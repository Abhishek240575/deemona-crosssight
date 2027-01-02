"""Evidence, inference and validation in the API; resolutions and the knowledge base built from them."""

import pytest

from app.analysis import analyzer

from .conftest import auth_headers, create_tenant, create_user
from .fakes import fake_analysis

RESOLUTION = {"confirmed_root_cause": "The source sent CUSTOMER_ID 1001 twice.", "cause_verified": True, "cause_match": "correct",
              "applied_solution": "Deduplicated the source file.", "solution_match": "modified", "outcome": "worked",
              "outcome_evidence": "Rerun 5512 loaded 1,200 rows."}


@pytest.fixture
def prompts(monkeypatch):
    seen: list[str] = []

    def call(system, user):
        seen.append(user)
        return fake_analysis(status="probable"), "claude-opus-5-5", 1000, 500

    monkeypatch.setattr(analyzer, "_claude_call", call)
    return seen


@pytest.fixture
def iid(client, prompts, fixture_text):
    return upload(client, fixture_text)


def upload(client, fixture_text):
    return client.post("/api/incidents/upload", files={"file": ("s.log", fixture_text("pc_session_unique_constraint.log").encode())}).json()["id"]


def rca(client, iid):
    r = client.get(f"/api/incidents/{iid}/rca")
    assert r.status_code == 200, r.text
    return r.json()


def validate(client, iid, key, outcome, finding=""):
    return client.post(f"/api/incidents/{iid}/validations", json={"check_key": key, "outcome": outcome, "finding": finding})


def resolve(client, iid, **over):
    return client.post(f"/api/incidents/{iid}/resolution", json={**RESOLUTION, **over})


def test_three_parts_are_separate(client, iid):
    v = rca(client, iid)
    assert v["evidence"]["quality"] == "strong" and "ORA-00001" in v["evidence"]["extracted"]["error_codes"]
    assert all(o["evidence_ids"] for o in v["evidence"]["observations"])
    assert v["inference"]["state"] == "probable" and v["inference"]["assumptions"]
    (check,) = [c for c in v["validation"]["checks"] if c["applies_to"] == -1]
    assert check["result"] is None and v["validation"]["required"]
    assert v["fix"]["state"] == "recommended"
    assert v["impact"]["technical"]["severity"] == "high"
    assert v["impact"]["business"]["assessed"] is False  # severity is not turned into business impact


def test_log_stating_a_cause_is_not_a_confirmed_cause(client, monkeypatch, fixture_text):
    monkeypatch.setattr(analyzer, "_claude_call", lambda s, u: (fake_analysis(), "m", 1, 1))
    assert rca(client, upload(client, fixture_text))["inference"]["state"] == "stated_by_log"


def test_validation_confirms_or_refutes_and_reaches_the_next_investigation(client, iid, prompts):
    key = next(c["key"] for c in rca(client, iid)["validation"]["checks"])
    assert validate(client, iid, key, "refuted").status_code == 422  # say what was found
    assert validate(client, iid, "nope", "confirmed").status_code == 404
    r = validate(client, iid, key, "confirmed", "2 rows for 1001").json()
    assert r["inference"]["state"] == "confirmed" and not r["validation"]["required"]
    assert r["fix"]["state"] == "recommended"  # a confirmed cause does not verify a fix
    r = validate(client, iid, key, "refuted", "No duplicates in the source").json()
    assert r["inference"]["state"] == "refuted"  # the later result wins
    client.post(f"/api/incidents/{iid}/analyze")
    assert "<engineer_findings>" in prompts[-1] and "No duplicates in the source" in prompts[-1]
    again = rca(client, iid)
    assert again["attempt"] == 2 and again["inference"]["state"] == "probable"  # the old result judged the old attempt
    assert again["validation"]["checks"][0]["result"]["counts"] is False


def test_resolution_keeps_suggestion_and_reality(client, iid):
    r = resolve(client, iid, minutes_to_resolve=95)
    assert r.status_code == 201, r.text
    v = r.json()
    res = v["resolution"]
    assert "duplicate an existing CUSTOMER_KEY" in res["suggested_root_cause"] and res["recommended_solution"] == ["Deduplicate in the mapping"]
    assert res["confirmed_root_cause"].startswith("The source sent") and (res["minutes_to_resolve"], res["minutes_source"]) == (95, "engineer")
    assert v["inference"]["state"] == "confirmed" and v["fix"]["state"] == "verified"
    d = client.get(f"/api/incidents/{iid}").json()
    assert d["status"] == "resolved" and "Cause (verified)" in d["resolution_notes"] and "Fix (worked)" in d["resolution_notes"]
    assert any(e["action"] == "incident.resolution" for e in client.get("/api/audit-logs").json()["items"])


def test_unverified_claims_stay_unverified(client, iid):
    assert resolve(client, iid, outcome_evidence=" ").status_code == 422
    v = resolve(client, iid, cause_verified=False, outcome="not_verified", outcome_evidence="").json()
    assert v["inference"]["state"] == "probable" and v["fix"]["state"] == "applied_not_verified"
    notes = client.get(f"/api/incidents/{iid}").json()["resolution_notes"]
    assert "Cause (not verified)" in notes and "not verified yet" in notes


