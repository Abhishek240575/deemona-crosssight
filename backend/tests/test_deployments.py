"""Approval and deployment. Every export and log is synthetic; no PowerCenter was involved."""

import hashlib
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from .conftest import auth_headers, create_tenant, create_user
from .test_mapping_repair import BAD, BASE, api, claude, raw  # noqa: F401
from .test_mapping_validation import by_level, export, log, repair, test_ as prove  # noqa: F401

URL = "/api/v1/deployments"
SHA = hashlib.sha256(BASE).hexdigest()
TARGET = {"environment": "Sales production", "repository": "REP_TEST", "folder": "SALES"}


@pytest.fixture
def people(api):
    return {n: auth_headers(create_user(api.tenant_id, f"{n}@acme.example.com", role)) for n, role in
            (("lead", "change_approver"), ("second", "data_engineering_analyst"), ("operator", "etl_operations_operator"), ("auditor", "read_only_auditor"))}


@pytest.fixture
def tested(api, repair):
    assert by_level(prove(api, repair, "import", export()))["V4"] == "passed"
    assert by_level(prove(api, repair, "run", log()))["V5"] == "passed"
    return repair


def ask(api, r, kind="production", headers=None, **kw):
    return api.post(URL, json={"repair_id": r["id"], "environment_kind": kind, **TARGET, "comment": "Month end is waiting for it.", **kw}, headers=headers)


def decide(api, d, headers=None, what="approve", sha=None):
    return api.post(f"/api/v1/repairs/{d['repair_id']}/{what}", json={"deployment_id": d["id"], "sha256": sha or d["sha256"], "comment": "Looked at every change."}, headers=headers)


def step(api, d, what, data=None, headers=None, **form):
    return api.post(f"{URL}/{d['id']}/{what}", files={"file": ("x.xml", data)} if data is not None else None, data={"time_zone": "UTC", **form}, headers=headers)


def test_from_request_to_confirmed_and_back(api, tested, people):
    r = ask(api, tested)
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["status"], d["sha256"], d["approvals_needed"], d["high_risk"], d["validation_state"]) == ("awaiting_approval", SHA, 1, False, "validated")
    assert d["impact"]["target_fields"] == ["F_SALES_HOME.SALE_DATE"] and "not known here" in d["impact"]["note"]
    assert d["cannot_approve"].startswith("You asked") and decide(api, d).status_code == 409
    assert step(api, d, "start", export(BAD)).status_code == 409 and api.get(f"{URL}/{d['id']}/file").status_code == 409
    assert ask(api, tested).status_code == 409  # one at a time
    assert api.get(f"{URL}/{d['id']}", headers=people["lead"]).json()["cannot_approve"] is None
    a = decide(api, d, people["lead"]).json()
    assert a["status"] == "approved" and a["approved_by"] == ["lead@acme.example.com"] and a["approvals"][0]["sha256"] == SHA and a["approvals"][0]["validation"]["V5"] == "passed"

    for data, why in ((None, "Upload an export of what production holds"), (export(BAD, minutes=-60), "before the deployment was approved"),
                      (export(raw("CUST_KEY = IN_CUST_ID", "CUST_KEY != IN_CUST_ID", BAD)), "overwrite someone's change"),
                      (export(raw('FOLDER NAME="SALES"', 'FOLDER NAME="OTHER"', BAD)), "no mapping called m_SALES_REPAIR in folder SALES")):
        r = step(api, d, "start", data)
        assert r.status_code == 422 and why in r.json()["detail"], r.text
    before = export(BAD)
    s = step(api, d, "start", before).json()
    assert s["status"] == "released" and s["backup_sha256"] == hashlib.sha256(before).hexdigest()
    got = api.get(f"{URL}/{d['id']}/file")
    assert got.content == BASE and got.headers["X-Content-SHA256"] == SHA
    assert step(api, d, "result", log(), kind="run").status_code == 409  # not confirmed yet
    assert api.post(f"{URL}/{d['id']}/cancel", json={"reason": "x"}).status_code == 409

    for data, why in ((BASE, "proposed file itself"), (export(BAD), "not the proposed one"), (export(minutes=-60), "before the deployment was started"),
                      (export(raw('FOLDER NAME="SALES"', 'FOLDER NAME="TEST"')), "in folder SALES")):
        r = step(api, d, "result", data, kind="export")
        assert r.status_code == 422 and why in r.json()["detail"], r.text
    assert api.get(f"{URL}/{d['id']}").json()["status"] == "released"
    done = step(api, d, "result", export(), kind="export").json()
    assert done["status"] == "succeeded" and done["execution_status"] == "not_run"
    assert step(api, d, "result", log(), kind="run").json()["execution_status"] == "passed"
    assert [e["event"] for e in done["history"]] == ["requested", "approved", "released", "file_downloaded", "import_confirmed"]

    # Back: a plan first, then a deployment of the backup with its own approval.
    plan = api.get(f"{URL}/{d['id']}/rollback-plan").json()
    assert plan["available"] and plan["backup_sha256"] == s["backup_sha256"] and len(plan["steps"]) == 7
    b = api.post(URL, json={"rollback_of": d["id"], "comment": "Wrong dates in the report."}).json()
    assert (b["kind"], b["status"], b["sha256"], b["folder"]) == ("rollback", "awaiting_approval", s["backup_sha256"], "SALES")
    assert decide(api, b).status_code == 409 and decide(api, b, people["second"]).json()["status"] == "approved"
    r = step(api, b, "start", export(BAD, minutes=6))
    assert r.status_code == 422 and "not hold what was expected" in r.json()["detail"]
    assert step(api, b, "start", export(minutes=6)).json()["status"] == "released"
    assert api.get(f"{URL}/{b['id']}/file").content == before
    assert step(api, b, "result", export(BAD, minutes=7), kind="export").json()["status"] == "succeeded"
    assert api.get(f"{URL}/{d['id']}").json()["rolled_back_by"] == b["id"] and api.get(URL).json()["total"] == 2


