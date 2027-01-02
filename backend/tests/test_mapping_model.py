"""Canonical model, graph, structural checks and the unchanged write. All exports here are synthetic."""

from pathlib import Path

import pytest
from sqlalchemy import text

from app.mapping.adapters.powercenter import MappingNotFound, PowerCenterAdapter
from app.mapping.graph import Graph, check
from app.mapping.lossless import Document, LosslessError
from app.mapping.powercenter_xml import read_elements
from app.mapping.references import names, parameters

from .conftest import auth_headers, create_tenant, create_user
from .test_mapping_store import ODD, SAMPLE, URL, api, send, small  # noqa: F401 - api is a fixture

ORDERS = (Path(__file__).parent / "fixtures/mappings/m_ORDERS_ROUTED.xml").read_bytes()


def model(data=ORDERS, name="m_ORDERS_ROUTED"):
    return PowerCenterAdapter(Document(data)).mapping("REP_TEST", "SALES", name)


def found(data):
    return [(f.code, f.severity, f.transformation, f.port) for f in check(model(data))]


def change(old: str, new: str) -> bytes:
    assert ORDERS.count(old.encode()) == 1, old
    return ORDERS.replace(old.encode(), new.encode())


# --- the file ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("data", [*ODD, ORDERS, ORDERS.replace(b"\n", b"\r\n")], ids=range(len(ODD) + 2))
def test_unchanged_write_is_identical(data):
    doc = Document(data)
    doc.check_against(data, read_elements(data))
    assert doc.write() == data


def test_an_edit_changes_only_its_place():
    doc = Document(ORDERS)
    el = next(e for e in doc.root.iter() if e.attrs().get("NAME") == "AMOUNT_NET" and "EXPRESSION" in e.attrs())
    start, end = el.spans()["EXPRESSION"]
    assert doc.write([(start, end, "v_AMOUNT")]) == change("v_amount * (1 - $$VAT_RATE)", "v_AMOUNT")
    with pytest.raises(LosslessError, match="overlap"):
        doc.write([(start, end, "a"), (start + 1, end, "b")])


def test_values_are_read_as_an_xml_parser_reads_them():
    data = b"<POWERMART A='&lt;&#65;&#x42;&amp;lt;&quot;' B = \"a\r\n\tb>c\"><!-- <X Y='1'/> --><Z/></POWERMART>"
    doc = Document(data)
    doc.check_against(data, read_elements(data))
    assert doc.root.attrs() == {"A": "<AB&lt;\"", "B": "a  b>c"}


def test_damaged_files_are_refused():
    for bad in (b"<a><b></a>", b"<a>", b"<a/><b/>", b"<a x=1/>", b"\xff<a/>"):
        with pytest.raises(LosslessError):
            Document(bad)
    with pytest.raises(LosslessError, match="disagree"):
        Document(b"<a x='1'/>").check_against(b"<a x='1'/>", read_elements(small()))


# --- the model ---------------------------------------------------------------------------------------


def test_model():
    m = model()
    kinds = {t.name: t.kind for t in m.transformations}
    assert kinds == {"ORDERS": "source", "SQ_ORDERS": "source_qualifier", "LKP_CUST": "lookup", "EXP_NET": "expression", "RTR_SIZE": "router",
                     "UN_ALL": "union", "BIG_ORDERS": "target", "ALL_ORDERS": "target"}
    assert [p.name for p in m.transformation("ORDERS").ports] == ["ORDER_ID", "CUST_ID", "AMOUNT"]  # not the ORDERS of another database
    lkp = m.transformation("LKP_CUST")
    assert lkp.definition == "LKP_CUSTOMER" and lkp.properties["Lookup table name"] == "DIM_CUSTOMER_V2"  # the instance's own setting wins
    assert [(r.kind, r.text) for r in lkp.rules] == [("lookup", "CUST_ID = IN_CUST_ID")]
    assert [(r.group, r.text) for r in m.transformation("RTR_SIZE").rules] == [("BIG", "AMOUNT_NET > 1000")]
    net = m.transformation("EXP_NET").port("amount_net")
    assert (net.expression, net.precision, net.scale, net.default, net.is_output, net.is_input) == ("v_amount * (1 - $$VAT_RATE)", 12, 2, "ERROR('x')", True, False)
    assert ORDERS.decode().split("\n")[net.line - 1].count('NAME="AMOUNT_NET"') == 1
    assert {(d.kind, d.name) for d in m.dependencies} == {
        ("source", "ORDERS"), ("target", "BIG_ORDERS"), ("target", "ALL_ORDERS"), ("reusable", "LKP_CUSTOMER"), ("lookup_object", "DIM_CUSTOMER_V2"),
        ("session", "s_m_ORDERS_ROUTED"), ("workflow", "wf_ORDERS"), ("connection", "ORA_DWH"), ("parameter_file", "$PMRootDir/orders.prm")}
    assert m.settings["s_m_ORDERS_ROUTED / BIG_ORDERS: Reject filename"] == "big_orders1.bad"
    assert m.not_modelled == {"ASSOCIATED_SOURCE_INSTANCE": 1, "METADATAEXTENSION": 1}


