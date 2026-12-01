"""Set mode: large live read-outs, light board, contrast, exposure/ND and distance/dimmer tools."""
from __future__ import annotations

import copy
import math
from typing import Optional

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from . import filters, settools
from .colorimetry import gm_correction
from .settools import LightBoard
from .storage import Measurement
from .views import BAD, GOOD, WARN, BigValue, ExposureView, _fmt, _tone

LIVE = "▶ Live"
TONE = {"good": GOOD, "okay": WARN, "bad": BAD}
RATIOS = ["1:1", "1,5:1", "2:1", "3:1", "4:1", "6:1", "8:1", "16:1"]


def _num(text: str) -> Optional[float]:
    try:
        t = text.replace(",", ".").replace("T", "").replace("f/", "").strip()
        for sep in (":", "/"):
            if sep in t:
                a, b = t.split(sep)
                return float(a) / float(b)
        return float(t)
    except (ValueError, ZeroDivisionError):
        return None


def _int(v: float) -> str:
    return f"{v:,.0f}".replace(",", ".")


def _de(v: float, f: str = "{:.1f}") -> str:
    """German decimal comma."""
    return f.format(v).replace(".", ",")


class SetView(QtWidgets.QWidget):
    night_changed = QtCore.Signal()

    def __init__(self, settings: QtCore.QSettings, exposure: ExposureView):
        super().__init__()
        self.s = settings
        self.expo = exposure
        self.m: Optional[Measurement] = None
        self.board = LightBoard().load()
        self._cmp_cache = {}
        self.setObjectName("setView")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(6)

        grid = QtWidgets.QGridLayout()
        grid.setSpacing(6)
        self.t = {}
        for i, (k, title, unit) in enumerate((("stop", "Blende (T)", ""), ("cct", "Farbtemperatur", "K"),
                                             ("duv", "Grün / Magenta", ""), ("lux", "Beleuchtungsstärke", "lx"),
                                             ("cri", "TLCI · Ra · R9", ""))):
            self.t[k] = BigValue(title, unit)
            self.t[k].v.setObjectName("setValue")
            grid.addWidget(self.t[k], 0, i)
        lay.addLayout(grid)

        split = QtWidgets.QSplitter(Qt.Horizontal)
        board = self._board_box()
        tools = self._tools_box()
        left = QtWidgets.QSplitter(Qt.Vertical)
        left.addWidget(board)
        left.addWidget(self.adjust_box)
        left.setStretchFactor(0, 3)
        left.setStretchFactor(1, 2)
        split.addWidget(left)
        split.addWidget(tools)
        split.setSizes([900, 480])
        lay.addWidget(split, 1)

        row = QtWidgets.QHBoxLayout()
        self.night = QtWidgets.QCheckBox("Rotlicht (Nachtmodus)")
        self.night.setToolTip("Rot auf Schwarz – blendet am dunklen Set nicht und stört die Dunkeladaption kaum")
        self.night.setChecked(self.s.value("set_night", "false") == "true")
        self.night.toggled.connect(self._night)
        row.addWidget(self.night)
        row.addStretch()
        self.hint = QtWidgets.QLabel("Tipp: Modus <b>Konstant</b> – dann laufen alle Werte live mit, während du einleuchtest.")
        self.hint.setObjectName("ckSub")
        row.addWidget(self.hint)
        lay.addLayout(row)
        self._night(self.night.isChecked())
        self._refresh_board()
        self.a_ratio.setEnabled(self.a_target.currentIndex() == 2)
        self.d_lux.setEnabled(self.a_target.currentIndex() == 3)

    # -- construction --------------------------------------------------------------------
    def _board_box(self):
        box = QtWidgets.QGroupBox("Lichter-Board – alle Lichter gegen die Referenz (★)")
        v = QtWidgets.QVBoxLayout(box)
        row = QtWidgets.QHBoxLayout()
        self.name = QtWidgets.QComboBox()
        self.name.setEditable(True)
        self.name.addItems(settools.LIGHT_PRESETS)
        self.name.setMinimumWidth(150)
        self.btn_take = QtWidgets.QPushButton("Aktuelle Messung übernehmen")
        self.btn_take.setToolTip("Speichert die aktuelle Messung unter diesem Namen. Gleicher Name = ersetzen "
                                 "(z. B. nach dem Nachregeln neu messen).")
        self.btn_ref = QtWidgets.QPushButton("★ Als Referenz")
        self.btn_del = QtWidgets.QPushButton("Entfernen")
        self.btn_clear = QtWidgets.QPushButton("Neues Setup …")
        self.btn_clear.setToolTip("Board leeren für die nächste Einstellung")
        row.addWidget(QtWidgets.QLabel("Licht:"))
        row.addWidget(self.name)
        row.addWidget(self.btn_take)
        row.addStretch()
        for b in (self.btn_ref, self.btn_del, self.btn_clear):
            row.addWidget(b)
        v.addLayout(row)
        self.table = QtWidgets.QTableWidget(0, 11)
        self.table.setHorizontalHeaderLabels(["", "Licht", "Abstand · Dimmer", "CCT", "Duv", "Lux", "Blende",
                                              "Δ Helligkeit", "Δ Farbe", "Angleichen mit", "SSI · TLMF"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setWordWrap(True)
        hh = self.table.horizontalHeader()
        for c in range(11):
            hh.setSectionResizeMode(c, QtWidgets.QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(9, QtWidgets.QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._row_selected)
        v.addWidget(self.table, 1)
        note = QtWidgets.QLabel("Δ Farbe: + mired = wärmer, CC M/G = magenta/grüner als die Referenz. "
                                "SSI/TLMF: spektrale Ähnlichkeit (100 = gleich) – niedrig heißt, Hauttöne "
                                "können trotz gleicher Farbtemperatur verschieden aussehen.")
        note.setObjectName("ckSub")
        note.setWordWrap(True)
        v.addWidget(note)
        self.btn_take.clicked.connect(lambda: self.take(self.m))
        self.btn_ref.clicked.connect(self._make_ref)
        self.btn_del.clicked.connect(self._remove)
        self.btn_clear.clicked.connect(self._clear)
        return box

    def _tools_box(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)

        g = QtWidgets.QGroupBox("Kamera")
        f = QtWidgets.QFormLayout(g)
        self.iso = QtWidgets.QComboBox()
        self.iso.setEditable(True)
        self.iso.addItems(["100", "200", "400", "640", "800", "1280", "1600", "3200", "6400"])
        self.iso.setCurrentText(self.expo.iso.currentText())
        self.shutter = QtWidgets.QComboBox()
        self.shutter.addItems(ExposureView.SHUTTERS)
        self.shutter.setCurrentText(self.expo.shutter.currentText())
        self.shutter.setToolTip("Film mit 180°-Umlaufblende: 24 fps → 1/48, 25 fps → 1/50")
        f.addRow("ISO / EI", self.iso)
        f.addRow("Verschluss", self.shutter)
        v.addWidget(g)

        g = QtWidgets.QGroupBox("Belichtung && ND")
        f = QtWidgets.QFormLayout(g)
        self.t_stop = QtWidgets.QComboBox()
        self.t_stop.setEditable(True)
        self.t_stop.addItems(["1.4", "2", "2.8", "4", "5.6", "8", "11"])
        self.t_stop.setCurrentText(str(self.s.value("set_target_stop", "2.8")))
        f.addRow("Wunsch-Blende T", self.t_stop)
        self.out_nd = self._out()
        f.addRow(self.out_nd)
        v.addWidget(g)

        g = QtWidgets.QGroupBox("Kontrast")
        f = QtWidgets.QFormLayout(g)
        self.c_a = QtWidgets.QComboBox()
        self.c_b = QtWidgets.QComboBox()
        self.c_ratio = QtWidgets.QComboBox()
        self.c_ratio.setEditable(True)
        self.c_ratio.addItems(RATIOS)
        self.c_ratio.setCurrentText(str(self.s.value("set_ratio", "2:1")))
        f.addRow("Hell (z. B. Key)", self.c_a)
        f.addRow("Dunkel (z. B. Fill)", self.c_b)
        f.addRow("Ziel-Verhältnis", self.c_ratio)
        self.out_c = self._out()
        f.addRow(self.out_c)
        v.addWidget(g)

        g = QtWidgets.QGroupBox("Licht anpassen – Abstand && Dimmer pro Licht")
        h = QtWidgets.QHBoxLayout(g)
        form = QtWidgets.QWidget()
        form.setMaximumWidth(460)
        f = QtWidgets.QFormLayout(form)
        f.setContentsMargins(0, 0, 0, 0)
        h.addWidget(form)
        self.a_light = QtWidgets.QComboBox()
        self.a_light.setToolTip("Licht aus dem Board. Klick auf eine Tabellenzeile wählt es auch hier.")
        self.a_kind = QtWidgets.QComboBox()
        for key, label in settools.KINDS:
            self.a_kind.addItem(label, key)
        self.a_dist = QtWidgets.QDoubleSpinBox()
        self.a_dist.setRange(0, 100)
        self.a_dist.setDecimals(2)
        self.a_dist.setSingleStep(0.1)
        self.a_dist.setSuffix(" m")
        self.a_dist.setSpecialValueText("– nicht gemessen")
        self.a_dist.setToolTip("Abstand Lampe → Motiv (= wo das Messgerät stand), z. B. mit Maßband/Laser")
        self.a_dim = QtWidgets.QDoubleSpinBox()
        self.a_dim.setRange(0, 100)
        self.a_dim.setDecimals(0)
        self.a_dim.setSuffix(" %")
        self.a_dim.setSpecialValueText("– nicht dimmbar / unbekannt")
        self.a_live = QtWidgets.QCheckBox("Live-Wert statt gespeicherter Messung")
        self.a_live.setToolTip("Zum Nachregeln: nur dieses Licht an, Messgerät am Motiv, Konstant-Modus")
        self.a_live.setChecked(self.s.value("set_adj_live", "false") == "true")
        self.a_target = QtWidgets.QComboBox()
        self.a_target.addItems(["Wunsch-Blende (Belichtung oben)", "gleich hell wie ★ Referenz",
                                "Verhältnis zur ★ Referenz", "eigene Lux"])
        self.a_target.setCurrentIndex(int(self.s.value("set_adj_target", 0)))
        self.a_ratio = QtWidgets.QComboBox()
        self.a_ratio.setEditable(True)
        self.a_ratio.addItems(RATIOS + ["1:2", "1:4"])
        self.a_ratio.setCurrentText(str(self.s.value("set_adj_ratio", "2:1")))
        self.a_ratio.setToolTip("★ : dieses Licht. 2:1 = halb so hell wie die Referenz (Fill), "
                                "1:2 = doppelt so hell (z. B. Spitze)")
        self.d_lux = QtWidgets.QDoubleSpinBox()
        self.d_lux.setRange(1, 200000)
        self.d_lux.setDecimals(0)
        self.d_lux.setValue(float(self.s.value("set_lux", 1000)))
        self.d_lux.setSuffix(" lx")
        f.addRow("Licht", self.a_light)
        f.addRow("Art", self.a_kind)
        f.addRow("Abstand → Motiv", self.a_dist)
        f.addRow("Dimmer jetzt", self.a_dim)
        f.addRow(self.a_live)
        f.addRow("Ziel", self.a_target)
        f.addRow("Verhältnis ★ : Licht", self.a_ratio)
        f.addRow("eigene Lux", self.d_lux)
        self.out_d = self._out()
        self.out_d.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        h.addWidget(self.out_d, 1)
        self.adjust_box = g        # placed under the board table, see __init__
        v.addStretch()

        for c in (self.iso, self.t_stop, self.c_ratio, self.a_ratio):
            c.currentTextChanged.connect(self._inputs_changed)
        for c in (self.shutter, self.c_a, self.c_b, self.a_target):
            c.currentIndexChanged.connect(self._inputs_changed)
        self.d_lux.valueChanged.connect(self._inputs_changed)
        self.a_live.toggled.connect(self._inputs_changed)
        self.a_light.currentIndexChanged.connect(self._load_props)
        self.a_kind.currentIndexChanged.connect(self._save_props)
        for sp in (self.a_dist, self.a_dim):
            sp.valueChanged.connect(self._save_props)
        sc = QtWidgets.QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QtWidgets.QFrame.NoFrame)
        sc.setWidget(w)
        return sc

    @staticmethod
    def _out():
        lab = QtWidgets.QLabel()
        lab.setTextFormat(Qt.RichText)
        lab.setWordWrap(True)
        lab.setObjectName("setOut")
        return lab

    # -- inputs ----------------------------------------------------------------------------
    def _inputs_changed(self, *_):
        self.s.setValue("set_target_stop", self.t_stop.currentText())
        self.s.setValue("set_ratio", self.c_ratio.currentText())
        self.s.setValue("set_lux", self.d_lux.value())
        self.s.setValue("set_adj_target", self.a_target.currentIndex())
        self.s.setValue("set_adj_ratio", self.a_ratio.currentText())
        self.s.setValue("set_adj_live", "true" if self.a_live.isChecked() else "false")
        self.a_ratio.setEnabled(self.a_target.currentIndex() == 2)
        self.d_lux.setEnabled(self.a_target.currentIndex() == 3)
        # keep the lab exposure tab in step (same ISO / shutter everywhere)
        if self.expo.iso.currentText() != self.iso.currentText():
            self.expo.iso.setCurrentText(self.iso.currentText())
        if self.expo.shutter.currentText() != self.shutter.currentText() or self.expo.shutter_mode.currentIndex():
            self.expo.shutter_mode.setCurrentIndex(0)
            self.expo.shutter.setCurrentText(self.shutter.currentText())
        self._tools()

    def _load_props(self, *_):
        """Show the stored kind / distance / dimmer of the light chosen in the adjust tool."""
        name = self.a_light.currentText()
        p = self.board.get_props(name) if self.board.get(name) is not None else settools.default_props("")
        for w in (self.a_kind, self.a_dist, self.a_dim):
            w.blockSignals(True)
        self.a_kind.setCurrentIndex(max(0, self.a_kind.findData(p["kind"])))
        self.a_dist.setValue(p["dist"] or 0.0)
        self.a_dim.setValue(p["dim"] or 0.0)
        for w in (self.a_kind, self.a_dist, self.a_dim):
            w.blockSignals(False)
        self.a_dist.setEnabled(p["kind"] != "ambient")
        self.display(self.m)

    def _save_props(self, *_):
        name = self.a_light.currentText()
        kind = self.a_kind.currentData()
        self.a_dist.setEnabled(kind != "ambient")
        self.board.set_props(name, kind=kind, dist=self.a_dist.value() or None, dim=self.a_dim.value() or None)
        self.display(self.m)

    def _cam(self):
        iso = _num(self.iso.currentText())
        t = _num(self.shutter.currentText())
        return (iso, t, self.expo.calib.value()) if iso and t else None

    def _night(self, on: bool):
        self.s.setValue("set_night", "true" if on else "false")
        self.setStyleSheet("QLabel#setValue { font-size: 44px; font-weight: 700; }")
        self.night_changed.emit()
        self.display(self.m)

    def _c(self, color):
        """Colour coding is switched off in red light – everything stays red."""
        return None if self.night.isChecked() else color

    # -- board -----------------------------------------------------------------------------
    def take(self, m: Optional[Measurement]):
        name = self.name.currentText().strip()
        if m is None or not name:
            return
        c = copy.deepcopy(m)
        c.meta["set_light"] = name
        self.board.put(name, c)
        self._adjust_name = name
        # next preset, so measuring a whole set-up is: measure → take → measure → take …
        i = self.name.findText(name)
        if 0 <= i < self.name.count() - 1:
            self.name.setCurrentIndex(i + 1)
        self._refresh_board()

    def _selected_name(self) -> Optional[str]:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        it = self.table.item(rows[0].row(), 1)
        n = it.data(Qt.UserRole) if it else None
        return n if n and n != LIVE else None

    def _row_selected(self):
        n = self._selected_name()
        if n:
            self.name.setCurrentText(n)
            self.a_light.setCurrentText(n)

    def _make_ref(self):
        n = self._selected_name() or self.name.currentText().strip()
        self.board.set_ref(n)
        self._refresh_board()

    def _remove(self):
        n = self._selected_name()
        if n:
            self.board.remove(n)
            self._refresh_board()

    def _clear(self):
        if not self.board.lights:
            return
        if QtWidgets.QMessageBox.question(self, "Neues Setup", "Alle Lichter vom Board entfernen?") \
                == QtWidgets.QMessageBox.Yes:
            self.board.clear()
            self.name.setCurrentIndex(0)
            self._refresh_board()

    def _refresh_board(self):
        for combo, default in ((self.c_a, 0), (self.c_b, 1)):
            cur = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems([LIVE] + self.board.names())
            if cur and combo.findText(cur) >= 0:
                combo.setCurrentText(cur)
            elif len(self.board.names()) > default:
                combo.setCurrentText(self.board.names()[default])
            combo.blockSignals(False)
        names = self.board.names()
        want = getattr(self, "_adjust_name", None) or self.a_light.currentText()
        self._adjust_name = None
        self.a_light.blockSignals(True)
        self.a_light.clear()
        self.a_light.addItems(names)
        if want in names:
            self.a_light.setCurrentText(want)
        self.a_light.blockSignals(False)
        self._load_props()
        if self.c_a.currentText() == self.c_b.currentText() and names:
            a = self.board.ref or names[0]
            b = next((n for n in names if n != a), LIVE)
            self.c_a.setCurrentText(a)
            self.c_b.setCurrentText(b)
        self.display(self.m)

    def _light(self, name: str) -> Optional[Measurement]:
        return self.m if name == LIVE else self.board.get(name)

    # -- display ---------------------------------------------------------------------------
    def display(self, m, overlays=None):
        self.m = m
        self._tiles(m)
        self._table()
        self._tools()

    def _tiles(self, m):
        if m is None:
            for t in self.t.values():
                t.set("–")
            return
        cam = self._cam()
        lux = settools.lux_of(m)
        n = settools.f_number(lux, *cam) if cam else None
        self.t["stop"].set(f"T{settools.stop_label(n)}" if n else "–",
                           f"genau {_de(n)} · ISO {self.iso.currentText()} · {self.shutter.currentText()}" if n else "")
        cct, duv = filters.cct_of(m), filters.duv_of(m)
        ref = self.board.reference()
        sub = ""
        if ref is not None and cct and filters.cct_of(ref):
            d = 1e6 / cct - 1e6 / filters.cct_of(ref)
            sub = f"{d:+.0f} mired zu ★ {self.board.ref}"
        self.t["cct"].set(_fmt(cct), sub)
        if duv is not None:
            g = gm_correction(duv)
            col = GOOD if g["cc_abs"] < 3.5 else WARN if g["cc_abs"] < 7.5 else BAD
            self.t["duv"].set(g["label"], f"Duv {duv:+.4f} · " + (g["short"] or "kein Filter nötig"), self._c(col))
        else:
            self.t["duv"].set("–")
        self.t["lux"].set(_int(lux) if lux else "–", f"{lux / 10.764:.0f} fc" if lux else "")
        c = m.metrics
        ra = m.device.get("ra")
        r9 = m.ri_device[8] if len(m.ri_device) > 8 else None
        self.t["cri"].set(_fmt(c.tlci), f"Ra {_fmt(ra)} · R9 {_fmt(r9)} · Rf {_fmt(c.tm30_rf)}", self._c(_tone(c.tlci, 90, 85, 75)))

    def _table(self):
        ref = self.board.reference()
        rows = ([(LIVE, self.m)] if self.m is not None else []) + self.board.lights
        sel = self._selected_name()
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        cam = self._cam()
        for r, (name, m) in enumerate(rows):
            cmp = self._compare(m, ref, cache=name != LIVE) if ref is not None and m is not ref else None
            lux = settools.lux_of(m)
            n = settools.f_number(lux, *cam) if cam else None
            is_ref = name == self.board.ref
            gels = ""
            if cmp and cmp["plan"]:
                gels = " + ".join(cmp["plan"]["pack"]) or "passt"
            dcol = ""
            if cmp and cmp["mired"] is not None:
                cc = cmp["cc"] or 0.0
                dcol = f"{cmp['mired']:+.0f} mired · CC{abs(cc):.1f} {'G' if cc > 0 else 'M'}"
            vals = ["★" if is_ref else ("●" if cmp and cmp["tone"] else ""), name, self._props_text(name),
                    _fmt(filters.cct_of(m)), _fmt(filters.duv_of(m), "{:+.4f}"),
                    _int(lux) if lux else "–",
                    f"T{settools.stop_label(n)}" if n else "–",
                    ("Referenz" if is_ref else f"{_de(cmp['stops'], '{:+.1f}')} Bl.") if (is_ref or (cmp and cmp["stops"] is not None)) else "",
                    "Referenz" if is_ref else dcol,
                    "" if is_ref else gels,
                    "" if is_ref or not cmp else f"{_fmt(cmp['ssi'])} · {_fmt(cmp['tlmf'])}"]
            for c, txt in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(txt)
                if c == 1:
                    it.setData(Qt.UserRole, name)
                    f = it.font()
                    f.setBold(True)
                    f.setItalic(name == LIVE)
                    it.setFont(f)
                if c == 0 and cmp and cmp["tone"] and not is_ref and not self.night.isChecked():
                    it.setForeground(QtGui.QColor(TONE[cmp["tone"]]))
                if c in (3, 4, 5, 6, 7):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, it)
        self.table.resizeRowsToContents()
        if sel:
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 1)
                if it and it.data(Qt.UserRole) == sel:
                    self.table.selectRow(r)
        self.table.blockSignals(False)

    def _props_text(self, name: str) -> str:
        if name == LIVE:
            return ""
        p = self.board.get_props(name)
        parts = ["Ambient" if p["kind"] == "ambient" else (f"{_de(p['dist'], '{:.2f}')} m" if p["dist"] else "– m")]
        if p["dim"]:
            parts.append(f"{p['dim']:.0f} %")
        return " · ".join(parts)

    def _compare(self, m, ref, cache=True):
        key = (id(m), id(ref))
        if cache and key in self._cmp_cache:
            return self._cmp_cache[key]
        out = settools.compare(m, ref)
        if cache:
            if len(self._cmp_cache) > 200:
                self._cmp_cache.clear()
            self._cmp_cache[key] = out
        return out

    def _tools(self):
        cam = self._cam()
        m = self.m
        # exposure / ND
        target = _num(self.t_stop.currentText())
        lux = settools.lux_of(m) if m is not None else None
        n = settools.f_number(lux, *cam) if (cam and lux) else None
        if n and target:
            nd = settools.nd_for(n, target)
            s = nd["stops"]
            if abs(s) < 1 / 6:
                txt = f"<b>passt</b> – gemessen T{_de(n)} für T{_de(target)}"
            elif s > 0:
                txt = (f"{_de(s)} Blenden <b>zu hell</b> für T{_de(target)}<br>"
                       + (f"→ <b>ND {_de(nd['nd'])}</b> ({nd['nd_stops']} Bl.)" if nd["nd_stops"] else "→ kein ND")
                       + (f", Rest {_de(nd['rest'])} Bl. über Blende/Licht" if abs(nd["rest"]) >= 1 / 6 else ""))
            else:
                iso = cam[0] * 2 ** (-s)
                txt = (f"{_de(-s)} Blenden <b>zu dunkel</b> für T{_de(target)}<br>"
                       f"→ mehr Licht, offener als T{_de(n)} oder ISO ≈ {iso:.0f}")
        else:
            txt = "<i>Noch keine Messung.</i>"
        self.out_nd.setText(txt)

        # contrast
        a, b = self._light(self.c_a.currentText()), self._light(self.c_b.currentText())
        want = _num(self.c_ratio.currentText())
        if a is not None and b is not None and a is not b:
            la, lb = settools.lux_of(a), settools.lux_of(b)
            st = settools.stops(la, lb)
            if st is not None:
                txt = f"<span style='font-size:20px'><b>{_de(la / lb)} : 1</b></span> = {_de(st)} Blenden"
                if want and want > 0:
                    d = st - math.log2(want)
                    if abs(d) < 1 / 6:
                        txt += f"<br><b>Ziel {self.c_ratio.currentText()} erreicht</b>"
                    else:
                        tgt_lux = la / want
                        nb = self.c_b.currentText()
                        dim_now = self.board.get_props(nb)["dim"] if self.board.get(nb) is not None else None
                        txt += (f"<br>Für {self.c_ratio.currentText()}: <b>{nb} "
                                f"{_de(abs(d))} Bl. {'heller' if d > 0 else 'dunkler'}</b> (≈ {_int(tgt_lux)} lx")
                        if dim_now:
                            dim = settools.dimmer_for(lb, tgt_lux, dim_now)
                            txt += (f", Dimmer {dim_now:.0f} % → {dim:.0f} %)" if dim <= 100 else
                                    f", Dimmer reicht nicht – bräuchte {dim:.0f} %)")
                        else:
                            txt += ")"
                        txt += "<br><small>Abstand/Dimmer dafür: unten bei „Licht anpassen“, Ziel „Verhältnis zur ★“.</small>"
            else:
                txt = "–"
        else:
            txt = "<i>Zwei verschiedene Lichter wählen (Board oder Live).</i>"
        self.out_c.setText(txt)

        self.out_d.setText(self._adjust_text(cam, target))

    def _adjust_text(self, cam, target) -> str:
        name = self.a_light.currentText()
        light = self.board.get(name) if name else None
        if light is None:
            return ("<i>Erst Lichter ins Board übernehmen – dann hier das Licht wählen und "
                    "Abstand zum Motiv und Dimmer eintragen.</i>")
        p = self.board.get_props(name)
        live = self.a_live.isChecked()
        src = self.m if live else light
        if src is None:
            return "<i>Noch keine Live-Messung.</i>"
        lux = settools.lux_of(src)
        ref, ref_name = self.board.reference(), self.board.ref
        i = self.a_target.currentIndex()
        goal, goal_txt = None, ""
        if i == 0:
            if cam and target:
                goal, goal_txt = settools.lux_for(target, *cam), f"T{_de(target)}"
        elif i in (1, 2):
            if ref is None or (ref_name == name and not live):
                return "<i>Dieses Licht ist selbst die ★ Referenz – anderes Licht oder anderes Ziel wählen.</i>"
            ratio = 1.0 if i == 1 else _num(self.a_ratio.currentText())
            if ratio and ratio > 0:
                goal = settools.lux_of(ref) / ratio
                goal_txt = f"wie ★ {ref_name}" if i == 1 else f"{self.a_ratio.currentText()} zu ★ {ref_name}"
        else:
            goal, goal_txt = self.d_lux.value(), "eigene Lux"
        if not goal:
            return "<i>Ziel fehlt.</i>"
        a = settools.adjust_plan(lux, goal, p["kind"], p["dist"], p["dim"])
        if a is None:
            return "–"
        src_txt = "live" if live else "gespeichert"
        txt = f"<b>{name}</b>: {_int(lux)} lx ({src_txt}) → Ziel {_int(goal)} lx ({goal_txt})<br>"
        if a["ok"]:
            return txt + "<span style='font-size:18px'><b>passt</b></span> (unter ⅙ Blende)"
        s = a["stops"]
        txt += (f"<span style='font-size:18px'><b>{_de(abs(s))} Bl. {'heller' if s > 0 else 'dunkler'}</b></span>")
        tips = []
        if a["dimmer"] is not None:
            if a["dimmer_short"]:
                t = f"Dimmer reicht nicht (bräuchte {a['dimmer']:.0f} %)"
                if a["distance_full"]:
                    t += f" – auf 100 % und auf <b>{_de(a['distance_full'], '{:.2f}')} m</b> heran"
                elif p["kind"] != "ambient":
                    t += " – auf 100 %, dann näher ans Motiv oder stärkeres Leuchtmittel"
                tips.append(t)
            else:
                tips.append(f"Dimmer <b>{p['dim']:.0f} % → {a['dimmer']:.0f} %</b>")
        if a["distance"] is not None and not a["dimmer_short"]:
            tips.append(f"{'oder ' if tips else ''}Abstand <b>{_de(p['dist'], '{:.2f}')} m → "
                        f"{_de(a['distance'], '{:.2f}')} m</b>" + (" (grob – Fläche)" if a["rough"] else ""))
        if s < 0:
            k = a["nd_stops"]
            if p["kind"] == "ambient":
                if a["nd"]:
                    tips.append(f"ND-Folie <b>{_de(a['nd'])}</b> ans Fenster ({k} Bl.)")
                tips.append("Netz/Scrim vor die Öffnung: einfach ≈ ½ Bl., doppelt ≈ 1 Bl."
                            if -s < 1.5 else "Fenster abhängen/Molton, oder Blende schließen und alle anderen Lichter mit hochziehen")
            else:
                tips.append("Scrim: einfach ≈ ½ Bl., doppelt ≈ 1 Bl." + (f", oder ND {_de(a['nd'])} Folie" if a["nd"] else ""))
        elif p["kind"] == "ambient":
            tips.append(f"Ambient lässt sich kaum heller machen → Blende/ISO um {_de(s)} Bl. öffnen "
                        f"und die anderen Lichter um {_de(s)} Bl. herunterregeln")
        elif a["dimmer"] is None and a["distance"] is None:
            tips.append("Für konkrete Werte Abstand und/oder Dimmer dieses Lichts eintragen.")
        txt += "<br>→ " + "<br>→ ".join(tips)
        notes = []
        if a["distance"] is not None or a["distance_full"]:
            notes.append("Abstandsgesetz: gilt für punktförmige Quellen" + ("; bei Flächen erst ab ≈ 5× Größe" if a["rough"] else ""))
        if a["dimmer"] is not None:
            notes.append("Dimmer linear angenommen – viele LEDs dimmen nicht linear, nachmessen")
        if not live:
            notes.append("Wert gilt nur, wenn das Licht allein gemessen wurde")
        if notes:
            txt += "<br><small>" + ". ".join(notes) + ".</small>"
        return txt

