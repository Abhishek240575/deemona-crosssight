#!/usr/bin/env python3
"""Send an ETL failure log to CrossSight, which creates an incident and investigates it.

Standard library only; Python 3.6 or later; Linux, UNIX and Windows. Typical use, from a PowerCenter
Command task that runs when a session fails (see docs/etl-senders.md):

    crosssight_push.py --url https://crosssight-api.example.com \
        --token-file /opt/crosssight/token --platform powercenter --environment PROD \
        --folder DW_LOADS --workflow $PMWorkflowName --session s_m_LOAD_DIM_CUSTOMER \
        --run-id $PMWorkflowRunId --log $PMSessionLogDir/s_m_LOAD_DIM_CUSTOMER.log

What it does
  * Waits until the log file stops growing (a post-session command can run while the log is still
    being written), for at most --settle-seconds.
  * Uses <log>.bin when only the binary log exists, and converts a binary log to text with
    `infacmd isp ConvertLogFile` when INFA_HOME (or --infacmd) points at an Informatica installation.
  * Sends logs larger than --max-bytes as head + tail, with a marker line between them.
  * Builds an idempotency key from environment, folder, workflow, session/task and run id, so a
    repeated send never creates a second incident.
  * Retries timeouts, 429 and 5xx answers with growing waits (a sleeping free-plan server needs about
    a minute to wake up). If every attempt fails, the request is saved to --spool-dir; run with
    --resend-spool later (for example from cron) to deliver it.
  * Exits 0 even when CrossSight cannot be reached, so the ETL run's own status is never changed by
    this script. Use --strict to exit non-zero instead.
The token is read from --token-file or the CROSSSIGHT_TOKEN environment variable, never from the
command line, and is never printed."""

from __future__ import print_function

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

try:  # Python 3
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen
except ImportError:  # pragma: no cover
    sys.exit("crosssight_push.py needs Python 3.6 or later.")

VERSION = "1.0"
ENDPOINT = "/api/ingest/v1/logs"
RETRYABLE = {408, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}
TEXT_FIELDS = ("platform", "environment", "workflow", "session", "folder", "task", "mapping", "run_id", "occurred_at")


def log(msg):
    sys.stderr.write("crosssight_push: %s\n" % msg)


def read_token(args):
    if args.token_file:
        with open(args.token_file) as f:
            token = f.read().strip()
    else:
        token = os.environ.get("CROSSSIGHT_TOKEN", "").strip()
    if not token.startswith("cs_ing_"):
        raise SystemExit("No ingestion token: set CROSSSIGHT_TOKEN or pass --token-file (token starts with cs_ing_).")
    return token


def wait_until_stable(path, settle_seconds):
    """Return once the file size has not changed for 3 seconds, or after settle_seconds."""
    deadline = time.time() + settle_seconds
    last, stable_since = -1, time.time()
    while time.time() < deadline:
        size = os.path.getsize(path)
        if size != last:
            last, stable_since = size, time.time()
        elif time.time() - stable_since >= 3:
            return
        time.sleep(1)


def find_infacmd(args):
    if args.infacmd:
        return args.infacmd
    home = os.environ.get("INFA_HOME")
    if not home:
        return None
    for name in ("infacmd.sh", "infacmd.bat", "infacmd"):
        p = os.path.join(home, "isp", "bin", name)
        if os.path.exists(p):
            return p
    return None


def looks_binary(data):
    sample = data[:65536]
    return bool(sample) and sample.count(b"\x00") > len(sample) // 20


def convert_binary(path, args):
    infacmd = find_infacmd(args)
    if not infacmd:
        log("the log is binary and infacmd was not found (set INFA_HOME or --infacmd); sending is skipped. "
            "Alternatively enable 'Write Backward Compatible Session Log File' on the session.")
        return None
    out_dir = tempfile.mkdtemp(prefix="crosssight_")
    out = os.path.join(out_dir, "log.txt")
    try:
        subprocess.run([infacmd, "isp", "ConvertLogFile", "-in", path, "-fm", "text", "-lo", out],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=True)
        with open(out, "rb") as f:
            return f.read()
    except (OSError, subprocess.SubprocessError) as exc:
        log("infacmd ConvertLogFile failed (%s); sending is skipped." % exc.__class__.__name__)
        return None
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def read_log(args):
    path = args.log
    if not os.path.exists(path) and os.path.exists(path + ".bin"):
        path = path + ".bin"
    if not os.path.exists(path):
        log("log file not found: %s" % args.log)
        return None, None
    if args.settle_seconds > 0:
        wait_until_stable(path, args.settle_seconds)
    with open(path, "rb") as f:
        data = f.read()
    if looks_binary(data):
        data = convert_binary(path, args)
        if data is None:
            return None, None
    return trim(data, args.max_bytes), os.path.basename(args.log)


