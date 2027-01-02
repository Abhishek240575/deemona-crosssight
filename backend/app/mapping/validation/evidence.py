"""Judges what a person brings back from PowerCenter: an export made after the import (V4) and the log of a
test run (V5). CrossSight has no connection to PowerCenter, so nothing is claimed beyond what these show."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ...parsing.base import Severity
from ...parsing.parser import _ROW_PATTERNS, parse_log
from ...services.sla import parse_log_time
from ..adapters.powercenter import PowerCenterAdapter
from ..lossless import Document
from ..model import Mapping
from ..powercenter_xml import read_elements
from ..repair.rebuild import differences
from .levels import Level, _level


class NotEvidence(ValueError):
    """The file does not show what it is meant to show. Nothing is recorded."""


@dataclass
class Evidence:
    level: Level
    facts: dict[str, Any] = field(default_factory=dict)


Target = tuple[str, str]  # repository, folder


def _find(doc: Document, name: str, target: Target | None = None) -> tuple[Mapping, dict[str, str]]:
    adapter = PowerCenterAdapter(doc)
    found = [(r, f, m) for r, f, fe in adapter.folders for m in fe.find("MAPPING") if m.attrs().get("NAME") == name and target in (None, (r, f))]
    if len(found) != 1:
        where = f" in folder {target[1]} of {target[0]}" if target else ""
        raise NotEvidence(f"The export has {len(found) or 'no'} mapping{'s' * (len(found) > 1)} called {name}{where}.")
    r, f, el = found[0]
    return adapter.mapping(r, f, name), {"repository": r, "folder": f, "marked_valid": el.attrs().get("ISVALID", ""), "exported_at": doc.root.attrs().get("CREATION_DATE", "")}


def _in_time(at: datetime, text: str, what: str, since: datetime, zone: ZoneInfo, before: str = "the proposed file existed") -> None:
    clock = f"Times were read in the time zone {zone.key}. If the PowerCenter server uses another one, choose it and upload the file again."
    if at < since - timedelta(minutes=1):
        raise NotEvidence(f"The {what} at {text}, before {before}. {clock}")
    if at > datetime.now(timezone.utc) + timedelta(hours=1):
        raise NotEvidence(f"The {what} at {text}, which is in the future. {clock}")


def _read(data: bytes, name: str, target: Target | None, since: datetime, zone: ZoneInfo, before: str) -> tuple[Mapping, dict[str, str]]:
    """The mapping in an export that must have been made since a given moment."""
    doc = Document(data)
    doc.check_against(data, read_elements(data))
    m, facts = _find(doc, name, target)
    try:
        made = datetime.strptime(facts["exported_at"], "%m/%d/%Y %H:%M:%S").replace(tzinfo=zone)
    except ValueError as exc:
        raise NotEvidence("The export has no creation date that can be read, so it does not show when it was made.") from exc
    _in_time(made, facts["exported_at"], "export was made", since, zone, before)
    return m, facts


def current(data: bytes, name: str, target: Target, expected: bytes | None, since: datetime, zone: ZoneInfo) -> tuple[dict[str, str], list[str]]:
    """What the target holds now, before anything is imported, and where it is not the expected mapping."""
    m, facts = _read(data, name, target, since, zone, "the deployment was approved")
    return facts, differences(_find(Document(expected), name)[0], m) if expected is not None else []


def imported(data: bytes, proposed: bytes, name: str, proposed_at: datetime, zone: ZoneInfo, target: Target | None = None,
             before_text: str = "the proposed file existed") -> Evidence:
    """An export made by PowerCenter after the proposed file was imported: the same mapping, and PowerCenter's own mark."""
    if data == proposed:
        raise NotEvidence("This is the proposed file itself. Import it into PowerCenter, then export the mapping again and upload that export.")
    planned, before = _find(Document(proposed), name)
    if Document(data).root.attrs().get("CREATION_DATE", "") == before["exported_at"]:
        raise NotEvidence("This export has the same creation date as the original, so it does not show that PowerCenter wrote it after the import.")
    m, facts = _read(data, name, target, proposed_at, zone, before_text)
    if off := differences(planned, m):
        raise NotEvidence(f"The mapping in this export is not the proposed one. It differs in {', '.join(off[:10])}. Import the proposed file without changes and export it again.")
    valid = facts["marked_valid"].upper()
    if valid not in ("YES", "NO"):
        raise NotEvidence("The export does not say whether PowerCenter found the mapping valid.")
    where = f"folder {facts['folder']} of {facts['repository']}"
    return Evidence(_level("V4", [] if valid == "YES" else [f"PowerCenter marks the mapping as not valid in {where}. Open it in Designer and read the validation messages."], [], [],
                           f"PowerCenter exported the same mapping from {where} on {facts['exported_at']} and marks it valid.",
                           ["The mapping in the export equals the proposed one.", f"PowerCenter's mark: ISVALID={valid}."]), facts)