NIGHT_CSS = """
    QMainWindow, QWidget { background: #000; color: #e02020; }
    QToolBar, QStatusBar, QMenuBar { background: #000; color: #b01818; border: none; }
    QFrame#ckTile, QFrame#controlBar, QFrame#tile { background: #140000; border: 1px solid #400; }
    QLabel#ckTitle, QLabel#ckSub, QLabel#ckUnit, QLabel#barCaption { color: #a01818; }
    QTableWidget { gridline-color: #400; }
    QHeaderView::section { background: #140000; color: #c01818; border: 1px solid #400; }
    QPushButton, QComboBox, QAbstractSpinBox, QLineEdit {
        background: #1a0000; color: #e02020; border: 1px solid #600; border-radius: 4px; padding: 3px 6px; }
    QPushButton#seg { background: #1a0000; color: #c01818; border: 1px solid #600; }
    QPushButton#seg:checked { background: #500000; color: #ff3030; border-color: #800; }
    QPushButton#bigStart, QPushButton#bigSave, QPushButton#bigContinue {
        background: #3a0000; color: #ff3030; border: 1px solid #800; }
    QLabel#barState, QLabel#barState[tone="ok"], QLabel#barState[tone="wait"], QLabel#barState[tone="warn"] { color: #ff3030; }
    QGroupBox { border: 1px solid #400; margin-top: 14px; }
    QGroupBox::title { subcontrol-origin: margin; left: 8px; }
    QProgressBar#fill::chunk { background: #a00; }
    QPushButton#bigStart:disabled, QPushButton#bigSave:disabled, QPushButton#bigContinue:disabled {
        background: #120000; color: #600; border: 1px solid #300; }
"""
