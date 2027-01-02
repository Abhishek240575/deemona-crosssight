"""Putting back missing ports, links and transformations. Every mapping is synthetic. Pieces come from the mapping,
another stored version or an engineer's answer; the tests also show what is asked for instead of guessed."""

import hashlib
import io
import json
import re
import zipfile

import pytest

from app.mapping.adapters.powercenter_edit import ChangeRefused
from app.mapping.adapters.powercenter_rebuild import rebuild
from app.mapping.repair.decide import IncidentContext, assess
from app.mapping.repair.rebuild import Other, differences
from app.mapping.repair.verify import all_findings, verify_rebuild

from .test_mapping_repair import (BASE, FAULTS, GOOD, ID, SALE_DATE, STRUCTURE, URL, WAS, api, auth_headers, claude, create_user, esc, load,  # noqa: F401
                                  original, raw, real_errors, start, upload)

TEXT = BASE.decode()
NO_PORT, BAD_LINK = STRUCTURE["missing port"], STRUCTURE["broken transformation link"]


def without(pattern, data=BASE, count=1) -> bytes:
    out, n = re.subn(rf"[ \t]*{pattern}\n", "", data.decode())
    assert n == count, n
    return out.encode()


LOOKUP = r'<TRANSFORMATION NAME="LKP_CUST"[\s\S]*?</TRANSFORMATION>'
NO_DEFINITION = without(LOOKUP)
NO_LOOKUP = without(r'<INSTANCE NAME="LKP_CUST".*', NO_DEFINITION)


def go(data, *others, **kw):
    """Decide, write the file, and check it. Returns the decision and the result (None when nothing is written)."""
    adapter, m = load(data)
    found = {i + 1: load(o) for i, o in enumerate(others)}
    before = all_findings(m)
    d, plan = assess(m, before, all_findings, others=[Other(i, x[1]) for i, x in found.items()], **kw)
    return d, verify_rebuild(adapter, ID, before, plan, {i: x[0] for i, x in found.items()}) if plan else None


def parts(d):
    return [(p["kind"], p["transformation"], p["name"], p["before"], p["after"], p["source"]) for p in d.parts]


def same_mapping(data):
    return differences(load(BASE)[1], load(data)[1]) == []


def test_missing_port_is_rebuilt_from_what_feeds_it():
    d, r = go(NO_PORT)
    assert (d.status, d.repair_type, d.use_claude) == ("ready", "mapping_reconstruction", False)
    assert parts(d) == [("port", "EXP_SALES", "QTY", "", "INPUT decimal(10,0)", "mapping")]
    assert r.problems == [] and same_mapping(r.data) and real_errors(r.data) == []
    # Written in the form of its neighbour, with nothing added to the file but that line.
    line = '<TRANSFORMFIELD DATATYPE="decimal" DEFAULTVALUE="" EXPRESSION="QTY" EXPRESSIONTYPE="GENERAL" NAME="QTY" PORTTYPE="INPUT" PRECISION="10" SCALE="0"/>'
    assert r.data.decode().count(line) == TEXT.count(line) and len(r.data) == len(NO_PORT) + len("\n      " + line)


def test_broken_link_follows_another_version_or_an_answer_and_is_never_guessed():
    d, r = go(BAD_LINK)
    assert d.status == "needs_information" and r is None and [n["name"] for n in d.needs] == ["JNR_STORE.SEGMENT"]
    assert "LKP_CUST.SEGMENT." in d.needs[0]["question"]  # suggested, not used
    d, r = go(BAD_LINK, BASE)
    assert parts(d) == [("link", "JNR_STORE", "SEGMENT", "LKP_CUST.SEGMENT_OLD", "LKP_CUST.SEGMENT", "earlier_version")] and r.data == BASE
    d, r = go(BAD_LINK, facts={"jnr_store.segment": " lkp_cust.SEGMENT "})
    assert d.parts[0]["source"] == "engineer" and r.data == BASE
    assert "NOPE.X is not an output port" in go(BAD_LINK, facts={"JNR_STORE.SEGMENT": "NOPE.X"})[0].needs[0]["question"]


def test_an_answer_can_remove_a_link():
    d, r = go(BAD_LINK, facts={"JNR_STORE.SEGMENT": "remove"})
    assert parts(d) == [("link", "JNR_STORE", "SEGMENT", "LKP_CUST.SEGMENT_OLD", "", "engineer")] and r.problems == []
    assert r.data == without(r'<CONNECTOR FROMFIELD="SEGMENT_OLD".*', BAD_LINK)


