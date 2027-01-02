"""Performance findings and impact reports, on synthetic mappings."""

import pytest

from app.mapping.performance import advise, busiest, not_seen, threads

from .conftest import auth_headers, create_tenant, create_user
from .test_mapping_repair import BASE, api, load, plant, raw, upload  # noqa: F401

URL = "/api/v1/mappings/versions"
CACHE = '<TABLEATTRIBUTE NAME="Lookup policy on multiple match" VALUE="Use Any Value"/>'
JOIN = '<TABLEATTRIBUTE NAME="Join Type" VALUE="Normal Join"/>'


def rules(data):
    return {a.rule: a for a in advise(load(data)[1])}


def attr(name, value, after, data=BASE):
    return raw(after, f'{after}<TABLEATTRIBUTE NAME="{name}" VALUE="{value}"/>', data)


def test_the_plain_mapping_has_little_to_say():
    assert set(rules(BASE)) == set()
    assert any("session" in x for x in not_seen(load(BASE)[1]))


@pytest.mark.parametrize("data,rule,where,word", [
    (attr("Lookup caching enabled", "NO", CACHE), "lookup_not_cached", "LKP_CUST", "off"),
    (plant(("CUST_KEY = IN_CUST_ID", "SEGMENT != 'x' AND CUST_KEY = IN_CUST_ID")), "lookup_condition_order", "LKP_CUST", "SEGMENT"),
    (raw(CACHE, '<TRANSFORMFIELD DATATYPE="string" DEFAULTVALUE="" NAME="SPARE" PORTTYPE="LOOKUP/OUTPUT" PRECISION="20" SCALE="0"/>' + CACHE), "lookup_unused_ports", "LKP_CUST", "SPARE"),
    (attr("Sorted Input", "NO", JOIN), "joiner_not_sorted", "JNR_STORE", "off"),
    (raw(JOIN, JOIN.replace("Normal", "Full Outer")), "full_outer_join", "JNR_STORE", "Full Outer"),
    (attr("Tracing Level", "Verbose Data", JOIN), "verbose_tracing", "JNR_STORE", "Verbose"),
    (plant(("v_AMOUNT * IIF(ISNULL(QTY), 0, QTY)", "IIF(ISNULL(AMOUNT_TXT), 0, TO_DECIMAL(AMOUNT_TXT, 2)) -- \"net\" & before tax")), "same_expression_twice", "EXP_SALES", "TOTAL"),
])
def test_each_rule_finds_its_case_and_says_what_it_rests_on(data, rule, where, word):
    got = rules(data)
    assert set(got) == {rule}, got
    a = got[rule]
    assert a.transformation == where and word in a.current and a.proposed and a.side_effects and a.validation
    assert a.source == "" or a.source.startswith("https://docs.informatica.com/")


def small(*middle, links, before="", attributes=""):
    """SRC -> SQ -> ... -> T, for rules about the order of steps."""
    fields = lambda tag, extra="": "".join(f'<{tag} DATATYPE="number(p,s)" NAME="{n}" KEYTYPE="NOT A KEY" NULLABLE="NULL" PRECISION="10" SCALE="0"/>' for n in ("ID", "QTY"))  # noqa: E731
    kinds = {"SQ": "Source Qualifier", **{n: k for n, k, _ in middle}}
    body = "".join(f'<TRANSFORMATION NAME="{n}" REUSABLE="NO" TYPE="{k}">' + x + "</TRANSFORMATION>" for n, k, x in (("SQ", "Source Qualifier", ports() + before), *middle))
    inst = '<INSTANCE DBDNAME="E" NAME="SRC" TRANSFORMATION_NAME="SRC" TRANSFORMATION_TYPE="Source Definition" TYPE="SOURCE"/><INSTANCE NAME="T" TRANSFORMATION_NAME="T" TRANSFORMATION_TYPE="Target Definition" TYPE="TARGET"/>'
    inst += "".join(f'<INSTANCE NAME="{n}" TRANSFORMATION_NAME="{n}" TRANSFORMATION_TYPE="{k}" TYPE="TRANSFORMATION"/>' for n, k in kinds.items())
    con = "".join(f'<CONNECTOR FROMFIELD="{f}" FROMINSTANCE="{a}" TOFIELD="{f}" TOINSTANCE="{b}"/>' for a, b in zip(links, links[1:]) for f in ("ID", "QTY"))
    return (f'<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE POWERMART SYSTEM "powrmart.dtd"><POWERMART CREATION_DATE="01/02/2027 10:00:00" REPOSITORY_VERSION="187.96">'
            f'<REPOSITORY NAME="REP_TEST" VERSION="187" CODEPAGE="UTF-8" DATABASETYPE="Oracle"><FOLDER NAME="SALES">'
            f'<SOURCE DATABASETYPE="Oracle" DBDNAME="E" NAME="SRC" OWNERNAME="E">{fields("SOURCEFIELD")}</SOURCE><TARGET DATABASETYPE="Oracle" NAME="T">{fields("TARGETFIELD")}</TARGET>'
            f'<MAPPING ISVALID="YES" NAME="m_SALES_REPAIR">{body}{inst}{con}</MAPPING></FOLDER></REPOSITORY></POWERMART>').encode()


