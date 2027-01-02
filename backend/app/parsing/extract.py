"""Turns an uploaded file into text logs the parser can read.

  text   .log, .txt or anything else that is not one of the below: used exactly as it is
  csv    a header row naming at least a message column; one record per row
  json   an array of records, an object holding one, or one JSON object per line
  xml    repeated elements carrying a message (as attributes or child elements)
  zip    each log file inside becomes its own log

Structured records are written out in the Log Viewer export layout, one record each, with every field value
taken from the file. Nothing is guessed: a file with no recognisable message field is refused. The caller
keeps the original bytes, because line numbers then refer to the converted text.

Everything here treats the file as hostile: sizes are checked while reading, not taken from headers, archives
are never unpacked to disk, nested archives are not opened, and XML entity declarations are refused."""

from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

MAX_ZIP_LOGS = 10
MAX_ZIP_ENTRIES = 200
MAX_RECORDS = 200_000
LOG_SUFFIXES = {".log", ".txt", ".out", ".csv", ".json", ".jsonl", ".xml", ""}


class ExtractError(ValueError):
    """The file cannot be used; the message is shown to the user."""


@dataclass
class ExtractedLog:
    name: str
    text: str
    source_format: str = "text"  # text | csv | json | xml
    original: bytes | None = None  # kept when the text was converted


@dataclass
class Extraction:
    logs: list[ExtractedLog]
    skipped: list[str] = field(default_factory=list)  # "name: why"


def decode(data: bytes) -> str:
    if not data.strip():
        raise ExtractError("The log is empty.")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    sample = data[:65536]
    if sample.count(b"\x00") > len(sample) // 20:
        raise ExtractError(
            "This looks like a binary PowerCenter log (.bin). Export it as text from the Log Viewer, "
            "or enable 'Write Backward Compatible Session Log File' on the session, then upload the text log."
        )
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = data.decode("utf-8", errors="replace")
    return text.replace("\x00", "")  # PostgreSQL text cannot hold NUL


# --- structured records ------------------------------------------------------------------------------

_ALIASES = {
    "ts": ("timestamp", "time", "datetime", "logtime", "eventtime", "date", "ts", "starttime"),
    "sev": ("severity", "level", "loglevel", "sev", "messagetype"),
    "code": ("code", "messagecode", "errorcode", "msgcode", "messageid"),
    "thread": ("thread", "threadname", "component", "logger"),
    "node": ("node", "nodename", "host", "hostname"),
    "msg": ("message", "msg", "errormessage", "errormsg", "messagetext", "logmessage", "text", "description", "error"),
}
_SEVERITIES = {"TRACE", "DEBUG", "INFO", "WARNING", "WARN", "ERROR", "FATAL", "SEVERE", "FINE", "FINER", "FINEST", "CONFIG"}
_CODE = re.compile(r"[A-Z][A-Z0-9]{1,15}_\d{1,6}")
_ERROR_WORDS = re.compile(r"\b(error|fail(?:ed|ure)?|exception|fatal|severe|ORA-\d{5}|denied|refused)\b", re.IGNORECASE)


def _key(name: str) -> str:
    return re.sub(r"[^a-z]", "", str(name).lower())


def _pick(record: dict[str, Any], what: str) -> str:
    by_key = {_key(k): v for k, v in record.items()}
    for alias in _ALIASES[what]:
        v = by_key.get(alias)
        if v not in (None, "") and not isinstance(v, (dict, list)):
            return str(v).strip()
    return ""


def _has_message(record: Any) -> bool:
    return isinstance(record, dict) and bool(_pick(record, "msg"))


def _render(records: Iterable[dict[str, Any]], what: str) -> str:
    """Log Viewer export layout: severity, time, node, thread, code, message, separated by tabs."""
    lines: list[str] = []
    found = 0
    for n, r in enumerate(records, start=1):
        if n > MAX_RECORDS:
            raise ExtractError(f"The {what} file has more than {MAX_RECORDS:,} records. Export only the failed run.")
        msg = _pick(r, "msg")
        if not msg:
            continue
        found += 1
        code = _pick(r, "code")
        if code and not _CODE.fullmatch(code):
            msg, code = f"{code}: {msg}", ""  # e.g. ORA-00001; the parser finds it in the message
        sev = _pick(r, "sev").upper()
        if sev not in _SEVERITIES:
            # No usable severity in the file: classify by wording, as the parser does for plain text.
            sev = "ERROR" if _ERROR_WORDS.search(msg) else "INFO"
        cells = [sev, *(" ".join(_pick(r, k).split()) for k in ("ts", "node", "thread")), code]
        first, *rest = msg.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        # Continuation lines are indented so that text inside a message can never pass for a new record.
        lines.append("\t".join([*cells, first.replace("\t", " ")]) + "".join(f"\n  {c}" for c in rest))
    if not found:
        raise ExtractError(f"No log messages were found in this {what} file. It needs a field named message (or msg, "
                           "error message, description). Otherwise upload the log as text.")
    return "\n".join(lines) + "\n"


def _csv_text(text: str) -> str:
    first = text.lstrip("\n").split("\n", 1)[0]
    delimiter = max(",;\t|", key=first.count)
    csv.field_size_limit(10 * 1024 * 1024)
    try:
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        names = [_key(n) for n in reader.fieldnames or [] if n]
        if not any(a in names for a in _ALIASES["msg"]):
            raise ExtractError("The first row of the CSV file must name the columns, one of them message "
                               "(or msg, error message, description).")
        return _render(({k: v for k, v in row.items() if isinstance(k, str)} for row in reader), "CSV")
    except csv.Error as exc:
        raise ExtractError(f"The CSV file cannot be read: {exc}") from exc