def trim(data, max_bytes):
    if len(data) <= max_bytes:
        return data
    head = max_bytes // 5
    tail = max_bytes - head - 200
    marker = ("\n... [crosssight_push: %d bytes omitted from the middle of this log] ...\n" % (len(data) - head - tail)).encode()
    head_part = data[:head].rsplit(b"\n", 1)[0]
    tail_part = data[-tail:].split(b"\n", 1)[-1]
    return head_part + marker + tail_part


def idempotency_key(meta, data):
    if meta.get("run_id"):
        parts = [meta.get("platform", ""), meta.get("environment", ""), meta.get("folder", ""), meta.get("workflow", ""),
                 meta.get("session", "") or meta.get("task", ""), meta["run_id"]]
        key = ":".join(parts)
    else:  # no run id: the server derives a key from the metadata and the log content
        return None
    key = re.sub(r"[^A-Za-z0-9._:/@=+-]", "_", key)
    return key[:200]


def multipart(fields, filename, data):
    boundary = "----crosssight" + uuid.uuid4().hex
    out = []
    for name, value in fields.items():
        out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n" % (boundary, name)).encode())
        out.append(value.encode("utf-8") + b"\r\n")
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename or "session.log")
    if not re.search(r"\.(log|txt|out|err|trc)$", safe_name, re.I):
        safe_name += ".log"
    out.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
                "Content-Type: text/plain\r\n\r\n" % (boundary, safe_name)).encode())
    out.append(data + b"\r\n")
    out.append(("--%s--\r\n" % boundary).encode())
    return b"".join(out), "multipart/form-data; boundary=" + boundary