def test_production_needs_a_test_and_two_people_for_high_risk(api, repair, people):
    r = ask(api, repair)
    assert r.status_code == 409 and "Production needs a successful import and test run" in r.json()["detail"]
    prove(api, repair, "import", export()), prove(api, repair, "run", log(written=None))  # no row counts: incomplete
    d = ask(api, repair).json()
    assert d["high_risk"] and d["approvals_needed"] == 2 and "Test run" in d["risks"][0]
    assert decide(api, d, people["lead"]).json()["status"] == "awaiting_approval"
    assert decide(api, d, people["lead"]).status_code == 409  # the same person again
    assert decide(api, d, people["second"]).json()["status"] == "approved"


def test_the_author_cannot_approve_for_production_even_when_someone_else_asks(api, tested, people):
    d = ask(api, tested, headers=people["operator"]).json()
    r = decide(api, d)
    assert r.status_code == 409 and "had this repair made" in r.json()["detail"]
    low = ask(api, tested, "non_production", environment="UAT", folder="SALES_UAT").json()
    assert low["approvals_needed"] == 1 and decide(api, low).json()["status"] == "approved"  # fine outside production
    assert step(api, low, "start").json()["status"] == "released"  # a backup is not required there
    plan = api.get(f"{URL}/{low['id']}/rollback-plan").json()
    assert not plan["available"] and "No backup" in plan["why"]
    assert api.post(f"{URL}/{low['id']}/fail", json={"reason": "Import refused: object in use."}).json()["status"] == "failed"
    assert api.post(URL, json={"rollback_of": low["id"], "comment": "x"}).status_code == 409


def test_an_approval_ends_when_the_file_or_its_validation_changes(api, tested, people):
    from app.db import session_factory
    d = ask(api, tested).json()
    assert decide(api, d, people["lead"], sha=hashlib.sha256(BAD).hexdigest()).status_code == 409
    assert decide(api, d, people["lead"]).json()["status"] == "approved"
    prove(api, tested, "run", log(end="completed with failure"))  # a later failed test
    r = step(api, d, "start", export(BAD))
    assert r.status_code == 409 and "withdrawn" in r.json()["detail"]
    got = api.get(f"{URL}/{d['id']}").json()
    assert got["status"] == "invalidated" and got["history"][-1]["event"] == "invalidated"
    prove(api, tested, "run", log())
    d = ask(api, tested).json()
    assert decide(api, d, people["lead"]).json()["status"] == "approved"
    with session_factory()() as db:  # one byte of the stored file changes behind the application's back
        db.execute(text("ALTER TABLE mapping_files DISABLE TRIGGER USER"))
        from app.models import MappingFile
        from app.security import crypto
        import zlib
        f = db.query(MappingFile).filter_by(sha256=SHA).one()
        f.content = crypto.encrypt_bytes(zlib.compress(BASE.replace(b"HH24", b"HH12", 1)))
        db.flush()
        db.execute(text("ALTER TABLE mapping_files ENABLE TRIGGER USER"))
        db.commit()
    r = step(api, d, "start", export(BAD))
    assert r.status_code == 409 and "SHA-256" in r.json()["detail"]
    assert api.get(f"{URL}/{d['id']}").json()["status"] == "invalidated"


