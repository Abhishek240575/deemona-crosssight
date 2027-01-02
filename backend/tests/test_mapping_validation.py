"""Validation levels, regression cases and evidence from PowerCenter. Every mapping, export and log here is
synthetic: the tests show what CrossSight records and refuses, not that a real repair works."""

import io
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.mapping.validation.evaluate import evaluate
from app.mapping.validation.levels import compare, overall, validate
from app.mapping.model import Port, Transformation

from .conftest import auth_headers, create_tenant, create_user
from .test_mapping_repair import BAD, BASE, GOOD, TOTAL, URL, api, claude, load, plant, raw, start, upload  # noqa: F401
from .test_mapping_store import original

LISTED = {("EXP_SALES", "expression", "SALE_DATE")}


def ev(expression, datatype="string", **inputs):
    ports = [Port("txt", is_input=True, datatype="string"), Port("num", is_input=True, datatype="decimal"), Port("day", is_input=True, datatype="date/time"),
             Port("v", is_variable=True, datatype="decimal", expression="num * 2"), Port("out", is_output=True, datatype=datatype, expression=expression)]
    r = evaluate(Transformation("E", "expression", "Expression", ports=ports), "out", inputs)
    return r["value"] if r["kind"] == "value" else r["kind"]


@pytest.mark.parametrize("expression,datatype,inputs,gives", [
    ("IIF(ISNULL(txt), 'none', UPPER(LTRIM(RTRIM(txt))))", "string", {"txt": " ab "}, "AB"), ("IIF(ISNULL(txt), 'none', txt)", "string", {"txt": None}, "none"),
    ("txt || '-' || txt", "string", {"txt": None}, "-"), ("txt || txt", "string", {"txt": None}, "null"), ("v + 1", "decimal", {"num": "2.50"}, "6"),
    ("num + 1", "decimal", {"num": None}, "null"), ("TO_DECIMAL(txt, 3)", "decimal", {"txt": "15.6789"}, "15.679"), ("TO_DECIMAL(txt)", "decimal", {"txt": "12.5abc"}, "12.5"),
    ("TO_DECIMAL(txt)", "decimal", {"txt": "abc"}, "0"), ("TO_DECIMAL(txt)", "decimal", {"txt": "1" * 29}, "error"), ("1 / num", "decimal", {"num": "0"}, "error"),
    ("TO_DATE(txt, 'YYYY-MM-DD')", "date/time", {"txt": "2026-02-28"}, "2026-02-28 00:00:00"), ("TO_DATE(txt, 'YYYY-MM-DD')", "date/time", {"txt": "28/02/2026"}, "error"),
    ("TO_DATE(txt, 'YYYY-MM-DD')", "date/time", {"txt": "2026-02-30"}, "error"), ("DECODE(num, 1, 'a', 2, 'b', 'c')", "string", {"num": "2"}, "b"),
    ("DECODE(TRUE, num > 5, 'big', 'small')", "string", {"num": "2"}, "small"), ("ERROR('x')", "string", {}, "error"), ("-num", "decimal", {"num": "100"}, "-100"),
    # Not worked out: these must never become a pass.
    ("IIF(num > 1, 'a', 'b')", "string", {"num": None}, "not_checked"), ("txt", "string", {}, "not_checked"), ("TO_CHAR(day, 'YYYY')", "string", {"day": "2026-01-01"}, "not_checked"),
    ("TO_DATE(txt, 'MON DD YYYY')", "date/time", {"txt": "JAN 01 2026"}, "not_checked"), ("num", "string", {"num": "1"}, "not_checked"), ("MY_FN(num)", "decimal", {"num": "1"}, "not_checked"),
    ("out + 1", "decimal", {}, "not_checked"), ("txt > 'a'", "decimal", {"txt": "b"}, "not_checked"), ("IIF(num = 1, 'x')", "string", {"num": "2"}, "not_checked"),
    ("IIF(num = 1", "string", {"num": "2"}, "not_checked"), ("num * num * num", "decimal", {"num": "1e999999"}, "not_checked"), ("$$P || txt", "string", {"txt": "a"}, "not_checked")])
def test_expressions_are_worked_out_or_left_open(expression, datatype, inputs, gives):
    assert ev(expression, datatype, **inputs) == gives


def levels(old, new, listed=LISTED, cases=()):
    return {x.level: x for x in validate(load(old)[1], load(new)[1], listed, list(cases))}


def test_a_sound_repair_passes_the_static_levels():
    got = levels(BAD, BASE)
    assert {k: v.status for k, v in got.items()} == {"V1": "passed", "V2": "passed", "V3": "passed", "R": "passed"}, got
    assert "not compared with the real tables" in got["V3"].summary and "No regression cases" in got["R"].summary


