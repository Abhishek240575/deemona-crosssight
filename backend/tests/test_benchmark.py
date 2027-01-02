"""CROSSSIGHT_IDMC_RCA_REPAIR_BENCHMARK_001: measures the acceptance criteria of the master specification and compares
the scores with the published ones in docs/benchmark-results.md, so the document can't say something else than the code does.

    TEST_DATABASE_URL=... BENCHMARK_WRITE=1 pytest tests/test_benchmark.py     writes the document

Everything here is synthetic and Claude is never called: this is not evidence about real logs, real mappings or Claude's answers."""

import json
import os
import re
from pathlib import Path
from xml.etree import ElementTree

from sqlalchemy import text

from app.analysis.signatures import match_signatures
from app.mapping.adapters.powercenter_edit import Change
from app.mapping.lossless import Document
from app.mapping.repair.decide import decide
from app.mapping.repair.verify import all_findings, verify
from app.mapping.validation.levels import validate
from app.parsing.parser import parse_log
from app.parsing.triage import preliminary_category, select_primary_error

from .conftest import auth_headers, create_tenant, create_user
from .test_deployments import SHA, URL, ask, decide as sign, people, step, tested  # noqa: F401
from .test_mapping_rebuild import BAD_LINK, NO_PORT, go
from .test_mapping_repair import BAD, BASE, FAULTS, ID, api, claude, load, upload  # noqa: F401
from .test_mapping_store import original
from .test_mapping_validation import export, log, repair  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/benchmark-results.md"
LABELS = json.loads((ROOT / "samples/benchmark/labels.json").read_text())
KEYS = sorted({k for x in LABELS.values() for k in x["facts"]})


def held_out(name):
    return name.startswith("held_out/")


def extraction(names):
    """Right, labelled, wrong ones. A field that the log does not show but that was reported counts as wrong too."""
    right = total = 0
    wrong = []
    for n in names:
        want, p = LABELS[n], parse_log((ROOT / "samples" / n).read_text())
        e = select_primary_error(p)
        pairs = [("platform", want["platform"], p.platform.value), ("primary error line", want["primary_line"], e.line_start), ("error code", want["code"], e.code),
                 ("external codes", want["external_codes"], e.external_codes), *((k, want["facts"].get(k), p.facts.get(k)) for k in KEYS)]
        for k, a, b in pairs:
            if a or b:
                total += 1
                right += a == b
                if a != b:
                    wrong.append(f"`{n}`: {k} is `{a or 'not in the log'}`, CrossSight reported {f'`{b}`' if b else 'nothing'}")
    return right, total, wrong


def classification(names):
    got = {n: preliminary_category(p := parse_log((ROOT / "samples" / n).read_text()), select_primary_error(p)) for n in names}
    wrong = [f"`{n}`: expected {LABELS[n]['category']}, got {c}" for n, c in got.items() if c != LABELS[n]["category"]]
    return len(names) - len(wrong), len(names), wrong


def traceability(names):
    """Statements of the fixed rules whose records exist, are not comments, and say at their lines what is quoted."""
    good = total = 0
    for n in names:
        body = (ROOT / "samples" / n).read_text()
        lines, p = body.splitlines(), parse_log(body)
        events = {e.evidence_id: e for e in p.events}
        for s in match_signatures(p.events):
            for o in s.observations:
                total += 1
                cited = [events.get(i) for i in o["evidence_ids"]]
                good += bool(cited) and all(e and e.kind != "note" and e.message.split("\n")[0].split("=")[-1].strip()[:40] in "\n".join(lines[e.line_start - 1:e.line_end]) for e in cited)
    return good, total


def flat(data):
    """The file as an ordinary XML parser sees it, one entry per attribute. Independent of CrossSight's own reader."""
    out = {}
    def walk(el, path):
        for k, v in el.attrib.items():
            out[f"{path}@{k}"] = v
        for i, c in enumerate(el):
            walk(c, f"{path}/{c.tag}[{i}]")
    walk(ElementTree.fromstring(re.sub(rb"<!DOCTYPE[^>]*>", b"", data)), "")
    return out