def test_an_answer_with_the_wrong_datatype_is_refused():
    _, r = go(BAD_LINK, facts={"JNR_STORE.SEGMENT": "EXP_SALES.SALE_DATE"})
    assert r.problems == []  # a date fits into text
    _, r = go(raw('FROMFIELD="TOTAL" FROMINSTANCE="EXP_SALES"', 'FROMFIELD="GONE" FROMINSTANCE="EXP_SALES"'), facts={"JNR_STORE.TOTAL": "EXP_SALES.SALE_DATE"})
    assert r.data is None and "new fault" in " ".join(r.problems)


@pytest.mark.parametrize("data", [NO_DEFINITION, NO_LOOKUP], ids=["definition", "all but its links"])
def test_missing_transformation_only_comes_back_word_for_word(data):
    d, r = go(data)
    assert d.status == "needs_information" and r is None and "export" in [n["name"] for n in d.needs]
    d, r = go(data, BASE)
    assert d.parts[0]["kind"] == "transformation" and r.problems == [] and same_mapping_any_order(r.data)
    assert re.search(LOOKUP, r.data.decode())[0] == re.search(LOOKUP, TEXT)[0]


def same_mapping_any_order(data):
    return differences(load(BASE)[1], load(data)[1]) == [] and real_errors(data) == []


def test_ports_come_back_in_their_order_with_their_logic():
    gone = without(r'<TRANSFORMFIELD [^\n]*NAME="(?:v_AMOUNT|SALE_DATE|QTY)" PORTTYPE="(?:INPUT|OUTPUT|LOCAL VARIABLE)"[^\n]*PRECISION="(?:10|12|29)" SCALE="[029]"/>', count=4)
    gone = gone if b'NAME="SALE_DATE" PORTTYPE="INPUT"' in gone else gone.replace(  # the Router keeps its own port
        b'<TRANSFORMFIELD DATATYPE="decimal" DEFAULTVALUE="" GROUP="INPUT" NAME="TOTAL"',
        b'<TRANSFORMFIELD DATATYPE="date/time" DEFAULTVALUE="" GROUP="INPUT" NAME="SALE_DATE" PORTTYPE="INPUT" PRECISION="29" SCALE="9"/>\n      '
        b'<TRANSFORMFIELD DATATYPE="decimal" DEFAULTVALUE="" GROUP="INPUT" NAME="TOTAL"')
    d, r = go(gone, BASE)
    assert r.problems == [] and r.data == BASE, parts(d)
    assert ("port", "EXP_SALES", "SALE_DATE", "", f"OUTPUT date/time(29,9) = {SALE_DATE}", "earlier_version") in parts(d)
    d, r = go(gone)  # without that version the logic is not made up
    assert d.status == "needs_information" and r is None


def test_missing_links_come_from_another_version_only():
    gone = without(r'<CONNECTOR FROMFIELD="TOTAL1".*')
    d, r = go(gone)
    assert d.status == "needs_information" and d.needs[0]["name"] == "F_SALES_HOME.TOTAL"
    d, r = go(gone, BASE)
    assert parts(d) == [("link", "F_SALES_HOME", "TOTAL", "", "RTR_COUNTRY.TOTAL1", "earlier_version")] and same_mapping(r.data)


def test_two_links_into_one_port():
    twice = raw('<CONNECTOR FROMFIELD="QTY" FROMINSTANCE="SQ_SALES"', '<CONNECTOR FROMFIELD="SALE_ID" FROMINSTANCE="SQ_SALES" TOFIELD="QTY" TOINSTANCE="EXP_SALES"/>\n    '
                '<CONNECTOR FROMFIELD="QTY" FROMINSTANCE="SQ_SALES"')
    assert "Which one should stay" in go(twice)[0].needs[0]["question"]
    assert go(twice, BASE)[1].data == BASE and go(twice, facts={"EXP_SALES.QTY": "SQ_SALES.QTY"})[1].data == BASE