def send_once(url, token, body, content_type, key, timeout):
    headers = {"Authorization": "Bearer " + token, "Content-Type": content_type,
               "User-Agent": "crosssight-push/" + VERSION, "Accept": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    req = Request(url.rstrip("/") + ENDPOINT, data=body, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}"), None
    except HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")[:500]
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        return exc.code, {"detail": text}, retry_after
    except (URLError, OSError) as exc:
        return None, {"detail": str(getattr(exc, "reason", exc))}, None


def deliver(args, token, request):
    """request = {"fields": {...}, "filename": str, "data_hex": str, "key": str|None}. Returns True when
    CrossSight has the log (new or already received), False when it should be tried again later, and
    raises SystemExit for answers that will never succeed (bad token, rejected log)."""
    data = bytes.fromhex(request["data_hex"])
    body, ctype = multipart(request["fields"], request["filename"], data)
    wait = args.retry_wait
    for attempt in range(1, args.attempts + 1):
        status, answer, retry_after = send_once(args.url, token, body, ctype, request.get("key"), args.timeout)
        if status in (200, 202):
            label = answer.get("status_label") or answer.get("status")
            dup = " (already received)" if answer.get("duplicate") else ""
            log("delivered%s: %s; incident %s" % (dup, label, answer.get("incident_url") or answer.get("incident_id")))
            return True
        if status is not None and status not in RETRYABLE:
            raise SystemExit("CrossSight refused the log (HTTP %s): %s" % (status, answer.get("detail", "")[:300]))
        why = "HTTP %s" % status if status else "no connection (%s)" % answer.get("detail")
        if attempt == args.attempts:
            log("attempt %d of %d failed: %s" % (attempt, args.attempts, why))
            break
        delay = wait
        if retry_after and retry_after.isdigit():
            delay = max(delay, int(retry_after))
        log("attempt %d of %d failed: %s; trying again in %ds" % (attempt, args.attempts, why, delay))
        time.sleep(delay + random.uniform(0, 1))
        wait = min(wait * 2, 300)
    return False


def spool(args, request):
    os.makedirs(args.spool_dir, exist_ok=True)
    try:
        os.chmod(args.spool_dir, 0o700)
    except OSError:
        pass
    path = os.path.join(args.spool_dir, "%d-%s.json" % (int(time.time()), uuid.uuid4().hex[:8]))
    with open(path, "w") as f:
        json.dump(request, f)
    log("saved for a later attempt: %s (run with --resend-spool to deliver)" % path)


def resend_spool(args, token):
    if not os.path.isdir(args.spool_dir):
        return 0
    left = 0
    for name in sorted(os.listdir(args.spool_dir)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(args.spool_dir, name)
        with open(path) as f:
            request = json.load(f)
        try:
            ok = deliver(args, token, request)
        except SystemExit as exc:  # will never succeed: drop it, but say why
            log("dropping %s: %s" % (name, exc))
            ok = True
        if ok:
            os.remove(path)
        else:
            left += 1
    return left


def parse_args(argv):
    p = argparse.ArgumentParser(description="Send an ETL failure log to CrossSight.")
    p.add_argument("--url", default=os.environ.get("CROSSSIGHT_URL"), help="CrossSight API base URL (or CROSSSIGHT_URL)")
    p.add_argument("--token-file", default=os.environ.get("CROSSSIGHT_TOKEN_FILE"),
                   help="file holding the ingestion token (or CROSSSIGHT_TOKEN / CROSSSIGHT_TOKEN_FILE)")
    p.add_argument("--log", help="path of the session, workflow or task log")
    p.add_argument("--text", help="send this text instead of a log file (for example an error message)")
    for name in TEXT_FIELDS:
        p.add_argument("--" + name.replace("_", "-"), dest=name, default="")
    p.add_argument("--idempotency-key", help="override the key built from the metadata")
    p.add_argument("--max-bytes", type=int, default=9 * 1024 * 1024)
    p.add_argument("--settle-seconds", type=int, default=30, help="wait at most this long for the log to stop growing")
    p.add_argument("--infacmd", help="path to infacmd.sh, for converting binary logs (default: $INFA_HOME/isp/bin)")
    p.add_argument("--attempts", type=int, default=5)
    p.add_argument("--retry-wait", type=int, default=15, help="seconds before the first retry; doubles each time")
    p.add_argument("--timeout", type=int, default=180, help="seconds to wait for each answer")
    p.add_argument("--spool-dir", default=os.environ.get("CROSSSIGHT_SPOOL_DIR") or
                   os.path.join(tempfile.gettempdir(), "crosssight-spool"))
    p.add_argument("--resend-spool", action="store_true", help="deliver logs saved by earlier failed sends, then exit")
    p.add_argument("--allow-http", action="store_true", help="allow a plain http:// URL (testing only)")
    p.add_argument("--strict", action="store_true", help="exit non-zero when the log could not be delivered")
    args = p.parse_args(argv)
    if not args.url:
        p.error("--url (or CROSSSIGHT_URL) is required")
    if not args.url.startswith("https://") and not args.allow_http:
        p.error("the URL must start with https:// (the token would otherwise travel in clear text)")
    if not args.resend_spool and not (args.log or args.text):
        p.error("give --log or --text")
    return args


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        token = read_token(args)
        if args.resend_spool:
            left = resend_spool(args, token)
            return 1 if (left and args.strict) else 0
        if args.text:
            data, filename = args.text.encode("utf-8"), "message.txt"
        else:
            data, filename = read_log(args)
            if data is None:
                return 1 if args.strict else 0
        meta = {k: getattr(args, k) for k in TEXT_FIELDS if getattr(args, k)}
        request = {"fields": meta, "filename": filename, "data_hex": data.hex(),
                   "key": args.idempotency_key or idempotency_key(meta, data)}
        if deliver(args, token, request):
            return 0
        spool(args, request)
        return 1 if args.strict else 0
    except SystemExit as exc:
        if isinstance(exc.code, str):
            log(exc.code)
            return 1 if args.strict else 0
        raise


if __name__ == "__main__":
    sys.exit(main())