def test_parameter_values_and_secrets_are_not_in_the_model():
    m = model()
    p = {p.name: p for p in m.parameters}
    assert p["$$FROM_DATE"].declared and p["$$FROM_DATE"].has_default and p["$$FROM_DATE"].used_in == ["SQ_ORDERS"]
    assert not p["$$VAT_RATE"].has_default and p["$PMRootDir"].kind == "service"
    assert "2020-01-01" not in repr(m) and "hunter2" not in repr(m)


def test_unknown_mapping():
    with pytest.raises(MappingNotFound):
        model(name="m_NOPE")


def test_references():
    assert names("IIF(ISNULL(A), 'B', c_1) /* D */ || :LKP.LKP_X(E) -- F\n + $$G + SYSDATE") == ["A", "c_1", "E"]
    assert parameters("x = '$$A' AND $PMDir || $$A") == ["$$A", "$PMDir"]


# --- the graph ---------------------------------------------------------------------------------------


def traced(m, t, p, direction):
    return {(x["transformation"], x["port"]): x["certain"] for x in Graph(m).trace(t, p, direction)}


def test_lineage_through_variable_router_union_and_lookup():
    m = model()
    up = traced(m, "BIG_ORDERS", "AMOUNT_NET", "upstream")
    assert ("EXP_NET", "v_AMOUNT") in up and ("ORDERS", "AMOUNT") in up and ("ORDERS", "ORDER_ID") not in up and all(up.values())
    assert ("ORDERS", "CUST_ID") in traced(m, "BIG_ORDERS", "REGION", "upstream")  # the key that picks the looked-up row
    down = traced(m, "ORDERS", "ORDER_ID", "downstream")
    assert {("BIG_ORDERS", "ORDER_ID"), ("ALL_ORDERS", "ORDER_ID"), ("RTR_SIZE", "ORDER_ID2"), ("UN_ALL", "ORDER_ID2")} <= set(down)


def test_lineage_is_uncertain_where_the_inside_is_not_visible():
    m = model(ORDERS.replace(b' REF_FIELD="AMOUNT_NET"', b""))
    up = traced(m, "BIG_ORDERS", "AMOUNT_NET", "upstream")
    assert up[("ORDERS", "AMOUNT")] is False and up[("ORDERS", "ORDER_ID")] is False and up[("RTR_SIZE", "AMOUNT_NET1")] is True


# --- structural checks -------------------------------------------------------------------------------


def test_a_sound_mapping_has_no_errors_or_warnings():
    assert [f for f in found(ORDERS) if f[1] != "info"] == []