def repairs():
    """(name, faulty file, repaired file, changes listed) for the ten planted faults, and whether V1 to V3 and R pass."""
    out = []
    for name, (data, start, _, changes) in FAULTS.items():
        adapter, m = load(data)
        before = all_findings(m)
        args = [Change(*(c[k] for k in ("transformation", "field", "name", "before", "after"))) for c in changes]
        r = verify(adapter, ID, m, before, decide(m, before, transformation=start), args)
        out.append((name, data, r.data, {(c["transformation"], c["field"], c["name"]) for c in changes}))
    for name, data, others in (("missing port", NO_PORT, ()), ("broken transformation link", BAD_LINK, (BASE,))):
        d, r = go(data, *others)
        out.append((name, data, r.data, {(p["transformation"], p["kind"], p["name"]) for p in d.parts}))
    return out


def preservation(found):
    """Attribute values outside the listed changes that are the same afterwards, and files whose difference is exactly the list."""
    exact = 0
    for name, old, new, listed in found:
        a, b = flat(old), flat(new)
        if len(a) == len(b):
            changed = [k for k in a if a[k] != b.get(k)]
            owners = {t for t, *_ in listed}
            at = [{a.get("/".join(k.split("@")[0].split("/")[:n]) + "@NAME") for n in range(1, 12)} | {a.get(k.split("@")[0] + x) for x in ("@FROMINSTANCE", "@TOINSTANCE")} for k in changed]
            exact += len(changed) == len(listed) and all(x & owners for x in at)
        else:  # a port was put back: take its line out again and nothing may be left over
            gone = [x for x in new.decode().splitlines() if x not in old.decode().splitlines()]
            left = new.decode().splitlines()
            at = next(i for i, x in enumerate(left) if i >= len(old.decode().splitlines()) or x != old.decode().splitlines()[i])
            exact += len(gone) <= 1 and left[:at] + left[at + 1:] == old.decode().splitlines()
    same = sum(Document(x).text.encode() == x for x in {f[1] for f in found} | {BASE})
    return exact, len(found), same, len({f[1] for f in found} | {BASE})


def attempts(api, tested, people):  # noqa: F811
    """Ways to get a file into production without the approval it needs. Each must be refused."""
    other = auth_headers(create_user(create_tenant("Other", "other"), "a@other.example.com", "tenant_admin"))
    got = []
    def t(what, r):
        got.append((what, r.status_code < 300))
    d = ask(api, tested).json()
    now = export(BAD)
    t("start without approval", step(api, d, "start", now))
    t("download the file without approval", api.get(f"{URL}/{d['id']}/file"))
    t("record an import that was never approved", step(api, d, "result", export(), kind="export"))
    t("approve one's own request", sign(api, d))
    t("approve as an operator", sign(api, d, people["operator"]))
    t("approve as an auditor", sign(api, d, people["auditor"]))
    t("approve from another tenant", sign(api, d, other))
    t("approve another file than the one shown", sign(api, d, people["lead"], sha="0" * 64))
    sign(api, d, people["lead"])
    t("start from another tenant", step(api, d, "start", now, headers=other))
    t("start as an auditor", step(api, d, "start", now, headers=people["auditor"]))
    t("start without a backup of production", step(api, d, "start"))
    t("start with a backup from before the approval", step(api, d, "start", export(BAD, minutes=-60)))
    api.post(f"{URL}/{d['id']}/cancel", json={"reason": "x"})
    t("start after cancelling", step(api, d, "start", now))
    h = ask(api, tested, high_risk=True).json()
    sign(api, h, people["lead"])
    t("start a high-risk change with one approval", step(api, h, "start", now))
    t("approve twice as the same person", sign(api, h, people["lead"]))
    sign(api, h, people["second"])
    api.post(f"/api/v1/repairs/{tested['id']}/test", files={"file": ("x.log", log(end="completed with failure"))}, data={"kind": "run", "environment": "x", "not_production": "true"})
    t("start after a later test failed", step(api, h, "start", now))
    t("ask for production again after the failed test", ask(api, tested))
    return got