def _rows(events) -> tuple[dict[str, int], list[str]]:
    totals: dict[str, int] = {}
    lines = []
    for e in events:
        hit = False
        for key, pattern in _ROW_PATTERNS:
            if m := pattern.search(e.message):
                totals[key] = totals.get(key, 0) + int(next(g for g in m.groups() if g is not None))
                hit = True
        if hit:
            lines.append(f"Line {e.line_start}: {e.message.splitlines()[0][:300]}")
    return totals, lines


def ran(text: str, name: str, proposed_at: datetime, zone: ZoneInfo, before_text: str = "the proposed file existed") -> Evidence:
    """The session log of a test run."""
    log = parse_log(text)
    if log.format in ("key_value", "plain_text"):
        raise NotEvidence("This is not a session log from PowerCenter. Upload the complete log, not a summary or a copy of a screen.")
    if log.facts.get("mapping") != name:
        raise NotEvidence(f"The log {'is for the mapping ' + log.facts['mapping'] if log.facts.get('mapping') else 'does not name its mapping'}, not {name}. Upload the complete session log.")
    started = parse_log_time(log.facts.get("first_timestamp"), zone)
    if started is None:
        raise NotEvidence("The log does not show when the run started.")
    _in_time(started, log.facts["first_timestamp"], "run started", proposed_at, zone, before_text)
    status = log.facts.get("run_status")
    if status not in ("succeeded", "failed", "errors_logged"):
        raise NotEvidence("The log does not say how the run ended. Upload the complete session log.")
    rows, lines = _rows(log.events)
    errors = [e for e in log.events if e.severity in (Severity.ERROR, Severity.FATAL)]
    problems = ["The run did not complete successfully."] if status != "succeeded" else []
    problems += [f"Line {e.line_start}: {e.code + ' ' if e.code else ''}{e.message.splitlines()[0][:300]}" for e in errors[:20]]
    if rows.get("rows_rejected"):
        problems.append(f"{rows['rows_rejected']} rows were rejected.")
    unchecked = [f"The log has no count of {what}." for key, what in (("rows_written", "rows written"), ("rows_rejected", "rejected rows")) if key not in rows]
    if rows.get("rows_written") == 0 and not problems:
        unchecked.append("No rows were written, so the run does not show that the repair works.")
    checked = [*lines[:50], "A log names the mapping, not the version. That this run used the proposed file is the statement of the person who uploaded it.",
               "The rows themselves were not compared with the source."]
    return Evidence(_level("V5", problems, [], unchecked, f"The run completed: {rows.get('rows_written', 'an unknown number of')} rows written, "
                           f"{rows.get('rows_rejected', 'an unknown number')} rejected.", checked),
                    {**{k: v for k, v in log.facts.items() if k in ("session", "workflow", "folder", "repository", "run_id", "integration_service", "first_timestamp",
                                                                     "last_timestamp", "run_status")}, **rows, "errors": len(errors)})
