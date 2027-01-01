"""How the Claude key is read, and what people see when it is missing or rejected."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.analysis import analyzer
from app.analysis import client as claude
from app.config import Settings
from app.services import assistant, impact

KEY = "sk-ant-test-not-a-real-key"


@pytest.fixture
def no_credentials(monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # no `ant auth login` profile
    monkeypatch.chdir(tmp_path)  # no .env
    monkeypatch.setattr(claude, "get_settings", lambda: Settings())


@pytest.mark.parametrize("pasted", [KEY, f"{KEY}\n", f"  {KEY} ", f'"{KEY}"', f"'{KEY}'\n"])
def test_pasted_key_is_cleaned(no_credentials, monkeypatch, pasted):
    monkeypatch.setenv("ANTHROPIC_API_KEY", pasted)
    assert claude.claude_client().api_key == KEY
    assert KEY not in repr(Settings())


def test_key_is_read_from_env_file(no_credentials, tmp_path):
    (tmp_path / ".env").write_text(f"ANTHROPIC_API_KEY={KEY}\n")
    assert claude.claude_client().api_key == KEY


@pytest.fixture
def rejecting_api():
    """A local stand-in for the Claude API that answers every request with 401."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", 0)))
            body = json.dumps({"type": "error", "error": {"type": "authentication_error",
                                                          "message": "invalid x-api-key"}}).encode()
            self.send_response(401)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


CALLS = [lambda: analyzer._claude_call("s", "u"), lambda: impact._claude_call("s", "u"),
         lambda: assistant._claude_call("s", [{"role": "user", "content": "u"}])]


@pytest.mark.parametrize("call", CALLS)
def test_missing_key_says_so(no_credentials, call):
    with pytest.raises(analyzer.AnalysisError, match="No Claude API key is configured"):
        call()


@pytest.mark.parametrize("call", CALLS)
def test_rejected_key_says_so(no_credentials, rejecting_api, monkeypatch, call):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", rejecting_api)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with pytest.raises(analyzer.AnalysisError, match="rejected the configured Claude API key") as err:
        call()
    assert KEY not in str(err.value) and not err.value.transient