def ports(group="", **expressions):
    return "".join(f'<TRANSFORMFIELD DATATYPE="decimal" DEFAULTVALUE="" {f"""EXPRESSION="{expressions[n]}" """ if n in expressions else ""}{"""EXPRESSIONTYPE="GROUPBY" """ if n == group else ""}NAME="{n}" '
                   f'PORTTYPE="INPUT/OUTPUT" PRECISION="10" SCALE="0"/>' for n in ("ID", "QTY"))


def ta(name, value):
    return f'<TABLEATTRIBUTE NAME="{name}" VALUE="{value}"/>'


FIL = ("FIL", "Filter", ports() + ta("Filter Condition", "ID &gt; 5"))
SRT = ("SRT", "Sorter", ports())


@pytest.mark.parametrize("data,found", [
    (small(FIL, links=["SRC", "SQ", "FIL", "T"]), {"filter_late"}),
    (small(FIL, links=["SRC", "SQ", "FIL", "T"], before=ta("Sql Query", "SELECT 1")), set()),
    (small(SRT, FIL, links=["SRC", "SQ", "SRT", "FIL", "T"]), {"filter_late"}),
    (small(("SRT", "Sorter", ports() + ta("Distinct", "YES")), FIL, links=["SRC", "SQ", "SRT", "FIL", "T"]), set()),
    (small(("AGG", "Aggregator", ports("ID")), FIL, links=["SRC", "SQ", "AGG", "FIL", "T"]), {"filter_late"}),
    (small(("AGG", "Aggregator", ports("QTY")), FIL, links=["SRC", "SQ", "AGG", "FIL", "T"]), set()),  # would change the totals
    (small(("AGG", "Aggregator", ports("ID") + ta("Sorted Input", "NO")), links=["SRC", "SQ", "AGG", "T"]), {"aggregator_not_sorted"}),
    (small(SRT, ("AGG", "Aggregator", ports("ID") + ta("Sorted Input", "NO")), links=["SRC", "SQ", "SRT", "AGG", "T"]), {"sort_not_used"}),
    (small(SRT, ("AGG", "Aggregator", ports("ID") + ta("Sorted Input", "YES")), links=["SRC", "SQ", "SRT", "AGG", "T"]), set()),
    (small(("EXP", "Expression", ports(ID="ID", QTY="QTY")), links=["SRC", "SQ", "EXP", "T"]), {"does_nothing"}),
    (small(("EXP", "Expression", ports(ID="ID", QTY="QTY + 1")), links=["SRC", "SQ", "EXP", "T"]), set()),
])
def test_rules_about_the_order_of_steps(data, found):
    assert set(rules(data)) == found


LOG = """2027-01-02 10:00:00 : INFO : (1 | MAPPING) : (IS | IS_TEST) : node01 : TM_6014 : Initializing session [s_m_SALES] at [Sat Jan 02 10:00:00 2027].
2027-01-02 10:00:00 : INFO : (1 | MAPPING) : (IS | IS_TEST) : node01 : TM_6101 : Mapping name: m_SALES_REPAIR.
***** RUN INFO FOR TGT LOAD ORDER GROUP [1], CONCURRENT SET [1] *****
Thread [READER_1_1_1] created for [the read stage] of partition point [SQ_SALES] has completed.
	Total Run Time = [505.871140] secs
	Total Idle Time = [457.038313] secs
	Busy Percentage = [9.653215]
Thread [TRANSF_1_1_1] created for [the transformation stage] of partition point [SQ_SALES] has completed.
	Total Run Time = [506.230461] secs
	Total Idle Time = [1.390318] secs
	Busy Percentage = [99.725359]
"""


