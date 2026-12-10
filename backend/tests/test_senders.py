"""The sender scripts in senders/ against a real HTTP server running the API (PowerCenter itself is
not available here; the scripts are called the way a Command task would call them)."""

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from sqlalchemy import text

from app.analysis import analyzer

from .fakes import fake_analysis

SENDERS = Path(__file__).resolve().parents[2] / "senders"
SAMPLE = Path(__file__).resolve().parents[2] / "samples" / "powercenter" / "01_session_db_connection_no_listener.log"


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
    monkeypatch.setattr(analyzer, "_claude_call", lambda s, u: (fake_analysis(), "claude-opus-5-5", 1000, 500))


@pytest.fixture
def server(client):
    from app.main import app

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    token = client.post("/api/ingestion/tokens", json={"name": "pc-test"}).json()["token"]
    yield f"http://127.0.0.1:{port}", token
    srv.should_exit = True
    t.join(timeout=5)


def count(sql):
    from app.db import engine

    with engine().connect() as conn:
        return conn.execute(text(sql)).scalar()


def run_py(url, token, *args, env=None):
    e = {**os.environ, "CROSSSIGHT_TOKEN": token, **(env or {})}
    return subprocess.run([sys.executable, "-I", str(SENDERS / "crosssight_push.py"), "--url", url, "--allow-http",
                           "--settle-seconds", "0", "--retry-wait", "0", *args],
                          env=e, capture_output=True, text=True, timeout=60)


def run_sh(url, token, *args):
    e = {**os.environ, "CROSSSIGHT_TOKEN": token}
    return subprocess.run(["sh", str(SENDERS / "crosssight_push.sh"), "--url", url, "--allow-http",
                           "--settle-seconds", "0", *args], env=e, capture_output=True, text=True, timeout=60)


META = ["--platform", "powercenter", "--environment", "PROD", "--folder", "DW", "--workflow", "wf_LOAD",
        "--session", "s_m_LOAD", "--run-id", "4711"]


def test_python_sender_delivers_once(server, tmp_path):
    url, token = server
    log = tmp_path / "s_m_LOAD.log"
    shutil.copy(SAMPLE, log)
    r = run_py(url, token, "--log", str(log), *META)
    assert r.returncode == 0, r.stderr
    assert "delivered" in r.stderr and token not in r.stderr
    again = run_py(url, token, "--log", str(log), *META)
    assert "already received" in again.stderr
    assert count("SELECT count(*) FROM incidents") == 1
    assert count("SELECT idempotency_key FROM ingestion_jobs") == "powercenter:PROD:DW:wf_LOAD:s_m_LOAD:4711"
    assert count("SELECT source_metadata->>'environment' FROM ingestion_jobs") == "PROD"


@pytest.mark.skipif(shutil.which("curl") is None, reason="curl not installed")
def test_shell_sender_delivers_once(server, tmp_path):
    url, token = server
    log = tmp_path / "s_m_LOAD.log"
    shutil.copy(SAMPLE, log)
    r = run_sh(url, token, "--log", str(log), *META)
    assert r.returncode == 0 and "delivered (HTTP 202)" in r.stderr, r.stderr
    again = run_sh(url, token, "--log", str(log), *META)
    assert "delivered (HTTP 200)" in again.stderr
    assert count("SELECT count(*) FROM incidents") == 1
    assert count("SELECT idempotency_key FROM ingestion_jobs") == "powercenter:PROD:DW:wf_LOAD:s_m_LOAD:4711"


@pytest.mark.parametrize("runner", ["py", "sh"])
def test_large_log_is_sent_as_head_and_tail(server, tmp_path, runner):
    if runner == "sh" and shutil.which("curl") is None:
        pytest.skip("curl not installed")
    url, token = server
    log = tmp_path / "big.log"
    log.write_text(SAMPLE.read_text() + ("INFO filler line\n" * 20000) + "ERROR final failure line\n")
    run = run_py if runner == "py" else run_sh
    r = run(url, token, "--log", str(log), "--max-bytes", "50000", "--platform", "powercenter")
    assert r.returncode == 0, r.stderr
    raw = count("SELECT raw_log FROM incidents")
    assert len(raw) <= 50000 and "omitted from the middle" in raw
    assert raw.rstrip().endswith("ERROR final failure line")
    assert raw.startswith(SAMPLE.read_text()[:100])


def test_binary_log_is_converted_with_infacmd(server, tmp_path):
    url, token = server
    (tmp_path / "s_m_LOAD.log.bin").write_bytes(b"\x00\x01" * 5000)
    fake = tmp_path / "infacmd.sh"  # stands in for $INFA_HOME/isp/bin/infacmd.sh
    fake.write_text(f"#!/bin/sh\n# isp ConvertLogFile -in X -fm text -lo OUT\ncp '{SAMPLE}' \"$8\"\n")
    fake.chmod(0o755)
    r = run_py(url, token, "--log", str(tmp_path / "s_m_LOAD.log"), "--infacmd", str(fake), "--platform", "powercenter")
    assert r.returncode == 0, r.stderr
    assert count("SELECT log_filename FROM incidents") == "s_m_LOAD.log"
    assert "ORA-12541" in count("SELECT raw_log FROM incidents")


def test_binary_log_without_infacmd_is_not_sent(server, tmp_path):
    url, token = server
    (tmp_path / "x.log").write_bytes(b"\x00\x01" * 5000)
    r = run_py(url, token, "--log", str(tmp_path / "x.log"), env={"INFA_HOME": ""})
    assert r.returncode == 0 and "infacmd was not found" in r.stderr
    assert run_py(url, token, "--log", str(tmp_path / "x.log"), "--strict", env={"INFA_HOME": ""}).returncode == 1
    assert count("SELECT count(*) FROM incidents") == 0


def test_bad_token_is_reported_and_never_spooled(server, tmp_path):
    url, _ = server
    log = tmp_path / "a.log"
    shutil.copy(SAMPLE, log)
    r = run_py(url, "cs_ing_wrongwrongwrong", "--log", str(log), "--spool-dir", str(tmp_path / "spool"), "--strict")
    assert r.returncode == 1 and "HTTP 401" in r.stderr
    assert not (tmp_path / "spool").exists()


def test_unreachable_server_is_spooled_then_resent(server, tmp_path):
    url, token = server
    log = tmp_path / "a.log"
    shutil.copy(SAMPLE, log)
    spool = tmp_path / "spool"
    dead = "http://127.0.0.1:9"  # discard port: connection refused
    r = run_py(dead, token, "--log", str(log), *META, "--attempts", "2", "--spool-dir", str(spool))
    assert r.returncode == 0 and "saved for a later attempt" in r.stderr
    assert len(list(spool.glob("*.json"))) == 1
    assert token not in next(spool.glob("*.json")).read_text()

    r = run_py(url, token, "--resend-spool", "--spool-dir", str(spool))
    assert r.returncode == 0 and "delivered" in r.stderr, r.stderr
    assert list(spool.glob("*.json")) == []
    assert count("SELECT count(*) FROM incidents") == 1


def test_https_is_required_unless_allowed(tmp_path):
    r = subprocess.run([sys.executable, "-I", str(SENDERS / "crosssight_push.py"), "--url", "http://example.com",
                        "--log", "x"], env={**os.environ, "CROSSSIGHT_TOKEN": "cs_ing_x"}, capture_output=True, text=True)
    assert r.returncode == 2 and "https://" in r.stderr