def test_fix_that_did_not_work_leaves_the_incident_open(client, iid, prompts):
    first = resolve(client, iid).json()["resolution"]
    v = resolve(client, iid, outcome="did_not_work", outcome_evidence="Failed again with ORA-00001.").json()
    assert v["fix"]["state"] == "did_not_work" and len(v["earlier_resolutions"]) == 1 and v["earlier_resolutions"][0]["id"] == first["id"]
    d = client.get(f"/api/incidents/{iid}").json()
    assert d["status"] == "analyzed" and d["resolved_at"] is None and d["resolution_notes"] is None
    client.post(f"/api/incidents/{iid}/analyze")
    assert "Result: did not work" in prompts[-1]


def test_wrong_suggestion_is_recorded_as_wrong(client, iid):
    v = resolve(client, iid, cause_match="incorrect", confirmed_root_cause="Two runs overlapped.", solution_match="different").json()
    assert v["inference"]["state"] == "refuted" and v["fix"]["state"] == "not_used"


def test_knowledge_base_measures_suggestions_and_informs_repeats(client, iid, prompts, fixture_text):
    resolve(client, iid, minutes_to_resolve=60)
    other = upload(client, fixture_text)
    assert "actual root cause (verified by an engineer): The source sent" in prompts[-1]
    resolve(client, other, cause_match="incorrect", outcome="partly_worked", outcome_evidence="", minutes_to_resolve=120)
    kb = client.get("/api/knowledge-base").json()
    s = kb["stats"]
    assert (s["recorded"], s["causes_judged"], s["causes_correct"], s["fixes_judged"], s["fixes_worked"]) == (2, 2, 1, 2, 1)
    assert s["median_minutes"] == 90 and kb["accuracy_by_status"] == [{"status": "probable", "judged": 2, "correct": 1}]
    assert next(e for e in kb["entries"] if e["incident_id"] == iid)["minutes_to_resolve"] == 60
    assert len(client.get("/api/knowledge-base", params={"outcome": "worked"}).json()["entries"]) == 1
    assert client.get("/api/knowledge-base", params={"q": "100%"}).json()["entries"] == []
    d = client.get(f"/api/incidents/{other}").json()["similar"][0]
    assert d["outcome"] == "worked" and d["cause_verified"] is True


def test_roles_and_tenants(client, iid):
    key = rca(client, iid)["validation"]["checks"][0]["key"]
    auditor = auth_headers(create_user(client.tenant_id, "aud@acme.example.com", "read_only_auditor"))
    assert client.get(f"/api/incidents/{iid}/rca", headers=auditor).status_code == 200
    assert client.post(f"/api/incidents/{iid}/resolution", json=RESOLUTION, headers=auditor).status_code == 403
    assert client.post(f"/api/incidents/{iid}/validations", json={"check_key": key, "outcome": "confirmed"}, headers=auditor).status_code == 403
    resolve(client, iid)
    h = auth_headers(create_user(create_tenant("Globex", "globex"), "a@globex.example.com", "tenant_admin"))
    for path in ("rca", "resolution", "validations"):
        call = client.get if path == "rca" else client.post
        kw = {} if path == "rca" else {"json": RESOLUTION if path == "resolution" else {"check_key": key, "outcome": "confirmed"}}
        assert call(f"/api/incidents/{iid}/{path}", headers=h, **kw).status_code == 404
    assert client.get("/api/knowledge-base", headers=h).json()["stats"]["recorded"] == 0


def test_rca_report_shows_evidence_checks_and_comparison(client, iid):
    resolve(client, iid)
    r = client.get("/api/reports/investigation", params={"format": "json", "incident_id": iid}).json()
    sec = {s["heading"]: s for s in r["sections"]}
    assert sec["Evidence: what the log proves"]["tables"][0]["rows"]
    assert dict(sec["Root cause"]["figures"])["Verification"] == "confirmed"
    assert dict(sec["Recommended remediation"]["figures"])["Status"] == "applied and verified to work"
    assert any(t["title"] == "Suggested and actual" for t in sec["Resolution"]["tables"])
    assert client.get("/api/reports/investigation", params={"format": "pdf", "incident_id": iid}).content.startswith(b"%PDF")


def test_plain_resolve_still_works(client, iid):
    r = client.post(f"/api/incidents/{iid}/resolve", json={"notes": "Fixed by hand."})
    assert r.json()["status"] == "resolved" and rca(client, iid)["resolution"] is None


def test_deleting_an_incident_removes_its_records(client, iid):
    validate(client, iid, rca(client, iid)["validation"]["checks"][0]["key"], "confirmed")
    resolve(client, iid)
    assert client.delete(f"/api/incidents/{iid}").status_code == 204
    assert client.get("/api/knowledge-base").json()["entries"] == []
