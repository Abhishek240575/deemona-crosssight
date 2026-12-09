"""Report renderers: PDF (reportlab) and CSV."""

from __future__ import annotations

import csv
import io
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .model import Report

MAX_CELL = 1500  # characters per table cell in the PDF; the CSV keeps full text


# --- CSV -------------------------------------------------------------------------------------------

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(v: Any) -> Any:
    """Neutralise spreadsheet formula injection: log text is untrusted, and a cell starting with
    = + - @ would be executed by Excel or Sheets. Numbers are left as numbers."""
    if v is None:
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    s = str(v)
    return "'" + s if s.startswith(_FORMULA_START) else s


def to_csv(report: Report) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    row = lambda *cells: w.writerow([safe_cell(c) for c in cells])  # noqa: E731
    row("Report", report.title)
    row("Subject", report.subtitle)
    row("Tenant", report.tenant)
    row("Period", report.period)
    row("Generated", report.generated_at.isoformat(), report.generated_by)
    for n in report.data_notes:
        row("Note", n)
    for s in report.sections:
        w.writerow([])
        row(f"## {s.heading}")
        if s.notice:
            row("Notice", s.notice)
        for p in s.paragraphs:
            if p:
                row("Text", p)
        for label, value in s.figures:
            row(label, value)
        for t in s.tables:
            if t.title:
                row(f"# {t.title}")
            row(*t.columns)
            if not t.rows:
                row(t.empty)
            for r in t.rows:
                row(*r)
    # UTF-8 with BOM so Excel opens accented characters correctly.
    return ("﻿" + buf.getvalue()).encode("utf-8")


# --- PDF -------------------------------------------------------------------------------------------

_INK = colors.HexColor("#1c2330")
_MUTED = colors.HexColor("#5d6778")
_RULE = colors.HexColor("#dde1e7")
_HEAD = colors.HexColor("#f3f4f6")
_WARN = colors.HexColor("#fffbeb")


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=base["BodyText"], fontName="Helvetica", fontSize=9, leading=12, textColor=_INK)
    return {
        "title": ParagraphStyle("title", parent=body, fontName="Helvetica-Bold", fontSize=18, leading=22),
        "subtitle": ParagraphStyle("subtitle", parent=body, fontSize=11, leading=14, textColor=_MUTED),
        "h2": ParagraphStyle("h2", parent=body, fontName="Helvetica-Bold", fontSize=12, leading=15, spaceBefore=10, spaceAfter=4),
        "h3": ParagraphStyle("h3", parent=body, fontName="Helvetica-Bold", fontSize=9.5, spaceBefore=4, spaceAfter=2),
        "body": body,
        "cell": ParagraphStyle("cell", parent=body, fontSize=8, leading=10),
        "cellh": ParagraphStyle("cellh", parent=body, fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=_MUTED),
        "note": ParagraphStyle("note", parent=body, fontSize=8, leading=10, textColor=_MUTED),
    }


def _p(text: Any, style: ParagraphStyle, limit: int | None = None) -> Paragraph:
    s = "" if text is None else str(text)
    if limit and len(s) > limit:
        s = s[:limit] + " … (truncated; full text in the CSV)"
    return Paragraph(escape(s).replace("\n", "<br/>"), style)


def to_pdf(report: Report) -> bytes:
    st = _styles()
    buf = io.BytesIO()
    page = landscape(A4)
    width = page[0] - 30 * mm

    def footer(canvas, doc):  # noqa: ANN001
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(_MUTED)
        canvas.drawString(15 * mm, 8 * mm, f"CrossSight · {report.title} · {report.tenant} · {report.period}")
        canvas.drawRightString(page[0] - 15 * mm, 8 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title=report.title, author="CrossSight")
    story: list[Any] = [
        _p(report.title, st["title"]),
        _p(report.subtitle, st["subtitle"]),
        Spacer(1, 3),
        _p(f"Tenant: {report.tenant}   ·   Period: {report.period}   ·   Generated {report.generated_at:%Y-%m-%d %H:%M} UTC "
           f"by {report.generated_by}", st["note"]),
        _p("All figures are computed from CrossSight's database at the time of generation.", st["note"]),
    ]
    for n in report.data_notes:
        story.append(_p(n, st["note"]))

    for s in report.sections:
        block: list[Any] = [_p(s.heading, st["h2"])]
        if s.notice:
            t = Table([[_p(s.notice, st["body"])]], colWidths=[width])
            t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), _WARN), ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#fcd34d")),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 5),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
            block.append(t)
        if s.figures:
            cells = [[_p(label, st["cellh"]), _p(value, st["body"])] for label, value in s.figures]
            per_row = 3
            grid = []
            for i in range(0, len(cells), per_row):
                chunk = cells[i:i + per_row]
                grid.append([c for pair in chunk for c in pair] + [""] * (2 * (per_row - len(chunk))))
            cw = width / per_row
            t = Table(grid, colWidths=[cw * 0.42, cw * 0.58] * per_row)
            t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.3, _RULE),
                                   ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
            block.append(t)
        for para in s.paragraphs:
            if para:
                block.append(_p(para, st["body"]))
                block.append(Spacer(1, 2))
        story.append(KeepTogether(block) if not s.tables else block[0])
        if s.tables:
            story.extend(block[1:])
        for tb in s.tables:
            if tb.title:
                story.append(_p(tb.title, st["h3"]))
            if not tb.rows:
                story.append(_p(tb.empty, st["note"]))
                continue
            n = len(tb.columns)
            # Every column first gets enough room for its header and short values (ids, codes,
            # dates) so they don't wrap mid-word; the remaining width goes to long text columns.
            lengths = [max([len(str(c))] + [min(len(str(r[i])), 120) for r in tb.rows[:200]]) for i, c in enumerate(tb.columns)]
            char = 2.0 * mm
            floors = [max(len(str(c)) * 2.1 * mm, min(lengths[i], 20) * char, 10 * mm) + 3 * mm for i, c in enumerate(tb.columns)]
            spare = width - sum(floors)
            if spare >= 0:
                extra = [max(0.0, lengths[i] * char - floors[i]) for i in range(n)]
                total_extra = sum(extra) or 1.0
                widths = [floors[i] + spare * extra[i] / total_extra if sum(extra) else floors[i] + spare / n for i in range(n)]
            else:
                widths = [f * width / sum(floors) for f in floors]
            data = [[_p(c, st["cellh"]) for c in tb.columns]] + [
                [_p(v, st["cell"], MAX_CELL) for v in r] + [""] * (n - len(r)) for r in tb.rows
            ]
            t = Table(data, colWidths=widths, repeatRows=1)
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), _HEAD), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, -1), 0.3, _RULE), ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]))
            story.append(t)
            story.append(Spacer(1, 4))
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
