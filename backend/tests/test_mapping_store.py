"""Mapping exports are kept unchanged, per tenant, and can't be altered."""

import hashlib
import re
from pathlib import Path

import pytest
from sqlalchemy import text

from app.config import get_settings
from app.mapping.powercenter_xml import MappingParseError, inspect_export, read_root

from .conftest import auth_headers, create_tenant, create_user

SAMPLE = (Path(__file__).parents[2] / "samples/mappings/m_LOAD_DIM_CUSTOMER.xml").read_bytes()
URL = "/api/v1/mappings"


@pytest.fixture
def api(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "encryption_key", "k" * 40)
    return client


def send(api, data, name="m.xml", **kw):
    return api.post(URL, files={"file": (name, data)}, **kw)


def original(api, version_id, **kw):
    return api.get(f"{URL}/versions/{version_id}/original", **kw)


def small(mapping="m_A", folder="F", repo="R", extra=""):
    return (f'<?xml version="1.0"?><POWERMART><REPOSITORY NAME="{repo}"><FOLDER NAME="{folder}">'
            f'<MAPPING NAME="{mapping}"/>{extra}</FOLDER></REPOSITORY></POWERMART>').encode()


def test_inspect_reports_only_what_the_file_says():
    [m] = inspect_export(read_root(SAMPLE))
    assert (m["repository"], m["folder"], m["name"]) == ("REP_DW_PROD", "DW_CUSTOMER", "m_LOAD_DIM_CUSTOMER")
    d = m["details"]
    assert d["marked_valid"] == "YES" and d["native_version"] == "1" and d["objects"] == 7 and d["links"] == 17
    assert d["sessions"] == ["s_m_LOAD_DIM_CUSTOMER"]
    assert inspect_export(read_root(small()))[0]["details"]["marked_valid"] is None


def test_entities_are_refused_in_utf16_too():
    with pytest.raises(MappingParseError, match="entities"):
        read_root('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY a "aa">]><POWERMART>&a;</POWERMART>'.encode("utf-16"))


# Byte-level details a parser would normalise away: line ends, BOM, spacing, other encodings, ASCII 31.
ODD = [
    SAMPLE,
    SAMPLE.replace(b"\n", b"\r\n") + b"\r\n\r\n",
    b"\xef\xbb\xbf" + small(),
    small().replace(b"<MAPPING NAME", b"<MAPPING   \t NAME").replace(b"/>", b"  ></MAPPING  >"),
    small(extra="<!-- a  comment --><CONFIG NAME='x'/>"),
    small(mapping="m_\u00e9").decode().replace('"1.0"', '"1.0" encoding="ISO-8859-1"').encode("latin-1"),
    small(mapping="m_u16").decode().replace('"1.0"', '"1.0" encoding="UTF-16"').encode("utf-16"),
    small(extra='<CONFIG NAME="a\x1fb"/>'),
]


@pytest.mark.parametrize("data", ODD, ids=range(len(ODD)))
def test_returned_byte_for_byte(api, data):
    r = send(api, data)
    assert r.status_code == 201, r.text
    assert r.json()["sha256"] == hashlib.sha256(data).hexdigest()
    got = original(api, r.json()["mappings"][0]["version_id"])
    assert got.status_code == 200 and got.content == data


def test_versions_count_up_and_repeats_add_nothing(api):
    first = send(api, SAMPLE).json()["mappings"][0]
    assert first["version_no"] == 1 and first["created"]
    again = send(api, SAMPLE, "renamed.xml").json()["mappings"][0]
    assert not again["created"] and again["version_id"] == first["version_id"]
    changed = SAMPLE.replace(b"LOWER(EMAIL)", b"UPPER(EMAIL)")
    second = send(api, changed).json()["mappings"][0]
    assert second["asset_id"] == first["asset_id"] and second["version_no"] == 2
    d = api.get(f"{URL}/{first['asset_id']}").json()
    assert [v["version_no"] for v in d["versions"]] == [2, 1]
    assert original(api, first["version_id"]).content == SAMPLE
    assert original(api, second["version_id"]).content == changed
    listing = api.get(URL, params={"q": "dim_cust"}).json()
    assert listing["total"] == 1 and listing["items"][0]["versions"] == 2 and listing["items"][0]["latest"]["version_no"] == 2
    assert api.get(URL, params={"q": "%"}).json()["total"] == 0


def test_every_mapping_in_a_file_gets_a_version_and_the_file_is_kept_once(api):
    from app.db import engine

    r = send(api, small("m_B", extra='<MAPPING NAME="m_A"/>')).json()
    assert [m["name"] for m in r["mappings"]] == ["m_A", "m_B"]
    send(api, small("m_B", folder="OTHER"))
    assert api.get(URL).json()["total"] == 3  # the same name in another folder is another mapping
    with engine().connect() as c:
        assert c.scalar(text("SELECT count(*) FROM mapping_files")) == 2


def test_refused_files(api, monkeypatch):
    assert send(api, b"<html/>").status_code == 422
    assert send(api, b"<POWERMART><REPOSITORY NAME='R'><FOLDER NAME='F'/></REPOSITORY></POWERMART>").status_code == 422
    assert "twice" in send(api, small(extra='<MAPPING NAME="m_A"/>')).json()["detail"]
    assert send(api, small("m" * 301)).status_code == 422
    monkeypatch.setattr("app.services.mapping_store.MAX_EXPORT_BYTES", 50)
    assert send(api, small()).status_code == 413
    assert api.get(URL).json()["total"] == 0


