"""One ZIP per repair: both files, every change, every check, and a SHA-256 for each file.

Built from what is stored each time it is asked for, so it can't drift from the repair."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from typing import Any

_NOTE = ("This is a proposal. Nobody has approved it, it was not imported into PowerCenter, and it was not run. "
         "Review every change, import the proposed file into a non-production folder, validate it in Designer and test it there.")
_ITEM = {"problem": "Problem", "known": "Already in the original", "not_checked": "Not checked", "checked": "Checked"}
_STATUS = {"passed": "passed", "failed": "failed", "not_run": "NOT RUN"}


def _fence(text: str) -> str:
    """Text from a customer's file, set apart so that nothing in it is read as markup."""
    return "\n".join("    " + line for line in (text or "(nothing)").splitlines())


def _report(repair: dict[str, Any], validation: dict[str, Any]) -> str:
    out = [f"# Repair of {repair['mapping']}", "", _NOTE, "", f"- Folder: {repair['folder'] or '(none)'}", f"- Original: version {repair['original']['version_no']}",
           f"- Proposed: version {repair['proposed']['version_no']}", f"- Kind: {repair['repair_type'].replace('_', ' ')}", "", "## Changes", ""]
    for i, c in enumerate(repair["changes"], 1):
        out += [f"{i}. {c['transformation']}.{c['name']} ({c['field'].replace('_', ' ')})", "", "Before:", "", _fence(c["before"]), "", "After:", "", _fence(c["after"]), "",
                f"Why: {c['reason']} Rests on: {c['basis'].replace('_', ' ')}.", ""]
    if repair["result"].get("behaviour_change"):
        out += ["## What will come out differently", "", repair["result"]["behaviour_change"], ""]
    out += ["## Checks made with the repair", ""] + [f"- {_STATUS[c['status']]}: {c['check']}. {c['detail']}" for c in repair["checks"]]
    out += ["", "## Validation", "", validation["summary"], ""]
    for x in validation["levels"]:
        out += [f"### {x['title']}: {x['status'].replace('_', ' ')}", "", x["summary"]]
        if x["evidence"]:
            out += ["", f"Evidence: {x['evidence']} (SHA-256 {x['evidence_sha256']}), from {x['environment']}."]
        out += ["", *(_fence(f"{_ITEM[i['kind']]}: {i['text']}") for i in x["items"]), ""]
    return "\n".join(out) + "\n"


def build(repair: dict[str, Any], validation: dict[str, Any], original: bytes, proposed: bytes) -> bytes:
    files = {
        "original.xml": original, "proposed.xml": proposed, "report.md": _report(repair, validation).encode(),
        "validation.json": json.dumps(validation, ensure_ascii=False, indent=2, default=str).encode(),
        "changes.json": json.dumps({k: repair[k] for k in ("id", "mapping", "folder", "repair_type", "original", "proposed", "changes", "checks", "facts", "model",
                                                           "prompt_version", "created_at")}, ensure_ascii=False, indent=2, default=str).encode(),
    }
    files["SHA256SUMS"] = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in files.items()).encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(zipfile.ZipInfo(name, repair["completed_at"].timetuple()[:6]), data, zipfile.ZIP_DEFLATED)
    return buffer.getvalue()
