"""Plot/visualisation widgets for HPCS-320 Studio."""
from __future__ import annotations

import datetime as _dt
import re
import math
from typing import List, Optional

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from . import colorimetry, filters
from .colorimetry import cc_quality, duv_quality, gm_correction, mired_quality
from .filters import CT_GELS, ct_correction
from .storage import Measurement

OVERLAY_COLORS = ["#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4", "#42d4f4", "#f032e6",
                  "#9a6324", "#808000", "#000075"]
TCS_RGB = [(168, 112, 107), (147, 128, 76), (113, 135, 56), (79, 135, 98), (82, 131, 152),
           (106, 111, 172), (148, 108, 160), (164, 104, 127), (200, 30, 40), (240, 205, 40),
           (40, 120, 70), (30, 60, 150), (240, 200, 170), (80, 100, 40), (210, 160, 120)]
TM30_ARROW = ["#E62828", "#E74B4B", "#FB812E", "#FFB529", "#CBCA46", "#7EB94C", "#41C06D", "#009C7C",
              "#16BCB0", "#00A4BF", "#0085C3", "#3B62AA", "#4568AE", "#6A4E85", "#9D69A1", "#A74F81"]
GELS = CT_GELS  # kept for report.py


def is_dark(widget: QtWidgets.QWidget) -> bool:
    return widget.palette().color(QtGui.QPalette.Window).lightness() < 128


def fg_color(widget) -> str:
    return "#ddd" if is_dark(widget) else "#222"


def style_plot(w: pg.PlotWidget):
    dark = is_dark(w)
    w.setBackground("#1e1e1e" if dark else "#ffffff")
    fg = "#ddd" if dark else "#333"
    for ax in ("left", "bottom"):
        a = w.getAxis(ax)
        a.setPen(fg)
        a.setTextPen(fg)
        a.enableAutoSIPrefix(False)


def _bars(plot: pg.PlotWidget, old, x, h, brushes, width=0.75):
    if old is not None:
        plot.removeItem(old)
    item = pg.BarGraphItem(x=x, height=h, width=width, brushes=brushes)
    plot.addItem(item)
    return item


def _fmt(v, f="{:.0f}"):
    return "–" if v is None or (isinstance(v, float) and math.isnan(v)) else f.format(v)


# --------------------------------------------------------------------------------------
class SpectrumView(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        self.rel = QtWidgets.QCheckBox("normiert")
        self.rel.setChecked(True)
        self.ref = QtWidgets.QCheckBox("Referenzlichtart (TM-30) einblenden")
        row.addWidget(self.rel)
        row.addWidget(self.ref)
        self.bands = QtWidgets.QLabel()
        row.addWidget(self.bands, 1)
        lay.addLayout(row)
        self.plot = pg.PlotWidget()
        lay.addWidget(self.plot, 1)
        p = self.plot
        p.setLabel("bottom", "Wellenlänge", units="nm")
        p.showGrid(x=True, y=True, alpha=0.2)
        p.setXRange(380, 780)
        self.legend = p.addLegend(offset=(-10, 10))
        grad = QtGui.QLinearGradient(380, 0, 780, 0)
        for w in range(380, 781, 10):
            r, g, b = colorimetry.wavelength_rgb(w)
            grad.setColorAt((w - 380) / 400, QtGui.QColor(r, g, b, 200))
        self.main = pg.PlotCurveItem(pen=pg.mkPen("#222", width=1.6), fillLevel=0, brush=QtGui.QBrush(grad))
        p.addItem(self.main)
        self.ref_curve = pg.PlotCurveItem(pen=pg.mkPen("#888", width=1.4, style=Qt.DashLine))
        p.addItem(self.ref_curve)
        self.overlays = []
        self.cursor = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen("#888", style=Qt.DashLine))
        p.addItem(self.cursor, ignoreBounds=True)
        self.label = pg.TextItem(anchor=(0, 1))
        p.addItem(self.label, ignoreBounds=True)
        p.scene().sigMouseMoved.connect(self._moved)
        self._cur = None
        self._args = (None, [])
        self.rel.toggled.connect(lambda *_: self.display(*self._args))
        self.ref.toggled.connect(lambda *_: self.display(*self._args))
        style_plot(p)

    def _norm(self, s, scale=None):
        s = np.asarray(s, dtype=float)
        if self.rel.isChecked():
            m = scale if scale else (s.max() if len(s) and s.max() > 0 else 1)
            return s / m
        return s * 1000.0  # mW/m²/nm

    def display(self, m: Optional[Measurement], overlays: List[Measurement]):
        self._args = (m, overlays)
        self._cur = m
        self.plot.setLabel("left", "relativ" if self.rel.isChecked() else "Bestrahlungsstärke",
                           units="" if self.rel.isChecked() else "mW/m²/nm")
        for it in self.overlays:
            self.plot.removeItem(it)
        self.overlays = []
        self.legend.clear()
        self.main.setPen(pg.mkPen(fg_color(self), width=1.6))
        if m is None:
            self.main.setData([], [])
            self.ref_curve.setData([], [])
            self.bands.setText("")
            return
        smax = float(np.max(m.spectrum_w)) if len(m.spectrum_w) else 1.0
        self.main.setData(m.wavelengths, self._norm(m.spectrum_w))
        self.legend.addItem(self.main, m.name)
        ref = m.metrics.tm30_ref_spectrum
        if self.ref.isChecked() and ref:
            self.ref_curve.setData(np.arange(380, 380 + len(ref)), self._norm(ref, smax if self.rel.isChecked() else None))
            self.legend.addItem(self.ref_curve, "Referenz (gleiche CCT)")
        else:
            self.ref_curve.setData([], [])
        for i, o in enumerate(overlays):
            it = self.plot.plot(o.wavelengths, self._norm(o.spectrum_w),
                                pen=pg.mkPen(OVERLAY_COLORS[i % len(OVERLAY_COLORS)], width=1.6), name=o.name)
            self.overlays.append(it)
        self.bands.setText("   ".join(f"{k}: {v:.1f}%" for k, v in m.metrics.bands.items()))

    def _moved(self, pos):
        m = self._cur
        if m is None or not self.plot.sceneBoundingRect().contains(pos):
            return
        p = self.plot.getPlotItem().vb.mapSceneToView(pos)
        wl = int(round(p.x()))
        if m.wavelengths[0] <= wl <= m.wavelengths[-1]:
            v = self._norm(m.spectrum_w)[int(wl - m.wavelengths[0])]
            self.cursor.setPos(wl)
            self.label.setText(f"{wl} nm: {v:.4g}")
            self.label.setPos(wl, v)


