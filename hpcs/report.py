"""Detailed PDF measurement report.

Layout, colours, page furniture and most chart types follow the LED Evaluator's
lab report (led_eval/pdf_report.py) so both reports look like one family:
landscape A4, navy header, value cards, white panels, TM-30 vector graphic,
bin bar charts, colour samples, spectrum-vs-reference and SSI charts.

Fonts are the PDF standard Helvetica, which only covers WinAnsi characters:
no arrows, primes, Greek letters, approx. or star signs in drawn text.
"""
from __future__ import annotations

import colorsys
import io
import math
import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, Table, TableStyle

from . import colorimetry, evaluator_export
from .colorimetry import cc_quality, duv_quality, gm_correction, mired_quality
from .filters import ct_correction
from .storage import Measurement

PAGE_SIZE = landscape(A4)
PAGE_WIDTH, PAGE_HEIGHT = PAGE_SIZE
MARGIN = 14 * mm
CONTENT_W = PAGE_WIDTH - 2 * MARGIN
NAVY = colors.HexColor("#17324D")
BLUE = colors.HexColor("#2A75A9")
CYAN = colors.HexColor("#4DB7D8")
TEAL = colors.HexColor("#2E9F8F")
ORANGE = colors.HexColor("#E69F35")
MAGENTA = colors.HexColor("#D04C87")
RED = colors.HexColor("#C0392B")
INK = colors.HexColor("#243746")
MUTED = colors.HexColor("#667784")
GRID = colors.HexColor("#D7E0E7")
PALE = colors.HexColor("#EEF4F7")
WHITE = colors.white

# same footer / watermark as the LED Evaluator reports
COPYRIGHT_TEXT = "© Marvin Kuhn | SMotographers.com"
COPYRIGHT_URL = "https://smotographers.com/"
WATERMARK_TEXT = "SMotographers.com"
WATERMARK_ALPHA = 0.02
APP_LABEL = "HPCS-320 STUDIO"

TM30_BIN_COLORS = (
    "#A35C60", "#CC765E", "#CC8145", "#D8AC62", "#AC9959", "#919E5D", "#668B5E", "#61B290",
    "#7BBAA6", "#297A7E", "#55788D", "#708AB2", "#988CAA", "#735877", "#8F6682", "#BA7A8E",
)
TM30_ARROW_COLORS = (
    "#E62828", "#E74B4B", "#FB812E", "#FFB529", "#CBCA46", "#7EB94C", "#41C06D", "#009C7C",
    "#16BCB0", "#00A4BF", "#0085C3", "#3B62AA", "#4568AE", "#6A4E85", "#9D69A1", "#A74F81",
)
# CIE 13.3 test colour samples TCS01-15 (approximate sRGB)
TCS_RGB = [(168, 112, 107), (147, 128, 76), (113, 135, 56), (79, 135, 98), (82, 131, 152), (106, 111, 172),
           (148, 108, 160), (164, 104, 127), (200, 30, 40), (240, 205, 40), (40, 120, 70), (30, 60, 150),
           (240, 200, 170), (80, 100, 40), (210, 160, 120)]
TCS_NAMES = ["Altrosa", "Senfgelb", "Gelbgrün", "Hellgrün", "Türkis", "Himmelblau", "Asterviolett",
             "Fliederviolett", "Rot (ges.)", "Gelb (ges.)", "Grün (ges.)", "Blau (ges.)", "Haut hell",
             "Blattgrün", "Haut asiatisch"]


# ======================================================================================
# public entry point
# ======================================================================================
def build_report(ms: Sequence[Measurement], path: str, details: bool = True, title: str = "") -> int:
    """Write the report for one or more measurements. Returns the number of pages."""
    ms = [m for m in ms if m is not None]
    if not ms:
        raise ValueError("Keine Messung für den Bericht")
    pages: List[Tuple[Callable, tuple, str]] = []
    if len(ms) > 1:
        for chunk in range(0, len(ms), 22):
            pages.append((_series_table_page, (ms, chunk, chunk + 22), "Messreihe - Tabelle"))
        pages.append((_series_chart_page, (ms,), "Messreihe - Diagramme"))
    if details or len(ms) == 1:
        for i, m in enumerate(ms):
            pages += _measurement_pages(m, i + 1 if len(ms) > 1 else None)

    pdf = canvas.Canvas(path, pagesize=PAGE_SIZE)
    head = title or _light(ms[0]) or "Lichtmessung"
    pdf.setTitle(f"Messbericht - {head}")
    pdf.setAuthor(COPYRIGHT_TEXT.replace("© ", ""))
    pdf.setCreator("HPCS-320 Studio")
    pdf.setSubject(f"{COPYRIGHT_TEXT} | {COPYRIGHT_URL}")
    total = len(pages)
    for number, (fn, args, section) in enumerate(pages, start=1):
        fn(pdf, *args)
        _page_footer(pdf, number, total, section)
        pdf.showPage()
    pdf.save()
    return total


def _measurement_pages(m: Measurement, index: Optional[int]):
    tag = f"Messung {index}: " if index else ""
    c = m.metrics
    pages = [(_overview_page, (m, index), f"{tag}Übersicht"),
             (_chroma_page, (m, index), f"{tag}Farbort & Farbkorrektur"),
             (_cri_page, (m, index), f"{tag}CRI R1-R15")]
    if c.tm30_rf is not None:
        pages += [(_tm30_page, (m, index), f"{tag}TM-30"),
                  (_tm30_swatch_page, (m, index), f"{tag}TM-30 Farbmuster"),
                  (_color_detail_page, (m, index), f"{tag}TM-30 Farbproben & SSI")]
    pages.append((_camera_page, (m, index), f"{tag}Kamera & Belichtung"))
    if m.n_avg > 1:
        pages.append((_averaging_page, (m, index), f"{tag}Mittelung & Stabilität"))
    pages.append((_spectrum_table_page, (m, index), f"{tag}Spektraldaten"))
    return pages


# ======================================================================================
# helpers: data
# ======================================================================================
def _light(m: Measurement) -> str:
    return (m.meta.get("light") or "").strip()


def _title(m: Measurement) -> str:
    return _light(m) or m.name or "Lichtmessung"


def _subtitle(m: Measurement, what: str, index: Optional[int]) -> str:
    parts = [what]
    if index:
        parts.append(f"Messung {index}")
    tok = " ".join(evaluator_export.plan_tokens(m.meta))
    if tok:
        parts.append(tok)
    parts.append(m.timestamp.replace("T", " ")[:19])
    if m.series:
        parts.append(f"Serie {m.series}")
    return "  |  ".join(parts)


def _clean(text) -> str:
    """Replace characters Helvetica (WinAnsi) cannot draw."""
    t = str(text)
    for a, b in (("′", "'"), ("→", "->"), ("≈", "~"), ("★", "*"), ("✓", ""),
                 ("Δ", "Delta "), ("σ", "Std."), ("≤", "<="), ("≥", ">="),
                 ("₀", "0"), ("₁", "1"), ("₂", "2"), (" ", " "), ("​", "")):
        t = t.replace(a, b)
    return t


def _num(v, default=None):
    try:
        if v is None or v == "":
            return default
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _fmt(v, decimals=1, suffix="", sign=False):
    n = _num(v)
    if n is None:
        return "-"
    if abs(n) < 0.5 * 10 ** -decimals:
        return f"{0:.{decimals}f}{suffix}"
    return f"{n:+.{decimals}f}{suffix}" if sign else f"{n:.{decimals}f}{suffix}"


def _spec_mw(m: Measurement, lo=380, hi=780) -> List[Tuple[int, float]]:
    """(wavelength, mW/m²/nm) inside lo..hi."""
    return [(int(w), float(v) * 1000.0) for w, v in zip(m.wavelengths, m.spectrum_w) if lo <= w <= hi]


def _dev(m: Measurement, key, fallback=None):
    v = _num(m.device.get(key))
    return v if v is not None else _num(fallback)


def _cct(m):
    return _dev(m, "cct", m.metrics.cct)


def _duv(m):
    return _dev(m, "duv", m.metrics.duv)


def _ra(m):
    return _dev(m, "ra", m.metrics.ra)


def _r(m, i):
    ri = m.ri_device
    return ri[i - 1] if len(ri) >= i else (m.metrics.ri[i - 1] if len(m.metrics.ri) >= i else None)


def _tlci_verdict(q):
    if q is None:
        return "-"
    return ("keine Korrektur nötig" if q >= 85 else "geringe Korrektur nötig" if q >= 75 else
            "Korrektur erforderlich" if q >= 50 else "für Kamera ungeeignet")


def _photo_verdict(m):
    ra, r9 = _ra(m), _r(m, 9)
    if ra is None or r9 is None:
        return "-"
    return ("sehr gut" if ra >= 95 and r9 >= 90 else "gut" if ra >= 90 and r9 >= 50
            else "eingeschränkt" if ra >= 80 else "schlecht")


def _in_poly(x, y, poly):
    inside, j = False, len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def _nearest_ellipse(x, y):
    ell = {k: v for k, v in colorimetry.sdcm_ellipses().items() if k.startswith("ANSI-C78-377")}
    if not ell:
        return None, None
    return min(ell.items(), key=lambda kv: (kv[1]["x"] - x) ** 2 + (kv[1]["y"] - y) ** 2)


# ======================================================================================
# helpers: page furniture (as in the LED Evaluator)
# ======================================================================================
def _page_header(pdf, title, subtitle, accent=CYAN):
    pdf.setFillColor(NAVY)
    pdf.rect(0, PAGE_HEIGHT - 24 * mm, PAGE_WIDTH, 24 * mm, fill=1, stroke=0)
    pdf.setFillColor(accent)
    pdf.rect(0, PAGE_HEIGHT - 24 * mm, 5 * mm, 24 * mm, fill=1, stroke=0)
    pdf.setFillColor(WHITE)
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(MARGIN, PAGE_HEIGHT - 10 * mm, _truncate(_clean(title), CONTENT_W - 45 * mm, 18))
    pdf.setFont("Helvetica", 9)
    pdf.setFillColor(colors.HexColor("#D7E6EF"))
    pdf.drawString(MARGIN, PAGE_HEIGHT - 17 * mm, _truncate(_clean(subtitle), CONTENT_W - 45 * mm, 9, "Helvetica"))
    pdf.setFont("Helvetica-Bold", 8)
    pdf.setFillColor(WHITE)
    pdf.drawRightString(PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 14 * mm, APP_LABEL)


def _page_footer(pdf, page, total, section):
    pdf.setStrokeColor(GRID)
    pdf.setLineWidth(0.5)
    pdf.line(MARGIN, 11 * mm, PAGE_WIDTH - MARGIN, 11 * mm)
    pdf.setFillColor(MUTED)
    pdf.setFont("Helvetica", 7)
    pdf.drawString(MARGIN, 6.5 * mm, _clean(section))
    pdf.drawRightString(PAGE_WIDTH - MARGIN, 6.5 * mm, f"Seite {page} / {total}")
    pdf.drawCentredString(PAGE_WIDTH / 2, 6.5 * mm, COPYRIGHT_TEXT)
    w = stringWidth(COPYRIGHT_TEXT, "Helvetica", 7)
    pdf.linkURL(COPYRIGHT_URL, ((PAGE_WIDTH - w) / 2, 5.5 * mm, (PAGE_WIDTH + w) / 2, 9 * mm),
                relative=0, thickness=0)