def _find_records(value: Any, depth: int = 0) -> list[dict[str, Any]] | None:
    """The first list of records with messages, looking a few levels into wrapper objects."""
    if isinstance(value, list):
        records = [v for v in value if isinstance(v, dict)]
        if any(_has_message(r) for r in records):
            return records
    if depth < 4:
        children = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
        for child in children:
            if isinstance(child, (dict, list)) and (hit := _find_records(child, depth + 1)) is not None:
                return hit
    return [value] if _has_message(value) else None


def _json_text(text: str) -> str:
    try:
        value: Any = json.loads(text)
    except RecursionError as exc:
        raise ExtractError("The JSON file is nested too deeply.") from exc
    except ValueError as whole:
        value = []
        for n, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                value.append(json.loads(line))
            except (ValueError, RecursionError):
                raise ExtractError(f"The JSON file cannot be read: {whole}" if n == 1 else
                                   f"Line {n} of the JSON file is not a complete record.") from whole
    records = _find_records(value)
    return _render(records or [], "JSON")


def _xml_text(data: bytes) -> str:
    if re.search(rb"<!\s*(?:ENTITY|DOCTYPE[^>]*\[)", data, re.IGNORECASE) or data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise ExtractError("The XML file declares entities or uses an encoding CrossSight does not accept. Save it as UTF-8 without them.")
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise ExtractError(f"The XML file cannot be read: {exc}") from exc
    if root.tag == "POWERMART":
        raise ExtractError("This is a PowerCenter mapping export, not a log. Upload the log first, then add this file "
                           "under Mapping design on the incident.")

    def records() -> Iterable[dict[str, Any]]:
        for el in root.iter():
            r: dict[str, Any] = {k.rsplit("}", 1)[-1]: v for k, v in el.attrib.items()}
            for child in el:
                if len(child) == 0 and (child.text or "").strip():
                    r.setdefault(child.tag.rsplit("}", 1)[-1], child.text)
            if _has_message(r):
                yield r

    return _render(records(), "XML")


# --- files -------------------------------------------------------------------------------------------

def _sniff(name: str, data: bytes) -> str:
    suffix = PurePosixPath(name.replace("\\", "/")).suffix.lower()
    if data[:4] == b"PK\x03\x04" or suffix == ".zip":
        return "zip"
    return {".csv": "csv", ".json": "json", ".jsonl": "json", ".xml": "xml"}.get(suffix, "text")


def _single(name: str, data: bytes) -> ExtractedLog:
    kind = _sniff(name, data)
    if kind == "zip":
        raise ExtractError("An archive inside the archive is not opened.")
    text = decode(data)
    if kind == "text":
        return ExtractedLog(name, text)
    converted = _csv_text(text) if kind == "csv" else _json_text(text) if kind == "json" else _xml_text(data)
    return ExtractedLog(name, converted, kind, data)


def _zip_logs(data: bytes, max_bytes: int) -> Extraction:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError) as exc:
        raise ExtractError("The ZIP file is damaged or not a ZIP file.") from exc
    out = Extraction([])
    with archive:
        entries = [i for i in archive.infolist() if not i.is_dir()]
        if len(entries) > MAX_ZIP_ENTRIES:
            raise ExtractError(f"The ZIP file holds more than {MAX_ZIP_ENTRIES} files. Include only the logs of the failed run.")
        left = max_bytes
        for info in entries:
            path = PurePosixPath(info.filename.replace("\\", "/"))
            name = path.name[:300]
            if "__MACOSX" in path.parts or name.startswith("."):
                continue
            if path.suffix.lower() not in LOG_SUFFIXES:
                out.skipped.append(f"{name}: not a log file type")
                continue
            if info.flag_bits & 0x1:
                raise ExtractError("The ZIP file is password-protected. Upload it without a password.")
            if len(out.logs) >= MAX_ZIP_LOGS:
                out.skipped.append(f"{name}: only the first {MAX_ZIP_LOGS} logs are used")
                continue
            try:
                with archive.open(info) as f:
                    content = f.read(left + 1)  # bounded by what is really there, not by the declared size
            except (zipfile.BadZipFile, NotImplementedError, EOFError, OSError, RuntimeError, ValueError) as exc:
                out.skipped.append(f"{name}: cannot be read ({exc})")
                continue
            except Exception as exc:  # zlib.error, lzma.LZMAError
                out.skipped.append(f"{name}: damaged ({type(exc).__name__})")
                continue
            if len(content) > left:
                raise ExtractError(f"The logs in the ZIP file are larger than {max_bytes // (1024 * 1024)} MB when unpacked.")
            left -= len(content)
            try:
                out.logs.append(_single(name, content))
            except ExtractError as exc:
                out.skipped.append(f"{name}: {exc}")
    if not out.logs:
        raise ExtractError("The ZIP file contains no usable log." + (f" {'; '.join(out.skipped[:5])}" if out.skipped else ""))
    return out


def extract(name: str, data: bytes, max_bytes: int) -> Extraction:
    if _sniff(name, data) == "zip":
        return _zip_logs(data, max_bytes)
    return Extraction([_single(name, data)])