def test_space_limit_and_missing_key(api, monkeypatch):
    monkeypatch.setattr(get_settings(), "mapping_storage_mb_per_tenant", 0)
    r = send(api, SAMPLE)
    assert r.status_code == 507 and "No space left" in r.json()["detail"]
    monkeypatch.setattr(get_settings(), "mapping_storage_mb_per_tenant", 1)
    monkeypatch.setattr(get_settings(), "encryption_key", "")
    assert "CROSSSIGHT_ENCRYPTION_KEY" in send(api, SAMPLE).json()["detail"]


def test_stored_encrypted_unchangeable_and_checked(api, monkeypatch):
    from app.db import engine

    vid = send(api, SAMPLE).json()["mappings"][0]["version_id"]
    with engine().connect() as c:
        assert b"DIM_CUSTOMER" not in bytes(c.scalar(text("SELECT content FROM mapping_files")))
    for sql in ("UPDATE mapping_files SET sha256 = 'x'", "DELETE FROM mapping_files", "UPDATE mapping_versions SET version_no = 9",
                "DELETE FROM mapping_versions"):
        with pytest.raises(Exception, match="cannot be changed or deleted"), engine().begin() as c:
            c.execute(text(sql))
    with engine().begin() as c:  # damage the row the way only a database administrator could
        c.execute(text("ALTER TABLE mapping_files DISABLE TRIGGER mapping_files_unchangeable"))
        c.execute(text("UPDATE mapping_files SET sha256 = repeat('0', 64)"))
        c.execute(text("ALTER TABLE mapping_files ENABLE TRIGGER mapping_files_unchangeable"))
    r = original(api, vid)
    assert r.status_code == 500 and "does not match" in r.json()["detail"]
    monkeypatch.setattr(get_settings(), "encryption_key", "n" * 40)
    assert original(api, vid).status_code == 503


def test_tenants_are_separate(api):
    m = send(api, SAMPLE).json()["mappings"][0]
    other = auth_headers(create_user(create_tenant("Beta", "beta"), "a@beta.example.com", "tenant_admin"))
    assert api.get(URL, headers=other).json()["total"] == 0
    assert api.get(f"{URL}/{m['asset_id']}", headers=other).status_code == 404
    assert original(api, m["version_id"], headers=other).status_code == 404
    mine = send(api, SAMPLE, headers=other).json()["mappings"][0]
    assert mine["created"] and mine["version_no"] == 1 and mine["asset_id"] != m["asset_id"]


def test_permissions(api):
    for role, code in [("read_only_auditor", 403), ("change_approver", 403), ("etl_operations_operator", 201), ("data_engineering_analyst", 201)]:
        h = auth_headers(create_user(api.tenant_id, f"{role}@acme.example.com", role))
        assert send(api, SAMPLE, headers=h).status_code == code, role
        assert api.get(URL, headers=h).status_code == 200
    assert api.get(URL, headers={"Authorization": ""}).status_code == 401


def test_download_is_audited_with_a_safe_name(api):
    vid = send(api, small('m a&quot;/../b')).json()["mappings"][0]["version_id"]
    assert re.fullmatch(r'attachment; filename="[A-Za-z0-9_.-]+"', original(api, vid).headers["content-disposition"])
    actions = [e["action"] for e in api.get("/api/audit-logs", params={"action": "mapping."}).json()["items"]]
    assert sorted(actions) == ["mapping.downloaded", "mapping.version_stored"]


def _incident(api, fixture_text):
    return api.post("/api/incidents/upload", files={"file": ("s.log", fixture_text("pc_workflow.log").encode())},
                    data={"analyze": "false"}).json()["id"]


def test_export_added_to_an_incident_is_kept_after_the_incident_is_deleted(api, fixture_text):
    iid = _incident(api, fixture_text)
    d = api.post(f"/api/incidents/{iid}/mapping-definition", files={"file": ("m.xml", SAMPLE)}).json()
    assert d["definition"]["version_no"] == 1 and d["not_stored"] is None
    mid = d["definition"]["mapping_id"]
    assert api.get(f"{URL}/{mid}").json()["incidents"][0]["id"] == iid
    assert api.delete(f"/api/incidents/{iid}").status_code == 204
    left = api.get(f"{URL}/{mid}").json()
    assert left["incidents"] == [] and original(api, left["versions"][0]["id"]).content == SAMPLE


def test_incident_checks_still_work_when_the_file_cannot_be_kept(api, fixture_text, monkeypatch):
    monkeypatch.setattr(get_settings(), "mapping_storage_mb_per_tenant", 0)
    iid = _incident(api, fixture_text)
    r = api.post(f"/api/incidents/{iid}/mapping-definition", files={"file": ("m.xml", SAMPLE)})
    assert r.status_code == 201 and "No space left" in r.json()["not_stored"]
    assert r.json()["definition"]["name"] == "m_LOAD_DIM_CUSTOMER" and r.json()["definition"]["mapping_id"] is None


def test_migration_is_reversible(api, fixture_text):
    from app.db import downgrade, engine, migrate

    iid = _incident(api, fixture_text)
    api.post(f"/api/incidents/{iid}/mapping-definition", files={"file": ("m.xml", SAMPLE)})
    downgrade("0017_background_jobs")
    migrate()
    with engine().connect() as c:
        assert c.scalar(text("SELECT count(*) FROM incidents")) == 1
    assert api.get(f"/api/incidents/{iid}/mapping-design").json()["definition"]["name"] == "m_LOAD_DIM_CUSTOMER"