@pytest.mark.parametrize("new,level,word", [
    (raw('    <CONNECTOR FROMFIELD="TOTAL1" FROMINSTANCE="RTR_COUNTRY" TOFIELD="TOTAL" TOINSTANCE="F_SALES_HOME"/>\n', ""), "V3", "TOTAL"),
    (raw(' FROMINSTANCE="JNR_STORE" TOFIELD="SALE_ID"', ' FROMINSTANCE="JNR_GONE" TOFIELD="SALE_ID"'), "V1", "JNR_GONE"),
    (plant((TOTAL, "v_AMOUNT * (QTY")), "V2", "TOTAL"),
    (raw('NAME="SEGMENT" KEYTYPE="NOT A KEY" NULLABLE="NULL" PRECISION="20"', 'NAME="SEGMENT" KEYTYPE="NOT A KEY" NULLABLE="NULL" PRECISION="5"'), "V3", "up to 20 characters"),
    (raw('NAME="TOTAL" KEYTYPE="NOT A KEY" NULLABLE="NOTNULL" PRECISION="12"', 'NAME="TOTAL" KEYTYPE="NOT A KEY" NULLABLE="NOTNULL" PRECISION="8"'), "V3", "digits before the point"),
    (plant((TOTAL, "v_AMOUNT")), "R", "expression of EXP_SALES.TOTAL"),
    (plant(("CUST_KEY = IN_CUST_ID", "CUST_KEY != IN_CUST_ID")), "R", "Lookup condition of LKP_CUST"),
    (plant(("COUNTRY = $$HOME", "COUNTRY != $$HOME")), "R", "HOME of RTR_COUNTRY"),
    (plant(("STORE_SALE_ID = SALE_ID", "SALE_ID = STORE_SALE_ID")), "R", "Join Condition"),
    (raw(' FROMINSTANCE="LKP_CUST" TOFIELD="SEGMENT"', ' FROMINSTANCE="SQ_SALES" TOFIELD="SEGMENT"', raw('FROMFIELD="SEGMENT" FROMINSTANCE="LKP_CUST"', 'FROMFIELD="AMOUNT_TXT" FROMINSTANCE="LKP_CUST"')), "R", "link into JNR_STORE"),
])
def test_what_a_repair_must_not_do_is_found(new, level, word):
    got = levels(BAD, new)
    assert got[level].status == "failed" and any(word in i["text"] and i["kind"] == "problem" for i in got[level].items), got[level]


def test_what_could_not_be_checked_is_not_passed():
    got = levels(BAD, plant((TOTAL, "MY_FN(v_AMOUNT)")), LISTED | {("EXP_SALES", "expression", "TOTAL")})
    assert got["V2"].status == "incomplete" and got["R"].status == "passed"
    missing = BASE[:BASE.index(b"  <TARGET DATABASETYPE=\"Oracle\" NAME=\"F_SALES_ABROAD\"")] + BASE[BASE.index(b"  <MAPPING "):]
    got = levels(missing, missing, set())
    assert got["V1"].status == "incomplete" and got["V3"].status == "incomplete"


def test_known_warnings_stay_known():
    narrow = raw('NAME="SEGMENT" KEYTYPE="NOT A KEY" NULLABLE="NULL" PRECISION="20"', 'NAME="SEGMENT" KEYTYPE="NOT A KEY" NULLABLE="NULL" PRECISION="5"')
    got = levels(narrow, narrow, set())["V3"]
    assert got.status == "passed" and "1 warning was already in the original" in got.summary


def test_nothing_is_validated_without_results():
    assert compare(load(BASE)[1], load(BASE)[1]) == {}
    static = dict.fromkeys(("V1", "V2", "V3", "R"), "passed")
    assert overall({})[0] == "not_run" and overall({**static, "V5": "passed"})[0] == "static" and overall(static)[0] == "static"
    assert overall({**static, "V4": "passed"})[0] == "imported" and overall({**static, "V4": "passed", "V5": "incomplete"})[0] == "incomplete"
    assert overall({**static, "V4": "passed", "V5": "passed"})[0] == "validated" and overall({**static, "V4": "passed", "V5": "failed"})[0] == "failed"


# --- through the API ---------------------------------------------------------------------------------------


def stamp(minutes=5, fmt="%m/%d/%Y %H:%M:%S"):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime(fmt)


def export(data=BASE, minutes=5, valid="YES"):
    return raw('CREATION_DATE="01/02/2027 10:00:00"', f'CREATION_DATE="{stamp(minutes)}"', raw('ISVALID="YES"', f'ISVALID="{valid}"', data))


