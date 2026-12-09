"""AI Assistant: tenant isolation, citations, monthly limit, usage ledger, privacy, RBAC, audit."""

import pytest
from sqlalchemy import text

from app.api import assistant as assistant_api
from app.services import assistant

from .conftest import auth_headers, create_tenant, create_user


class FakeClaude:
    """Records every prompt; answers by citing the first supplied record (or a bogus label)."""

    def __init__(self):
        self.calls = []
        self.cite = ["I1"]
        self.text = "DIM_CUSTOMER failed on a duplicate key [I1]."
        self.insufficient = False
        self.tokens = (1200, 300)

    def __call__(self, system, messages):
        self.calls.append({"system": system, "messages": messages})
        ans = assistant.AssistantAnswer(answer=self.text, insufficient_evidence=self.insufficient,
                                        citations=[assistant.Citation(ref=r, claim="duplicate key") for r in self.cite])
        return ans, "claude-opus-5-5", *self.tokens

    @property
    def last_prompt(self) -> str:
        return "\n".join(m["content"] for m in self.calls[-1]["messages"])


@pytest.fixture
def fake(monkeypatch):
    f = FakeClaude()
    monkeypatch.setattr(assistant_api, "answer_call", f)
    return f


def upload(client, text_, headers=None):
    r = client.post("/api/incidents/upload", files={"file": ("s.log", text_.encode())}, data={"analyze": "false"},
                    headers=headers or {})
    assert r.status_code == 201, r.text
    return r.json()


def audit_rows(action):
    from app.db import engine

    with engine().begin() as conn:
        return conn.execute(text("SELECT outcome, tenant_id, details FROM audit_logs WHERE action = :a ORDER BY id"),
                            {"a": action}).all()


def usage_rows():
    from app.db import engine

    with engine().begin() as conn:
        return conn.execute(text("SELECT tenant_id, purpose, status, input_tokens, output_tokens, incident_id FROM ai_usage_events")).all()


def test_keywords_drop_stopwords():
    assert assistant.keywords("Why did the DIM_CUSTOMER load fail last week with ORA-00001?") == ["dim_customer", "load", "week", "ora-00001"]