def _score_cards(pdf, cards, x=MARGIN, y=161 * mm, width=CONTENT_W, height=16 * mm):
    gap = 3 * mm
    cw = (width - gap * (len(cards) - 1)) / len(cards)
    for i, (label, value, color) in enumerate(cards):
        cx = x + i * (cw + gap)
        pdf.setFillColor(PALE)
        pdf.roundRect(cx, y, cw, height, 3 * mm, fill=1, stroke=0)
        pdf.setFillColor(color)
        pdf.roundRect(cx, y, 3 * mm, height, 1.5 * mm, fill=1, stroke=0)
        pdf.setFillColor(MUTED)
        pdf.setFont("Helvetica-Bold", 6.5)
        pdf.drawString(cx + 6 * mm, y + 11 * mm, _truncate(_clean(label), cw - 7 * mm, 6.5))
        pdf.setFillColor(INK)
        size = 15 if len(cards) <= 7 else 13
        pdf.setFont("Helvetica-Bold", size)
        pdf.drawString(cx + 6 * mm, y + 3.8 * mm, _truncate(_clean(value), cw - 7 * mm, size))


def _panel(pdf, x, y, width, height, title, note=""):
    pdf.setFillColor(WHITE)
    pdf.setStrokeColor(GRID)
    pdf.setLineWidth(0.6)
    pdf.roundRect(x, y, width, height, 2 * mm, fill=1, stroke=1)
    _watermark(pdf, x, y, width, height)
    pdf.setFillColor(INK)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(x + 5 * mm, y + height - 7 * mm, _clean(title))
    if note:
        pdf.setFillColor(MUTED)
        pdf.setFont("Helvetica", 6)
        pdf.drawRightString(x + width - 4 * mm, y + height - 7 * mm, _clean(note))


def _watermark(pdf, x, y, width, height):
    pdf.saveState()
    clip = pdf.beginPath()
    clip.roundRect(x, y, width, height, 2 * mm)
    pdf.clipPath(clip, stroke=0, fill=0)
    pdf.setFillColor(NAVY)
    pdf.setFillAlpha(WATERMARK_ALPHA)
    pdf.setFont("Helvetica-Bold", 13)
    step_x = stringWidth(WATERMARK_TEXT, "Helvetica-Bold", 13) + 18 * mm
    step_y = 22 * mm
    pdf.translate(x + width / 2, y + height / 2)
    pdf.rotate(18)
    reach = math.hypot(width, height) / 2 + step_x
    row, ty = 0, -reach
    while ty <= reach:
        tx = -reach + (row % 2) * step_x / 2
        while tx <= reach:
            pdf.drawString(tx, ty, WATERMARK_TEXT)
            tx += step_x
        ty += step_y
        row += 1
    pdf.restoreState()


def _table(pdf, rows, x, top, width, header=True, font_size=6.8, col_widths=None, first_bold=False,
           align_right_from=None) -> float:
    """Draw a table whose top edge is at `top`; returns its height."""
    if not rows:
        return 0.0
    style = ParagraphStyle("t", fontName="Helvetica", fontSize=font_size, leading=font_size + 1.5,
                           textColor=INK, alignment=TA_LEFT)
    right = ParagraphStyle("tr", parent=style, alignment=2)
    head = ParagraphStyle("th", parent=style, fontName="Helvetica-Bold", textColor=WHITE)
    bold = ParagraphStyle("tb", parent=style, fontName="Helvetica-Bold")
    cells = []
    for r, row in enumerate(rows):
        line = []
        for c, v in enumerate(row):
            empty = "" if header and r == 0 else "-"
            txt = _escape(_clean(v if v not in (None, "") else empty))
            if header and r == 0:
                st = head
            elif first_bold and c == 0:
                st = bold
            elif align_right_from is not None and c >= align_right_from:
                st = right
            else:
                st = style
            line.append(Paragraph(txt, st))
        cells.append(line)
    t = Table(cells, colWidths=col_widths or [width / len(rows[0])] * len(rows[0]))
    cmd = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("GRID", (0, 0), (-1, -1), 0.35, GRID),
           ("LEFTPADDING", (0, 0), (-1, -1), 3.5), ("RIGHTPADDING", (0, 0), (-1, -1), 3.5),
           ("TOPPADDING", (0, 0), (-1, -1), 2.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
           ("BACKGROUND", (0, 0), (-1, -1), WHITE)]
    if header:
        cmd += [("BACKGROUND", (0, 0), (-1, 0), NAVY)]
    if first_bold:
        cmd += [("BACKGROUND", (0, 1 if header else 0), (0, -1), PALE)]
    t.setStyle(TableStyle(cmd))
    _, h = t.wrapOn(pdf, width, PAGE_HEIGHT)
    t.drawOn(pdf, x, top - h)
    return h


def _escape(v: str) -> str:
    return v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _truncate(value, width, size, font="Helvetica-Bold"):
    text = str(value)
    if stringWidth(text, font, size) <= width:
        return text
    while text and stringWidth(text + "...", font, size) > width:
        text = text[:-1]
    return text.rstrip() + "..."


def _note(pdf, x, y, text, size=6):
    pdf.setFillColor(MUTED)
    pdf.setFont("Helvetica", size)
    pdf.drawString(x, y, _clean(text))


def _legend(pdf, items, x, y, width):
    cursor = x
    pdf.setFont("Helvetica", 5.8)
    for label, color, *dash in items:
        label = _clean(label)
        need = 6 * mm + stringWidth(label, "Helvetica", 5.8)
        if cursor + need > x + width:
            break
        pdf.setStrokeColor(color)
        pdf.setLineWidth(1.8)
        pdf.setDash(dash[0] if dash else [])
        pdf.line(cursor, y, cursor + 4 * mm, y)
        pdf.setDash([])
        pdf.setFillColor(MUTED)
        pdf.drawString(cursor + 5 * mm, y - 2, label)
        cursor += need + 4 * mm


def _empty(pdf, x, y, w, h, msg):
    pdf.setFillColor(PALE)
    pdf.rect(x, y, w, h, fill=1, stroke=0)
    pdf.setFillColor(MUTED)
    pdf.setFont("Helvetica", 8)
    pdf.drawCentredString(x + w / 2, y + h / 2, _clean(msg))


def _nice_max(v, ticks=4):
    if v <= 0:
        return 1.0
    raw = v / ticks
    mag = 10 ** math.floor(math.log10(raw))
    step = next(s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw)
    return step * ticks


def _nice_ticks(lo, hi, n=4):
    """Round axis limits and tick values covering lo..hi."""
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(k * mag for k in (1, 2, 2.5, 5, 10) if k * mag >= raw)
    a = math.floor(lo / step) * step
    b = math.ceil(hi / step) * step
    ticks, v = [], a
    while v <= b + step * 1e-6:
        ticks.append(round(v, 10))
        v += step
    dec = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
    return a, b, ticks, dec


def _value_axis(pdf, x, y, w, h, low, high, decimals=0, suffix="", fractions=(0, 0.25, 0.5, 0.75, 1), ticks=None):
    pdf.setLineWidth(0.35)
    pdf.setFont("Helvetica", 5.5)
    values = ticks if ticks is not None else [low + f * (high - low) for f in fractions]
    for v in values:
        py = y + (v - low) / (high - low) * h
        pdf.setStrokeColor(GRID)
        pdf.line(x, py, x + w, py)
        pdf.setFillColor(MUTED)
        pdf.drawRightString(x - 1.5 * mm, py - 1.5, f"{v:.{decimals}f}{suffix}")


def _y_label(pdf, x, y, h, text):
    pdf.saveState()
    pdf.setFillColor(MUTED)
    pdf.setFont("Helvetica", 5.5)
    pdf.translate(x, y + h / 2)
    pdf.rotate(90)
    pdf.drawCentredString(0, 0, _clean(text))
    pdf.restoreState()


def _wl_color(wl):
    r, g, b = colorimetry.wavelength_rgb(wl)
    return colors.Color(r / 255, g / 255, b / 255)


def _rgb(rgb):
    return colors.Color(*(max(0.0, min(1.0, float(v))) for v in rgb[:3]))


def _cct_color(cct):
    v = _num(cct, 5500)
    stops = ((2000, "#D97924"), (2700, "#ED9334"), (3200, "#EFB258"), (4500, "#B8C9CF"), (5500, "#63A8CF"),
             (6500, "#377FBE"), (10000, "#4669B2"), (20000, "#594AA5"))
    if v <= stops[0][0]:
        return colors.HexColor(stops[0][1])
    if v >= stops[-1][0]:
        return colors.HexColor(stops[-1][1])
    for (a, ah), (b, bh) in zip(stops, stops[1:]):
        if a <= v <= b:
            f = (v - a) / (b - a)
            ca, cb = colors.HexColor(ah), colors.HexColor(bh)
            return colors.Color(ca.red + (cb.red - ca.red) * f, ca.green + (cb.green - ca.green) * f,
                                ca.blue + (cb.blue - ca.blue) * f)
    return BLUE


def _line_color(m):
    """Stroke colour for a measurement: its hue for RGB channels, else its CCT colour (darkened for contrast)."""
    ch = m.meta.get("hue")
    if ch is not None and m.meta.get("channel") not in (None, "Weiss", "Weiß", "RGB-Weiß"):
        r, g, b = colorsys.hsv_to_rgb((float(ch) % 360) / 360, 0.78, 0.82)
        return colors.Color(r, g, b)
    c = _cct_color(_cct(m))
    return colors.Color(c.red * 0.72, c.green * 0.72, c.blue * 0.72)


def _blend_white(color, strength):
    return colors.Color(1 - (1 - color.red) * strength, 1 - (1 - color.green) * strength,
                        1 - (1 - color.blue) * strength)


def _series_color(i):
    return (BLUE, ORANGE, TEAL, MAGENTA, CYAN, colors.HexColor("#7A67B8"), RED, NAVY,
            colors.HexColor("#8C6D31"), colors.HexColor("#3F8F3F"))[i % 10]


def _arrow_head(pdf, sx, sy, ex, ey, size):
    length = math.hypot(ex - sx, ey - sy)
    if length < size * 0.6:
        pdf.circle(ex, ey, 1.1, fill=1, stroke=0)
        return
    ux, uy = (ex - sx) / length, (ey - sy) / length
    p = pdf.beginPath()
    p.moveTo(ex, ey)
    p.lineTo(ex - size * ux + size * 0.45 * uy, ey - size * uy - size * 0.45 * ux)
    p.lineTo(ex - size * ux - size * 0.45 * uy, ey - size * uy + size * 0.45 * ux)
    p.close()
    pdf.drawPath(p, stroke=0, fill=1)


def _polyline(pdf, pts, color, width=1.2, dash=None):
    pts = [p for p in pts if p is not None]
    if len(pts) < 2:
        return
    path = pdf.beginPath()
    path.moveTo(*pts[0])
    for p in pts[1:]:
        path.lineTo(*p)
    pdf.setStrokeColor(color)
    pdf.setLineWidth(width)
    pdf.setDash(dash or [])
    pdf.drawPath(path, stroke=1, fill=0)
    pdf.setDash([])


