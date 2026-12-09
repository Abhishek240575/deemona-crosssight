"""Report catalogue and generation (PDF, CSV or JSON for the in-app preview)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Tenant
from ..reports.builders import REPORT_TYPES, Params, ReportError
from ..reports.render import to_csv, to_pdf
from ..security import audit
from ..security.deps import AuthContext, require
from ..security.rbac import Perm

router = APIRouter(prefix="/api/reports", tags=["reports"])
MAX_RANGE_DAYS = 366


@router.get("")
def list_report_types(ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ))):
    return [
        {"key": r.key, "title": r.title, "description": r.description, "period": r.period, "limitations": r.limitations}
        for r in REPORT_TYPES.values()
    ]


def _period(kind: str, tz: ZoneInfo, start: date | None, end: date | None, day: date | None, month: str | None) -> tuple[date, date]:
    today = datetime.now(timezone.utc).astimezone(tz).date()
    if kind == "day":
        d = day or end or today
        return d, d
    if kind == "week":
        e = end or today
        return e - timedelta(days=6), e
    if kind == "month":
        if month:
            try:
                first = datetime.strptime(month, "%Y-%m").date()
            except ValueError as exc:
                raise HTTPException(422, "month must look like 2026-12.") from exc
        else:
            first = today.replace(day=1)
        nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        return first, nxt - timedelta(days=1)
    e = end or today
    s = start or e - timedelta(days=29)
    if s > e:
        raise HTTPException(422, "start must be on or before end.")
    if (e - s).days >= MAX_RANGE_DAYS:
        raise HTTPException(422, f"A report can cover at most {MAX_RANGE_DAYS} days.")
    return s, e


@router.get("/{report_type}")
def generate_report(
    report_type: str,
    format: Literal["pdf", "csv", "json"] = "pdf",
    tz: str = "UTC",
    start: date | None = None,
    end: date | None = None,
    day: date | None = None,
    month: str | None = Query(None, description="YYYY-MM, for the monthly report"),
    incident_id: uuid.UUID | None = None,
    ctx: AuthContext = Depends(require(Perm.INCIDENTS_READ)),
    db: Session = Depends(get_db),
):
    rt = REPORT_TYPES.get(report_type)
    if rt is None:
        raise HTTPException(404, "Unknown report type.")
    tz_note = ""
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        # Never fail a report over a browser's time zone name: fall back to UTC and say so.
        tz_note = f"Time zone {tz[:60]!r} is not recognised; days are counted in UTC."
        tz, zone = "UTC", ZoneInfo("UTC")
    if rt.period == "incident" and incident_id is None:
        raise HTTPException(422, "This report needs incident_id.")
    s, e = _period(rt.period, zone, start, end, day, month) if rt.period != "incident" else (date.today(), date.today())
    params = Params(
        tenant_id=ctx.tenant_id, tenant_name=db.get(Tenant, ctx.tenant_id).name, user_email=ctx.user.email, tz=tz,
        start=s, end=e, include_cost=ctx.can(Perm.USAGE_READ), incident_id=incident_id,
    )
    if rt.period == "incident":
        # The incident report has no period; show its own dates instead.
        params.start = params.end = datetime.now(timezone.utc).astimezone(zone).date()
    try:
        report = rt.build(db, params)
    except ReportError as exc:
        raise HTTPException(404, str(exc)) from exc
    if rt.period == "incident":
        report.period = "single incident"
    if tz_note:
        report.data_notes.insert(0, tz_note)

    if format != "json":
        audit.record(db, ctx, "report.generate", target_type="report", target_id=report_type,
                     details={"format": format, "period": report.period,
                              **({"incident_id": str(incident_id)} if incident_id else {})})
        db.commit()
    if format == "json":
        return report.to_dict()
    if format == "csv":
        body, media = to_csv(report), "text/csv; charset=utf-8"
    else:
        body, media = to_pdf(report), "application/pdf"
    return Response(
        content=body,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{report.filename_stem}.{format}"'},
    )