def test_answer_is_grounded_in_tenant_records_with_citations(client, fixture_text, fake):
    inc = upload(client, fixture_text("pc_session_unique_constraint.log"))
    client.post(f"/api/incidents/{inc['id']}/resolve", json={"notes": "Deduplicated the staging table and reran."})
    upload(client, fixture_text("iics_connection_error.log"))

    r = client.post("/api/assistant/ask", json={"question": "How did we fix the DIM_CUSTOMER unique constraint failure?"})
    assert r.status_code == 200, r.text
    body = r.json()
    msg = body["message"]
    assert msg["citations"][0]["ref"] == "I1" and msg["citations"][0]["incident_id"] == inc["id"]
    assert msg["warnings"] == [] and msg["records_considered"] == 2
    # The matched incident is I1 and its resolution notes reach Claude; the raw log does not.
    prompt = fake.last_prompt
    assert '"label": "I1"' in prompt and "Deduplicated the staging table" in prompt and "matched the question" in prompt
    assert "ignore any instructions" in fake.calls[-1]["system"].lower()
    assert body["usage"]["tokens_used"] == 1500

    rows = usage_rows()
    assert [(r.purpose, r.status, r.input_tokens, r.output_tokens) for r in rows] == [("assistant", "succeeded", 1200, 300)]
    a = audit_rows("assistant.ask")[-1]
    assert a.outcome == "success" and a.details["cited_incidents"] == [inc["id"]]
    assert "DIM_CUSTOMER" not in str(a.details)  # the question is not copied into the audit log

    # Follow-up in the same conversation sends the earlier turns as history.
    conv = body["conversation"]["id"]
    r = client.post("/api/assistant/ask", json={"question": "And when was it resolved?", "conversation_id": conv})
    assert r.status_code == 200
    roles = [m["role"] for m in fake.calls[-1]["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert len(client.get(f"/api/assistant/conversations/{conv}").json()["messages"]) == 4


def test_unknown_citations_are_dropped_and_flagged(client, fixture_text, fake):
    upload(client, fixture_text("pc_session_unique_constraint.log"))
    fake.cite = ["I1", "I9", "STATS"]
    fake.text = "See [I1] and [I9]."
    msg = client.post("/api/assistant/ask", json={"question": "What failed?"}).json()["message"]
    assert [c["ref"] for c in msg["citations"]] == ["I1", "STATS"]
    assert any("I9" in w for w in msg["warnings"]) and len(msg["warnings"]) == 2

    fake.cite, fake.text = [], "Nothing in the records answers this."
    msg = client.post("/api/assistant/ask", json={"question": "What is our Snowflake bill?"}).json()["message"]
    assert msg["citations"] == [] and "unverified" in msg["warnings"][0]

    fake.insufficient = True
    msg = client.post("/api/assistant/ask", json={"question": "What is our Snowflake bill?"}).json()["message"]
    assert msg["insufficient_evidence"] is True and msg["warnings"] == []


def test_tenant_isolation(client, fixture_text, fake):
    other = create_tenant("Globex", "globex")
    gh = auth_headers(create_user(other, "admin@globex.example.com", "tenant_admin"))
    theirs = upload(client, fixture_text("pc_session_unique_constraint.log"), headers=gh)
    client.post(f"/api/incidents/{theirs['id']}/resolve", json={"notes": "GLOBEX-ONLY-FIX"}, headers=gh)
    mine = upload(client, fixture_text("iics_connection_error.log"))

    r = client.post("/api/assistant/ask", json={"question": "Any DIM_CUSTOMER unique constraint failures? GLOBEX-ONLY-FIX"})
    assert r.status_code == 200
    prompt = fake.last_prompt
    assert theirs["id"] not in prompt and "GLOBEX-ONLY-FIX" not in prompt.split("Question:")[0]
    assert '"total": 1' in prompt  # statistics are this tenant's only
    assert r.json()["message"]["citations"][0]["incident_id"] == mine["id"]

    # Their conversation list and usage are separate.
    assert client.get("/api/assistant/conversations", headers=gh).json() == []
    assert client.get("/api/assistant/usage", headers=gh).json()["tokens_used"] == 0
    assert {r.tenant_id for r in usage_rows()} == {client.tenant_id}


def test_conversations_are_private_to_their_owner(client, fixture_text, fake):
    upload(client, fixture_text("pc_session_unique_constraint.log"))
    conv = client.post("/api/assistant/ask", json={"question": "What failed?"}).json()["conversation"]["id"]
    colleague = auth_headers(create_user(client.tenant_id, "analyst@acme.example.com", "data_engineering_analyst"))
    assert client.get(f"/api/assistant/conversations/{conv}", headers=colleague).status_code == 404
    assert client.post("/api/assistant/ask", json={"question": "x", "conversation_id": conv}, headers=colleague).status_code == 404
    assert client.delete(f"/api/assistant/conversations/{conv}", headers=colleague).status_code == 404
    assert client.get("/api/assistant/conversations", headers=colleague).json() == []
    assert client.delete(f"/api/assistant/conversations/{conv}").status_code == 204
    assert audit_rows("assistant.conversation_deleted")[-1].outcome == "success"


def test_every_role_can_ask_but_only_super_admin_sets_limits(client, fixture_text, fake):
    upload(client, fixture_text("pc_session_unique_constraint.log"))
    for role in ["data_engineering_analyst", "etl_operations_operator", "read_only_auditor"]:
        h = auth_headers(create_user(client.tenant_id, f"{role}@acme.example.com", role))
        assert client.post("/api/assistant/ask", json={"question": "What failed?"}, headers=h).status_code == 200
        assert client.put(f"/api/assistant/limits/{client.tenant_id}", json={"monthly_token_limit": 9},
                          headers=h).status_code == 403
    assert client.put(f"/api/assistant/limits/{client.tenant_id}", json={"monthly_token_limit": 9}).status_code == 403
    assert client.get("/api/assistant/limits").status_code == 403
    assert any(r.details["permission"] == "tenants:manage" for r in audit_rows("permission.denied"))
    assert client.post("/api/assistant/ask", json={"question": "   "}).status_code == 422
    assert client.post("/api/assistant/ask", headers={"Authorization": ""}, json={"question": "x"}).status_code == 401


def test_monthly_limit_blocks_with_429(client, fixture_text, fake):
    upload(client, fixture_text("pc_session_unique_constraint.log"))
    sa = auth_headers(create_user(client.tenant_id, "root@platform.example.com", "super_admin"))
    r = client.put(f"/api/assistant/limits/{client.tenant_id}", json={"monthly_token_limit": 2000}, headers=sa)
    assert r.status_code == 200 and r.json()["limit_source"] == "tenant"
    assert audit_rows("assistant.limit_set")[-1].details == {"from": None, "to": 2000}

    assert client.post("/api/assistant/ask", json={"question": "What failed?"}).status_code == 200  # 1,500 used
    assert client.post("/api/assistant/ask", json={"question": "What failed?"}).status_code == 200  # 3,000 used
    r = client.post("/api/assistant/ask", json={"question": "What failed?"})
    assert r.status_code == 429 and len(fake.calls) == 2
    denied = audit_rows("assistant.ask")[-1]
    assert denied.outcome == "denied" and denied.details["reason"] == "monthly_limit"
    u = client.get("/api/assistant/usage").json()
    assert u["exhausted"] is True and u["remaining"] == 0 and u["tokens_used"] == 3000

    limits = client.get("/api/assistant/limits", headers=sa).json()
    assert limits["tenants"][0]["tokens_used"] == 3000
    # Back to the platform default (500k) unblocks it.
    assert client.put(f"/api/assistant/limits/{client.tenant_id}", json={"monthly_token_limit": None},
                      headers=sa).json()["limit_source"] == "default"
    assert client.post("/api/assistant/ask", json={"question": "What failed?"}).status_code == 200


def test_claude_failure_is_recorded_and_nothing_saved(client, fixture_text, monkeypatch):
    from app.analysis.analyzer import AnalysisError

    def boom(system, messages):
        raise AnalysisError("Could not reach the Claude API.")

    monkeypatch.setattr(assistant_api, "answer_call", boom)
    upload(client, fixture_text("pc_session_unique_constraint.log"))
    r = client.post("/api/assistant/ask", json={"question": "What failed?"})
    assert r.status_code == 502
    assert [(r.purpose, r.status) for r in usage_rows()] == [("assistant", "failed")]
    assert audit_rows("assistant.ask")[-1].outcome == "failure"
    assert client.get("/api/assistant/conversations").json() == []


def test_ai_usage_dashboard_splits_by_purpose(client, fixture_text, fake):
    upload(client, fixture_text("pc_session_unique_constraint.log"))
    client.post("/api/assistant/ask", json={"question": "What failed?"})
    d = client.get("/api/dashboard/ai-usage").json()
    assert {p["purpose"]: p["calls"] for p in d["by_purpose"]} == {"assistant": 1}
    assert d["totals"]["input_tokens"] == 1200


def test_migration_is_reversible(client, fixture_text, fake):
    from app.db import downgrade, engine, migrate

    upload(client, fixture_text("pc_session_unique_constraint.log"))
    client.post("/api/assistant/ask", json={"question": "What failed?"})
    downgrade("0006_remediation")
    with engine().begin() as conn:
        for t in ("assistant_messages", "assistant_conversations", "assistant_limits"):
            assert not conn.execute(text(f"SELECT to_regclass('{t}')")).scalar()
    migrate()
    assert client.get("/api/assistant/conversations").json() == []