def log(minutes=10, mapping="m_SALES_REPAIR", end="completed successfully", written=90, rejected=0, extra=""):
    at = stamp(minutes, "%Y-%m-%d %H:%M:%S")
    head = f"{at} : INFO : (1 | MAPPING) : (IS | IS_TEST) : node01 : "
    rows = f"{head}WRT_8036 : Target: F_SALES_HOME (Instance Name: [F_SALES_HOME]) Requested rows [{written + rejected}] Applied rows [{written}] Rejected rows [{rejected}] Affected rows [{written}]\n" \
        if written is not None else ""
    return (f"{head}TM_6014 : Initializing session [s_m_SALES] at [{at}].\n{head}TM_6101 : Mapping name: {mapping}.\n{extra}{rows}"
            f"{head}TM_6020 : Session [s_m_SALES] {end}.\n").encode()


def test_(api, d, kind, data, **kw):
    return api.post(f"{URL}/{d['id']}/test", files={"file": (f"{kind}.xml", data)}, data={"kind": kind, "environment": "Test folder", "not_production": "true", **kw})


test_.__test__ = False


@pytest.fixture
def repair(api, claude):
    up = upload(api, BAD)
    claude.answers = [GOOD]
    return api.get(f"{URL}/{start(api, up['version_id']).json()['id']}").json()


def by_level(r):
    assert r.status_code == 200, r.text
    return {x["level"]: x["status"] for x in r.json()["levels"]}


def test_from_proposal_to_validated(api, repair):
    r = api.get(f"{URL}/{repair['id']}/validation")
    assert by_level(r) == {"V1": "passed", "V2": "passed", "V3": "passed", "R": "passed", "V4": "not_run", "V5": "not_run"}
    assert r.json()["state"] == "static" and "has not been run" in r.json()["summary"]
    assert test_(api, repair, "run", log()).status_code == 409
    r = test_(api, repair, "import", export())
    assert by_level(r)["V4"] == "passed" and r.json()["state"] == "imported"
    r = test_(api, repair, "run", log())
    assert by_level(r)["V5"] == "passed" and r.json()["state"] == "validated"
    v5 = r.json()["levels"][4]
    assert (v5["environment"], v5["evidence"]) == ("Test folder", "run.xml") and any("not the version" in i["text"] for i in v5["items"])
    assert r.json()["history"][1]["facts"]["rows_written"] == 90
    row = api.get("/api/v1/validations").json()
    assert row["total"] == 1 and row["items"][0]["state"] == "validated" and row["items"][0]["repair"]["id"] == repair["id"]
    z = zipfile.ZipFile(io.BytesIO(api.get(f"{URL}/{repair['id']}/package").content))
    assert "validation.json" in z.namelist() and "### Test run: passed" in z.read("report.md").decode()
    # A later failed run counts, and the repair is no longer validated.
    r = test_(api, repair, "run", log(end="completed with failure"))
    assert r.json()["state"] == "failed" and len(r.json()["history"]) == 3


@pytest.mark.parametrize("data,why", [
    (lambda: BASE, "proposed file itself"), (lambda: BASE + b"\n", "same creation date"), (lambda: export(minutes=-60), "before the proposed file"),
    (lambda: export(minutes=600), "in the future"), (lambda: export(BAD), "not the proposed one. It differs in EXP_SALES"),
    (lambda: export(valid="MAYBE"), "does not say"), (lambda: b"<x/>", ""), (lambda: b"", ""),
    (lambda: export().replace(b"m_SALES_REPAIR", b"m_OTHER"), "no mapping")])
def test_exports_that_prove_nothing_are_refused(api, repair, data, why):
    r = test_(api, repair, "import", data())
    assert r.status_code == 422 and why in r.json()["detail"], r.text
    assert by_level(api.get(f"{URL}/{repair['id']}/validation"))["V4"] == "not_run"


def test_powercenter_can_mark_the_mapping_invalid(api, repair):
    r = test_(api, repair, "import", export(valid="NO"))
    assert by_level(r)["V4"] == "failed" and r.json()["state"] == "failed"
    assert test_(api, repair, "run", log()).status_code == 409


def test_logs_are_judged_by_what_they_show(api, repair):
    assert test_(api, repair, "import", export()).status_code == 200
    for data, why in ((log(mapping="m_OTHER"), "not m_SALES_REPAIR"), (log(minutes=-60), "before the proposed"), (b"it worked", "not a session log"), (b"", "empty"),
                      (log().rsplit(b"\n", 2)[0], "how the run ended")):
        r = test_(api, repair, "run", data)
        assert r.status_code == 422 and why in r.json()["detail"], r.text
    assert by_level(test_(api, repair, "run", log(written=None)))["V5"] == "incomplete"
    assert by_level(test_(api, repair, "run", log(written=0)))["V5"] == "incomplete"
    assert by_level(test_(api, repair, "run", log(rejected=2)))["V5"] == "failed"
    error = f"{stamp(10, '%Y-%m-%d %H:%M:%S')} : ERROR : (1 | TRANSF_1_1_1) : (IS | IS_TEST) : node01 : TT_11132 : Transformation [EXP_SALES] had an error.\n"
    assert by_level(test_(api, repair, "run", log(extra=error)))["V5"] == "failed"
    india = log(minutes=340)  # the same moment on a server in India
    assert test_(api, repair, "run", india).status_code == 422
    assert by_level(test_(api, repair, "run", india, time_zone="Asia/Kolkata"))["V5"] == "passed"
    assert test_(api, repair, "run", log(), not_production="false").status_code == 422
    assert test_(api, repair, "run", log(), time_zone="../x").status_code == 422