def test_thread_figures_are_only_what_the_log_says():
    found = threads(LOG)
    assert [(t["thread"], t["stage"], t["busy_percent"]) for t in found] == [("READER_1_1_1", "read", 9.653215), ("TRANSF_1_1_1", "transformation", 99.725359)]
    assert busiest(found)["thread"] == "TRANSF_1_1_1"
    assert busiest(threads(LOG.replace("9.653215", "95.0"))) is None and busiest([]) is None and threads("Busy Percentage = [5.0]") == []
    assert busiest(threads(LOG.replace("506.230461", "0.2"))) ["thread"] == "READER_1_1_1"


def test_performance_report(api):
    v = upload(api, attr("Sorted Input", "NO", JOIN))["version_id"]
    d = api.get(f"{URL}/{v}/performance").json()
    assert [f["rule"] for f in d["findings"]] == ["joiner_not_sorted"] and d["run"] is None and "no log with thread" in d["not_seen"][0]
    r = api.post(f"{URL}/{v}/performance", files={"file": ("run.log", LOG)})
    assert r.status_code == 200 and r.json()["run"]["busiest"]["stage"] == "transformation"
    assert "not m_SALES_REPAIR" in api.post(f"{URL}/{v}/performance", files={"file": ("run.log", LOG.replace("m_SALES_REPAIR", "m_X"))}).json()["detail"]
    assert "no thread statistics" in api.post(f"{URL}/{v}/performance", files={"file": ("run.log", LOG.split("***")[0])}).json()["detail"]
    assert api.post(f"{URL}/{v}/performance", files={"file": ("run.log", b"")}).status_code == 422
    assert api.post("/api/incidents/upload", files={"file": ("s.log", LOG)}, data={"analyze": "false"}).status_code in (200, 201)
    assert api.get(f"{URL}/{v}/performance").json()["run"]["incident_id"]


def test_impact_reports_reach_other_stored_mappings(api):
    v = upload(api, BASE)["version_id"]
    reader = small(links=["SRC", "SQ", "T"]).replace(b'"SRC"', b'"F_SALES_HOME"').replace(b"m_SALES_REPAIR", b"m_READS_IT")
    writer = small(links=["SRC", "SQ", "T"]).replace(b'"T"', b'"sales"').replace(b"m_SALES_REPAIR", b"m_WRITES_IT")
    upload(api, reader), upload(api, writer)
    d = api.get(f"{URL}/{v}/impact").json()
    by = {r["key"]: r for r in d["reports"]}
    assert list(by) == ["upstream", "downstream", "connections", "parameters", "transformations", "deployment"] and all(r["not_seen"] for r in by.values())
    others = lambda key, name: [o["mapping"] for r in by[key]["rows"] if r["name"] == name for o in r["others"]]  # noqa: E731
    assert others("upstream", "SALES") == ["m_WRITES_IT"] and others("downstream", "F_SALES_HOME") == ["m_READS_IT"] and others("downstream", "F_SALES_ABROAD") == []
    assert "no session" in by["deployment"]["not_seen"][0] and by["parameters"]["rows"][0]["name"] == "$$HOME" and d["unread_versions"] == 0
    one = {r["key"]: r for r in api.get(f"{URL}/{v}/impact", params={"transformation": "LKP_CUST"}).json()["reports"]}
    assert [(r["name"], r["fields"]) for r in one["downstream"]["rows"]] == [("F_SALES_HOME", ["SEGMENT"])]
    assert {r["name"] for r in one["upstream"]["rows"]} == {"SALES", "DIM_CUST"}
    assert api.get(f"{URL}/{v}/impact", params={"transformation": "NOPE"}).status_code == 404


def test_other_tenants_see_nothing(api):
    v = upload(api, BASE)["version_id"]
    other = auth_headers(create_user(create_tenant("Other", "other"), "a@other.example.com", "tenant_admin"))
    for path in ("performance", "impact"):
        assert api.get(f"{URL}/{v}/{path}", headers=other).status_code == 404
    data = {"file": ("x.xml", small(links=["SRC", "SQ", "T"]).replace(b'"SRC"', b'"F_SALES_HOME"'))}
    theirs = api.post("/api/v1/mappings", files=data, headers=other).json()["mappings"][0]["version_id"]
    assert all(not r["others"] for x in api.get(f"{URL}/{theirs}/impact", headers=other).json()["reports"] for r in x["rows"])