def test_link_kind_attributes_follow_the_new_end():
    """Real exports also name the kind of each end; it has to match the transformation."""
    def kinds(data):
        types = dict(re.findall(r'<INSTANCE (?:DBDNAME="ERP" )?NAME="(\w+)" TRANSFORMATION_NAME="\w+" TRANSFORMATION_TYPE="([^"]+)"', TEXT))
        return re.sub(r'FROMINSTANCE="(\w+)" TOFIELD="(\w+)" TOINSTANCE="(\w+)"', lambda m: f'FROMINSTANCE="{m[1]}" FROMINSTANCETYPE="{types[m[1]]}" '
                      f'TOFIELD="{m[2]}" TOINSTANCE="{m[3]}" TOINSTANCETYPE="{types[m[3]]}"', data.decode()).encode()
    sound = kinds(BASE)
    bad = raw('FROMFIELD="SEGMENT" FROMINSTANCE="LKP_CUST" FROMINSTANCETYPE="Lookup Procedure"', 'FROMFIELD="NO" FROMINSTANCE="SQ_SALES" FROMINSTANCETYPE="Source Qualifier"', sound)
    assert go(bad, sound)[1].data == sound
    gone = without(r'<CONNECTOR FROMFIELD="TOTAL1".*', sound)
    line = re.search(r'<CONNECTOR FROMFIELD="TOTAL1".*', sound.decode())[0]
    assert line in go(gone, sound)[1].data.decode()


def test_what_informatica_forbids_or_is_unknown_is_refused():
    for data, other, why in (
            (raw("<MAPPING ISVALID", '<MAPPING CRCVALUE="1" ISVALID', NO_PORT), None, "CRCVALUE"),
            (raw('TRANSFORMATION_NAME="SQ_STORES" TRANSFORMATION_TYPE="Source Qualifier"', 'TRANSFORMATION_NAME="SQ_STORES" TRANSFORMATION_TYPE="XML Source Qualifier"', NO_PORT), None, "XML"),
            (NO_PORT.replace(b'EXPRESSIONTYPE="GENERAL"', b'EXPRESSIONTYPE="GENERAL" ODD="1"'), None, "ODD"),
            (NO_DEFINITION, raw('<TRANSFORMATION NAME="LKP_CUST"', '<TRANSFORMATION CRCVALUE="1" NAME="LKP_CUST"'), "CRCVALUE"),
            (NO_PORT.replace(b"UTF-8", b"ISO-8859-1"), raw('NAME="QTY" PORTTYPE="INPUT"', 'DESCRIPTION="数量" NAME="QTY" PORTTYPE="INPUT"'), "encoding")):
        _, r = go(data, *([other] if other else []))
        assert r.data is None and why in " ".join(r.problems), why


def test_source_and_shared_objects_are_not_rebuilt():
    # A Source Qualifier port is fed by a database column, whose datatype has another name there.
    gone = without(r'<TRANSFORMFIELD DATATYPE="string" DEFAULTVALUE="" NAME="AMOUNT_TXT".*')
    d, r = go(gone)
    assert d.status == "needs_information" and "upload an export" in " ".join(n["question"].lower() for n in d.needs)
    assert go(gone, BASE)[1].data == BASE


def test_loop_and_duplicates_stay_refused():
    d, r = go(raw('NAME="SQ_STORES" REUSABLE="NO" TYPE="Source Qualifier">\n      <TRANSFORMFIELD DATATYPE="decimal" DEFAULTVALUE="" NAME="STORE_SALE_ID"',
                  'NAME="SQ_STORES" REUSABLE="NO" TYPE="Source Qualifier">\n      <TRANSFORMFIELD DATATYPE="decimal" DEFAULTVALUE="" NAME="COUNTRY"'), BASE)
    assert d.status == "refused" and r is None


def test_infrastructure_incident_is_never_answered_with_a_rebuild():
    d, r = go(NO_PORT, BASE, incident=IncidentContext(repair_type="infrastructure_correction", rationale="Disk full."))
    assert (d.status, d.repair_type, r) == ("refused", "infrastructure_correction", None)


def test_a_plan_that_does_not_fit_the_file_changes_nothing():
    _, m = load(BAD_LINK)
    _, plan = assess(m, all_findings(m), all_findings, others=[Other(1, load(BASE)[1])])
    with pytest.raises(ChangeRefused, match="has no link"):
        rebuild(load(BASE)[0], ID, plan, {1: load(BASE)[0]})


# --- through the API ------------------------------------------------------------------------------------