def test_regression_cases_hold_for_every_repair(api, repair):
    url = f"/api/v1/mappings/{repair['mapping_id']}/regression-cases"
    case = {"name": "Evening sale", "transformation": "EXP_SALES", "port": "sale_date", "inputs": {"SALE_DATE_TXT": "2026-12-31 23:59:00"},
            "expected_kind": "value", "expected": "2026-12-31 23:59:00"}
    for bad in ({"port": "NOPE"}, {"port": "QTY"}, {"inputs": {"NOPE": "1"}}, {"inputs": {"QTY": "many"}}, {"expected": None}, {"expected_kind": "null"},
                {"name": "password=hunter2secret"}):
        assert api.post(url, json={**case, **bad}).status_code == 422, bad
    assert api.post(url, json=case).json()["port"] == "SALE_DATE"
    r = api.post(f"{URL}/{repair['id']}/validate")
    assert by_level(r)["R"] == "passed" and "1 regression case checked" in r.json()["levels"][5]["summary"]
    wrong = api.post(url, json={**case, "name": "No amount", "port": "TOTAL", "inputs": {"AMOUNT_TXT": None, "QTY": "3"}, "expected": "7"}).json()
    r = api.post(f"{URL}/{repair['id']}/validate")
    assert by_level(r)["R"] == "failed" and any("gives '0', expected '7'. The original gives '0'" in i["text"] for i in r.json()["levels"][5]["items"])
    assert api.delete(f"{url}/{wrong['id']}").status_code == 204 and api.delete(f"{url}/{wrong['id']}").status_code == 404
    assert len(api.get(url).json()) == 1 and by_level(api.post(f"{URL}/{repair['id']}/validate"))["R"] == "passed"


def test_permissions_and_repairs_without_a_file(api, repair, claude):
    auditor = auth_headers(create_user(api.tenant_id, "aud@acme.example.com", "read_only_auditor"))
    assert api.get(f"{URL}/{repair['id']}/validation", headers=auditor).status_code == 200
    assert api.post(f"{URL}/{repair['id']}/validate", headers=auditor).status_code == 403
    other = auth_headers(create_user(create_tenant("Other", "other"), "a@other.example.com", "tenant_admin"))
    assert api.get(f"{URL}/{repair['id']}/validation", headers=other).status_code == 404 and api.get("/api/v1/validations", headers=other).json()["total"] == 0
    assert api.get(f"/api/v1/mappings/{repair['mapping_id']}/regression-cases", headers=other).status_code == 404
    claude.answers = [{"cannot_repair": "No."}]
    refused = start(api, repair["original"]["id"], again=True).json()
    assert api.post(f"{URL}/{refused['id']}/validate").status_code == 409
    assert api.get(f"{URL}/{refused['id']}/validation").json()["state"] == "not_run"


@pytest.mark.parametrize("sql,why", [
    ("UPDATE mapping_validation_results SET status = 'passed'", ""), ("DELETE FROM mapping_validation_results", ""),
    ("INSERT INTO mapping_validation_results (tenant_id, repair_id, sha256, level, status, summary, validator_version) "
     "SELECT tenant_id, id, 'x', 'V5', 'passed', 's', 'v' FROM mapping_repair_jobs", "ck_mapping_validation_results_evidence")])
def test_results_cannot_be_changed_or_made_up(api, repair, sql, why):
    from app.db import session_factory
    with session_factory()() as db, pytest.raises(DBAPIError, match=why):
        db.execute(text(sql))


def test_a_crash_in_validation_keeps_the_repair(api, claude, monkeypatch):
    from app.services import validation
    monkeypatch.setattr(validation, "validate", lambda *a: 1 / 0)
    up = upload(api, BAD)
    claude.answers = [GOOD]
    d = api.get(f"{URL}/{start(api, up['version_id']).json()['id']}").json()
    assert d["status"] == "proposed" and original(api, d["proposed"]["id"]).content == BASE
    assert api.get(f"{URL}/{d['id']}/validation").json()["state"] == "not_run"


def test_migration_is_reversible(api, repair):
    from app.db import downgrade, migrate
    downgrade("0020_mapping_repairs")
    migrate()
    assert api.get(f"{URL}/{repair['id']}/validation").json()["state"] == "not_run"
    assert by_level(api.post(f"{URL}/{repair['id']}/validate"))["V1"] == "passed"