# ======================================================================================
# charts
# ======================================================================================
def _spectrum_chart(pdf, curves, x, y, w, h, mode="abs", lo=380, hi=780, fill_first=True, unit="mW/m²/nm"):
    """curves: [(label, [(wl, value)], color, dash)]; the first curve gets the rainbow fill.
    mode 'abs': absolute values; 'each': every curve scaled to its own maximum;
    'common': all curves scaled by the common maximum (keeps e.g. equal-area normalisation)."""
    curves = [(lab, [(wl, v) for wl, v in pts if lo <= wl <= hi], col, dash) for lab, pts, col, dash in curves]
    curves = [c for c in curves if c[1]]
    if not curves:
        _empty(pdf, x, y, w, h, "Keine Spektraldaten")
        return
    absolute = mode == "abs"
    if mode == "each":
        curves = [(lab, [(wl, v / (max(vv for _, vv in pts) or 1)) for wl, v in pts], col, dash)
                  for lab, pts, col, dash in curves]
    elif mode == "common":
        peak = max(v for _, pts, _, _ in curves for _, v in pts) or 1
        curves = [(lab, [(wl, v / peak) for wl, v in pts], col, dash) for lab, pts, col, dash in curves]
    top = _nice_max(max(v for _, pts, _, _ in curves for _, v in pts)) if absolute else 1.0
    X = lambda wl: x + (wl - lo) / (hi - lo) * w
    Y = lambda v: y + max(0.0, min(v, top)) / top * h
    if fill_first:
        pts = curves[0][1]
        area = pdf.beginPath()
        area.moveTo(X(pts[0][0]), y)
        for wl, v in pts:
            area.lineTo(X(wl), Y(v))
        area.lineTo(X(pts[-1][0]), y)
        area.close()
        pdf.saveState()
        pdf.clipPath(area, stroke=0, fill=0)
        pdf.setFillAlpha(0.55)
        sw = w / (hi - lo) + 0.4
        for wl in range(lo, hi + 1):
            pdf.setFillColor(_wl_color(wl))
            pdf.rect(X(wl), y, sw, h, fill=1, stroke=0)
        pdf.restoreState()
    dec = 0 if top >= 10 else 1 if top >= 1 else 2 if top >= 0.1 else 3
    _value_axis(pdf, x, y, w, h, 0, top, dec if absolute else 2)
    pdf.setFont("Helvetica", 5.5)
    step = 50 if hi - lo > 300 else 25
    for wl in range(lo - lo % step + step, hi + 1, step):
        pdf.setStrokeColor(GRID)
        pdf.line(X(wl), y, X(wl), y + h)
        pdf.setFillColor(MUTED)
        pdf.drawCentredString(X(wl), y - 3 * mm, str(wl))
    pdf.drawCentredString(x + w / 2, y - 6 * mm, "Wellenlänge (nm)")
    _y_label(pdf, x - 11 * mm, y, h, unit if absolute else "relativ")
    for lab, pts, col, dash in curves:
        _polyline(pdf, [(X(wl), Y(v)) for wl, v in pts], col, 1.3, dash)
    if len(curves) > 1 or curves[0][0]:
        _legend(pdf, [(lab, col, dash or []) for lab, _, col, dash in curves], x, y + h + 2.5 * mm, w)


def _bars_h(pdf, items, x, y, w, h, decimals=1, suffix="", maximum=None):
    """Horizontal bars: items [(label, value, color)]."""
    items = [(a, b, c) for a, b, c in items if b is not None]
    if not items:
        _empty(pdf, x, y, w, h, "Keine Werte")
        return
    top = maximum or max(v for _, v, _ in items) or 1
    gap = h / len(items)
    bh = gap * 0.58
    for i, (label, v, col) in enumerate(items):
        by = y + h - (i + 0.79) * gap
        pdf.setFillColor(PALE)
        pdf.roundRect(x, by, w, bh, 1.5, fill=1, stroke=0)
        pdf.setFillColor(col)
        pdf.roundRect(x, by, max(1.0, w * min(v, top) / top), bh, 1.5, fill=1, stroke=0)
        pdf.setFillColor(INK)
        pdf.setFont("Helvetica-Bold", 6.5)
        pdf.drawRightString(x - 2 * mm, by + bh / 2 - 2.2, _clean(label))
        pdf.drawString(min(x + w - 14 * mm, x + w * min(v, top) / top + 2), by + bh / 2 - 2.2,
                       f"{v:.{decimals}f}{suffix}")


def _bin_bar_chart(pdf, values, x, y, w, h, low, high, decimals, suffix, colors_=TM30_BIN_COLORS, labels=None):
    _value_axis(pdf, x, y, w, h, low, high, decimals, suffix)
    zero_y = y + (0 - low) / (high - low) * h if low < 0 else y
    gap = w / len(values)
    for i, v in enumerate(values):
        bx = x + i * gap + gap * 0.14
        top = y + (max(low, min(high, v)) - low) / (high - low) * h
        col = colors_[i % len(colors_)]
        pdf.setFillColor(colors.HexColor(col) if isinstance(col, str) else col)
        pdf.rect(bx, min(zero_y, top), gap * 0.72, abs(top - zero_y), fill=1, stroke=0)
        pdf.setFillColor(INK)
        pdf.setFont("Helvetica", 5.2)
        ly = top + 1.2 * mm if v >= 0 or low >= 0 else top - 2.8 * mm
        lab = f"{v:.{decimals}f}"
        pdf.drawCentredString(bx + gap * 0.36, ly, "0" if float(lab) == 0 else lab)
        pdf.setFillColor(MUTED)
        pdf.drawCentredString(bx + gap * 0.36, y - 3.2 * mm, labels[i] if labels else str(i + 1))
    if low < 0:
        pdf.setStrokeColor(INK)
        pdf.setLineWidth(0.6)
        pdf.line(x, zero_y, x + w, zero_y)