def test_rebuild_end_to_end_without_claude_and_its_package(api, claude, monkeypatch):  # noqa: F811
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "manual_analysis_monthly_tokens", 0)  # nothing is spent, so no budget is needed
    upload(api, BASE)
    v = upload(api, NO_DEFINITION)
    rec = api.post(f"{URL}/recommendation", json={"version_id": v["version_id"]}).json()
    assert rec["status"] == "ready" and not rec["use_claude"] and rec["parts"][0]["version"] == 1
    d = api.get(f"{URL}/{start(api, v['version_id']).json()['id']}").json()
    assert d["status"] == "proposed" and not claude.sent and d["model"] is None, d
    assert d["repair_type"] == "mapping_reconstruction" and [(c["field"], c["basis"]) for c in d["changes"]] == [("transformation", "earlier_version")]
    assert {c["status"] for c in d["checks"]} == {"passed", "not_run"}
    proposed = original(api, d["proposed"]["id"]).content
    assert same_mapping_any_order(proposed) and original(api, v["version_id"]).content == NO_DEFINITION
    r = api.get(f"{URL}/{d['id']}/package")
    assert r.status_code == 200 and "m_SALES_REPAIR_repair_v2.zip" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.read("original.xml") == NO_DEFINITION and z.read("proposed.xml") == proposed
    for line in z.read("SHA256SUMS").decode().splitlines():
        sha, name = line.split("  ")
        assert hashlib.sha256(z.read(name)).hexdigest() == sha
    assert "NOT RUN: PowerCenter accepts the file" in z.read("report.md").decode() and len(json.loads(z.read("changes.json"))["changes"]) == 1
    assert api.get(f"{URL}/{d['id']}/package").content == r.content
    # A proposed version is not a source for other repairs, and asking again costs nothing.
    assert start(api, v["version_id"], again=True).status_code == 200
    other = auth_headers(create_user(api.tenant_id, "aud2@acme.example.com", "read_only_auditor"))
    assert api.get(f"{URL}/{d['id']}/package", headers=other).status_code == 200


def test_rebuild_then_claude_corrects_what_is_left(api, claude):  # noqa: F811
    upload(api, BASE)
    v = upload(api, raw(esc(SALE_DATE), esc(WAS), NO_PORT))
    claude.answers = [GOOD]
    d = api.get(f"{URL}/{start(api, v['version_id']).json()['id']}").json()
    assert d["status"] == "proposed", d
    assert [(c["field"], c["name"]) for c in d["changes"]] == [("port", "QTY"), ("expression", "SALE_DATE")]
    assert '"QTY"' in claude.sent[0]["messages"][0]["content"]  # Claude sees the rebuilt mapping
    assert same_mapping(original(api, d["proposed"]["id"]).content)
    # When Claude's part fails, no half-finished file is kept.
    claude.answers = [{"changes": [{**GOOD["changes"][0], "after": "TO_DATE(NOT_THERE, 'YYYY')"}]}] * 2
    d = api.get(f"{URL}/{start(api, v['version_id'], again=True).json()['id']}").json()
    assert d["status"] == "refused" and d["proposed"] is None and len(d["changes"]) == 2
    assert api.get(f"{URL}/{d['id']}/package").status_code == 409


def test_missing_piece_is_asked_for_and_the_answer_or_an_upload_settles_it(api, claude):  # noqa: F811
    v = upload(api, BAD_LINK)
    d = start(api, v["version_id"]).json()
    assert d["status"] == "needs_information" and d["decision"]["needs"][0]["name"] == "JNR_STORE.SEGMENT"
    d = api.get(f"{URL}/{start(api, v['version_id'], facts={'JNR_STORE.SEGMENT': 'LKP_CUST.SEGMENT'}).json()['id']}").json()
    assert d["status"] == "proposed" and d["changes"][0]["basis"] == "engineer" and original(api, d["proposed"]["id"]).content == BASE
    assert not claude.sent


def test_an_unapproved_proposal_is_not_a_source(api, claude):  # noqa: F811
    gone = without(r'<CONNECTOR FROMFIELD="TOTAL1".*')
    d = start(api, upload(api, gone)["version_id"], facts={"F_SALES_HOME.TOTAL": "RTR_COUNTRY.TOTAL1"}).json()
    assert api.get(f"{URL}/{d['id']}").json()["status"] == "proposed"
    later = upload(api, gone.replace(b'VERSIONNUMBER="7"', b'VERSIONNUMBER="8"'))
    assert start(api, later["version_id"]).json()["status"] == "needs_information"


def test_secrets_in_a_restored_piece_stay_in_the_file_and_out_of_the_record(api, claude):  # noqa: F811
    secret = raw('<TABLEATTRIBUTE NAME="Lookup table name" VALUE="DIM_CUST"/>',
                 '<TABLEATTRIBUTE NAME="Lookup table name" VALUE="DIM_CUST"/>\n      <TABLEATTRIBUTE NAME="Lookup Sql Override" VALUE="select 1 -- password=Tiger12345"/>')
    upload(api, secret)
    v = upload(api, NO_DEFINITION)
    d = api.get(f"{URL}/{start(api, v['version_id']).json()['id']}").json()
    assert d["status"] == "proposed", d
    assert "Tiger12345" not in json.dumps(d) and b"Tiger12345" in original(api, d["proposed"]["id"]).content