@pytest.mark.parametrize(("old", "new", "expected"), [
    # a link to a port that is not there / to a transformation that is not there
    ('TOFIELD="IN_CUST_ID"', 'TOFIELD="GONE"', ("broken_link", "error", "LKP_CUST", "GONE")),
    ('TOFIELD="IN_CUST_ID" TOINSTANCE="LKP_CUST"', 'TOFIELD="IN_CUST_ID" TOINSTANCE="LKP_GONE"', ("broken_link", "error", "", "IN_CUST_ID")),
    # the missing port is also reported where an expression needs it
    ('EXPRESSION="IIF(ISNULL(AMOUNT), 0, AMOUNT) ', 'EXPRESSION="IIF(ISNULL(AMOUNT), 0, AMT) ', ("unknown_name", "error", "EXP_NET", "v_AMOUNT")),
    ('EXPRESSION="AMOUNT_NET &gt; 1000"', 'EXPRESSION="NET &gt; 1000"', ("unknown_name", "error", "RTR_SIZE", "")),
    ('TOFIELD="REGION" TOINSTANCE="RTR_SIZE"', 'TOFIELD="ORDER_ID" TOINSTANCE="RTR_SIZE"', ("several_links_into_port", "error", "RTR_SIZE", "ORDER_ID")),
    ('FROMFIELD="AMOUNT" FROMINSTANCE="SQ_ORDERS" TOFIELD="AMOUNT" TOINSTANCE="EXP_NET"',
     'FROMFIELD="AMOUNT" FROMINSTANCE="SQ_ORDERS" TOFIELD="AMOUNT_NET" TOINSTANCE="EXP_NET"', ("link_direction", "error", "EXP_NET", "AMOUNT_NET")),
    ('    <CONNECTOR FROMFIELD="AMOUNT" FROMINSTANCE="SQ_ORDERS" TOFIELD="AMOUNT" TOINSTANCE="EXP_NET"/>\n', "",
     ("used_input_not_fed", "warning", "EXP_NET", "AMOUNT")),
    ('    <CONNECTOR FROMFIELD="ORDER_ID1" FROMINSTANCE="RTR_SIZE" TOFIELD="ORDER_ID" TOINSTANCE="BIG_ORDERS"/>\n', "",
     ("required_target_field_not_fed", "warning", "BIG_ORDERS", "ORDER_ID")),
    ('    <CONNECTOR FROMFIELD="ORDER_ID" FROMINSTANCE="UN_ALL" TOFIELD="ORDER_ID" TOINSTANCE="ALL_ORDERS"/>\n', "",
     ("does_not_reach_target", "warning", "UN_ALL", "")),
    ('NAME="$$VAT_RATE" PREC', 'NAME="$$VAT" PREC', ("parameter_not_declared", "warning", "EXP_NET", "AMOUNT_NET")),
    ('<TABLEATTRIBUTE NAME="Lookup condition" VALUE="CUST_ID = IN_CUST_ID"/>', "", ("property_missing", "warning", "LKP_CUST", "")),
    ('NAME="v_AMOUNT" PORT', 'NAME="AMOUNT" PORT', ("duplicate_port", "error", "EXP_NET", "AMOUNT")),
    ('<INSTANCE NAME="UN_ALL"', '<INSTANCE NAME="RTR_SIZE"', ("duplicate_transformation", "error", "RTR_SIZE", "")),
    ('<TARGET DATABASETYPE="Oracle" NAME="ALL_ORDERS">', '<TARGET DATABASETYPE="Oracle" NAME="ELSEWHERE">', ("definition_missing", "warning", "ALL_ORDERS", "")),
    ('FROMFIELD="AMOUNT" FROMINSTANCE="SQ_ORDERS"', 'FROMFIELD="ORDER_ID2" FROMINSTANCE="RTR_SIZE"', ("loop", "error", "EXP_NET", "")),
])
def test_faults_are_found(old, new, expected):
    assert expected in found(change(old, new))


def test_a_lookup_called_from_an_expression_counts_as_used():
    data = ORDERS
    for line in (b'FROMFIELD="CUST_ID" FROMINSTANCE="SQ_ORDERS"', b'FROMFIELD="REGION" FROMINSTANCE="LKP_CUST"'):
        start = data.index(b"<CONNECTOR " + line)
        data = data[:start] + data[data.index(b"/>", start) + 2:]
    assert ("not_connected", "warning", "LKP_CUST", "") in found(data)
    data = data.replace(b"* (1 - $$VAT_RATE)", b"* :LKP.LKP_CUST(AMOUNT)")
    assert not [f for f in found(data) if f[2] == "LKP_CUST" and f[1] != "info"]


# --- storage and API ---------------------------------------------------------------------------------


def test_api_model_and_lineage(api):  # noqa: F811
    v = send(api, ORDERS).json()["mappings"][0]
    d = api.get(f"{URL}/versions/{v['version_id']}/model").json()
    assert d["status"] == "ready" and len(d["transformations"]) == 8 and len(d["links"]) == 14 and d["version"]["errors"] == 0
    lkp = next(t for t in d["transformations"] if t["name"] == "LKP_CUST")
    assert lkp["rules"][0]["text"] == "CUST_ID = IN_CUST_ID" and [p["name"] for p in lkp["ports"]] == ["IN_CUST_ID", "CUST_ID", "REGION"]
    assert "hunter2" not in str(d) and "2020-01-01" not in str(d)
    url = f"{URL}/versions/{v['version_id']}/lineage"
    up = api.get(url, params={"transformation": "BIG_ORDERS", "port": "AMOUNT_NET"}).json()["upstream"]
    assert {"transformation": "ORDERS", "port": "AMOUNT", "certain": True} in up
    assert api.get(url, params={"transformation": "BIG_ORDERS", "port": "NOPE"}).status_code == 404
    other = auth_headers(create_user(create_tenant("Beta", "beta"), "a@beta.example.com", "tenant_admin"))
    assert api.get(f"{URL}/versions/{v['version_id']}/model", headers=other).status_code == 404
    assert api.get(url, params={"transformation": "ORDERS", "port": "AMOUNT"}, headers=other).status_code == 404