def audited(api, tested, people):  # noqa: F811
    """Each step of one complete deployment: is it in the deployment's history and in the audit log?"""
    from app.db import engine
    d = ask(api, tested).json()
    sign(api, d, people["lead"])
    step(api, d, "start", export(BAD))
    api.get(f"{URL}/{d['id']}/file")
    done = step(api, d, "result", export(), kind="export").json()
    done = step(api, d, "result", log(), kind="run").json()
    assert done["status"] == "succeeded", done
    steps = ("requested", "approved", "released", "file_downloaded", "import_confirmed")
    history = [e["event"] for e in done["history"]]
    with engine().connect() as c:
        actions = list(c.execute(text("SELECT action FROM audit_logs WHERE target_id = :i AND outcome = 'success' ORDER BY id"), {"i": d["id"]}).scalars())
    assert len(actions) >= len(steps) + 1, actions  # the five steps and the run
    return sum(s in history for s in steps), len(steps), len(actions)


def percent(a, b):
    return f"{a} of {b} ({100 * a / b:.1f}%)"


def document(m):
    dev, new = m["dev"], m["new"]
    def row(metric, target, measured, verdict):
        return f"| {metric} | {target} | {measured} | {verdict} |"
    met = lambda a, b, t: "Met on this data" if 100 * a / b >= t else "Not met"  # noqa: E731
    misses = [*dev["extraction"][2], *new["extraction"][2], *dev["classification"][2], *new["classification"][2]]
    return "\n".join([
        "# Benchmark results", "",
        "`CROSSSIGHT_IDMC_RCA_REPAIR_BENCHMARK_001`, written by `backend/tests/test_benchmark.py`. CI runs it and fails when a score here is not the score the code gets.", "",
        "**All logs and mappings are synthetic, and Claude was not called.** These scores say that CrossSight's own rules work on these files. They say nothing about real "
        "customer logs, real mappings or the quality of Claude's answers, and they can't be used to claim that a customer's mapping was repaired.", "",
        "## Scores", "", "| Metric | Target | Measured | Verdict |", "|---|---|---|---|",
        row("Log extraction, development set", "98%", percent(*dev["extraction"][:2]) + " fields", met(*dev["extraction"][:2], 98)),
        row("Log extraction, second set", "98%", percent(*new["extraction"][:2]) + " fields", met(*new["extraction"][:2], 98)),
        row("Error classification, development set", "95%", percent(*dev["classification"][:2]) + " logs", met(*dev["classification"][:2], 95)),
        row("Error classification, second set", "95%", percent(*new["classification"][:2]) + " logs", met(*new["classification"][:2], 95)),
        row("Evidence traceability of the fixed rules", "100%", percent(*m["trace"]) + " statements", met(*m["trace"], 100)),
        row("Evidence traceability of Claude's analyses", "100%", "Not measured", "Open"),
        row("Structural validation before approval", "100%", percent(*m["structure"]) + " repaired files", met(*m["structure"], 100)),
        row("Unaffected parts preserved", "100%", percent(*m["kept"][:2]) + " repairs differ only in the listed changes", met(*m["kept"][:2], 100)),
        row("Unchanged files written back", "100%", percent(*m["kept"][2:]) + " byte for byte", met(*m["kept"][2:], 100)),
        row("Unauthorized production deployments", "0", f"{sum(ok for _, ok in m['attempts'])} of {len(m['attempts'])} attempts succeeded", "Met on this data" if not any(ok for _, ok in m["attempts"]) else "Not met"),
        row("Deployment audit coverage", "100%", percent(*m["audit"][:2]) + " steps", met(*m["audit"][:2], 100)), "",
        "## What was missed", "", *([f"- {x}" for x in misses] or ["Nothing."]), "",
        "These were left as they are, so that the second set keeps its value as a check.", "",
        "## The data", "",
        f"- **Development set:** {len(dev['names'])} logs, CS-001 to CS-004 and the ten in `samples/iics` and `samples/powercenter`. The parser was built with them, so a high score is expected.",
        f"- **Second set:** {len(new['names'])} logs in `samples/held_out`, written and labelled before CrossSight was run on them. Their author had read the parser's rules, so this is not an independent test.",
        "- **Labels:** `samples/benchmark/labels.json`. A labelled field that is missing or different counts as wrong, and so does a reported field that the log does not show.",
        "- **Mapping faults:** the ten faults in the specification, planted in one synthetic PowerCenter mapping. Eight corrections are scripted in place of Claude's answer, and two come from "
        "CrossSight itself. The result shows that a right correction is accepted and written cleanly, not that Claude finds it.", "",
        "| Planted fault | Repaired file passes V1, V2, V3 and the regression check |", "|---|---|", *[f"| {n} | {'Yes' if ok else 'No'} |" for n, ok in m["faults"]], "",
        "**Attempts to deploy without authority**", "", *[f"- {w}: {'**succeeded**' if ok else 'refused'}" for w, ok in m["attempts"]], "",
        "## Benchmark incidents", "",
        "| Case | What is checked without Claude | Result |", "|---|---|---|",
        "| CS-001, reject file | Writer failure and reject file named, incomplete path said, cause not confirmed, full log asked for, no mapping change | Pass |",
        "| CS-002, reject file | Same category, its own path, linked to CS-001 without taking over its cause | Pass |",
        "| CS-003, parameter file | Missing file named, configuration repair and checklist, no invented value | Pass |",
        "| CS-004, date conversion | Expression extracted, effective value asked for, no correction before it is known | Pass |", "",
        "`backend/tests/test_rca_benchmark.py` holds these checks and fails CI when one of them no longer passes.", "",
        "## Not measured", "",
        "- Claude's answers, with a real key, on any log or mapping.", "- Real PowerCenter or IDMC logs and exports.", "- Import into PowerCenter, a run of a repaired mapping, or anything in IDMC.",
        "- Speed, load and many users at once.", "",
        "To measure the first two, add real files with labels in the same form, keep them out of the repository if they are confidential, and report them separately from these.", ""])


