"""How the Claude key is read, and what people see when it is missing or rejected."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.analysis import analyzer
from app.analysis import client as claude
from app.config import Settings
from app.services import assistant, impact

from .fakes import fake_analysis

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
def claude_api(monkeypatch):
    """A local stand-in for the Claude API: answers with `replies` in turn and keeps the requests."""
    replies: list[tuple[int, dict]] = []
    requests: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            status, payload = replies.pop(0)
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield replies, requests
    server.shutdown()
    server.server_close()


def message(content, stop_reason):
    return 200, {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
                 "content": content, "stop_reason": stop_reason, "stop_sequence": None,
                 "usage": {"input_tokens": 100, "output_tokens": 50}}


def submission(analysis):
    return message([{"type": "thinking", "thinking": "", "signature": "sig"},
                    {"type": "tool_use", "id": "toolu_1", "name": "submit_analysis", "input": analysis}], "tool_use")


CALLS = [lambda: analyzer._claude_call("s", "u"), lambda: impact._claude_call("s", "u"),
         lambda: assistant._claude_call("s", [{"role": "user", "content": "u"}])]


@pytest.mark.parametrize("call", CALLS)
def test_missing_key_says_so(no_credentials, call):
    with pytest.raises(analyzer.AnalysisError, match="No Claude API key is configured"):
        call()


@pytest.mark.parametrize("call", CALLS)
def test_rejected_key_says_so(no_credentials, claude_api, call):
    claude_api[0].append((401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}))
    with pytest.raises(analyzer.AnalysisError, match="rejected the configured Claude API key") as err:
        call()
    assert KEY not in str(err.value) and not err.value.transient


def test_analysis_is_submitted_without_a_compiled_grammar(no_credentials, claude_api):
    replies, requests = claude_api
    good = fake_analysis().model_dump()
    replies.append(submission(good))
    result, model, tokens_in, tokens_out = analyzer._claude_call("s", "u")
    assert result.model_dump() == good
    assert (model, tokens_in, tokens_out) == ("claude-opus-5-5", 100, 50)
    # Strict modes compile the schema; this one is too large and the API answers 400.
    (sent,) = requests
    assert "format" not in sent["output_config"] and "output_format" not in sent
    assert not sent["tools"][0].get("strict")
    assert "migration" in sent["tools"][0]["input_schema"]["required"]


def test_invalid_analysis_is_corrected_once(no_credentials, claude_api):
    replies, requests = claude_api
    good = fake_analysis().model_dump()
    replies += [submission({**good, "severity": "urgent"}), submission(good)]
    result, _, tokens_in, tokens_out = analyzer._claude_call("s", "u")
    assert result.severity == "high" and (tokens_in, tokens_out) == (200, 100)
    assistant_turn, correction = requests[1]["messages"][1:]
    assert assistant_turn["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    (tool_result,) = correction["content"]
    assert tool_result["tool_use_id"] == "toolu_1" and tool_result["is_error"]
    assert "severity" in tool_result["content"]


def test_analysis_never_submitted_is_a_retryable_failure(no_credentials, claude_api):
    replies, requests = claude_api
    replies += [message([{"type": "text", "text": "The database was down."}], "end_turn")] * 2
    with pytest.raises(analyzer.AnalysisError, match="no valid structured analysis") as err:
        analyzer._claude_call("s", "u")
    assert err.value.transient and len(requests) == 2


@pytest.mark.parametrize("stop, text", [("refusal", "declined"), ("max_tokens", "cut off")])
def test_unusable_stop_reasons(no_credentials, claude_api, stop, text):
    claude_api[0].append(message([], stop))
    with pytest.raises(analyzer.AnalysisError, match=text):
        analyzer._claude_call("s", "u")