def test_loaded_model_equals_the_parsed_one(api):  # noqa: F811
    from app.db import session_factory
    from app.models import MappingAnalysis, MappingAsset, MappingVersion
    from app.services import mapping_index

    send(api, ORDERS)
    with session_factory()() as db:
        v = db.query(MappingVersion).one()
        assert mapping_index.load(db, v, db.get(MappingAsset, v.asset_id), db.get(MappingAnalysis, v.id)) == model()


def test_find_mappings_by_what_they_use(api):  # noqa: F811
    assert api.post(f"{URL}/import", files={"file": ("a.xml", ORDERS)}).status_code == 201
    send(api, SAMPLE)
    assert [i["name"] for i in api.get(URL, params={"uses": "dim_customer_v2"}).json()["items"]] == ["m_ORDERS_ROUTED"]
    assert api.get(URL, params={"uses": "NOTHING"}).json()["total"] == 0
    asset = send(api, change('VALUE="DIM_CUSTOMER_V2"', 'VALUE="DIM_CUSTOMER_V3"')).json()["mappings"][0]["asset_id"]
    assert api.get(URL, params={"uses": "DIM_CUSTOMER_V2"}).json()["total"] == 0  # only the latest version counts
    assert [v["version_no"] for v in api.get(f"{URL}/{asset}/versions").json()] == [2, 1]


def test_secrets_inside_text_are_not_stored_in_the_model(api):  # noqa: F811
    from app.db import engine

    v = send(api, change("v_amount * (1 - $$VAT_RATE)", "'password=Sup3rSecret!'")).json()["mappings"][0]
    with engine().connect() as c:
        assert "Sup3rSecret" not in str(c.execute(text("SELECT * FROM mapping_ports")).all())
    assert b"Sup3rSecret" in api.get(f"{URL}/versions/{v['version_id']}/original").content


def test_large_files_and_older_readings_are_left_to_the_worker(api, monkeypatch):  # noqa: F811
    from app.db import engine, session_factory
    from app.services import mapping_index

    monkeypatch.setattr(mapping_index, "READ_NOW_BYTES", 10)
    url = f"{URL}/versions/{send(api, ORDERS).json()['mappings'][0]['version_id']}/model"
    assert api.get(url).json()["status"] == "pending"
    with session_factory()() as db:
        assert mapping_index.run_one(db) and not mapping_index.run_one(db)
        assert api.get(url).json()["status"] == "ready"
        monkeypatch.setattr(mapping_index, "READER_VERSION", 99)
        assert mapping_index.run_one(db) and not mapping_index.run_one(db)
    with engine().connect() as c:
        assert c.scalar(text("SELECT count(*) FROM mapping_transformations")) == 8  # replaced, not added


def test_a_file_that_cannot_be_read_says_so_and_is_not_retried(api, monkeypatch):  # noqa: F811
    from app.db import session_factory
    from app.services import mapping_index

    def refuse(*_):
        raise LosslessError("Two readers disagree about line 1.")

    monkeypatch.setattr(Document, "check_against", refuse)
    r = send(api, ORDERS)
    assert r.status_code == 201  # still stored
    d = api.get(f"{URL}/versions/{r.json()['mappings'][0]['version_id']}/model").json()
    assert d["status"] == "failed" and "disagree" in d["error"] and d["transformations"] == [] and d["version"]["errors"] is None
    with session_factory()() as db:
        assert not mapping_index.run_one(db)


def test_migration_is_reversible(api):  # noqa: F811
    from app.db import downgrade, migrate

    vid = send(api, ORDERS).json()["mappings"][0]["version_id"]
    downgrade("0018_mapping_store")
    migrate()
    assert api.get(f"{URL}/versions/{vid}/model").json()["status"] == "ready"  # rebuilt from the original
