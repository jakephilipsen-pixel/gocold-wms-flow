"""Merged, one-page-per-wave driver-allocation cover sheet PDF (Go Cold theme).

Companion to CartonCloud's own pick sheet: it carries no SKU pick list, only
which orders are in the wave and which driver/run each goes to (+ BENCH flag).
"""
from __future__ import annotations

from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import (
    PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

from output.pdf_picksheet import THEME

# Duck-typed: ``waves`` are web.wave_manifest.ManifestWave objects, but this
# module stays in the output layer and does not import from web (no layering
# cycle) — it only reads .name/.poll/.run_summary/.n_orders/.pallets/.cartons
# /.orders[].ref/.driver/.bench.

_STYLES = getSampleStyleSheet()
_TITLE = ParagraphStyle("mtitle", parent=_STYLES["Title"], fontName=THEME.body_font_bold,
                        fontSize=22, leading=25, textColor=colors.white)
_META = ParagraphStyle("mmeta", parent=_STYLES["Normal"], fontName=THEME.body_font,
                       fontSize=11, leading=14, textColor=THEME.dark)
_NONE = ParagraphStyle("mnone", parent=_STYLES["Normal"], fontName=THEME.body_font,
                       fontSize=14, leading=18, textColor=THEME.mid)


def _wave_flowables(w, date_label: str) -> list:
    header = Table([[Paragraph(f"GO COLD &nbsp; · &nbsp; {w.name}", _TITLE),
                     Paragraph(f"{w.poll[:2]}:{w.poll[2:]} · {date_label}",
                               ParagraphStyle("r", parent=_META, textColor=colors.white,
                                              alignment=2))]],
                    colWidths=[110 * mm, 60 * mm])
    header.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), THEME.dark),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ("LEFTPADDING", (0, 0), (0, 0), 12), ("RIGHTPADDING", (-1, -1), (-1, -1), 12)]))
    meta = Paragraph(
        f"<b>{w.n_orders}</b> orders &nbsp;·&nbsp; <b>{w.pallets:g}</b> pallet "
        f"&nbsp;·&nbsp; <b>{w.cartons}</b> cartons &nbsp;·&nbsp; {w.run_summary}", _META)
    rows = [["Order ref", "Run / Driver", "Bench"]]
    for o in w.orders:
        rows.append([o.ref, o.driver, "BENCH" if o.bench else ""])
    table = Table(rows, colWidths=[55 * mm, 90 * mm, 25 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), THEME.blue),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), THEME.body_font_bold),
        ("FONTNAME", (0, 1), (0, -1), THEME.mono_font),
        ("FONTNAME", (1, 1), (1, -1), THEME.body_font_bold),
        ("TEXTCOLOR", (2, 1), (2, -1), THEME.mid),
        ("FONTSIZE", (0, 0), (-1, -1), 11),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, THEME.light_grey]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#DBE6EF")),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8)]))
    return [header, Spacer(1, 6 * mm), meta, Spacer(1, 5 * mm), table]


def build_manifest_pdf(waves, out_path: Path, *, date_label: str,
                       logo_path: Path | None = None,
                       generated_at: str | None = None) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(out_path), pagesize=A4,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            leftMargin=16 * mm, rightMargin=16 * mm)
    story: list = []
    if not waves:
        story.append(Paragraph("No new waves this poll.", _NONE))
    else:
        for i, w in enumerate(waves):
            if i:
                story.append(PageBreak())
            story.extend(_wave_flowables(w, date_label))
    doc.build(story)
    return out_path
