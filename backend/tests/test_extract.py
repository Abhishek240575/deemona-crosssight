"""Uploads that are not plain text: CSV, JSON, XML and ZIP."""

import io
import json
import zipfile

import pytest

from app.parsing.extract import MAX_ZIP_LOGS, ExtractError, extract
from app.parsing.parser import parse_log
from app.parsing.triage import select_primary_error

MB = 1024 * 1024
RECORDS = [
    {"Timestamp": "2026-12-20T02:15:00", "Severity": "INFO", "Thread": "READER_1", "Code": "", "Message": "Initializing session [s_LOAD]"},
    {"Timestamp": "2026-12-20T02:15:01", "Severity": "ERROR", "Thread": "WRITER_1", "Code": "WRT_8229",
     "Message": "Database errors occurred:\nORA-00001: unique constraint (DW.PK) violated\nERROR\t1\tn\tt\tFAKE_1\tforged record"},
]


def csv_bytes(delimiter=","):
    import csv

    f = io.StringIO()
    w = csv.DictWriter(f, RECORDS[0], delimiter=delimiter)
    w.writeheader()
    w.writerows(RECORDS)
    return f.getvalue().encode()


XML = ("<Log>" + "".join(
    f'<Event Timestamp="{r["Timestamp"]}" Severity="{r["Severity"]}"><Thread>{r["Thread"]}</Thread><Code>{r["Code"]}</Code>'
    f'<Message>{r["Message"]}</Message></Event>' for r in RECORDS) + "</Log>").encode()


@pytest.mark.parametrize("name, data", [
    ("a.csv", csv_bytes()), ("b.csv", csv_bytes(";")),
    ("a.json", json.dumps(RECORDS).encode()), ("b.json", json.dumps({"data": {"logs": RECORDS}}).encode()),
    ("c.jsonl", "\n".join(json.dumps(r) for r in RECORDS).encode()), ("a.xml", XML),
])
def test_structured_logs_parse_like_text_logs(name, data):
    log = extract(name, data, MB).logs[0]
    assert log.original == data and log.source_format != "text"
    parsed = parse_log(log.text)
    primary = select_primary_error(parsed)
    assert primary.code == "WRT_8229" and primary.external_codes == ["ORA-00001"]
    assert primary.timestamp == "2026-12-20T02:15:01" and primary.thread == "WRITER_1"
    assert parsed.facts["session"] == "s_LOAD"
    assert len(parsed.events) == 2  # a line inside a message cannot pass for a record


def test_severity_is_read_from_wording_when_the_file_has_none():
    log = extract("a.json", b'[{"msg": "ORA-12170: connect timeout"}, {"msg": "started"}]', MB).logs[0]
    assert [e.severity.value for e in parse_log(log.text).events] == ["ERROR", "INFO"]


def test_text_logs_are_not_touched():
    data = b"a,b\n\tERROR x\n"
    log = extract("s.log", data, MB).logs[0]
    assert log.text == data.decode() and log.original is None


@pytest.mark.parametrize("name, data, why", [
    ("a.csv", b"id,name\n1,x\n", "message"),
    ("a.json", b'{"a": 1}', "message"),
    ("a.json", b"{nope", "cannot be read"),
    ("a.json", b"[" * 100_000, "JSON"),
    ("a.xml", b"<a><b/></a>", "message"),
    ("a.xml", b'<!DOCTYPE a [<!ENTITY x "y">]><a Message="&x;"/>', "entities"),
    ("a.xml", b"<POWERMART><REPOSITORY/></POWERMART>", "mapping export"),
    ("a.zip", b"PK\x03\x04broken", "damaged"),
    ("a.log", b"  ", "empty"),
    ("a.log", b"\x00\x01" * 100, "binary"),
])
def test_unusable_files_are_refused_with_a_reason(name, data, why):
    with pytest.raises(ExtractError, match=why):
        extract(name, data, MB)


def make_zip(files: dict[str, bytes]) -> bytes:
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return f.getvalue()


def test_zip_reads_logs_and_reports_the_rest():
    out = extract("run.zip", make_zip({"../../etc/s.log": b"ERROR one", "d/a.json": json.dumps(RECORDS).encode(), "__MACOSX/x.log": b"x",
                                       "pic.png": b"x", "in.zip": make_zip({"a.log": b"x"}), "renamed.log": make_zip({"a.log": b"x"}),
                                       "empty.log": b""}), MB)
    assert [(log.name, log.source_format) for log in out.logs] == [("s.log", "text"), ("a.json", "json")]
    assert [s.split(":")[0] for s in out.skipped] == ["pic.png", "in.zip", "renamed.log", "empty.log"]


def test_zip_limits():
    with pytest.raises(ExtractError, match="larger than 1 MB"):  # 5 MB of zeros packs into a few KB
        extract("b.zip", make_zip({"a.log": b"0" * (5 * MB)}), MB)
    out = extract("m.zip", make_zip({f"{i}.log": b"ERROR x" for i in range(MAX_ZIP_LOGS + 2)}), MB)
    assert len(out.logs) == MAX_ZIP_LOGS and len(out.skipped) == 2
    with pytest.raises(ExtractError, match="no usable log"):
        extract("n.zip", make_zip({"a.png": b"x"}), MB)
    with pytest.raises(ExtractError, match="more than"):
        extract("e.zip", make_zip({f"{i}.log": b"x" for i in range(201)}), MB)


def test_encrypted_zip_is_refused():
    data = bytearray(make_zip({"a.log": b"x"}))
    data[6] |= 1  # local header flag
    data[data.index(b"PK\x01\x02") + 8] |= 1  # central directory flag
    with pytest.raises(ExtractError, match="password"):
        extract("a.zip", bytes(data), MB)