# --------------------------------------------------------------------------------------
class SSIView(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        self.title = QtWidgets.QLabel()
        self.title.setTextFormat(Qt.RichText)
        lay.addWidget(self.title)
        self.p1 = pg.PlotWidget(title="Spektrum in 10-nm-Bändern (normiert) – farbig: Messung · grau: Referenz")
        self.p2 = pg.PlotWidget(title="Gewichtete relative Abweichung je Band")
        for p in (self.p1, self.p2):
            style_plot(p)
            p.showGrid(y=True, alpha=0.2)
            p.setLabel("bottom", "Wellenlänge", units="nm")
            lay.addWidget(p, 1)
        self.p2.setXLink(self.p1)
        self.b_test = self.b_ref = self.b_diff = None

    def display(self, m: Optional[Measurement]):
        c = m.metrics if m else None
        if not c or not c.ssi_bins_test:
            self.title.setText("<i>SSI nicht verfügbar (Spektrum muss 375–675 nm abdecken).</i>")
            return
        self.title.setText(
            f"<h2>SSI = {c.ssi:.0f}</h2> Referenz: <b>{c.ssi_ref_label}</b> (Academy-Standard, eigene CCT) "
            f"&nbsp;·&nbsp; gegen 3200 K: {_fmt(c.ssi_3200)} &nbsp;·&nbsp; gegen D55: {_fmt(c.ssi_d55)}")
        x = np.array(colorimetry.SSI_BIN_CENTERS, dtype=float)
        brushes = [pg.mkBrush(*colorimetry.wavelength_rgb(w)) for w in x]
        self.b_test = _bars(self.p1, self.b_test, x - 2.2, c.ssi_bins_test, brushes, width=4.2)
        self.b_ref = _bars(self.p1, self.b_ref, x + 2.2, c.ssi_bins_ref, [pg.mkBrush("#999")] * len(x), width=4.2)
        diff = np.array(c.ssi_diff)
        self.b_diff = _bars(self.p2, self.b_diff, x, diff,
                            [pg.mkBrush("#d33" if d < 0 else "#3a3") for d in diff], width=8)


# --------------------------------------------------------------------------------------
def _diagram_image(x0, x1, y0, y1, n=300, alpha_outside=0):
    loc = colorimetry.spectral_locus_xy()
    xs = np.linspace(x0, x1, n)
    ys = np.linspace(y0, y1, n)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    inside = np.zeros_like(X, dtype=bool)
    px, py = loc[:, 0], loc[:, 1]
    j = len(px) - 1
    for i in range(len(px)):
        cond = ((py[i] > Y) != (py[j] > Y)) & (X < (px[j] - px[i]) * (Y - py[i]) / (py[j] - py[i] + 1e-12) + px[i])
        inside ^= cond
        j = i
    with np.errstate(divide="ignore", invalid="ignore"):
        Xv = np.where(Y > 0, X / Y, 0)
        Zv = np.where(Y > 0, (1 - X - Y) / Y, 0)
    M = np.array([[3.2406, -1.5372, -0.4986], [-0.9689, 1.8758, 0.0415], [0.0557, -0.2040, 1.0570]])
    rgb = np.einsum("ij,abj->abi", M, np.stack([Xv, np.ones_like(X), Zv], -1))
    rgb = np.clip(rgb, 0, None)
    rgb /= np.maximum(rgb.max(-1, keepdims=True), 1e-9)
    rgb = np.where(rgb <= 0.0031308, 12.92 * rgb, 1.055 * rgb ** (1 / 2.4) - 0.055)
    img = np.zeros(X.shape + (4,), dtype=np.ubyte)
    img[..., :3] = (np.clip(rgb, 0, 1) * 235).astype(np.ubyte)
    img[..., 3] = np.where(inside, 255, alpha_outside)
    return img


class CIEView(pg.PlotWidget):
    def __init__(self):
        super().__init__()
        self.setAspectLocked(True)
        self.setXRange(0, 0.8)
        self.setYRange(0, 0.9)
        self.setLabel("bottom", "x")
        self.setLabel("left", "y")
        style_plot(self)
        self.showGrid(x=True, y=True, alpha=0.15)
        ii = pg.ImageItem(_diagram_image(0, 0.8, 0, 0.9))
        ii.setRect(QtCore.QRectF(0, 0, 0.8, 0.9))
        self.addItem(ii)
        loc = colorimetry.spectral_locus_xy()
        loc = np.vstack([loc, loc[:1]])
        self.plot(loc[:, 0], loc[:, 1], pen=pg.mkPen("#333", width=1.2))
        _, pl = colorimetry.planck_locus_xy()
        self.plot(pl[:, 0], pl[:, 1], pen=pg.mkPen("#000", width=1.4))
        for t in (2000, 3000, 4000, 6500, 10000):
            xy = colorimetry._planck_xy(t)
            ti = pg.TextItem(f"{t} K", color="#222", anchor=(1, 0))
            ti.setPos(xy[0] - 0.004, xy[1] - 0.006)
            self.addItem(ti)
        self.pts = pg.ScatterPlotItem(size=11, pen=pg.mkPen("w", width=1.5))
        self.addItem(self.pts)

    def display(self, m, overlays):
        spots = [dict(pos=(o.metrics.x, o.metrics.y), brush=OVERLAY_COLORS[i % len(OVERLAY_COLORS)])
                 for i, o in enumerate(overlays)]
        if m is not None:
            spots.append(dict(pos=(m.metrics.x, m.metrics.y), brush="#000", size=13))
        self.pts.setData(spots)


class ChromaDetailView(QtWidgets.QWidget):
    """Zoomed xy view: Planck locus, Duv lines, CCT isotherms, ANSI C78.377 bins, MacAdam ellipses."""

    def __init__(self):
        super().__init__()
        lay = QtWidgets.QHBoxLayout(self)
        self.plot = pg.PlotWidget()
        style_plot(self.plot)
        self.plot.setAspectLocked(True)
        self.plot.setLabel("bottom", "x")
        self.plot.setLabel("left", "y")
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        lay.addWidget(self.plot, 3)
        self.info = QtWidgets.QLabel()
        self.info.setTextFormat(Qt.RichText)
        self.info.setAlignment(Qt.AlignTop)
        self.info.setWordWrap(True)
        self.info.setMinimumWidth(230)
        lay.addWidget(self.info, 1)
        ii = pg.ImageItem(_diagram_image(0.2, 0.6, 0.2, 0.5, n=260))
        ii.setRect(QtCore.QRectF(0.2, 0.2, 0.4, 0.3))
        ii.setOpacity(0.35)
        self.plot.addItem(ii)
        ts = np.geomspace(1700, 20000, 200)
        pl = np.array([colorimetry._planck_xy(t) for t in ts])
        self.plot.plot(pl[:, 0], pl[:, 1], pen=pg.mkPen("#000", width=1.6))
        for duv, style in ((0.006, Qt.DashLine), (-0.006, Qt.DashLine), (0.003, Qt.DotLine), (-0.003, Qt.DotLine)):
            pts = np.array([colorimetry.isotherm_xy(t, duv) for t in ts])
            self.plot.plot(pts[:, 0], pts[:, 1], pen=pg.mkPen("#555", width=0.8, style=style))
        for t in (2700, 3000, 3200, 3500, 4000, 4500, 5000, 5600, 6500, 8000, 10000):
            a, b = colorimetry.isotherm_xy(t, -0.02), colorimetry.isotherm_xy(t, 0.02)
            self.plot.plot([a[0], b[0]], [a[1], b[1]], pen=pg.mkPen("#777", width=0.7))
            lab = pg.TextItem(f"{t}", color="#444", anchor=(0.5, 0))
            lab.setPos(*colorimetry.isotherm_xy(t, -0.021))
            self.plot.addItem(lab)
        self.quads = colorimetry.ansi_quadrangles()
        for name, q in self.quads.items():
            poly = np.vstack([q[1:], q[1:2]])
            self.plot.plot(poly[:, 0], poly[:, 1], pen=pg.mkPen("#1f6fd1", width=1.1))
            lab = pg.TextItem(f"ANSI {name}", color="#1f6fd1", anchor=(0.5, 1))
            lab.setPos(q[0, 0], q[1:, 1].max() + 0.001)
            self.plot.addItem(lab)
        self.ellipses = {k: v for k, v in colorimetry.sdcm_ellipses().items() if k.startswith("ANSI-C78-377")}
        self.ell_items = []
        self.pts = pg.ScatterPlotItem(size=11, pen=pg.mkPen("w", width=1.5))
        self.plot.addItem(self.pts)
        self.plot.setXRange(0.28, 0.5)
        self.plot.setYRange(0.29, 0.44)

    def display(self, m, overlays):
        for it in self.ell_items:
            self.plot.removeItem(it)
        self.ell_items = []
        spots = [dict(pos=(o.metrics.x, o.metrics.y), brush=OVERLAY_COLORS[i % len(OVERLAY_COLORS)])
                 for i, o in enumerate(overlays)]
        if m is None:
            self.pts.setData(spots)
            self.info.setText("")
            return
        x, y = m.metrics.x, m.metrics.y
        spots.append(dict(pos=(x, y), brush="#000", size=13))
        self.pts.setData(spots)
        html = [f"<h3>Farbort</h3>x = {x:.4f}<br>y = {y:.4f}<br>u′ = {m.metrics.u_prime:.4f}<br>"
                f"v′ = {m.metrics.v_prime:.4f}<br>CCT = {_fmt(m.device.get('cct') or m.metrics.cct)} K<br>"
                f"Duv = {_fmt(m.device.get('duv', m.metrics.duv), '{:+.4f}')}"]
        if self.ellipses:
            name, e = min(self.ellipses.items(), key=lambda kv: (kv[1]["x"] - x) ** 2 + (kv[1]["y"] - y) ** 2)
            for steps, style in ((1, Qt.SolidLine), (3, Qt.DashLine), (5, Qt.DotLine)):
                ex, ey = colorimetry.ellipse_points(e["x"], e["y"], e["g11"], e["g12"], e["g22"], steps)
                it = self.plot.plot(ex, ey, pen=pg.mkPen("#c0392b", width=1.2, style=style))
                self.ell_items.append(it)
            st = colorimetry.sdcm_steps(x, y, e)
            html.append(f"<h3>MacAdam / SDCM</h3>nächstes Zentrum: <b>{name.split('/')[-1]}</b><br>"
                        f"Abstand: <b>{st:.1f} SDCM</b><br>(Ellipsen: 1 / 3 / 5 Stufen)"
                        f"<br>Gerät meldet: {_fmt(m.device.get('sdcm'), '{:.1f}')} SDCM")
        inside = [n for n, q in self.quads.items() if _in_poly(x, y, q[1:])]
        html.append("<h3>ANSI C78.377</h3>" + (f"liegt im Feld <b>{inside[0]}</b>" if inside else "außerhalb aller Nennfelder"))
        self.info.setText("".join(html))
        r = 0.035
        self.plot.setXRange(x - r, x + r)
        self.plot.setYRange(y - r * 0.8, y + r * 0.8)


def _in_poly(x, y, poly):
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi:
            inside = not inside
        j = i
    return inside


# --------------------------------------------------------------------------------------
class CRIView(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        self.plot = pg.PlotWidget()
        style_plot(self.plot)
        self.plot.setYRange(-20, 105)
        self.plot.showGrid(y=True, alpha=0.2)
        self.plot.getAxis("bottom").setTicks([[(i, f"R{i}") for i in range(1, 16)]])
        lay.addWidget(self.plot)
        self.bars = None
        self.calc = pg.ScatterPlotItem(symbol="t", size=10, brush="#000", pen=None)
        self.plot.addItem(self.calc)
        self.texts = []

    def display(self, m):
        for t in self.texts:
            self.plot.removeItem(t)
        self.texts = []
        if m is None:
            return
        vals = list(m.ri_device[:15])
        self.bars = _bars(self.plot, self.bars, np.arange(1, len(vals) + 1), vals,
                          [pg.mkBrush(*c) for c in TCS_RGB[: len(vals)]])
        self.calc.setData(np.arange(1, len(m.metrics.ri) + 1), m.metrics.ri)
        for i, v in enumerate(vals):
            t = pg.TextItem(f"{v:.0f}", anchor=(0.5, 1), color="#888")
            t.setPos(i + 1, max(v, 0) + 1)
            self.plot.addItem(t)
            self.texts.append(t)
        self.plot.setTitle(f"Ra (Gerät) = {_fmt(m.device.get('ra'), '{:.1f}')}  ·  Ra (berechnet) = "
                           f"{_fmt(m.metrics.ra, '{:.1f}')}  ·  ▲ = berechnet aus Spektrum")


# --------------------------------------------------------------------------------------
class TM30View(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        lay = QtWidgets.QHBoxLayout(self)
        self.cvg = pg.PlotWidget(title="Farbvektorgrafik")
        style_plot(self.cvg)
        self.cvg.setAspectLocked(True)
        self.cvg.setXRange(-1.5, 1.5)
        self.cvg.setYRange(-1.5, 1.5)
        self.cvg.hideAxis("bottom")
        self.cvg.hideAxis("left")
        th = np.linspace(0, 2 * np.pi, 200)
        self.cvg.plot(np.cos(th), np.sin(th), pen=pg.mkPen("#666", width=1.5, style=Qt.DashLine))
        for r in (0.8, 1.2):
            self.cvg.plot(r * np.cos(th), r * np.sin(th), pen=pg.mkPen("#bbb", width=0.6, style=Qt.DotLine))
        for j in range(16):
            a = 2 * np.pi * j / 16
            self.cvg.plot([0, 1.45 * np.cos(a)], [0, 1.45 * np.sin(a)], pen=pg.mkPen("#ccc", width=0.5))
        self.test = self.cvg.plot(pen=pg.mkPen("#d22", width=2.2))
        self.arrows = []
        self.dots = pg.ScatterPlotItem(size=8)
        self.cvg.addItem(self.dots)
        lay.addWidget(self.cvg, 5)
        self.side = QtWidgets.QWidget()
        right = QtWidgets.QVBoxLayout(self.side)
        right.setContentsMargins(0, 0, 0, 0)
        self.p_rf = pg.PlotWidget(title="Farbtreue je Farbton Rf,h")
        self.p_rcs = pg.PlotWidget(title="Chromaverschiebung Rcs,h (%)")
        self.p_rhs = pg.PlotWidget(title="Farbtonverschiebung Rhs,h")
        for p in (self.p_rf, self.p_rcs, self.p_rhs):
            style_plot(p)
            p.showGrid(y=True, alpha=0.2)
            p.getAxis("bottom").setTicks([[(i, str(i)) for i in range(1, 17)]])
            right.addWidget(p)
        self.p_rf.setYRange(0, 100)
        self.p_rcs.setYRange(-30, 30)
        self.p_rhs.setYRange(-0.3, 0.3)
        self.b = {}
        lay.addWidget(self.side, 4)

    def display(self, m):
        for a in self.arrows:
            self.cvg.removeItem(a)
        self.arrows = []
        c = m.metrics if m else None
        if not c or not c.tm30_ref_xy:
            self.test.setData([], [])
            self.dots.setData([])
            return
        ref = np.array(c.tm30_ref_xy)
        tst = np.array(c.tm30_test_xy)
        theta = np.arctan2(ref[:, 1], ref[:, 0])
        cr = np.hypot(ref[:, 0], ref[:, 1])
        tx = np.cos(theta) + (tst[:, 0] - ref[:, 0]) / cr
        ty = np.sin(theta) + (tst[:, 1] - ref[:, 1]) / cr
        self.test.setData(np.r_[tx, tx[:1]], np.r_[ty, ty[:1]])
        for j in range(16):
            arr = self.cvg.plot([np.cos(theta[j]), tx[j]], [np.sin(theta[j]), ty[j]],
                                pen=pg.mkPen(TM30_ARROW[j], width=2.4))
            self.arrows.append(arr)
        self.dots.setData(tx, ty, brush=[pg.mkBrush(cc) for cc in TM30_ARROW])
        self.cvg.setTitle(f"TM-30   Rf = {c.tm30_rf:.0f}   Rg = {c.tm30_rg:.0f}   (CCT {_fmt(m.metrics.cct)} K)")
        x = np.arange(1, 17)
        br = [pg.mkBrush(cc) for cc in TM30_ARROW]
        for key, plot, vals in (("rf", self.p_rf, c.tm30_rf_bins), ("rcs", self.p_rcs, c.tm30_rcs),
                                ("rhs", self.p_rhs, c.tm30_rhs)):
            if vals:
                self.b[key] = _bars(plot, self.b.get(key), x, vals, br)


class SwatchView(QtWidgets.QWidget):
    """TM-30 colour samples: left half reference, right half under the test light."""

    def __init__(self):
        super().__init__()
        self.m = None
        self.setMinimumHeight(300)

    def display(self, m):
        self.m = m
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillRect(self.rect(), self.palette().window())
        c = self.m.metrics if self.m else None
        pen = QtGui.QColor(fg_color(self))
        if not c or not c.tm30_sample_rgb_test:
            p.setPen(pen)
            p.drawText(self.rect(), Qt.AlignCenter, "Keine TM-30-Daten")
            return
        W, H = self.width(), self.height()
        p.setPen(pen)
        p.drawText(12, 22, "16 Farbtonsegmente (oben: Referenz · unten: Messung)")
        bw = (W - 24) / 16
        for j in range(16):
            for k, rgb in enumerate((c.tm30_bin_rgb_ref[j], c.tm30_bin_rgb_test[j])):
                p.fillRect(QtCore.QRectF(12 + j * bw, 32 + k * 36, bw - 2, 34), QtGui.QColor.fromRgbF(*rgb))
            p.drawText(QtCore.QRectF(12 + j * bw, 104, bw, 14), Qt.AlignCenter, str(j + 1))
        p.drawText(12, 140, "99 Farbproben (linke Hälfte: Referenz · rechte Hälfte: Messung) · Zahl = Rf der Probe")
        cols = 17
        rows = int(math.ceil(len(c.tm30_sample_rgb_test) / cols))
        size = min((W - 24) / cols, (H - 155) / max(rows, 1))
        f = p.font()
        f.setPointSizeF(max(7.0, size / 6))
        p.setFont(f)
        for i, (t, r) in enumerate(zip(c.tm30_sample_rgb_test, c.tm30_sample_rgb_ref)):
            x = 12 + (i % cols) * size
            y = 150 + (i // cols) * size
            p.fillRect(QtCore.QRectF(x, y, size / 2, size - 3), QtGui.QColor.fromRgbF(*r))
            p.fillRect(QtCore.QRectF(x + size / 2, y, size / 2 - 3, size - 3), QtGui.QColor.fromRgbF(*t))
            if c.tm30_rf_samples:
                rf = c.tm30_rf_samples[i]
                lum = 0.3 * t[0] + 0.59 * t[1] + 0.11 * t[2]
                p.setPen(QtGui.QColor("#000" if lum > 0.55 else "#fff"))
                p.drawText(QtCore.QRectF(x, y + size - 3 - size / 3, size - 3, size / 3), Qt.AlignCenter, f"{rf:.0f}")
        p.end()


# --------------------------------------------------------------------------------------
def _colorchecker_rgb():
    try:
        import colour
        cc = colour.CCS_COLOURCHECKERS["ColorChecker24 - After November 2014"]
        out = []
        for name, xyY in cc.data.items():
            rgb = colour.XYZ_to_sRGB(colour.xyY_to_XYZ(xyY), illuminant=cc.illuminant)
            out.append((name, tuple(float(v) for v in np.clip(rgb, 0, 1))))
        return out
    except Exception:
        return [(f"#{i + 1}", (0.5, 0.5, 0.5)) for i in range(24)]


class TLCIView(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        self.title = QtWidgets.QLabel()
        self.title.setTextFormat(Qt.RichText)
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        self.plot = pg.PlotWidget(title="ΔE (CIEDE2000) je ColorChecker-Feld – Kamera-Modell EBU Tech 3355")
        style_plot(self.plot)
        self.plot.showGrid(y=True, alpha=0.2)
        lay.addWidget(self.plot, 1)
        self.cc = _colorchecker_rgb()[:18]
        self.plot.getAxis("bottom").setTicks([[(i + 1, str(i + 1)) for i in range(18)]])
        self.bars = None

    def display(self, m):
        c = m.metrics if m else None
        if not c or c.tlci is None:
            self.title.setText("<i>TLCI nicht verfügbar (Spektrum muss 380–760 nm abdecken).</i>")
            return
        q = c.tlci
        verdict = ("keine Korrektur nötig" if q >= 85 else "geringe Korrektur nötig" if q >= 75 else
                   "Korrektur erforderlich" if q >= 50 else "für Kamera ungeeignet")
        self.title.setText(f"<h2>TLCI-2012 = {q:.0f}</h2>Einstufung nach EBU: <b>{verdict}</b> "
                           f"&nbsp;·&nbsp; Ra {_fmt(m.device.get('ra'), '{:.0f}')} &nbsp;·&nbsp; "
                           f"TM-30 Rf {_fmt(c.tm30_rf)} &nbsp;·&nbsp; SSI {_fmt(c.ssi)}")
        de = [v if v is not None else 0 for v in c.tlci_de[:18]]
        self.bars = _bars(self.plot, self.bars, np.arange(1, len(de) + 1), de,
                          [pg.mkBrush(*(int(255 * v) for v in rgb)) for _, rgb in self.cc[: len(de)]])
        self.plot.getAxis("bottom").setTicks([[(i + 1, f"{i + 1}\n{self.cc[i][0][:10]}") for i in range(len(de))]])


# --------------------------------------------------------------------------------------
class TimeSeriesView(QtWidgets.QWidget):
    METRICS = [("Lux", lambda m: m.device.get("lux"), "lx"),
               ("CCT", lambda m: m.device.get("cct"), "K"),
               ("Duv", lambda m: m.device.get("duv"), ""),
               ("Ra", lambda m: m.device.get("ra"), ""),
               ("R9", lambda m: m.ri_device[8] if len(m.ri_device) > 8 else None, ""),
               ("TM-30 Rf", lambda m: m.metrics.tm30_rf, ""),
               ("TLCI", lambda m: m.metrics.tlci, ""),
               ("SSI", lambda m: m.metrics.ssi, ""),
               ("x", lambda m: m.device.get("x"), ""),
               ("y", lambda m: m.device.get("y"), "")]
    STD = {"Lux": "lux", "CCT": "cct", "Duv": "duv", "Ra": "ra", "x": "x", "y": "y"}

    def __init__(self):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Zeitreihe:"))
        self.scope = QtWidgets.QComboBox()
        row.addWidget(self.scope, 1)
        row.addWidget(QtWidgets.QLabel("Werte:"))
        self.checks = {}
        for name, _, _ in self.METRICS:
            cb = QtWidgets.QCheckBox(name)
            cb.setChecked(name in ("Lux", "CCT", "Duv", "Ra"))
            cb.toggled.connect(self.redraw)
            self.checks[name] = cb
            row.addWidget(cb)
        lay.addLayout(row)
        self.stats = QtWidgets.QLabel()
        self.stats.setTextFormat(Qt.RichText)
        lay.addWidget(self.stats)
        self.area = pg.GraphicsLayoutWidget()
        lay.addWidget(self.area, 1)
        self.scope.currentIndexChanged.connect(self.redraw)
        self.groups = {}

    def set_groups(self, groups: dict):
        """groups: label -> list of Measurements (chronological)."""
        cur = self.scope.currentText()
        self.groups = groups
        self.scope.blockSignals(True)
        self.scope.clear()
        self.scope.addItems(list(groups))
        i = self.scope.findText(cur)
        self.scope.setCurrentIndex(i if i >= 0 else 0)
        self.scope.blockSignals(False)
        self.redraw()

    def redraw(self, *_):
        self.area.clear()
        self.area.setBackground("#1e1e1e" if is_dark(self) else "#ffffff")
        ms = self.groups.get(self.scope.currentText(), [])
        if len(ms) < 1:
            self.stats.setText("<i>Keine Messungen. Die Konstantmessung erzeugt hier automatisch eine Zeitreihe.</i>")
            return
        t = []
        for m in ms:
            try:
                t.append(_dt.datetime.strptime(m.timestamp, "%Y-%m-%d %H:%M:%S").timestamp())
            except ValueError:
                t.append(float(len(t)))
        t = np.array(t)
        sel = [mt for mt in self.METRICS if self.checks[mt[0]].isChecked()]
        first = None
        lines = []
        for i, (name, fn, unit) in enumerate(sel):
            vals = np.array([fn(m) if fn(m) is not None else np.nan for m in ms], dtype=float)
            p = self.area.addPlot(row=i, col=0, axisItems={"bottom": pg.DateAxisItem()})
            p.setLabel("left", name, units=unit)
            p.getAxis("left").enableAutoSIPrefix(False)
            p.showGrid(x=True, y=True, alpha=0.2)
            color = OVERLAY_COLORS[i % len(OVERLAY_COLORS)]
            p.plot(t, vals, pen=pg.mkPen(color, width=1.6), symbol="o", symbolSize=5, symbolBrush=color)
            key = self.STD.get(name)
            if key:
                err = np.array([((m.extra.get("avg") or {}).get(key) or {}).get("std", 0) for m in ms], dtype=float)
                if np.any(err > 0):
                    p.addItem(pg.ErrorBarItem(x=t, y=vals, top=err, bottom=err, beam=0, pen=pg.mkPen(color, width=1)))
            if first is None:
                first = p
            else:
                p.setXLink(first)
            ok = vals[np.isfinite(vals)]
            if len(ok):
                drift = ok[-1] - ok[0]
                lines.append(f"<b>{name}</b>: Ø {ok.mean():.4g} · σ {ok.std():.3g} · "
                             f"min {ok.min():.4g} · max {ok.max():.4g} · Drift {drift:+.3g}")
        dur = t[-1] - t[0] if len(t) > 1 else 0
        self.stats.setText(f"{len(ms)} Messungen über {dur / 60:.1f} min<br>" + "<br>".join(lines))


# --------------------------------------------------------------------------------------
class CompareView(QtWidgets.QWidget):
    ROWS = [("Licht", lambda m: m.meta.get("light", ""), None),
            ("Zeit", lambda m: m.timestamp, None),
            ("Mittel aus", lambda m: m.n_avg, None),
            ("Lux", lambda m: m.device.get("lux"), "{:.1f}"),
            ("CCT (K)", lambda m: m.device.get("cct"), "{:.0f}"),
            ("Duv", lambda m: m.device.get("duv"), "{:+.4f}"),
            ("x", lambda m: m.device.get("x"), "{:.4f}"),
            ("y", lambda m: m.device.get("y"), "{:.4f}"),
            ("Ra", lambda m: m.device.get("ra"), "{:.1f}"),
            ("R9", lambda m: m.ri_device[8] if len(m.ri_device) > 8 else None, "{:.0f}"),
            ("R12", lambda m: m.ri_device[11] if len(m.ri_device) > 11 else None, "{:.0f}"),
            ("TM-30 Rf", lambda m: m.metrics.tm30_rf, "{:.0f}"),
            ("TM-30 Rg", lambda m: m.metrics.tm30_rg, "{:.0f}"),
            ("SSI (eigene CCT)", lambda m: m.metrics.ssi, "{:.0f}"),
            ("TLCI", lambda m: m.metrics.tlci, "{:.0f}"),
            ("Peak (nm)", lambda m: m.device.get("peak_wl"), "{:.1f}"),
            ("SDCM", lambda m: m.device.get("sdcm"), "{:.1f}"),
            ("PPFD", lambda m: m.metrics.ppfd, "{:.2f}")]

    def __init__(self):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("Aktuelle Messung (Spalte 1) gegen alle mit Haken markierten Messungen. "
                                       "SSI/TLMF zeigen, wie gut die Leuchten spektral bzw. auf der Kamera zusammenpassen."))
        self.table = QtWidgets.QTableWidget()
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        lay.addWidget(self.table, 1)

    def display(self, m, overlays):
        ms = ([m] if m else []) + list(overlays)
        rows = list(self.ROWS)
        if m is not None:
            rows += [("SSI zu Spalte 1", lambda o, m=m: colorimetry.ssi_between(o.wavelengths, o.spectrum_w, m.wavelengths, m.spectrum_w), "{:.0f}"),
                     ("TLMF zu Spalte 1", lambda o, m=m: colorimetry.tlmf(o.wavelengths, o.spectrum_w, m.wavelengths, m.spectrum_w), "{:.0f}"),
                     ("Δu′v′ zu Spalte 1", lambda o, m=m: math.hypot(o.metrics.u_prime - m.metrics.u_prime, o.metrics.v_prime - m.metrics.v_prime), "{:.4f}")]
        self.table.setColumnCount(len(ms))
        self.table.setRowCount(len(rows))
        self.table.setHorizontalHeaderLabels([x.name for x in ms])
        self.table.setVerticalHeaderLabels([r[0] for r in rows])
        for j, x in enumerate(ms):
            for i, (_, fn, fmt) in enumerate(rows):
                try:
                    v = fn(x)
                except Exception:
                    v = None
                txt = "" if v is None else (fmt.format(v) if fmt and isinstance(v, (int, float)) else str(v))
                it = QtWidgets.QTableWidgetItem(txt)
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(i, j, it)
        self.table.resizeColumnsToContents()


# --------------------------------------------------------------------------------------
class ExposureView(QtWidgets.QWidget):
    """Incident-light exposure + colour-correction helper for photo/film work."""

    SHUTTERS = ["1/8000", "1/4000", "1/2000", "1/1000", "1/500", "1/250", "1/125", "1/100", "1/60",
                "1/50", "1/48", "1/30", "1/25", "1/15", "1/8", "1/4", "1/2", "1"]

    def __init__(self, settings: QtCore.QSettings):
        super().__init__()
        self.settings = settings
        self.m: Optional[Measurement] = None
        form = QtWidgets.QFormLayout()
        self.iso = QtWidgets.QComboBox()
        self.iso.setEditable(True)
        self.iso.addItems(["50", "100", "200", "400", "640", "800", "1600", "3200", "6400", "12800"])
        self.iso.setCurrentText(settings.value("iso", "800"))
        self.shutter_mode = QtWidgets.QComboBox()
        self.shutter_mode.addItems(["Verschlusszeit", "Film: fps + Umlaufblende"])
        self.shutter = QtWidgets.QComboBox()
        self.shutter.addItems(self.SHUTTERS)
        self.shutter.setCurrentText(settings.value("shutter", "1/50"))
        self.fps = QtWidgets.QDoubleSpinBox()
        self.fps.setRange(1, 240)
        self.fps.setValue(float(settings.value("fps", 25)))
        self.angle = QtWidgets.QDoubleSpinBox()
        self.angle.setRange(1, 360)
        self.angle.setValue(float(settings.value("angle", 180)))
        self.target = QtWidgets.QComboBox()
        self.target.addItems(["3200", "4300", "5600", "6500"])
        self.target.setEditable(True)
        self.target.setCurrentText(settings.value("target_cct", "5600"))
        self.calib = QtWidgets.QDoubleSpinBox()
        self.calib.setRange(200, 400)
        self.calib.setValue(float(settings.value("C", 250)))
        self.calib.setToolTip("Kalibrierkonstante C für Flachkalotte (250 – Sekonic/Minolta-Standard; 330 für Kugelkalotte)")
        form.addRow("ISO", self.iso)
        form.addRow("Modus", self.shutter_mode)
        form.addRow("Verschlusszeit", self.shutter)
        form.addRow("Bildrate (fps)", self.fps)
        form.addRow("Umlaufblende (°)", self.angle)
        form.addRow("Ziel-Farbtemperatur (K)", self.target)
        form.addRow("Messkonstante C", self.calib)
        self.out = QtWidgets.QLabel()
        self.out.setTextFormat(Qt.RichText)
        self.out.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.out.setWordWrap(True)
        self.out.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay = QtWidgets.QHBoxLayout(self)
        left = QtWidgets.QWidget()
        left.setLayout(form)
        left.setMaximumWidth(360)
        lay.addWidget(left)
        lay.addWidget(self.out, 1)
        for w in (self.iso, self.shutter, self.target):
            w.currentTextChanged.connect(self.update_view)
        for w in (self.fps, self.angle, self.calib):
            w.valueChanged.connect(self.update_view)
        self.shutter_mode.currentIndexChanged.connect(self.update_view)

    def exposure_time(self) -> float:
        if self.shutter_mode.currentIndex() == 1:
            return self.angle.value() / 360.0 / self.fps.value()
        s = self.shutter.currentText()
        if "/" in s:
            a, b = s.split("/")
            return float(a) / float(b)
        return float(s)

    def display(self, m):
        self.m = m
        self.update_view()

    def _filter_html(self, cct, duv, target) -> str:
        """CTO/CTB for the colour temperature + Plus/Minus Green for Duv (CC as in the LED Evaluator)."""
        rows, pack = [], []
        if cct and cct > 0:
            ct = ct_correction(cct, target)
            shift, rest = ct["shift"], ct["rest"]
            pack += ct["gels"]
            rows.append(("Farbtemperatur",
                         f"{cct:.0f} K → {target:.0f} K: <b>{shift:+.0f} mired</b> "
                         f"({ct['direction']} machen)",
                         f"<b>{ct['short']}</b>" + (f" ({ct['gel_mired']:+.0f} mired)" if ct["gels"] else "")
                         + f"<br><small>Rest {rest:+.0f} mired · {mired_quality(abs(rest))}</small>"))
            cct_set = (self.m.meta or {}).get("cct_set")
            if cct_set:
                d = 1e6 / cct - 1e6 / cct_set
                rows.append(("Abweichung Soll-CCT", f"{cct:.0f} K statt {cct_set} K: <b>{d:+.1f} mired</b>",
                             f"Bewertung (Evaluator): <b>{mired_quality(abs(d))}</b>"))
        if duv is not None:
            g = gm_correction(duv)
            cast = ("Grünstich" if duv > 0 else "Magentastich") if abs(g["cc"]) >= 0.05 else "neutral"
            if g["gels"]:
                pack += g["gels"]
                fix = "<b>" + " + ".join(g["gels"]) + "</b>" + f" (CC{g['gel_cc']:.1f})"
            else:
                fix = "<b>kein G/M-Filter nötig</b>"
            rows.append(("Grün / Magenta",
                         f"Duv {duv:+.4f} ({duv_quality(abs(duv))}) ≈ <b>{g['label']}</b> – {cast}",
                         fix + f"<br><small>Rest CC{abs(g['residual_cc']):.1f} · CC-Bewertung (Evaluator): "
                               f"{cc_quality(g['cc_abs'])}</small>"))
        if not rows:
            return ""
        fg = fg_color(self)
        tr = "".join(f"<tr><td style='padding:4px 12px 4px 0;color:#888'>{a}</td>"
                     f"<td style='padding:4px 12px 4px 0'>{b}</td><td style='padding:4px 0'>{c}</td></tr>"
                     for a, b, c in rows)
        out = [f"<h3>Farbkorrektur auf {target:.0f} K</h3>",
               f"<table style='color:{fg}' cellspacing='0'><tr><th align='left'></th>"
               f"<th align='left' style='padding-right:12px'>Messung</th><th align='left'>Filter</th></tr>{tr}</table>"]
        out.append(f"<p><b>Filterpaket:</b> {' + '.join(pack) if pack else 'kein Filter nötig'}</p>")
        out.append("<p><small>Grün/Magenta-Umrechnung wie im LED Evaluator: |Duv| 0,004 ≈ CC035 ≈ 1/8 Plus/Minus "
                   "Green (CC035 · CC075 · CC15 · CC30 = 1/8 · 1/4 · 1/2 · voll). Positives Duv = Grünstich → "
                   "Minus Green (magenta), negatives Duv = Magentastich → Plus Green. Fotografische Näherung: "
                   "die tatsächliche Wirkung hängt vom Spektrum und vom Kamerasystem ab.</small></p>")
        return "".join(out)

    def update_view(self, *_):
        film = self.shutter_mode.currentIndex() == 1
        self.shutter.setEnabled(not film)
        self.fps.setEnabled(film)
        self.angle.setEnabled(film)
        for k, w in (("iso", self.iso), ("shutter", self.shutter), ("target_cct", self.target)):
            self.settings.setValue(k, w.currentText())
        self.settings.setValue("fps", self.fps.value())
        self.settings.setValue("angle", self.angle.value())
        self.settings.setValue("C", self.calib.value())
        if self.m is None:
            self.out.setText("<i>Noch keine Messung.</i>")
            return
        try:
            iso = float(self.iso.currentText())
            target = float(self.target.currentText())
        except ValueError:
            return
        lux = self.m.device.get("lux") or self.m.metrics.lux
        t = self.exposure_time()
        C = self.calib.value()
        html = []
        if lux and lux > 0:
            n = math.sqrt(lux * t * iso / C)
            ev100 = math.log2(lux * 100 / C)
            stops = [1, 1.4, 2, 2.8, 4, 5.6, 8, 11, 16, 22, 32]
            near = min(stops, key=lambda s: abs(math.log2(s / n)))
            html.append(f"<h2>Blende f/{n:.1f}</h2>")
            html.append(f"<p>nächste volle Blende f/{near:g} ({2 * math.log2(n / near):+.1f} EV)<br>"
                        f"EV₁₀₀ = {ev100:.2f} &nbsp;·&nbsp; Belichtungszeit {t * 1000:.2f} ms &nbsp;·&nbsp; {lux:.0f} lx</p>")
        cct = self.m.device.get("cct") or self.m.metrics.cct
        duv = self.m.device.get("duv", self.m.metrics.duv)
        html.append(self._filter_html(cct, duv, target))
        ri = self.m.ri_device
        ra = self.m.device.get("ra")
        c = self.m.metrics
        if ra is not None and len(ri) > 8:
            verdict = ("sehr gut" if ra >= 95 and ri[8] >= 90 else "gut" if ra >= 90 and ri[8] >= 50
                       else "eingeschränkt" if ra >= 80 else "schlecht")
            html.append(f"<p>Farbwiedergabe für Foto/Film: <b>{verdict}</b> (Ra {ra:.0f}, R9 {ri[8]:.0f}"
                        + (f", TM-30 Rf {c.tm30_rf:.0f}" if c.tm30_rf else "")
                        + (f", TLCI {c.tlci:.0f}" if c.tlci else "")
                        + (f", SSI {c.ssi:.0f} gegen {c.ssi_ref_label}" if c.ssi else "") + ")</p>")
        self.out.setText("".join(html))


# --------------------------------------------------------------------------------------
GOOD, OKAY, WARN, BAD = "#2e9d4e", "#8fb03a", "#d98a0b", "#d33b3b"


def _tone(v, good, ok, warn=None):
    """Colour for a 'higher is better' value."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if v >= good:
        return GOOD
    if v >= ok:
        return OKAY
    return WARN if warn is None or v >= warn else BAD


_QUAL_TONE = {"Sehr gut": GOOD, "Gut": GOOD, "Okay": OKAY, "Mäßig": WARN, "Genügend": WARN,
              "Nicht gut": WARN, "Ungenügend": BAD, "Schlecht": BAD}


def _wavelength_brush(x0=380, x1=780, alpha=200):
    grad = QtGui.QLinearGradient(x0, 0, x1, 0)
    for w in range(x0, x1 + 1, 10):
        r, g, b = colorimetry.wavelength_rgb(w)
        grad.setColorAt((w - x0) / (x1 - x0), QtGui.QColor(r, g, b, alpha))
    return QtGui.QBrush(grad)


class BigValue(QtWidgets.QFrame):
    """Cockpit read-out: caption, large number, small line below; the number can be colour-coded."""

    def __init__(self, title: str, unit: str = "", big: bool = True):
        super().__init__()
        self.setObjectName("ckTile")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(0)
        t = QtWidgets.QLabel(title)
        t.setObjectName("ckTitle")
        self.v = QtWidgets.QLabel("–")
        self.v.setObjectName("ckValue" if big else "ckValueSmall")
        self.u = QtWidgets.QLabel(unit)
        self.u.setObjectName("ckUnit")
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(self.v)
        row.addWidget(self.u, 0, Qt.AlignBottom)
        row.addStretch()
        self.sub = QtWidgets.QLabel("")
        self.sub.setObjectName("ckSub")
        self.sub.setTextFormat(Qt.RichText)
        lay.addWidget(t)
        lay.addLayout(row)
        lay.addWidget(self.sub)

    def set(self, text: str, sub: str = "", color: Optional[str] = None, tip: str = ""):
        self.v.setText(text)
        self.v.setStyleSheet(f"color: {color};" if color else "")
        self.sub.setText(sub)
        self.setToolTip(tip)


class CockpitView(QtWidgets.QWidget):
    """Everything at a glance (like a light-meter screen) plus the gels needed to match a target."""

    def __init__(self, settings: QtCore.QSettings, exposure: "ExposureView"):
        super().__init__()
        self.settings = settings
        self.expo = exposure
        self.m: Optional[Measurement] = None
        self.target_light: Optional[Measurement] = None
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(6)

        grid = QtWidgets.QGridLayout()
        grid.setSpacing(6)
        self.t = {}
        for i, (k, title, unit, big) in enumerate((
                ("cct", "Farbtemperatur", "K", True), ("duv", "Duv · Grün/Magenta", "", True),
                ("lux", "Beleuchtungsstärke", "lx", True), ("f", "Blende", "", True),
                ("peak", "Peak", "nm", True),
                ("ra", "CRI Ra", "", False), ("r9", "R9 (Rot)", "", False), ("tlci", "TLCI", "", False),
                ("tm30", "TM-30 Rf / Rg", "", False), ("ssi", "SSI", "", False))):
            self.t[k] = BigValue(title, unit, big)
            grid.addWidget(self.t[k], i // 5, i % 5)
        lay.addLayout(grid)

        vs = QtWidgets.QSplitter(Qt.Vertical)
        top = QtWidgets.QSplitter(Qt.Horizontal)
        self.spec = pg.PlotWidget()
        style_plot(self.spec)
        self.spec.setLabel("bottom", "Wellenlänge", units="nm")
        self.spec.showGrid(x=True, y=True, alpha=0.15)
        self.spec.setXRange(380, 780)
        self.spec.setYRange(0, 1.05)
        self.spec.hideAxis("left")
        self.spec_curve = pg.PlotCurveItem(pen=pg.mkPen("#222", width=1.6), fillLevel=0, brush=_wavelength_brush())
        self.spec.addItem(self.spec_curve)
        self.spec_target = pg.PlotCurveItem(pen=pg.mkPen("#888", width=1.4, style=Qt.DashLine))
        self.spec.addItem(self.spec_target)
        top.addWidget(self.spec)
        self.chroma = ChromaDetailView()
        self.chroma.info.hide()
        self.chroma.layout().setContentsMargins(0, 0, 0, 0)
        self.target_pt = pg.ScatterPlotItem(size=16, symbol="star", brush="#ffcc00", pen=pg.mkPen("#000", width=1))
        self.target_line = pg.PlotCurveItem(pen=pg.mkPen("#ffcc00", width=2, style=Qt.DashLine))
        self.chroma.plot.addItem(self.target_line)
        self.chroma.plot.addItem(self.target_pt)
        top.addWidget(self.chroma)
        top.setSizes([600, 400])
        vs.addWidget(top)

        bottom = QtWidgets.QSplitter(Qt.Horizontal)
        self.cri = CRIView()
        self.cri.layout().setContentsMargins(0, 0, 0, 0)
        bottom.addWidget(self.cri)
        self.tm30 = TM30View()
        self.tm30.side.hide()
        self.tm30.layout().setContentsMargins(0, 0, 0, 0)
        bottom.addWidget(self.tm30)

        box = QtWidgets.QFrame()
        box.setObjectName("ckTile")
        bl = QtWidgets.QVBoxLayout(box)
        bl.setContentsMargins(10, 8, 10, 8)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("<b>Angleichen an</b>"))
        self.target_mode = QtWidgets.QComboBox()
        self.target_mode.addItems(["Farbtemperatur", "Referenzlicht"])
        self.target_mode.setCurrentIndex(int(settings.value("cockpit_target_mode", 0)))
        self.target_cct = QtWidgets.QComboBox()
        self.target_cct.setEditable(True)
        self.target_cct.addItems(["2700", "3200", "4300", "5600", "6500"])
        self.target_cct.setCurrentText(str(settings.value("cockpit_target_cct", "5600")))
        self.target_cct.setMaximumWidth(80)
        row.addWidget(self.target_mode)
        row.addWidget(self.target_cct)
        row.addWidget(QtWidgets.QLabel("K"))
        row.addStretch()
        bl.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.btn_target = QtWidgets.QPushButton("Aktuelles Licht als Ziel")
        self.btn_target.setToolTip("Erst das Licht messen, an das angeglichen werden soll (z. B. das Führungslicht), "
                                   "dann hier klicken. Danach das anzupassende Licht messen.")
        self.target_name = QtWidgets.QLabel("")
        self.target_name.setObjectName("ckSub")
        row.addWidget(self.btn_target)
        row.addWidget(self.target_name, 1)
        bl.addLayout(row)
        self.out = QtWidgets.QLabel()
        self.out.setTextFormat(Qt.RichText)
        self.out.setWordWrap(True)
        self.out.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.out.setTextInteractionFlags(Qt.TextSelectableByMouse)
        sc = QtWidgets.QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QtWidgets.QFrame.NoFrame)
        sc.setWidget(self.out)
        bl.addWidget(sc, 1)
        bottom.addWidget(box)
        bottom.setSizes([300, 260, 440])
        vs.addWidget(bottom)
        vs.setSizes([330, 330])
        lay.addWidget(vs, 1)

        self.btn_big = QtWidgets.QPushButton("Großansicht")
        self.btn_big.setCheckable(True)
        self.btn_big.setToolTip("Seitenleisten ausblenden, damit das Cockpit den ganzen Platz bekommt")
        row = QtWidgets.QHBoxLayout()
        row.addStretch()
        row.addWidget(self.btn_big)
        lay.addLayout(row)

        self.target_mode.currentIndexChanged.connect(self._target_changed)
        self.target_cct.currentTextChanged.connect(self._target_changed)
        self._target_changed()

    # ----------------------------------------------------------------------------------
    def set_target_light(self, m: Optional[Measurement]):
        if m is None:
            return
        import copy
        self.target_light = copy.deepcopy(m)
        self.target_mode.setCurrentIndex(1)
        self._target_changed()

    def _target_changed(self, *_):
        light = self.target_mode.currentIndex() == 1
        self.target_cct.setEnabled(not light)
        self.settings.setValue("cockpit_target_mode", self.target_mode.currentIndex())
        self.settings.setValue("cockpit_target_cct", self.target_cct.currentText())
        tl = self.target_light
        if light:
            self.target_name.setText(f"Ziel: <b>{tl.meta.get('light') or tl.name}</b>" if tl
                                     else "<i>noch kein Ziellicht gewählt</i>")
        else:
            self.target_name.setText("")
        self.display(self.m)

    def _target(self):
        """(label, cct, duv, Measurement or None) of the current target, or None."""
        if self.target_mode.currentIndex() == 1:
            tl = self.target_light
            if tl is None or not filters.cct_of(tl):
                return None
            return (tl.meta.get("light") or tl.name, filters.cct_of(tl), filters.duv_of(tl) or 0.0, tl)
        try:
            t = float(self.target_cct.currentText().replace(",", "."))
        except ValueError:
            return None
        return (f"{t:.0f} K", t, 0.0, None) if 1000 <= t <= 25000 else None

    # ----------------------------------------------------------------------------------
    def display(self, m, overlays=None):
        self.m = m
        tgt = self._target()
        self._tiles(m, tgt)
        self._plots(m, tgt)
        self.out.setText(self._filter_html(m, tgt))

    def _tiles(self, m, tgt):
        if m is None:
            for t in self.t.values():
                t.set("–")
            return
        d, c = m.device, m.metrics
        cct, duv = filters.cct_of(m), filters.duv_of(m)
        sub = ""
        if cct and tgt:
            shift = 1e6 / tgt[1] - 1e6 / cct
            sub = f"Ziel {tgt[1]:.0f} K: {shift:+.0f} mired"
        self.t["cct"].set(_fmt(cct), sub)
        if duv is not None:
            g = gm_correction(duv)
            cast = ("grünlich" if duv > 0 else "magenta") if g["cc_abs"] >= 0.05 else "neutral"
            q = duv_quality(abs(duv))
            self.t["duv"].set(f"{duv:+.4f}", f"{g['label']} · {cast} · {q}", _QUAL_TONE.get(q))
        else:
            self.t["duv"].set("–")
        lux = d.get("lux") or c.lux
        if lux:
            self.t["lux"].set(f"{lux:,.0f}".replace(",", "."),
                              f"EV₁₀₀ {math.log2(lux * 100 / self.expo.calib.value()):.1f} · {lux / 10.764:.0f} fc")
            try:
                iso = float(self.expo.iso.currentText())
                tt = self.expo.exposure_time()
                n = math.sqrt(lux * tt * iso / self.expo.calib.value())
                shutter = (self.expo.shutter.currentText() if self.expo.shutter_mode.currentIndex() == 0
                           else f"{self.expo.fps.value():g} fps / {self.expo.angle.value():g}°")
                self.t["f"].set(f"f/{n:.1f}", f"ISO {iso:g} · {shutter}",
                                tip="Einstellungen im Reiter „Belichtung & Filter“")
            except (ValueError, ZeroDivisionError):
                self.t["f"].set("–")
        else:
            self.t["lux"].set("–")
            self.t["f"].set("–")
        pk = d.get("peak_wl") or c.peak_wl
        self.t["peak"].set(_fmt(pk), f"dominant {_fmt(d.get('dominant_wl') or c.dominant_wl)} nm"
                           + (f" · FWHM {c.fwhm:.0f} nm" if c.fwhm else ""))
        ra = d.get("ra")
        self.t["ra"].set(_fmt(ra, "{:.1f}"), f"berechnet {_fmt(c.ra, '{:.1f}')}", _tone(ra, 95, 90, 80))
        r9 = m.ri_device[8] if len(m.ri_device) > 8 else None
        r12 = m.ri_device[11] if len(m.ri_device) > 11 else None
        self.t["r9"].set(_fmt(r9), f"R12 Blau {_fmt(r12)}", _tone(r9, 90, 75, 50))
        q = c.tlci
        verdict = ("" if q is None else "keine Korrektur" if q >= 85 else "geringe Korrektur" if q >= 75
                   else "Korrektur nötig" if q >= 50 else "ungeeignet")
        self.t["tlci"].set(_fmt(q), verdict, _tone(q, 90, 85, 75))
        self.t["tm30"].set(f"{_fmt(c.tm30_rf)} / {_fmt(c.tm30_rg)}",
                           "Rg über 100: Farben gesättigter" if (c.tm30_rg or 100) > 102 else
                           "Rg unter 100: Farben blasser" if (c.tm30_rg or 100) < 98 else "Sättigung neutral",
                           _tone(c.tm30_rf, 90, 85, 75))
        self.t["ssi"].set(_fmt(c.ssi), f"gegen {c.ssi_ref_label}" if c.ssi_ref_label else "", _tone(c.ssi, 80, 70, 60))

    def _plots(self, m, tgt):
        self.spec_curve.setPen(pg.mkPen(fg_color(self), width=1.6))
        if m is None:
            self.spec_curve.setData([], [])
            self.spec_target.setData([], [])
            self.chroma.display(None, [])
            self.cri.display(None)
            self.tm30.display(None)
            self.target_pt.setData([])
            self.target_line.setData([], [])
            return
        s = np.asarray(m.spectrum_w, float)
        self.spec_curve.setData(m.wavelengths, s / (s.max() or 1))
        tl = tgt[3] if tgt else None
        if tl is not None:
            ts = np.asarray(tl.spectrum_w, float)
            self.spec_target.setData(tl.wavelengths, ts / (ts.max() or 1))
        else:
            self.spec_target.setData([], [])
        self.chroma.display(m, [])
        self.cri.display(m)
        self.cri.plot.setTitle("")
        self.tm30.display(m)
        if tgt:
            txy = (tl.metrics.x, tl.metrics.y) if tl is not None else tuple(colorimetry.isotherm_xy(tgt[1], 0.0))
            x, y = m.metrics.x, m.metrics.y
            self.target_pt.setData([txy[0]], [txy[1]])
            self.target_line.setData([x, txy[0]], [y, txy[1]])
            r = max(0.035, 0.6 * max(abs(txy[0] - x), abs(txy[1] - y)) + 0.01)
            cx, cy = (x + txy[0]) / 2, (y + txy[1]) / 2
            self.chroma.plot.setXRange(cx - r, cx + r)
            self.chroma.plot.setYRange(cy - r * 0.8, cy + r * 0.8)
        else:
            self.target_pt.setData([])
            self.target_line.setData([], [])

    def _filter_html(self, m, tgt) -> str:
        if self.target_mode.currentIndex() == 1 and self.target_light is None:
            return ("<p><b>So gleichst du zwei Lichter an:</b><br>1. Das Ziellicht (z. B. Führungslicht) messen.<br>"
                    "2. <i>Aktuelles Licht als Ziel</i> klicken.<br>3. Das anzupassende Licht messen – "
                    "am besten im Modus <b>Konstant</b>, dann siehst du jede Änderung sofort.</p>")
        if m is None or tgt is None:
            return "<i>Noch keine Messung.</i>"
        cct, duv = filters.cct_of(m), filters.duv_of(m)
        if not cct:
            return "<i>Keine Farbtemperatur messbar.</i>"
        name, t_cct, t_duv, tl = tgt
        plan = filters.match_plan(cct, duv, t_cct, t_duv)
        fg = fg_color(self)
        rows = []
        ct = plan["ct"]
        if ct:
            rows.append(("Farbtemperatur", f"{cct:.0f} → {t_cct:.0f} K<br><b>{ct['shift']:+.0f} mired</b> ({ct['direction']})",
                         f"<b>{ct['short']}</b><br><small>Rest {ct['rest']:+.0f} mired · {mired_quality(abs(ct['rest']))}</small>"))
        g = plan["gm"]
        if g:
            fix = "<b>" + " + ".join(g["gels"]) + "</b>" if g["gels"] else "<b>kein G/M-Filter</b>"
            what = "Duv" if tl is None else "ΔDuv zum Ziel"
            rows.append(("Grün / Magenta", f"{what} {duv - t_duv:+.4f}<br>≈ {g['label']}",
                         fix + f"<br><small>Rest CC{abs(g['residual_cc']):.1f} · {cc_quality(abs(g['residual_cc']))}</small>"))
        tr = "".join(f"<tr><td style='padding:3px 10px 3px 0;color:#888'>{a}</td>"
                     f"<td style='padding:3px 10px 3px 0'>{b}</td><td style='padding:3px 0'>{c}</td></tr>"
                     for a, b, c in rows)
        ok_txt = f"<span style='color:{GOOD}'>passt – kein Filter nötig</span>"
        pack = " + ".join(plan["pack"]) if plan["pack"] else ok_txt
        html = [f"<table style='color:{fg}' cellspacing='0'>{tr}</table>",
                f"<p style='font-size:15px'><b>Filterpaket:</b> {pack}</p>"]
        dm = abs(ct["shift"]) if ct else 0
        dcc = abs(duv_to_cc_safe(duv - t_duv)) if duv is not None else 0
        tone = GOOD if dm < 6 and dcc < 5 else WARN if dm < 20 and dcc < 10 else BAD
        txy = (tl.metrics.x, tl.metrics.y) if tl is not None else None
        extra = [f"<span style='color:{tone}'>●</span> Abweichung jetzt: {dm:.0f} mired · CC{dcc:.1f}"]
        if tl is not None:
            duv_uv = math.hypot(m.metrics.u_prime - tl.metrics.u_prime, m.metrics.v_prime - tl.metrics.v_prime)
            extra.append(f"Δu′v′ zum Ziel: {duv_uv:.4f}")
            try:
                ssi = colorimetry.ssi_between(m.wavelengths, m.spectrum_w, tl.wavelengths, tl.spectrum_w)
                tlmf = colorimetry.tlmf(m.wavelengths, m.spectrum_w, tl.wavelengths, tl.spectrum_w)
                extra.append(f"Spektrale Ähnlichkeit: SSI {_fmt(ssi)} · TLMF {_fmt(tlmf)}")
            except Exception:
                pass
            extra.append(f"oder ohne Filter: Lampe auf <b>{t_cct:.0f} K</b>"
                         + (f", Tint {'Richtung Grün' if (duv or 0) < t_duv else 'Richtung Magenta'}"
                            if dcc >= 2 else "") + " stellen (falls regelbar)")
        elif txy is None:
            extra.append(f"oder ohne Filter: Lampe bzw. Kamera-Weißabgleich auf <b>{t_cct:.0f} K</b>")
        html.append("<p>" + "<br>".join(extra) + "</p>")
        html.append("<p><small>Filter gleichen Farbtemperatur und Grün/Magenta an, nicht das Spektrum. "
                    "Bleibt SSI/TLMF niedrig, sehen Hauttöne und Farben unter beiden Lichtern trotzdem verschieden aus. "
                    "Gelwerte sind Herstellerangaben (LEE); die echte Wirkung zeigt der Reiter <i>Filtertest</i>.</small></p>")
        return "".join(html)


def _delta(x, y, f: str) -> str:
    if x is None or y is None:
        return ""
    d = y - x
    return f.replace("{:+", "{:").replace("{:", "{:+").format(d)


def duv_to_cc_safe(d):
    return colorimetry.duv_to_cc(d) if d is not None else 0.0


# --------------------------------------------------------------------------------------
class FilterTestView(QtWidgets.QWidget):
    """Reference without filter → measurement with filter → spectral transmission and colour effect."""

    def __init__(self, settings: QtCore.QSettings):
        super().__init__()
        self.settings = settings
        self.ref: Optional[Measurement] = None
        self.m: Optional[Measurement] = None
        self.a: Optional[dict] = None
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        row = QtWidgets.QHBoxLayout()
        self.btn_ref = QtWidgets.QPushButton("① Aktuelle Messung als Referenz (ohne Filter)")
        self.btn_ref.setToolTip("Licht ohne Filter messen, dann hier klicken. Danach Filter vor das Gerät "
                                "halten und messen – Abstand und Winkel nicht verändern.")
        row.addWidget(self.btn_ref)
        self.ref_label = QtWidgets.QLabel("<i>keine Referenz</i>")
        self.ref_label.setTextFormat(Qt.RichText)
        row.addWidget(self.ref_label, 1)
        row.addWidget(QtWidgets.QLabel("Filter:"))
        self.name = QtWidgets.QLineEdit(settings.value("filter_name", ""))
        self.name.setPlaceholderText("z. B. UV-Filter B+W 010")
        self.name.setMaximumWidth(220)
        row.addWidget(self.name)
        lay.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.shape = QtWidgets.QCheckBox("nur Farbwirkung (Helligkeit angleichen)")
        self.shape.setToolTip("Rechnet den reinen Helligkeitsverlust heraus. Hilfreich, wenn sich Abstand "
                              "oder Leuchte leicht geändert haben, oder um nur die Farbwirkung zu sehen.")
        row.addWidget(self.shape)
        row.addStretch()
        self.btn_csv = QtWidgets.QPushButton("Transmission als CSV …")
        row.addWidget(self.btn_csv)
        lay.addLayout(row)

        split = QtWidgets.QSplitter(Qt.Horizontal)
        plots = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(plots)
        pl.setContentsMargins(0, 0, 0, 0)
        self.p_spec = pg.PlotWidget(title="Spektrum – grau gestrichelt: ohne Filter · farbig: mit Filter")
        self.p_t = pg.PlotWidget(title="Transmission des Filters")
        for p in (self.p_spec, self.p_t):
            style_plot(p)
            p.showGrid(x=True, y=True, alpha=0.2)
            p.setLabel("bottom", "Wellenlänge", units="nm")
            p.setXRange(380, 780)
            pl.addWidget(p, 1)
        self.p_t.setXLink(self.p_spec)
        self.p_spec.setLabel("left", "Bestrahlungsstärke", units="mW/m²/nm")
        self.p_t.setLabel("left", "Transmission", units="%")
        self.c_ref = pg.PlotCurveItem(pen=pg.mkPen("#888", width=1.6, style=Qt.DashLine))
        self.c_f = pg.PlotCurveItem(pen=pg.mkPen("#222", width=1.6), fillLevel=0, brush=_wavelength_brush(alpha=150))
        self.p_spec.addItem(self.c_f)
        self.p_spec.addItem(self.c_ref)
        self.c_t = pg.PlotCurveItem(pen=pg.mkPen("#222", width=2), fillLevel=0, brush=_wavelength_brush(alpha=170))
        self.p_t.addItem(self.c_t)
        for v, st in ((100, Qt.DashLine), (50, Qt.DotLine)):
            self.p_t.addItem(pg.InfiniteLine(pos=v, angle=0, movable=False, pen=pg.mkPen("#888", style=st)))
        for _, a, _b in filters.FILTER_BANDS[1:]:
            self.p_t.addItem(pg.InfiniteLine(pos=a, angle=90, movable=False, pen=pg.mkPen("#bbb", width=0.6)))
        self.band_labels = []
        for i, (name, a, b) in enumerate(filters.FILTER_BANDS):
            ti = pg.TextItem("UV" if a < 400 else name, color="#888", anchor=(0.5, 0))
            self.p_t.addItem(ti)
            self.band_labels.append((ti, (a + b) / 2, i % 2))
        self.cursor = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen("#888", style=Qt.DashLine))
        self.p_t.addItem(self.cursor, ignoreBounds=True)
        self.cursor_label = pg.TextItem(anchor=(0, 1))
        self.p_t.addItem(self.cursor_label, ignoreBounds=True)
        self.p_t.scene().sigMouseMoved.connect(self._moved)
        split.addWidget(plots)
        self.info = QtWidgets.QLabel()
        self.info.setTextFormat(Qt.RichText)
        self.info.setWordWrap(True)
        self.info.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        sc = QtWidgets.QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QtWidgets.QFrame.NoFrame)
        sc.setWidget(self.info)
        sc.setMinimumWidth(300)
        split.addWidget(sc)
        split.setSizes([650, 360])
        lay.addWidget(split, 1)
        self.shape.toggled.connect(lambda *_: self.display(self.m))
        self.name.editingFinished.connect(self._name_changed)
        self.btn_csv.clicked.connect(self.save_csv)

    def _name_changed(self):
        self.settings.setValue("filter_name", self.name.text())
        self.display(self.m)

    def set_reference(self, m: Optional[Measurement]):
        if m is None:
            return
        import copy
        self.ref = copy.deepcopy(m)
        self.display(self.m)

    def _same(self, m) -> bool:
        r = self.ref
        return m is not None and r is not None and (m.id is not None and m.id == r.id
                                                    or m.timestamp == r.timestamp and m.name == r.name)

    def display(self, m, overlays=None):
        self.m = m
        self.a = None
        fg = fg_color(self)
        self.c_f.setPen(pg.mkPen(fg, width=1.6))
        self.c_t.setPen(pg.mkPen(fg, width=2))
        r = self.ref
        if r is not None:
            self.ref_label.setText(f"Referenz: <b>{r.meta.get('light') or r.name}</b> · "
                                   f"{_fmt(r.device.get('lux') or r.metrics.lux)} lx · {_fmt(filters.cct_of(r))} K")
            self.c_ref.setData(r.wavelengths, np.asarray(r.spectrum_w) * 1000)
        else:
            self.ref_label.setText("<i>keine Referenz</i>")
            self.c_ref.setData([], [])
        if r is None or m is None or self._same(m):
            self.c_f.setData([], [])
            self.c_t.setData([], [])
            self.info.setText(self._guide(r is not None))
            return
        a = filters.filter_analysis(r, m, self.shape.isChecked())
        self.a = a
        self.c_f.setData(m.wavelengths, np.asarray(m.spectrum_w) * 1000 * a["scale"])
        t = a["t"] * 100
        ok = np.isfinite(t)
        self.c_t.setData(a["wl"][ok], t[ok], connect="finite")
        top = max(110.0, float(np.nanmax(t)) + 5 if ok.any() else 110.0)
        self.p_t.setYRange(0, top)
        for ti, x, low in self.band_labels:
            ti.setPos(x, top * (0.94 if low else 1.0))
        self.info.setText(self._html(r, m, a))

    def _guide(self, have_ref: bool) -> str:
        step = 2 if have_ref else 1
        steps = ["Licht <b>ohne Filter</b> messen (Konstant-Modus ist am bequemsten) und "
                 "<b>① Aktuelle Messung als Referenz</b> klicken.",
                 "Filter direkt vor die Messkugel halten – Abstand und Winkel zum Licht nicht verändern.",
                 "Messen: Die Transmission erscheint sofort, im Konstant-Modus live."]
        bold = " style='font-weight:600'"
        lis = "".join(f"<li{bold if i + 1 == step else ''}>{s}</li>" for i, s in enumerate(steps))
        return (f"<h3>Filtertest</h3><ol>{lis}</ol>"
                "<p><small>Tipp: <i>Messungen je Wert</i> auf 3–5 stellen, dann wird die Kurve ruhiger. "
                "Das HPCS-320 misst 380–780 nm. Echtes UV unter 380 nm sieht es nicht – bei einem UV-Filter "
                "zeigt der Test nur, ob er zusätzlich Violett/Blau (380–420 nm) wegnimmt oder die Farbe "
                "verändert. Ob er UV sperrt, kann dieses Gerät nicht messen.</small></p>")

    def _html(self, r, m, a) -> str:
        fg = fg_color(self)
        name = self.name.text().strip() or "Filter"
        h = [f"<h3>{name}</h3>"]
        if a["t_v"] is not None:
            if self.shape.isChecked():
                h.append("<p>Helligkeit angeglichen – es wird nur die Farbwirkung gezeigt.</p>")
            else:
                h.append(f"<p style='font-size:16px'>Lichtdurchlass <b>{a['t_v'] * 100:.1f} %</b><br>"
                         f"= <b>{a['stops']:.2f} Blenden</b> Lichtverlust · ND {a['nd']:.2f}</p>")
        h.append("<p><b>Wirkung:</b><br>" + "<br>".join("• " + v for v in a["verdict"]) + "</p>")
        rows = []
        for b in a["bands"]:
            if b["t"] is None:
                rows.append((b["name"], f"{b['from']}–{b['to'] - 1 if b['to'] == 781 else b['to']}", "–", ""))
                continue
            loss = -math.log2(b["t"]) if b["t"] > 0 else float("inf")
            col = GOOD if b["t"] >= 0.9 * (a["t_v"] or 1) else WARN if b["t"] >= 0.6 * (a["t_v"] or 1) else BAD
            rows.append((b["name"], f"{b['from']}–{b['to'] - 1 if b['to'] == 781 else b['to']}",
                         f"<span style='color:{col}'><b>{b['t'] * 100:.0f} %</b></span>", f"{-loss:+.2f}"))
        tr = "".join(f"<tr><td style='padding:2px 8px 2px 0'>{a_}</td><td style='padding:2px 8px 2px 0;color:#888'>{b_} nm</td>"
                     f"<td align='right' style='padding:2px 8px 2px 0'>{c_}</td><td align='right' style='color:#888'>{d_}</td></tr>"
                     for a_, b_, c_, d_ in rows)
        h.append(f"<p><b>Je Spektralbereich</b></p><table style='color:{fg}' cellspacing='0'>"
                 f"<tr><td></td><td></td><td align='right' style='color:#888'>Durchlass</td>"
                 f"<td align='right' style='color:#888'>&nbsp;Blenden</td></tr>{tr}</table>")
        if a["wl_min"] is not None:
            h.append(f"<p>Stärkste Dämpfung bei <b>{a['wl_min']:.0f} nm</b> ({a['t_min'] * 100:.0f} %)"
                     + (f"<br>Spektrale Ähnlichkeit mit/ohne Filter: SSI {a['ssi']:.0f}" if a["ssi"] is not None else "")
                     + "</p>")
        cr = filters.compare_rows(r, m)
        tr = "".join(f"<tr><td style='padding:2px 10px 2px 0;color:#888'>{lab}</td>"
                     f"<td align='right' style='padding:2px 10px 2px 0'>{_fmt(x, f)}</td>"
                     f"<td align='right' style='padding:2px 10px 2px 0'><b>{_fmt(y, f)}</b></td>"
                     f"<td align='right' style='color:#888'>{_delta(x, y, f)}</td></tr>"
                     for lab, x, y, f in cr)
        h.append(f"<p><b>Vorher / nachher</b></p><table style='color:{fg}' cellspacing='0'>"
                 f"<tr><td></td><td align='right' style='color:#888;padding-right:10px'>ohne</td>"
                 f"<td align='right' style='color:#888;padding-right:10px'>mit</td><td align='right' style='color:#888'>Δ</td></tr>"
                 f"{tr}</table>")
        h.append("<p><small>Messbereich 380–780 nm: Wirkung unter 380 nm (echtes UV) ist nicht messbar. "
                 "Grau dargestellte Bereiche ohne Kurve: dort hat das Licht zu wenig Energie für eine "
                 "verlässliche Aussage.</small></p>")
        return "".join(h)

    def _moved(self, pos):
        a = self.a
        if a is None or not self.p_t.sceneBoundingRect().contains(pos):
            return
        p = self.p_t.getPlotItem().vb.mapSceneToView(pos)
        wl = int(round(p.x()))
        i = int(np.searchsorted(a["wl"], wl))
        if 0 <= i < len(a["wl"]) and np.isfinite(a["t"][i]):
            v = a["t"][i] * 100
            self.cursor.setPos(wl)
            self.cursor_label.setText(f"{wl} nm: {v:.1f} %")
            self.cursor_label.setPos(wl, v)

    def save_csv(self):
        if self.a is None or self.ref is None or self.m is None:
            QtWidgets.QMessageBox.information(self, "Filtertest", "Erst Referenz setzen und mit Filter messen.")
            return
        base = re.sub(r"[^\w\-. ]+", "_", self.name.text().strip() or "Filter")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Transmission speichern",
                                                        f"{base}_Transmission.csv", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(filters.transmission_csv(self.a, self.ref.name, f"{self.name.text()} · {self.m.name}"))