def _line_chart(pdf, series, x, y, w, h, x_label, y_label, decimals=0, zero=False):
    """series: [(label, [(x, y)], color)]"""
    series = [(a, [(p, q) for p, q in pts if p is not None and q is not None], c) for a, pts, c in series]
    series = [s for s in series if s[1]]
    if not series:
        _empty(pdf, x, y, w, h, "Keine Daten")
        return
    xs = [p for _, pts, _ in series for p, _ in pts]
    ys = [q for _, pts, _ in series for _, q in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = (0 if zero else min(ys)), max(ys)
    if x1 == x0:
        x0, x1 = x0 - 1, x1 + 1
    if y1 == y0:
        pad = abs(y1) * 0.01 or 1
        y0, y1 = y0 - pad, y1 + pad
    y0, y1, ticks, dec = _nice_ticks(y0, y1)
    _value_axis(pdf, x, y, w, h, y0, y1, max(decimals if decimals < 3 else 0, dec), ticks=ticks)
    pdf.setFont("Helvetica", 5.5)
    pdf.setFillColor(MUTED)
    if all(float(p).is_integer() for p in xs) and x1 - x0 <= 30:
        step = 1 if x1 - x0 <= 15 else 2
        for v in range(int(x0), int(x1) + 1, step):
            pdf.drawCentredString(x + (v - x0) / (x1 - x0) * w, y - 3 * mm, str(v))
    else:
        for f in (0, 0.5, 1):
            v = x0 + f * (x1 - x0)
            pdf.drawCentredString(x + f * w, y - 3 * mm, f"{v:.0f}")
    pdf.drawCentredString(x + w / 2, y - 6 * mm, _clean(x_label))
    _y_label(pdf, x - 12 * mm, y, h, y_label)
    for label, pts, col in series:
        sc = [(x + (p - x0) / (x1 - x0) * w, y + (q - y0) / (y1 - y0) * h) for p, q in sorted(pts)]
        _polyline(pdf, sc, col, 1.4)
        pdf.setFillColor(col)
        for px, py in sc:
            pdf.circle(px, py, 1.4, fill=1, stroke=0)
    if len(series) > 1 or series[0][0]:
        _legend(pdf, [(a, c) for a, _, c in series], x, y + h + 2.5 * mm, w)


def _cri_radar(pdf, values, cx, cy, radius, color, values2=None, color2=None):
    for level in (25, 50, 75, 100):
        pdf.setStrokeColor(GRID)
        pdf.setLineWidth(0.35)
        pdf.circle(cx, cy, radius * level / 100, fill=0, stroke=1)
    n = 15
    for i in range(n):
        a = math.pi / 2 - 2 * math.pi * i / n
        pdf.setStrokeColor(GRID)
        pdf.line(cx, cy, cx + radius * math.cos(a), cy + radius * math.sin(a))
        pdf.setFillColor(MUTED)
        pdf.setFont("Helvetica", 5.5)
        pdf.drawCentredString(cx + (radius + 4 * mm) * math.cos(a), cy + (radius + 4 * mm) * math.sin(a) - 2,
                              f"R{i + 1}")
    for vals, col, dash in ((values2, color2, [2, 1.5]), (values, color, [])):
        if not vals:
            continue
        pts = []
        for i, v in enumerate(vals[:n]):
            a = math.pi / 2 - 2 * math.pi * i / n
            r = radius * max(0, min(100, v or 0)) / 100
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
        _polyline(pdf, pts + pts[:1], col, 1.5, dash)


# -- chromaticity ----------------------------------------------------------------------
_DIAGRAM_CACHE: Dict[tuple, ImageReader] = {}


def _diagram_image(x0, x1, y0, y1, n=320) -> ImageReader:
    key = (round(x0, 4), round(x1, 4), round(y0, 4), round(y1, 4), n)
    if key not in _DIAGRAM_CACHE:
        from PIL import Image
        from .views import _diagram_image as make
        arr = make(x0, x1, y0, y1, n=n)                 # [x, y, rgba]
        arr = np.flipud(np.transpose(arr, (1, 0, 2)))   # rows = y from top
        bg = np.full(arr.shape[:2] + (3,), 255, dtype=np.float32)
        a = arr[..., 3:4].astype(np.float32) / 255
        rgb = (arr[..., :3] * a + bg * (1 - a)).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(rgb, "RGB").save(buf, "PNG")
        buf.seek(0)
        _DIAGRAM_CACHE[key] = ImageReader(buf)
    return _DIAGRAM_CACHE[key]


def _xy_of_wavelength(wl):
    i = int(np.argmin(np.abs(colorimetry._WL_FULL - wl)))
    X = colorimetry._XYZ_BAR[i]
    return X[0] / X.sum(), X[1] / X.sum()


def _cie_chart(pdf, x, y, w, h, points, rx=(0.0, 0.8), ry=(0.0, 0.9), detail=False, label_points=False):
    """points: [(x, y, color, label)]. detail=True: zoomed view with ANSI bins, Duv lines, MacAdam ellipses."""
    sx = w / (rx[1] - rx[0])
    sy = h / (ry[1] - ry[0])
    X = lambda v: x + (v - rx[0]) * sx
    Y = lambda v: y + (v - ry[0]) * sy
    pdf.saveState()
    clip = pdf.beginPath()
    clip.rect(x, y, w, h)
    pdf.clipPath(clip, stroke=0, fill=0)
    pdf.drawImage(_diagram_image(rx[0], rx[1], ry[0], ry[1], 360 if not detail else 260), x, y, w, h)
    if detail:
        pdf.setFillColor(WHITE)
        pdf.setFillAlpha(0.55)
        pdf.rect(x, y, w, h, fill=1, stroke=0)
        pdf.setFillAlpha(1)
    # grid
    step = 0.1 if not detail else (0.01 if rx[1] - rx[0] > 0.04 else 0.005)
    pdf.setLineWidth(0.3)
    pdf.setStrokeColor(colors.Color(0.6, 0.65, 0.7, alpha=0.6))
    v = math.ceil(rx[0] / step) * step
    while v <= rx[1] + 1e-9:
        pdf.line(X(v), y, X(v), y + h)
        v += step
    v = math.ceil(ry[0] / step) * step
    while v <= ry[1] + 1e-9:
        pdf.line(x, Y(v), x + w, Y(v))
        v += step
    # spectral locus
    loc = colorimetry.spectral_locus_xy()
    pts = [(X(a), Y(b)) for a, b in loc] + [(X(loc[0][0]), Y(loc[0][1]))]
    _polyline(pdf, pts, INK, 0.8)
    # Planck locus + isotherms
    ts = np.geomspace(1000 if not detail else 1700, 25000, 220)
    _polyline(pdf, [(X(p[0]), Y(p[1])) for p in (colorimetry._planck_xy(t) for t in ts)], INK, 1.0)
    if detail:
        for duv, dash in ((0.003, [1, 1.5]), (-0.003, [1, 1.5]), (0.006, [3, 2]), (-0.006, [3, 2])):
            _polyline(pdf, [(X(p[0]), Y(p[1])) for p in (colorimetry.isotherm_xy(t, duv) for t in ts)],
                      MUTED, 0.6, dash)
        for name, q in colorimetry.ansi_quadrangles().items():
            poly = list(q[1:]) + [q[1]]
            _polyline(pdf, [(X(a), Y(b)) for a, b in poly], BLUE, 0.9)
            if rx[0] < q[0][0] < rx[1] and ry[0] < q[1:, 1].max() < ry[1]:
                pdf.setFillColor(BLUE)
                pdf.setFont("Helvetica-Bold", 5.5)
                pdf.drawCentredString(X(q[0][0]), Y(q[1:, 1].max()) + 1.2 * mm, f"ANSI {name}")
    temps = (2700, 3000, 3200, 3500, 4000, 4500, 5000, 5600, 6500, 8000, 10000) if detail else \
            (2000, 2700, 4000, 6500, 10000)
    for t in temps:
        span = 0.02 if detail else 0.03
        a, b = colorimetry.isotherm_xy(t, -span), colorimetry.isotherm_xy(t, span)
        _polyline(pdf, [(X(a[0]), Y(a[1])), (X(b[0]), Y(b[1]))], MUTED, 0.5)
        if detail:
            lx, ly = colorimetry.isotherm_xy(t, -span - 0.0015)
            if rx[0] < lx < rx[1] and ry[0] < ly < ry[1]:
                pdf.setFillColor(MUTED)
                pdf.setFont("Helvetica", 5)
                pdf.drawCentredString(X(lx), Y(ly) - 2.2 * mm, f"{t} K")
    # MacAdam ellipses around the nearest ANSI centre of the main point
    if detail and points:
        name, e = _nearest_ellipse(points[-1][0], points[-1][1])
        if e:
            for steps, dash in ((1, []), (3, [3, 1.5]), (5, [1, 1.5])):
                ex, ey = colorimetry.ellipse_points(e["x"], e["y"], e["g11"], e["g12"], e["g22"], steps)
                _polyline(pdf, [(X(a), Y(b)) for a, b in zip(ex, ey)], RED, 0.9, dash)
    pdf.restoreState()
    # frame + axes labels
    pdf.setStrokeColor(GRID)
    pdf.setLineWidth(0.6)
    pdf.rect(x, y, w, h, fill=0, stroke=1)
    pdf.setFont("Helvetica", 5.5)
    pdf.setFillColor(MUTED)
    dec = 1 if not detail else 3
    tick = 0.1 if not detail else (0.01 if rx[1] - rx[0] > 0.04 else 0.005)
    v = math.ceil(rx[0] / tick) * tick
    while v <= rx[1] + 1e-9:
        pdf.drawCentredString(X(v), y - 3 * mm, f"{v:.{dec if detail else 1}f}")
        v += tick * (2 if detail else 1)
    v = math.ceil(ry[0] / tick) * tick
    while v <= ry[1] + 1e-9:
        pdf.drawRightString(x - 1.5 * mm, Y(v) - 1.5, f"{v:.{dec if detail else 1}f}")
        v += tick * (2 if detail else 1)
    pdf.drawCentredString(x + w / 2, y - 6 * mm, "x")
    _y_label(pdf, x - 11 * mm, y, h, "y")
    if not detail:
        pdf.setFont("Helvetica", 5.5)
        pdf.setFillColor(INK)
        for wl in (460, 480, 490, 500, 510, 520, 540, 560, 580, 600, 620, 700):
            a, b = _xy_of_wavelength(wl)
            dx, dy = a - 0.33, b - 0.33
            n = math.hypot(dx, dy) or 1
            pdf.drawCentredString(X(a) + dx / n * 3.5 * mm, Y(b) + dy / n * 3.5 * mm - 2, str(wl))

    # points
    for i, (px, py, col, lab) in enumerate(points):
        if not (rx[0] <= px <= rx[1] and ry[0] <= py <= ry[1]):
            continue
        pdf.setFillColor(col)
        pdf.setStrokeColor(WHITE)
        pdf.setLineWidth(1)
        pdf.circle(X(px), Y(py), 2.2 if i == len(points) - 1 else 1.8, fill=1, stroke=1)
        if lab and (label_points or i == len(points) - 1):
            pdf.setFillColor(INK)
            pdf.setFont("Helvetica-Bold", 6)
            pdf.drawString(X(px) + 2.5 * mm, Y(py) + 1, _clean(lab))


# ======================================================================================
# pages: one measurement
# ======================================================================================
def _main_cards(m: Measurement):
    c = m.metrics
    return [("BELEUCHTUNG", _fmt(_dev(m, "lux", c.lux), 0, " lx"), CYAN),
            ("CCT", _fmt(_cct(m), 0, " K"), _cct_color(_cct(m))),
            ("DUV", _fmt(_duv(m), 4, sign=True), MAGENTA),
            ("CRI RA", _fmt(_ra(m), 1), TEAL),
            ("R9", _fmt(_r(m, 9), 0), RED),
            ("TM-30 RF", _fmt(c.tm30_rf, 0), TEAL),
            ("TM-30 RG", _fmt(c.tm30_rg, 0), BLUE),
            (f"SSI [{c.ssi_ref_label}]" if c.ssi_ref_label else "SSI", _fmt(c.ssi, 0), ORANGE),
            ("TLCI", _fmt(c.tlci, 0), NAVY)]


def _overview_page(pdf, m: Measurement, index):
    c, d = m.metrics, m.device
    _page_header(pdf, _title(m), _subtitle(m, "Messbericht", index))
    _score_cards(pdf, _main_cards(m))

    # spectrum
    lw = 176 * mm
    _panel(pdf, MARGIN, 76 * mm, lw, 79 * mm, "Spektrale Bestrahlungsstärke",
           f"Peak {_fmt(_dev(m, 'peak_wl', c.peak_wl), 0, ' nm')} | Schwerpunkt {_fmt(c.centroid_wl, 0, ' nm')}")
    _spectrum_chart(pdf, [("", _spec_mw(m), INK, None)], MARGIN + 16 * mm, 89 * mm, lw - 22 * mm, 52 * mm)

    # bands + spectral values
    _panel(pdf, MARGIN, 16 * mm, 86 * mm, 55 * mm, "Spektralanteile (Energie 360-830 nm)")
    band_cols = {"UV <400": colors.HexColor("#7B3FB5"), "Blau 400-500": colors.HexColor("#2E62D9"),
                 "Grün 500-600": colors.HexColor("#3FAE4F"), "Rot 600-700": colors.HexColor("#D9412E"),
                 "IR >700": colors.HexColor("#7A2121")}
    items = []
    for k, v in c.bands.items():
        kk = _clean(k)
        items.append((kk, v, band_cols.get(kk, MUTED)))
    _bars_h(pdf, items, MARGIN + 25 * mm, 21 * mm, 55 * mm, 40 * mm, 1, " %", maximum=100)

    rows = [["Spektrale Kennwerte", "Wert"],
            ["Peak-Wellenlänge", _fmt(_dev(m, "peak_wl", c.peak_wl), 1, " nm")],
            ["Schwerpunkt-Wellenlänge", _fmt(_dev(m, "centroid_wl", c.centroid_wl), 1, " nm")],
            ["Dominante Wellenlänge", _fmt(_dev(m, "dominant_wl", c.dominant_wl), 1, " nm")],
            ["Farbreinheit", _fmt(_dev(m, "purity", c.purity), 1, " %")],
            ["Halbwertsbreite", _fmt(_dev(m, "half_width", c.fwhm), 1, " nm")],
            ["S/P-Verhältnis", _fmt(d.get("sp_ratio"), 2)],
            ["R / G / B-Anteil (Gerät)", f"{_fmt(d.get('r_ratio'), 1)} / {_fmt(d.get('g_ratio'), 1)} / "
                                         f"{_fmt(d.get('b_ratio'), 1)} %"],
            ["PPFD 400-700 nm", _fmt(c.ppfd, 2, " µmol/m²/s")],
            ["Fernrot 700-780 nm", _fmt(c.pfd_fr, 2, " µmol/m²/s")]]
    _panel(pdf, MARGIN + 90 * mm, 16 * mm, 86 * mm, 55 * mm, "Spektrale Kennwerte")
    _table(pdf, rows[1:], MARGIN + 93 * mm, 60.5 * mm, 80 * mm, header=False, font_size=6.2,
           col_widths=[40 * mm, 40 * mm], first_bold=True, align_right_from=1)

    # right column: measurement data + assessment
    rx = MARGIN + 180 * mm
    rw = CONTENT_W - 180 * mm
    meta = m.meta
    stable = meta.get("stable") or {}
    mittel = f"Mittel aus {m.n_avg} Messungen" if m.n_avg > 1 else "Einzelmessung"
    if stable:
        mittel += (" (Auto-Stabil, manuell)" if stable.get("forced") else
                   f" (Auto-Stabil: {stable.get('means', '?')} Mittelwerte stimmen überein)")
    tokens = " ".join(evaluator_export.plan_tokens(meta))
    rows = [["Messung", ""],
            ["Licht", _light(m) or "-"],
            ["Serie", m.series or "-"],
            ["Messplan", tokens or "-"],
            ["Kanal / Hue", f"{meta.get('channel') or '-'}" + (f" / {meta['hue']}°" if meta.get("hue") is not None else "")],
            ["Reflektor", meta.get("reflector") or "-"],
            ["Aufnahme", m.timestamp.replace("T", " ")[:19]],
            ["Gerät / Firmware", f"{d.get('model', '-')} / {d.get('version', '-')}"],
            ["Integrationszeit", _fmt(d.get("integration_ms"), 1, " ms")],
            ["Mittelung", mittel],
            ["Markiert", "ja" if meta.get("manual") else "nein"]]
    if m.note:
        rows.append(["Notiz", m.note[:160]])
    h = _table(pdf, rows, rx, 155 * mm, rw, font_size=6.4, col_widths=[24 * mm, rw - 24 * mm])

    cct, duv = _cct(m), _duv(m)
    rows = [["Bewertung (Maßstab LED Evaluator)", "Wert", "Einstufung"]]
    if duv is not None:
        rows.append(["Duv (Neutralität)", _fmt(duv, 4, sign=True), duv_quality(abs(duv))])
        g = gm_correction(duv)
        rows.append(["Grün/Magenta als CC", g["label"], cc_quality(g["cc_abs"])])
    if cct and meta.get("cct_set"):
        dm = 1e6 / cct - 1e6 / meta["cct_set"]
        rows.append([f"CCT gegen Soll {meta['cct_set']} K", f"{dm:+.1f} mired", mired_quality(abs(dm))])
    if c.tlci is not None:
        rows.append(["TLCI-2012 (EBU)", _fmt(c.tlci, 0), _tlci_verdict(c.tlci)])
    rows.append(["Foto/Film (Ra, R9)", f"{_fmt(_ra(m), 0)} / {_fmt(_r(m, 9), 0)}", _photo_verdict(m)])
    top = 155 * mm - h - 4 * mm
    h2 = _table(pdf, rows, rx, top, rw, font_size=6.4, col_widths=[rw * 0.46, rw * 0.24, rw * 0.30])

    rows = [["Filter-Empfehlung", ""]]
    if duv is not None:
        g = gm_correction(duv)
        rows.append(["Grün / Magenta", g["short"] or "kein G/M-Filter nötig"])
    if cct:
        for target in (3200, 5600):
            ct = ct_correction(cct, target)
            rows.append([f"auf {target} K", f"{ct['short']}  ({ct['shift']:+.0f} mired)"])
    top -= h2 + 4 * mm
    if top - 25 * mm > 16 * mm:
        _table(pdf, rows, rx, top, rw, font_size=6.4, col_widths=[24 * mm, rw - 24 * mm])


def _chroma_page(pdf, m: Measurement, index):
    c, d = m.metrics, m.device
    _page_header(pdf, _title(m), _subtitle(m, "Farbort, ANSI C78.377, MacAdam & Farbkorrektur", index))
    x, y = _num(d.get("x"), c.x), _num(d.get("y"), c.y)
    _panel(pdf, MARGIN, 16 * mm, 96 * mm, 164 * mm, "CIE 1931 Normfarbtafel")
    _cie_chart(pdf, MARGIN + 13 * mm, 52 * mm, 78 * mm, 78 * mm * 0.9 / 0.8, [(x, y, INK, f"{_fmt(_cct(m), 0)} K")])
    _note(pdf, MARGIN + 5 * mm, 22 * mm, "Schwarz: Planckscher Kurvenzug mit Isothermen 2000 / 2700 / 4000 / 6500 / 10000 K.", 5.6)

    # detail
    dx = 100 * mm
    dw, dh = 103 * mm, 136 * mm
    _panel(pdf, MARGIN + dx, 16 * mm, dw + 14 * mm, 164 * mm, "Farbort-Detail",
           "ANSI-Felder blau | MacAdam 1/3/5 Stufen rot | Duv ±0,003 / ±0,006")
    span_x = 0.06
    span_y = span_x * dh / dw
    _cie_chart(pdf, MARGIN + dx + 11 * mm, 30 * mm, dw, dh, [(x, y, INK, f"{_fmt(_cct(m), 0)} K")],
               rx=(x - span_x / 2, x + span_x / 2), ry=(y - span_y / 2, y + span_y / 2), detail=True)

    # values
    rx = MARGIN + dx + dw + 18 * mm
    rw = PAGE_WIDTH - MARGIN - rx
    name, e = _nearest_ellipse(x, y)
    quads = colorimetry.ansi_quadrangles()
    inside = [n for n, q in quads.items() if _in_poly(x, y, q[1:])]
    rows = [["Farbort", "Wert"],
            ["x / y", f"{x:.4f} / {y:.4f}"],
            ["u' / v'", f"{_num(d.get('u_prime'), c.u_prime):.4f} / {_num(d.get('v_prime'), c.v_prime):.4f}"],
            ["CCT Gerät", _fmt(d.get("cct"), 0, " K")],
            ["CCT berechnet", _fmt(c.cct, 0, " K")],
            ["Duv Gerät", _fmt(d.get("duv"), 4, sign=True)],
            ["Duv berechnet", _fmt(c.duv, 4, sign=True)],
            ["SDCM (Gerät)", _fmt(d.get("sdcm"), 1)],
            ["ANSI-Feld", inside[0] if inside else "außerhalb"],
            ["MacAdam-Zentrum", (name or "-").split("/")[-1]],
            ["Abstand", f"{colorimetry.sdcm_steps(x, y, e):.1f} SDCM" if e else "-"],
            ["Dominante WL", _fmt(_dev(m, "dominant_wl", c.dominant_wl), 1, " nm")],
            ["Farbreinheit", _fmt(_dev(m, "purity", c.purity), 1, " %")]]
    h = _table(pdf, rows, rx, 180 * mm, rw, font_size=6.3, col_widths=[rw * 0.48, rw * 0.52])

    cct, duv = _cct(m), _duv(m)
    rows = [["Farbkorrektur", "Filter"]]
    targets = [3200, 4300, 5600, 6500]
    if m.meta.get("cct_set") and m.meta["cct_set"] not in targets:
        targets.insert(0, m.meta["cct_set"])
    if cct:
        for t in targets:
            ct = ct_correction(cct, t)
            rows.append([f"auf {t} K ({ct['shift']:+.0f} mired)",
                         (ct["short"] if ct["gels"] else "keiner") + (f" | Rest {ct['rest']:+.0f}" if ct["gels"] else "")])
    if duv is not None:
        g = gm_correction(duv)
        rows.append([f"G/M: Duv {duv:+.4f} = {g['label']}",
                     (g["short"] or "kein Filter") + (f" | Rest CC{abs(g['residual_cc']):.1f}" if g["gels"] else "")])
    h2 = _table(pdf, rows, rx, 180 * mm - h - 4 * mm, rw, font_size=6.0, col_widths=[rw * 0.5, rw * 0.5])
    yy = 180 * mm - h - h2 - 8 * mm
    for line in ("CC wie LED Evaluator: |Duv| 0,004 = CC035 = 1/8", "Plus/Minus Green. Positives Duv = Grünstich",
                 "-> Minus Green; negatives -> Plus Green.", "Fotografische Näherung.",
                 "CTO/CTB: LEE, nächster Mired-Wert."):
        if yy > 18 * mm:
            _note(pdf, rx, yy, line, 5.6)
            yy -= 3 * mm


def _cri_page(pdf, m: Measurement, index):
    c = m.metrics
    _page_header(pdf, _title(m), _subtitle(m, "Farbwiedergabe CIE 13.3 | R1-R15", index))
    dev = [float(v) for v in m.ri_device[:15]]
    calc = [float(v) for v in c.ri[:15]]
    ri = dev or calc
    special = lambda i: ri[i - 1] if len(ri) >= i else None
    cards = [("RA GERÄT", _fmt(_num(m.device.get("ra")), 1), TEAL),
             ("RA BERECHNET", _fmt(c.ra, 1), BLUE),
             ("R9 ROT", _fmt(special(9), 0), RED),
             ("R12 BLAU", _fmt(special(12), 0), colors.HexColor("#1E3C96")),
             ("R13 HAUT", _fmt(special(13), 0), colors.HexColor("#E0B090")),
             ("R15 HAUT", _fmt(special(15), 0), colors.HexColor("#C89060")),
             ("RE (R1-R15)", _fmt(sum(ri) / len(ri) if ri else None, 1), NAVY),
             ("MINIMUM", f"{min(ri):.0f} (R{ri.index(min(ri)) + 1})" if ri else "-", ORANGE)]
    _score_cards(pdf, cards)

    lw = 176 * mm
    _panel(pdf, MARGIN, 16 * mm, lw, 139 * mm, "R1-R15 je Testfarbe",
           "Balken: Gerät | Strich: eigene Berechnung aus dem Spektrum (R1-R14)")
    x0, y0, w, h = MARGIN + 14 * mm, 40 * mm, lw - 20 * mm, 96 * mm
    lowest = min(ri + calc) if (ri or calc) else 0
    low = 0.0 if lowest >= 0 else math.floor(lowest / 20) * 20
    _value_axis(pdf, x0, y0, w, h, low, 100, 0, "", ticks=list(range(int(low), 101, 20)))
    zero = y0 + (0 - low) / (100 - low) * h
    gap = w / 15
    for i in range(15):
        bx = x0 + i * gap + gap * 0.15
        if i < len(dev):
            v = dev[i]
            top = y0 + (max(low, min(100, v)) - low) / (100 - low) * h
            pdf.setFillColorRGB(*(t / 255 for t in TCS_RGB[i]))
            pdf.rect(bx, min(zero, top), gap * 0.7, abs(top - zero), fill=1, stroke=0)
            pdf.setFillColor(INK)
            pdf.setFont("Helvetica-Bold", 6.5)
            pdf.drawCentredString(bx + gap * 0.35, max(top, zero) + 1.5 * mm, f"{v:.0f}")
        if i < len(calc):
            v = calc[i]
            ty = y0 + (max(low, min(100, v)) - low) / (100 - low) * h
            pdf.setStrokeColor(INK)
            pdf.setLineWidth(1.4)
            pdf.line(bx - 1, ty, bx + gap * 0.7 + 1, ty)
        pdf.setFillColorRGB(*(t / 255 for t in TCS_RGB[i]))
        pdf.rect(bx, y0 - 9 * mm, gap * 0.7, 4 * mm, fill=1, stroke=0)
        pdf.setFillColor(INK)
        pdf.setFont("Helvetica-Bold", 6.5)
        pdf.drawCentredString(bx + gap * 0.35, y0 - 3.5 * mm, f"R{i + 1}")
        pdf.setFillColor(MUTED)
        pdf.setFont("Helvetica", 5.2)
        pdf.drawCentredString(bx + gap * 0.35, y0 - 12.5 * mm, TCS_NAMES[i])
    if low < 0:
        pdf.setStrokeColor(INK)
        pdf.setLineWidth(0.6)
        pdf.line(x0, zero, x0 + w, zero)
    _note(pdf, MARGIN + 5 * mm, 19 * mm, "Ra = Mittel R1-R8. R9 (gesättigtes Rot) ist für Hauttöne und Film besonders wichtig; "
          "R13/R15 = Hauttöne. Farben der Testfelder angenähert (sRGB).")

    rx = MARGIN + lw + 4 * mm
    rw = PAGE_WIDTH - MARGIN - rx
    _panel(pdf, rx, 93 * mm, rw, 62 * mm, "CRI-Radar")
    _cri_radar(pdf, dev or calc, rx + rw / 2, 120 * mm, 21 * mm, _line_color(m), calc if dev else None, INK)
    _legend(pdf, [("Gerät", _line_color(m)), ("berechnet", INK, [2, 1.5])], rx + 5 * mm, 96 * mm, rw - 8 * mm)
    rows = [["Ri", "Gerät", "berechnet", "Diff."]]
    for i in range(15):
        a = dev[i] if i < len(dev) else None
        b = calc[i] if i < len(calc) else None
        rows.append([f"R{i + 1}", _fmt(a, 1), _fmt(b, 1), _fmt(a - b, 1, sign=True) if a is not None and b is not None else "-"])
    rows.append(["Ra", _fmt(_num(m.device.get("ra")), 1), _fmt(c.ra, 1),
                 _fmt(_num(m.device.get("ra")) - c.ra, 1, sign=True) if _num(m.device.get("ra")) is not None and c.ra is not None else "-"])
    _table(pdf, rows, rx, 89 * mm, rw, font_size=5.6, align_right_from=1)


def _tm30_cards(m):
    c = m.metrics
    return [("TM-30 RF", _fmt(c.tm30_rf, 0), TEAL), ("TM-30 RG", _fmt(c.tm30_rg, 0), BLUE),
            (f"SSI [{c.ssi_ref_label}]" if c.ssi_ref_label else "SSI", _fmt(c.ssi, 0), ORANGE),
            ("CCT", _fmt(_cct(m), 0, " K"), _cct_color(_cct(m))), ("DUV", _fmt(_duv(m), 4, sign=True), MAGENTA),
            ("TLCI", _fmt(c.tlci, 0), NAVY),
            ("RF,H1 ROT", _fmt(c.tm30_rf_bins[0] if c.tm30_rf_bins else None, 0), colors.HexColor(TM30_BIN_COLORS[0])),
            ("RCS,H1", _fmt(c.tm30_rcs[0] if c.tm30_rcs else None, 0, " %", sign=True), colors.HexColor(TM30_ARROW_COLORS[0]))]


def _tm30_vector_graphic(pdf, ref_ab, test_ab, rf, rg, cx, cy, radius):
    pdf.saveState()
    outer = radius * 1.32
    for i in range(16):
        pdf.setFillColor(_blend_white(colors.HexColor(TM30_BIN_COLORS[i]), 0.42))
        pdf.wedge(cx - outer, cy - outer, cx + outer, cy + outer, i * 22.5, 22.5, stroke=0, fill=1)
    pdf.setStrokeColor(WHITE)
    pdf.setLineWidth(0.5)
    for i in range(16):
        a = math.radians(i * 22.5)
        pdf.line(cx, cy, cx + outer * math.cos(a), cy + outer * math.sin(a))
    pdf.setLineWidth(0.6)
    pdf.setDash([1.5, 1.5])
    for f in (0.8, 1.2):
        pdf.circle(cx, cy, radius * f, fill=0, stroke=1)
    pdf.setDash()
    pdf.setStrokeColor(INK)
    pdf.setLineWidth(1.1)
    pdf.circle(cx, cy, radius, fill=0, stroke=1)
    pts = []
    for i, ((ra, rb), (ta, tb)) in enumerate(zip(ref_ab, test_ab)):
        norm = math.hypot(ra, rb) or 1
        a = math.radians(i * 22.5 + 11.25)
        s = (math.cos(a), math.sin(a))
        e = (s[0] + (ta - ra) / norm, s[1] + (tb - rb) / norm)
        pts.append(e)
        col = colors.HexColor(TM30_ARROW_COLORS[i])
        pdf.setStrokeColor(col)
        pdf.setFillColor(col)
        pdf.setLineWidth(1.4)
        sx, sy, ex, ey = cx + s[0] * radius, cy + s[1] * radius, cx + e[0] * radius, cy + e[1] * radius
        pdf.line(sx, sy, ex, ey)
        _arrow_head(pdf, sx, sy, ex, ey, 2.2 * mm)
    _polyline(pdf, [(cx + px * radius, cy + py * radius) for px, py in pts + pts[:1]], RED, 1.3)
    pdf.setFillColor(INK)
    pdf.setFont("Helvetica-Bold", 7)
    for i in range(16):
        a = math.radians(i * 22.5 + 11.25)
        pdf.drawCentredString(cx + radius * 1.42 * math.cos(a), cy + radius * 1.42 * math.sin(a) - 2, str(i + 1))
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawCentredString(cx, cy + 4, f"Rf {rf:.0f}")
    pdf.drawCentredString(cx, cy - 8, f"Rg {rg:.0f}")
    pdf.restoreState()


def _tm30_page(pdf, m: Measurement, index):
    c = m.metrics
    _page_header(pdf, _title(m), _subtitle(m, "ANSI/IES TM-30-18 Farbwiedergabe", index))
    _score_cards(pdf, _tm30_cards(m))
    _panel(pdf, MARGIN, 16 * mm, 118 * mm, 139 * mm, "Color Vector Graphic")
    if c.tm30_ref_xy and c.tm30_test_xy:
        _tm30_vector_graphic(pdf, c.tm30_ref_xy, c.tm30_test_xy, c.tm30_rf, c.tm30_rg, MARGIN + 59 * mm, 82 * mm, 40 * mm)
    _note(pdf, MARGIN + 5 * mm, 19 * mm, "Kreis = Referenz, Pfeile = Verschiebung der Testquelle je Hue-Bin (CAM02-UCS). "
          "Gestrichelt: ±20 % Chroma.")
    rx = MARGIN + 124 * mm
    rw = PAGE_WIDTH - MARGIN - rx
    charts = (("Lokale Chroma-Verschiebung Rcs,hj", c.tm30_rcs, "%", 0, 30, 112 * mm),
              ("Lokale Hue-Verschiebung Rhs,hj", c.tm30_rhs, "", 2, 0.3, 64 * mm),
              ("Lokale Farbtreue Rf,hj", c.tm30_rf_bins, "", 0, None, 16 * mm))
    for title, values, suffix, dec, sym, y in charts:
        _panel(pdf, rx, y, rw, 43 * mm, title)
        if not values:
            continue
        if sym is None:
            low, high = min(50, math.floor(min(values) / 10) * 10), 100
        else:
            span = max(sym, max(abs(v) for v in values) * 1.15)
            low, high = -span, span
        _bin_bar_chart(pdf, list(values), rx + 13 * mm, y + 8 * mm, rw - 18 * mm, 25 * mm, low, high, dec, suffix)


def _tm30_swatch_page(pdf, m: Measurement, index):
    c = m.metrics
    _page_header(pdf, _title(m), _subtitle(m, "TM-30 Farbmuster: Referenz vs. Messung", index))
    _score_cards(pdf, _tm30_cards(m))
    w = CONTENT_W
    _panel(pdf, MARGIN, 117 * mm, w, 38 * mm, "Hue-Bins 1-16: Mittelwert je Bin")
    if c.tm30_bin_rgb_ref and c.tm30_bin_rgb_test:
        lw = 18 * mm
        cw = (w - lw - 8 * mm) / 16
        sx = MARGIN + 5 * mm + lw
        _note(pdf, MARGIN + 5 * mm, 137 * mm, "Referenz", 6.5)
        _note(pdf, MARGIN + 5 * mm, 128 * mm, "Messung", 6.5)
        for i in range(16):
            xx = sx + i * cw
            pdf.setFillColor(_rgb(c.tm30_bin_rgb_ref[i]))
            pdf.rect(xx, 134 * mm, cw - 1.2 * mm, 9 * mm, fill=1, stroke=0)
            pdf.setFillColor(_rgb(c.tm30_bin_rgb_test[i]))
            pdf.rect(xx, 125 * mm, cw - 1.2 * mm, 9 * mm, fill=1, stroke=0)
            pdf.setFillColor(INK)
            pdf.setFont("Helvetica-Bold", 6.5)
            pdf.drawCentredString(xx + cw / 2 - 0.6 * mm, 121 * mm, str(i + 1))
            if c.tm30_rcs:
                pdf.setFillColor(MUTED)
                pdf.setFont("Helvetica", 5.5)
                pdf.drawCentredString(xx + cw / 2 - 0.6 * mm, 118.5 * mm, f"{c.tm30_rcs[i]:+.0f} % Chroma")
    _panel(pdf, MARGIN, 16 * mm, w, 96 * mm, "Farbproben CES 1-99 (links Referenz, rechts Messung; sortiert nach Hue-Bin)")
    if c.tm30_sample_rgb_ref and c.tm30_sample_rgb_test:
        n = len(c.tm30_sample_rgb_test)
        bins = c.tm30_sample_bins if len(c.tm30_sample_bins) == n else [0] * n
        order = sorted(range(n), key=lambda i: (bins[i], i))
        cols = 11
        gx, gtop = MARGIN + 5 * mm, 102 * mm
        cw = (w - 10 * mm) / cols
        ch = 8.8 * mm
        for pos, i in enumerate(order):
            xx = gx + (pos % cols) * cw
            yy = gtop - (pos // cols + 1) * ch
            pdf.setFillColor(_rgb(c.tm30_sample_rgb_ref[i]))
            pdf.rect(xx, yy + 1 * mm, 6.5 * mm, 6.6 * mm, fill=1, stroke=0)
            pdf.setFillColor(_rgb(c.tm30_sample_rgb_test[i]))
            pdf.rect(xx + 6.5 * mm, yy + 1 * mm, 6.5 * mm, 6.6 * mm, fill=1, stroke=0)
            pdf.setFillColor(INK)
            pdf.setFont("Helvetica-Bold", 6)
            pdf.drawString(xx + 14.5 * mm, yy + 4.8 * mm, f"CES {i + 1}")
            if i < len(c.tm30_rf_samples):
                pdf.setFillColor(MUTED)
                pdf.setFont("Helvetica", 5.5)
                pdf.drawString(xx + 14.5 * mm, yy + 2 * mm, f"Rf {c.tm30_rf_samples[i]:.0f}")
    _note(pdf, MARGIN + 5 * mm, 18.5 * mm, "Darstellung als korrespondierende Farben in sRGB (CAM02-UCS, an D65 adaptiert); "
          "die Bildschirm-/Druckwiedergabe ist nur eine Annäherung.")


def _ssi_reference(m: Measurement):
    lab = m.metrics.ssi_ref_label or ""
    mt = re.match(r"([PD])(\d+)", lab)
    if not mt:
        return None
    try:
        _, ref = colorimetry.reference_for_ssi(float(mt.group(2)))
        return ref
    except Exception:
        return None


def _ssi_bins_chart(pdf, values, x, y, w, h, span, title=True):
    _value_axis(pdf, x, y, w, h, -span, span, 2, "")
    zero = y + h / 2
    gap = w / len(values)
    for i, v in enumerate(values):
        top = y + (max(-span, min(span, v)) + span) / (2 * span) * h
        pdf.setFillColor(_wl_color(colorimetry.SSI_BIN_CENTERS[i]))
        pdf.rect(x + i * gap + gap * 0.12, min(zero, top), gap * 0.76, abs(top - zero), fill=1, stroke=0)
    pdf.setStrokeColor(INK)
    pdf.setLineWidth(0.6)
    pdf.line(x, zero, x + w, zero)
    pdf.setFillColor(MUTED)
    pdf.setFont("Helvetica", 5.5)
    for i in range(0, len(values), 5):
        pdf.drawCentredString(x + (i + 0.5) * gap, y - 3 * mm, str(colorimetry.SSI_BIN_CENTERS[i]))
    if title:
        pdf.drawString(x, y + h + 1.5 * mm, "Gewichtete, geglättete relative Abweichung je 10 nm")


def _norm_curve(pts, lo, hi):
    pts = [(w, v) for w, v in pts if lo <= w <= hi]
    tot = sum(v for _, v in pts) or 1
    return [(w, v / tot) for w, v in pts]


def _color_detail_page(pdf, m: Measurement, index):
    c = m.metrics
    _page_header(pdf, _title(m), _subtitle(m, "TM-30 Farbproben & Academy SSI", index))
    _score_cards(pdf, _tm30_cards(m))
    w = CONTENT_W
    _panel(pdf, MARGIN, 110 * mm, w, 45 * mm, "Farbtreue je Farbprobe Rf,CES1-99")
    if c.tm30_rf_samples:
        xs, ys, cw, ch = MARGIN + 13 * mm, 118 * mm, w - 18 * mm, 26 * mm
        low = min(50, math.floor(min(c.tm30_rf_samples) / 10) * 10)
        _value_axis(pdf, xs, ys, cw, ch, low, 100, 0, "")
        n = len(c.tm30_rf_samples)
        bins = c.tm30_sample_bins if len(c.tm30_sample_bins) == n else [0] * n
        order = sorted(range(n), key=lambda i: (bins[i], i))
        gap = cw / n
        for pos, i in enumerate(order):
            v = max(low, min(100, c.tm30_rf_samples[i]))
            pdf.setFillColor(colors.HexColor(TM30_BIN_COLORS[bins[i] % 16]))
            pdf.rect(xs + pos * gap + gap * 0.1, ys, gap * 0.8, (v - low) / (100 - low) * ch, fill=1, stroke=0)
        _note(pdf, xs, ys - 3.5 * mm, "Farbproben sortiert nach Hue-Bin 1-16; Farbe = Hue-Bin.", 5.5)

    half = (w - 5 * mm) / 2
    test = _spec_mw(m)
    _panel(pdf, MARGIN, 16 * mm, half, 88 * mm, "Spektrum vs. TM-30-Referenz (gleiche Fläche)")
    if c.tm30_ref_spectrum:
        ref = [(380 + i, v) for i, v in enumerate(c.tm30_ref_spectrum)]
        _spectrum_chart(pdf, [("Messung", _norm_curve(test, 380, 780), _line_color(m), None),
                              ("TM-30-Referenz", _norm_curve(ref, 380, 780), INK, [2, 1.5])],
                        MARGIN + 14 * mm, 28 * mm, half - 20 * mm, 60 * mm, mode="common", fill_first=False)
    sx = MARGIN + half + 5 * mm
    _panel(pdf, sx, 16 * mm, half, 88 * mm, f"Academy SSI [{c.ssi_ref_label}]  =  {_fmt(c.ssi, 0)}")
    ref = _ssi_reference(m)
    if ref and c.ssi_diff:
        refpts = sorted((int(k), float(v)) for k, v in ref.items())
        _spectrum_chart(pdf, [("Messung", _norm_curve(test, 380, 675), _line_color(m), None),
                              (f"Referenz {c.ssi_ref_label}", _norm_curve(refpts, 380, 675), INK, [2, 1.5])],
                        sx + 14 * mm, 62 * mm, half - 20 * mm, 26 * mm, mode="common", lo=380, hi=675,
                        fill_first=False)
        span = max(0.2, max(abs(v) for v in c.ssi_diff) * 1.15)
        _ssi_bins_chart(pdf, c.ssi_diff, sx + 14 * mm, 27 * mm, half - 20 * mm, 22 * mm, span)
    _note(pdf, sx + 5 * mm, 19 * mm, "Referenz wie im Academy-SSI-Rechner (Default): Planck < 4000 K, CIE-Tageslicht ab "
          "4000 K, jeweils bei der gemessenen CCT.", 5.6)


def _camera_page(pdf, m: Measurement, index):
    c = m.metrics
    _page_header(pdf, _title(m), _subtitle(m, "Kamera & Film: TLCI, SSI, Belichtung", index))
    lux = _dev(m, "lux", c.lux)
    ev = math.log2(lux / 2.5) if lux and lux > 0 else None
    _score_cards(pdf, [("TLCI-2012", _fmt(c.tlci, 0), NAVY),
                       (f"SSI [{c.ssi_ref_label}]" if c.ssi_ref_label else "SSI", _fmt(c.ssi, 0), ORANGE),
                       ("SSI 3200 K", _fmt(c.ssi_3200, 0), _cct_color(3200)),
                       ("SSI D55", _fmt(c.ssi_d55, 0), _cct_color(5500)),
                       ("EV100", _fmt(ev, 2), CYAN),
                       ("BELEUCHTUNG", _fmt(lux, 0, " lx"), TEAL),
                       ("FOTO/FILM", _photo_verdict(m), MAGENTA)])
    # TLCI
    lw = 150 * mm
    _panel(pdf, MARGIN, 82 * mm, lw, 73 * mm, f"TLCI-2012: Delta E00 je ColorChecker-Feld  ({_tlci_verdict(c.tlci)})")
    de = [v if v is not None else 0.0 for v in c.tlci_de[:18]]
    if de:
        from .views import _colorchecker_rgb
        cc = _colorchecker_rgb()[:18]
        cols = [_rgb(rgb) for _, rgb in cc[:len(de)]]
        top = max(4.0, math.ceil(max(de) * 1.2))
        x0, y0, w, h = MARGIN + 13 * mm, 98 * mm, lw - 19 * mm, 42 * mm
        _bin_bar_chart(pdf, de, x0, y0, w, h, 0, top, 1, "", colors_=cols, labels=[str(i + 1) for i in range(len(de))])
        pdf.setFont("Helvetica", 4.6)
        pdf.setFillColor(MUTED)
        gap = w / len(de)
        for i, (name, _) in enumerate(cc[:len(de)]):
            pdf.drawCentredString(x0 + i * gap + gap * 0.5, y0 - 6.3 * mm, _truncate(name, gap - 0.5 * mm, 4.6, "Helvetica"))
        _note(pdf, MARGIN + 5 * mm, 85 * mm, "Kamera-Modell nach EBU Tech 3355. TLCI 85-100: keine Korrektur, 75-85: gering, "
              "50-75: Korrektur nötig, < 50: ungeeignet.", 5.6)
    else:
        _empty(pdf, MARGIN + 13 * mm, 98 * mm, lw - 19 * mm, 42 * mm, "TLCI nicht verfügbar")
    # SSI vs studio references
    spec = {w_: v for w_, v in _spec_mw(m, 360, 830)}
    refs = []
    try:
        import colour
        refs = [("SSI gegen 3200 K (Kunstlicht)", {int(k): float(v) for k, v in zip(
                    colorimetry.FULL.wavelengths, colour.sd_blackbody(3200, colorimetry.FULL).values)}),
                ("SSI gegen D55 (Tageslicht)", {int(k): float(v) for k, v in zip(
                    colorimetry.FULL.wavelengths, colour.SDS_ILLUMINANTS["D55"].copy().align(colorimetry.FULL).values)})]
    except Exception:
        pass
    rx = MARGIN + lw + 4 * mm
    rw = PAGE_WIDTH - MARGIN - rx
    for k, (title, ref) in enumerate(refs):
        y = 120 * mm - k * 38 * mm
        r = colorimetry.ssi_from_spectra(spec, ref)
        _panel(pdf, rx, y, rw, 35 * mm, f"{title}  =  {r[0]:.0f}" if r else title)
        if r:
            span = max(0.2, float(np.max(np.abs(r[3]))) * 1.15)
            _ssi_bins_chart(pdf, list(r[3]), rx + 13 * mm, y + 7 * mm, rw - 18 * mm, 18 * mm, span, title=False)
    # exposure table
    _panel(pdf, MARGIN, 16 * mm, lw, 61 * mm, "Belichtung: Blende für Objektmessung (Kalibrierkonstante C = 250)")
    shutters = [("1/50 (25p, 180°)", 1 / 50), ("1/48 (24p)", 1 / 48), ("1/60", 1 / 60), ("1/100", 1 / 100),
                ("1/125", 1 / 125), ("1/250", 1 / 250)]
    rows = [["ISO"] + [s for s, _ in shutters]]
    for iso in (100, 200, 400, 800, 1600, 3200):
        line = [str(iso)]
        for _, t in shutters:
            n = math.sqrt(lux * t * iso / 250) if lux and lux > 0 else None
            line.append(f"f/{n:.1f}" if n else "-")
        rows.append(line)
    _table(pdf, rows, MARGIN + 5 * mm, 67 * mm, lw - 10 * mm, font_size=6.6, align_right_from=1)
    _note(pdf, MARGIN + 5 * mm, 19 * mm, f"EV100 = log2(Lux / 2,5) = {_fmt(ev, 2)}  (wie LED Evaluator).  "
          f"N = sqrt(E x t x ISO / C).", 5.8)
    # photometry
    rows = [["Photometrie", "Wert"],
            ["Beleuchtungsstärke", _fmt(lux, 1, " lx")],
            ["Footcandle", _fmt(_num(m.device.get("fc")), 2, " fc")],
            ["Berechnet aus Spektrum", _fmt(c.lux, 1, " lx")],
            ["PPFD 400-700 nm", _fmt(c.ppfd, 2, " µmol/m²/s")],
            ["S/P-Verhältnis", _fmt(_num(m.device.get("sp_ratio")), 2)]]
    _panel(pdf, rx, 16 * mm, rw, 61 * mm, "Photometrie")
    _table(pdf, rows, rx + 4 * mm, 67 * mm, rw - 8 * mm, font_size=6.6, align_right_from=1)


def _averaging_page(pdf, m: Measurement, index):
    avg = m.extra.get("avg") or {}
    stable = m.meta.get("stable") or {}
    _page_header(pdf, _title(m), _subtitle(m, f"Mittelung aus {m.n_avg} Einzelmessungen", index))
    keys = [("lux", "Beleuchtung", "lx", 1), ("cct", "CCT", "K", 0), ("duv", "Duv", "", 5), ("x", "x", "", 5),
            ("y", "y", "", 5), ("ra", "Ra", "", 1), ("integration_ms", "Integrationszeit", "ms", 2)]
    cards = []
    for k, lab, unit, dec in keys[:3]:
        s = avg.get(k) or {}
        cards.append((f"{lab.upper()} STD.-ABW.", _fmt(s.get("std"), dec, f" {unit}".rstrip()), _series_color(len(cards))))
    s = avg.get("lux") or {}
    rel = (s.get("std") or 0) / s["mean"] * 100 if s.get("mean") else None
    cards.append(("LUX REL. STD.", _fmt(rel, 2, " %"), TEAL))
    cards.append(("EINZELMESSUNGEN", str(m.n_avg), NAVY))
    if stable:
        cards.append(("AUTO-STABIL", "manuell" if stable.get("forced") else f"{stable.get('means', '?')} x {stable.get('per_mean', '?')}", ORANGE))
    _score_cards(pdf, cards)
    rows = [["Größe", "Mittelwert", "Std.-Abw.", "Minimum", "Maximum", "Spannweite", "rel. Std."]]
    for k, lab, unit, dec in keys:
        s = avg.get(k)
        if not isinstance(s, dict):
            continue
        u = f" {unit}" if unit else ""
        relv = (s["std"] / abs(s["mean"]) * 100) if s.get("mean") else None
        rows.append([lab, _fmt(s.get("mean"), dec, u), _fmt(s.get("std"), dec + 1, u), _fmt(s.get("min"), dec, u),
                     _fmt(s.get("max"), dec, u), _fmt((s.get("max") or 0) - (s.get("min") or 0), dec, u),
                     _fmt(relv, 2, " %") if k not in ("duv",) else "-"])
    _panel(pdf, MARGIN, 104 * mm, CONTENT_W, 51 * mm, "Statistik der Einzelmessungen")
    _table(pdf, rows, MARGIN + 5 * mm, 146 * mm, CONTENT_W - 10 * mm, font_size=6.6, align_right_from=1, first_bold=False)
    if stable:
        txt = ("Auto-Stabil: manuell gespeichert (ohne Stabilitätsnachweis)." if stable.get("forced") else
               f"Auto-Stabil: gespeichert, als {stable.get('means')} aufeinanderfolgende Mittelwerte aus je "
               f"{stable.get('per_mean')} Messungen übereinstimmten (max. Unterschied: Lux "
               f"{stable.get('max_diff_lux_pct')} %, CCT {stable.get('max_diff_cct_k')} K, Duv {stable.get('max_diff_duv')}).")
        _note(pdf, MARGIN + 5 * mm, 107 * mm, txt, 6.2)
    w3 = (CONTENT_W - 8 * mm) / 3
    for i, (k, lab, unit, dec) in enumerate(keys[:3]):
        x = MARGIN + i * (w3 + 4 * mm)
        _panel(pdf, x, 16 * mm, w3, 83 * mm, f"{lab} je Einzelmessung")
        vals = (avg.get(k) or {}).get("values") or []
        mean = (avg.get(k) or {}).get("mean")
        series = [(lab, [(j + 1, v) for j, v in enumerate(vals)], _series_color(i))]
        if mean is not None and vals:
            series.append(("Mittelwert", [(1, mean), (len(vals), mean)], MUTED))
        _line_chart(pdf, series, x + 17 * mm, 30 * mm, w3 - 23 * mm, 55 * mm, "Einzelmessung Nr.", f"{lab} {unit}".strip(),
                    decimals=dec if dec < 3 else 4)


def _spectrum_table_page(pdf, m: Measurement, index):
    _page_header(pdf, _title(m), _subtitle(m, "Spektrale Bestrahlungsstärke in mW/m²/nm (1 nm)", index))
    pts = _spec_mw(m, 380, 780)
    cols = 8
    per = math.ceil(len(pts) / cols)
    col_w = CONTENT_W / cols
    top = 178 * mm
    row_h = (top - 16 * mm) / (per + 1)
    size = min(6.2, row_h / mm * 2.3)
    peak = max((v for _, v in pts), default=1) or 1
    for c in range(cols):
        x = MARGIN + c * col_w
        pdf.setFillColor(NAVY)
        pdf.rect(x, top - row_h, col_w - 1.5 * mm, row_h, fill=1, stroke=0)
        pdf.setFillColor(WHITE)
        pdf.setFont("Helvetica-Bold", size)
        pdf.drawString(x + 1.5 * mm, top - row_h + row_h * 0.28, "nm")
        pdf.drawRightString(x + col_w - 3 * mm, top - row_h + row_h * 0.28, "mW/m²/nm")
        for r in range(per):
            i = c * per + r
            if i >= len(pts):
                break
            wl, v = pts[i]
            y = top - (r + 2) * row_h
            if r % 2 == 0:
                pdf.setFillColor(PALE)
                pdf.rect(x, y, col_w - 1.5 * mm, row_h, fill=1, stroke=0)
            # tiny bar showing the relative value
            pdf.setFillColor(_blend_white(_wl_color(wl), 0.45))
            pdf.rect(x + 9 * mm, y + row_h * 0.2, (col_w - 24 * mm) * max(0, v) / peak, row_h * 0.6, fill=1, stroke=0)
            pdf.setFillColor(INK)
            pdf.setFont("Helvetica", size)
            pdf.drawString(x + 1.5 * mm, y + row_h * 0.28, str(wl))
            pdf.drawRightString(x + col_w - 3 * mm, y + row_h * 0.28, f"{v:.4g}")


# ======================================================================================
# pages: several measurements
# ======================================================================================
def _series_table_page(pdf, ms, start, stop):
    first, last = ms[0], ms[-1]
    lights = sorted({_light(m) for m in ms if _light(m)})
    title = ", ".join(lights) if lights else "Messreihe"
    _page_header(pdf, title, f"Messreihe  |  {len(ms)} Messungen  |  {first.timestamp[:16].replace('T', ' ')} bis "
                             f"{last.timestamp[:16].replace('T', ' ')}")
    rows = [["Nr", "Zeit", "Licht / Serie", "Plan", "Lux", "CCT", "Duv", "CC", "Ra", "R9", "Rf", "Rg", "SSI", "TLCI",
             "SDCM", "Mittel"]]
    for i, m in enumerate(ms[start:stop], start=start + 1):
        g = gm_correction(_duv(m)) if _duv(m) is not None else None
        rows.append([str(i), m.timestamp[11:19], " / ".join(x for x in (_light(m), m.series) if x)[:40],
                     " ".join(evaluator_export.plan_tokens(m.meta)), _fmt(_dev(m, "lux", m.metrics.lux), 0),
                     _fmt(_cct(m), 0), _fmt(_duv(m), 4, sign=True), g["label"] if g else "-", _fmt(_ra(m), 1),
                     _fmt(_r(m, 9), 0), _fmt(m.metrics.tm30_rf, 0), _fmt(m.metrics.tm30_rg, 0),
                     _fmt(m.metrics.ssi, 0), _fmt(m.metrics.tlci, 0), _fmt(_num(m.device.get("sdcm")), 1),
                     str(m.n_avg)])
    widths = [8, 15, 52, 30, 16, 15, 17, 17, 13, 12, 12, 12, 12, 13, 13, 12]
    scale = CONTENT_W / (sum(widths) * mm)
    _table(pdf, rows, MARGIN, 180 * mm, CONTENT_W, font_size=6.4, col_widths=[w_ * mm * scale for w_ in widths],
           align_right_from=4)
    if stop >= len(ms):
        # statistics across the series
        def stat(fn):
            vals = [v for v in (fn(m) for m in ms) if v is not None]
            return (min(vals), max(vals), sum(vals) / len(vals)) if vals else None
        rows = [["Über alle Messungen", "Minimum", "Maximum", "Mittel", "Spannweite"]]
        for lab, fn, dec in (("Beleuchtung (lx)", lambda m: _dev(m, "lux", m.metrics.lux), 0), ("CCT (K)", _cct, 0),
                             ("Duv", _duv, 4), ("Ra", _ra, 1), ("TM-30 Rf", lambda m: m.metrics.tm30_rf, 0),
                             ("SSI", lambda m: m.metrics.ssi, 0), ("TLCI", lambda m: m.metrics.tlci, 0)):
            s = stat(fn)
            if s:
                rows.append([lab, f"{s[0]:.{dec}f}", f"{s[1]:.{dec}f}", f"{s[2]:.{dec}f}", f"{s[1] - s[0]:.{dec}f}"])
        n_rows = len(ms[start:stop]) + 1
        top = 180 * mm - n_rows * 4.4 * mm - 8 * mm
        if top - len(rows) * 4.4 * mm > 16 * mm:
            _table(pdf, rows, MARGIN, top, 140 * mm, font_size=6.4, align_right_from=1)


def _series_chart_page(pdf, ms):
    lights = sorted({_light(m) for m in ms if _light(m)})
    _page_header(pdf, ", ".join(lights) if lights else "Messreihe", "Messreihe  |  Spektren, Farborte und Verlauf")
    lw = 150 * mm
    _panel(pdf, MARGIN, 92 * mm, lw, 88 * mm, "Spektren (normiert auf das jeweilige Maximum)")
    shown = ms[:14]
    curves = [(f"{i + 1}", _spec_mw(m), _line_color(m), None) for i, m in enumerate(shown)]
    _spectrum_chart(pdf, curves, MARGIN + 14 * mm, 104 * mm, lw - 20 * mm, 60 * mm, mode="each", fill_first=False)
    if len(ms) > len(shown):
        _note(pdf, MARGIN + 5 * mm, 95 * mm, f"Die ersten {len(shown)} von {len(ms)} Messungen.")
    # chromaticity
    rx = MARGIN + lw + 4 * mm
    rw = PAGE_WIDTH - MARGIN - rx
    pts = [(_num(m.device.get("x"), m.metrics.x), _num(m.device.get("y"), m.metrics.y), _line_color(m), str(i + 1))
           for i, m in enumerate(ms)]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    cw, ch = rw - 18 * mm, 64 * mm
    span_x = max(0.03, (max(xs) - min(xs)) * 1.3)
    span_y = span_x * ch / cw
    if (max(ys) - min(ys)) * 1.3 > span_y:
        span_y = (max(ys) - min(ys)) * 1.3
        span_x = span_y * cw / ch
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    _panel(pdf, rx, 92 * mm, rw, 88 * mm, "Farborte (Detail)")
    _cie_chart(pdf, rx + 13 * mm, 102 * mm, cw, ch, pts, rx=(cx - span_x / 2, cx + span_x / 2),
               ry=(cy - span_y / 2, cy + span_y / 2), detail=True, label_points=len(ms) <= 20)
    # trends
    w3 = (CONTENT_W - 8 * mm) / 3
    nr = list(range(1, len(ms) + 1))
    charts = [("Beleuchtungsstärke je Messung", [("Lux", [(i, _dev(m, "lux", m.metrics.lux)) for i, m in zip(nr, ms)], CYAN)],
               "lx", 0, True),
              ("CCT je Messung", [("CCT", [(i, _cct(m)) for i, m in zip(nr, ms)], ORANGE)], "K", 0, False),
              ("Farbwiedergabe je Messung", [("Ra", [(i, _ra(m)) for i, m in zip(nr, ms)], TEAL),
                                             ("TM-30 Rf", [(i, m.metrics.tm30_rf) for i, m in zip(nr, ms)], BLUE),
                                             ("SSI", [(i, m.metrics.ssi) for i, m in zip(nr, ms)], ORANGE),
                                             ("TLCI", [(i, m.metrics.tlci) for i, m in zip(nr, ms)], NAVY)], "", 0, False)]
    for k, (title, series, unit, dec, zero) in enumerate(charts):
        x = MARGIN + k * (w3 + 4 * mm)
        _panel(pdf, x, 16 * mm, w3, 71 * mm, title)
        _line_chart(pdf, series, x + 18 * mm, 30 * mm, w3 - 24 * mm, 42 * mm, "Messung Nr.", unit, decimals=dec, zero=zero)