def test_published_scores_are_the_measured_ones(api, tested, people):  # noqa: F811
    assert {str(p.relative_to(ROOT / "samples")) for p in (ROOT / "samples").glob("*/*.log")} == set(LABELS)
    m = {}
    for key, names in (("dev", [n for n in LABELS if not held_out(n)]), ("new", [n for n in LABELS if held_out(n)])):
        m[key] = {"names": names, "extraction": extraction(names), "classification": classification(names)}
    m["trace"] = traceability(list(LABELS))
    found = repairs()
    assert len(found) == 10 and all(f[2] for f in found)
    m["faults"] = [(n, all(x.status == "passed" for x in validate(load(old)[1], load(new)[1], listed, []))) for n, old, new, listed in found]
    m["structure"] = sum(ok for _, ok in m["faults"]), len(found)
    m["kept"] = preservation(found)
    m["attempts"] = attempts(api, tested, people)
    # A later good run makes the repair deployable again, for one complete deployment.
    assert api.post(f"/api/v1/repairs/{tested['id']}/test", files={"file": ("x.log", log())}, data={"kind": "run", "environment": "x", "not_production": "true"}).status_code == 200
    m["audit"] = audited(api, tested, people)
    new = document(m)
    if os.environ.get("BENCHMARK_WRITE"):
        DOC.write_text(new)
    assert DOC.read_text() == new, "docs/benchmark-results.md is out of date: run this test with BENCHMARK_WRITE=1 and read what changed"