def test_reject_cancel_and_permissions(api, tested, people):
    d = ask(api, tested).json()
    assert ask(api, tested, headers=people["lead"]).status_code == 403 and decide(api, d, people["operator"]).status_code == 403
    assert decide(api, d, people["auditor"]).status_code == 403 and api.get(f"{URL}/{d['id']}", headers=people["auditor"]).status_code == 200
    assert api.get(f"{URL}/{d['id']}/file", headers=people["auditor"]).status_code == 403
    other = auth_headers(create_user(create_tenant("Other", "other"), "a@other.example.com", "tenant_admin"))
    assert api.get(f"{URL}/{d['id']}", headers=other).status_code == 404 and decide(api, d, other).status_code == 404 and api.get(URL, headers=other).json()["total"] == 0
    assert ask(api, tested, headers=other).status_code == 404
    got = decide(api, d, people["lead"], "reject").json()
    assert (got["status"], got["status_reason"]) == ("rejected", "Looked at every change.") and decide(api, d, people["second"]).status_code == 409
    d = ask(api, tested).json()
    assert api.post(f"{URL}/{d['id']}/cancel", json={"reason": "Not needed."}).json()["status"] == "cancelled"
    assert step(api, d, "start", export(BAD)).status_code == 409
    for bad in ({"comment": ""}, {"folder": " "}, {"environment_kind": None}, {"rollback_of": d["id"]}):
        assert ask(api, tested, **bad).status_code == 422, bad
    assert decide(api, {**d, "repair_id": str(uuid.uuid4())}, people["lead"]).status_code == 404


def test_an_import_that_powercenter_marks_invalid_has_failed(api, tested, people):
    d = ask(api, tested).json()
    decide(api, d, people["lead"]), step(api, d, "start", export(BAD))
    got = step(api, d, "result", export(valid="NO"), kind="export").json()
    assert got["status"] == "failed" and "not valid" in got["status_reason"]
    assert step(api, d, "result", export(), kind="export").status_code == 409
    assert api.post(URL, json={"rollback_of": d["id"], "comment": "Undo."}).status_code == 201


def test_the_database_itself_refuses_shortcuts(api, tested, people):
    from app.db import session_factory
    d = ask(api, tested).json()
    me = "(SELECT requested_by_user_id FROM deployment_jobs)"
    insert = ("INSERT INTO deployment_approvals (tenant_id, deployment_id, decision, sha256, environment, comment, user_id) "
              "SELECT tenant_id, id, 'approved', {sha}, environment, 'c', {user} FROM deployment_jobs")
    for sql, why in (("UPDATE deployment_jobs SET status = 'approved'", "approvals it needs"), ("UPDATE deployment_jobs SET status = 'succeeded'", "cannot go from"),
                     ("UPDATE deployment_jobs SET approvals_needed = 0", "cannot be changed"), ("UPDATE deployment_jobs SET sha256 = 'x'", "cannot be changed"),
                     ("DELETE FROM deployment_jobs", "cannot be changed"), (insert.format(sha="sha256", user=me), "second person"),
                     (insert.format(sha="'x'", user="gen_random_uuid()"), "another file"), ("DELETE FROM deployment_audit", "cannot be changed")):
        with session_factory()() as db, pytest.raises(DBAPIError, match=why):
            db.execute(text(sql))
    decide(api, d, people["lead"])
    for sql, why in (("UPDATE deployment_jobs SET status = 'released'", "ck_deployment_jobs_backup"), ("UPDATE deployment_approvals SET decision = 'rejected'", "cannot be changed")):
        with session_factory()() as db, pytest.raises(DBAPIError, match=why):
            db.execute(text(sql))


def test_rules_for_high_risk():
    from types import SimpleNamespace as N

    from app.services.deployments import risks
    c = lambda field, basis="mapping": N(transformation="T", field=field, name="x", basis=basis)  # noqa: E731
    assert risks([c("expression"), c("datatype")], {"V1": "passed"}) == []
    assert [len(risks([x], {})) for x in (c("link"), c("property"), c("group_condition"), c("transformation"), c("expression", "general_knowledge"))] == [1] * 5


def test_migration_is_reversible(api, tested):
    from app.db import downgrade, migrate
    ask(api, tested)
    downgrade("0021_mapping_validation")
    migrate()
    assert api.get(URL).json()["total"] == 0 and ask(api, tested).status_code == 201
