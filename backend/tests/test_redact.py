"""Credentials never reach the Claude API, and evidence that only looks like one is left alone."""

import json

import httpx2 as httpx
import pytest

from app.analysis import client as client_mod
from app.security.redact import MASK, redact, redact_content

SECRETS = [
    ("Connecting with user=etl password=Tiger#123 to ORCL", "Tiger#123"),
    ("PWD: s3cr3t!x;", "s3cr3t!x"),
    ("$$SRC_DB_PASSWORD=abc.def", "abc.def"),
    ("$PMTargetPwd = [hunter2 x]", "hunter2 x"),
    ('{"username": "bob", "password": "p w \' d"}', "p w ' d"),
    ('{\\"client_secret\\": \\"q9Q9q9\\"}', "q9Q9q9"),
    ("<password>abc123</password>", "abc123"),
    ("Authorization: Bearer abc.DEF-123", "abc.DEF-123"),
    ("authorization=Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    ("icSessionId: 4kfQw2Lm99", "4kfQw2Lm99"),
    ("INFA-SESSION-ID=7hJkL0", "7hJkL0"),
    ("jdbc:postgresql://etl:pa55w0rd@db.example.com/x", "pa55w0rd"),
    ("sqlplus -s scott/tiger@ORCL", "/tiger"),
    ("pmcmd startworkflow -sv IS -d Dom -u admin -p Adm1n! -f F wf_X", "Adm1n!"),
    ("key AKIAABCDEFGHIJKLMNOP used", "AKIAABCDEFGHIJKLMNOP"),
    ("sk-ant-api03-abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnop"),
    ("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln", "eyJzdWIi"),
    ("https://x.blob.core.windows.net/c?sv=1&sig=Zm9v%3D", "Zm9v"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\nxyz\n-----END RSA PRIVATE KEY-----", "MIIabc"),
    ("-----BEGIN PRIVATE KEY-----\nMIIcut off", "MIIcut"),
]


@pytest.mark.parametrize("text, secret", SECRETS)
def test_secret_is_removed(text, secret):
    out = redact(text)
    assert secret not in out and MASK in out
    assert redact(out) == out  # running it twice changes nothing more


@pytest.mark.parametrize("text", [
    "ORA-01017: invalid username/password; logon denied",
    "ORA-28001: the password has expired",
    "Unexpected token: SELECT near line 4",
    "Error opening file /data/in/a@b.csv",
    "ORA-00001: unique constraint (DW.PK_DIM_CUSTOMER) violated",
    "Parameter file [/infa/params/sap_hr_parameters.prm] not found.",
    "TO_DATE($$LastRun,'YYYY-MM-DD') in port [NewSourcePullUTCDate]",
    "$PMTargetFileDir=[/data/out]",
    "URL https://api.example.com:443/v1/users returned 401 Unauthorized",
])
def test_evidence_is_unchanged(text):
    assert redact(text) == text


def test_signed_thinking_blocks_go_back_unchanged():
    block = {"type": "thinking", "thinking": "password=x", "signature": "s"}
    assert redact_content([block, {"type": "text", "text": "password=x"}]) == [block, {"type": "text", "text": f"password={MASK}"}]


def test_every_claude_request_is_redacted(monkeypatch):
    """Checked on the bytes that go out, so it covers every feature that uses the shared client."""
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "x", "content": [],
                                         "stop_reason": "end_turn", "stop_sequence": None,
                                         "usage": {"input_tokens": 1, "output_tokens": 1}})

    monkeypatch.setattr(client_mod.get_settings(), "anthropic_api_key", "test-key")
    c = client_mod.claude_client().with_options(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    messages = [{"role": "user", "content": "login failed, password=Tiger1"},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "n", "input": {"q": "pwd=Tiger1"}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "secret: Tiger1"}]}]
    c.messages.create(model="x", max_tokens=5, messages=messages)
    c.beta.messages.create(model="x", max_tokens=5, messages=messages)
    assert len(sent) == 2
    for body in sent:
        assert "Tiger1" not in json.dumps(body) and "login failed, password=" in json.dumps(body)
        assert body["messages"][1]["content"][0]["id"] == "t1"


def test_features_only_build_the_client_in_one_place():
    from pathlib import Path

    app = Path(client_mod.__file__).parents[1]
    builders = [p.name for p in app.rglob("*.py") if "anthropic.Anthropic(" in p.read_text() or "AsyncAnthropic(" in p.read_text()]
    assert builders == []  # only RedactingClient, in app/analysis/client.py
