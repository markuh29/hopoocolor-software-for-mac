"""HPCS-320 Studio – macOS GUI."""
from __future__ import annotations

import copy
import datetime as _dt
import faulthandler
import json
import math
import os
import queue
import re
import sys
import time
import traceback
from typing import Dict, List, Optional

import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from . import evaluator_export, export
from .average import average_records
from .device import MODE_AUTO, MODE_FIXED, Device, list_ports
from .stability import STABLE, WAIT_CHANGE, StabilityTracker, Tolerance, values_of
from .setview import NIGHT_CSS, SetView
from .storage import History, Measurement
from .views import (ChromaDetailView, CIEView, CockpitView, CompareView, CRIView, ExposureView, FilterTestView,
                    SpectrumView, SSIView, SwatchView, TimeSeriesView, TLCIView, TM30View, is_dark)

APP_NAME = "HPCS-320 Studio"
CHANNELS = [("Weiß", None), ("Rot", 0), ("Gelb", 60), ("Grün", 120), ("Cyan", 180), ("Blau", 240),
            ("Magenta", 300), ("RGB-Weiß", None)]
REFLECTORS = ["–", "Standardreflektor", "BDR-W55", "Kit-Reflektor"]
EXPORT_MODES = ["aus", "nur manuell gespeicherte", "alle gespeicherten"]


def _safe(name: str) -> str:
    return re.sub(r"[^\w\-. äöüÄÖÜß]+", "_", name).strip() or "Licht"


# --------------------------------------------------------------------------------------
class DeviceWorker(QtCore.QObject):
    """Runs in its own QThread.

    Python objects (identity, measurements, stats) are never sent through Qt signals:
    they go into a thread-safe queue and the GUI is only told that something is
    ready. Cross-thread signals carrying Python objects/bytes were the cause of
    sporadic native crashes (PySide6) during fast constant measurements."""
    ready = QtCore.Signal()                 # something waits in self.results
    disconnected = QtCore.Signal()
    progress = QtCore.Signal(int, int, float, float)   # index, total, lux, cct
    cycle_failed = QtCore.Signal(str)
    error = QtCore.Signal(str)
    logline = QtCore.Signal(str)
    busy = QtCore.Signal(bool)

    def __init__(self):
        super().__init__()
        self.dev: Optional[Device] = None
        self._cancel = False
        self.results: "queue.Queue[tuple]" = queue.Queue()
        self.inbox: "queue.Queue[list]" = queue.Queue()   # record lists to average (auto-stable mode)
        self.log_enabled = False            # set by the GUI while the log window is visible
        self._integ_set: Optional[float] = None
        self._multi_seen = False

    def _apply_integration(self, mode: int, integ_ms: float):
        """The app's "Automatisch/Fest" choice → device (02 flag, 01 time). `mode` here is
        that choice (MODE_AUTO / MODE_FIXED), not the start mode: measurements are always
        started as single (0E 01) or as continuous Multi (0E 02, _ensure_continuous)."""
        want = (mode != MODE_FIXED, round(integ_ms, 3) if mode == MODE_FIXED else None)
        if want != self._integ_set:
            self.dev.configure_integration(want[0], integ_ms)
            self._integ_set = want

    def _ensure_continuous(self):
        """Constant / auto-stable runs: start the device's Multi mode once instead of
        restarting every single measurement (each restart beeps)."""
        if not self.dev.in_multi():
            self.dev.start_continuous()

    @QtCore.Slot()
    def do_stop_continuous(self):
        if self.dev:
            try:
                self.dev.stop_continuous()
            except Exception as e:
                self.error.emit(f"Dauermessung konnte nicht beendet werden: {e}")

    def _measure(self, mode: int):
        """dev.measure() plus a status note when the device's own Multi mode starts/stops
        (then the app only reads along and never restarts a measurement → no beeps)."""
        rec = self.dev.measure(mode, cancelled=lambda: self._cancel)
        if self.dev.multi_active != self._multi_seen:
            self._multi_seen = self.dev.multi_active
            self.error.emit("Gerät im Multi-Modus – die App liest nur mit, ohne neu zu starten."
                            if self._multi_seen else "Multi-Modus am Gerät beendet – die App startet die Messungen wieder selbst.")
        return rec

    def _put(self, *item):
        self.results.put(item)
        self.ready.emit()

    def _log(self, direction: str, data: bytes):
        if not self.log_enabled:
            return
        hx = data.hex(" ")
        if len(hx) > 300:
            hx = hx[:300] + f" … ({len(data)} Bytes)"
        self.logline.emit(f"{time.strftime('%H:%M:%S')} {direction} {hx}")

    @QtCore.Slot(str)
    def do_connect(self, port: str):
        self.busy.emit(True)
        try:
            if self.dev:
                self.dev.close()
            self._integ_set = None
            self.dev = Device.open(port, log=self._log)
            ident = self.dev.connect()
            try:
                ident.integration, ident.auto_integration = self.dev.get_integration()
            except Exception:
                ident.integration, ident.auto_integration = None, None
            self._put("connected", ident)
        except Exception as e:
            if self.dev:
                try:
                    self.dev.transport.close()
                except Exception:
                    pass
            self.dev = None
            self.error.emit(f"Verbindung fehlgeschlagen: {e}")
        finally:
            self.busy.emit(False)

    @QtCore.Slot()
    def do_disconnect(self):
        if self.dev:
            self.dev.close()
            self.dev = None
        self.disconnected.emit()

    @QtCore.Slot(int, float, int, str)
    def do_cycle(self, mode: int, integ_ms: float, n: int, tag: str):
        """n single measurements → one averaged record."""
        if not self.dev:
            self.error.emit("Kein Gerät verbunden")
            self.cycle_failed.emit(tag)
            return
        self._cancel = False
        self.busy.emit(True)
        recs = []
        try:
            self._apply_integration(mode, integ_ms)
            if tag == "constant":
                self._ensure_continuous()
            for i in range(max(1, n)):
                if self._cancel:
                    break
                rec = self._measure(MODE_AUTO)
                recs.append(rec)
                self.progress.emit(i + 1, n, float(rec.values.get("lux", 0) or 0), float(rec.values.get("cct", 0) or 0))
            if self._cancel or not recs:
                self.cycle_failed.emit(tag)
                return
            avg, stats = average_records(recs)
            self._put("cycle", Measurement.from_record(avg, stats=stats), stats, tag)
        except Exception as e:
            if not self._cancel:
                self.error.emit(f"Messung fehlgeschlagen: {e}")
            self.cycle_failed.emit(tag)
        finally:
            self.busy.emit(False)

    @QtCore.Slot(int, float)
    def do_reading(self, mode: int, integ_ms: float):
        """One single measurement for the auto-stable mode → ("reading", record, live measurement)."""
        if not self.dev:
            self.error.emit("Kein Gerät verbunden")
            self.cycle_failed.emit("reading")
            return
        self._cancel = False
        self.busy.emit(True)
        try:
            self._apply_integration(mode, integ_ms)
            self._ensure_continuous()
            rec = self._measure(MODE_AUTO)
            self._put("reading", rec, Measurement.from_record(rec))
        except Exception as e:
            if not self._cancel:
                self.error.emit(f"Messung fehlgeschlagen: {e}")
            self.cycle_failed.emit("reading")
        finally:
            self.busy.emit(False)

    @QtCore.Slot(str)
    def do_finalize(self, tag: str):
        """Average the record list waiting in self.inbox → ("cycle", measurement, stats, tag)."""
        try:
            recs = self.inbox.get_nowait()
            avg, stats = average_records(recs)
            self._put("cycle", Measurement.from_record(avg, stats=stats), stats, tag)
        except Exception as e:
            self.error.emit(f"Mittelwert konnte nicht berechnet werden: {e}")
            self.cycle_failed.emit(tag)

    @QtCore.Slot()
    def do_read_last(self):
        if not self.dev:
            return
        self.busy.emit(True)
        try:
            self._put("cycle", Measurement.from_record(self.dev.read_record()), {"n": 1}, "single")
        except Exception as e:
            self.error.emit(f"Lesen fehlgeschlagen: {e}")
        finally:
            self.busy.emit(False)

    @QtCore.Slot(str)
    def do_dump_raw(self, path: str):
        if not self.dev:
            return
        try:
            raw = self.dev.read_raw_record()
            with open(path, "wb") as fh:
                fh.write(raw)
            try:
                with open(path + ".info", "wb") as fh:
                    fh.write(self.dev.read_info())
            except Exception:
                pass
            self.error.emit(f"Rohdaten gespeichert: {path} ({len(raw)} Bytes)")
        except Exception as e:
            self.error.emit(f"Rohdaten konnten nicht gelesen werden: {e}")

    def cancel(self):
        self._cancel = True


# --------------------------------------------------------------------------------------
class Tile(QtWidgets.QFrame):
    def __init__(self, title: str, unit: str = ""):
        super().__init__()
        self.setObjectName("tile")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 5, 10, 5)
        lay.setSpacing(0)
        t = QtWidgets.QLabel(title)
        t.setObjectName("tileTitle")
        self.v = QtWidgets.QLabel("–")
        self.v.setObjectName("tileValue")
        u = QtWidgets.QLabel(unit)
        u.setObjectName("tileUnit")
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.v)
        row.addWidget(u, 0, Qt.AlignBottom)
        row.addStretch()
        lay.addWidget(t)
        lay.addLayout(row)

    def set(self, value, fmt: str = "{:.0f}", tip: str = ""):
        bad = value is None or (isinstance(value, float) and math.isnan(value))
        self.v.setText("–" if bad else fmt.format(value))
        self.setToolTip(tip)


class CapturePanel(QtWidgets.QScrollArea):
    """Light / test series / measurement-plan metadata, averaging, constant mode, evaluator export."""

    def __init__(self, settings: QtCore.QSettings):
        super().__init__()
        self.s = settings
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QtWidgets.QWidget()
        self.setWidget(body)
        lay = QtWidgets.QVBoxLayout(body)

        g = QtWidgets.QGroupBox("Licht")
        f = QtWidgets.QFormLayout(g)
        self.light = QtWidgets.QComboBox()
        self.light.setEditable(True)
        self.light.setInsertPolicy(QtWidgets.QComboBox.NoInsert)
        self.light.setToolTip("Alle neuen Messungen werden mit diesem Lichtnamen gespeichert")
        self.btn_new_light = QtWidgets.QPushButton("Neues Licht …")
        self.series = QtWidgets.QLineEdit(settings.value("series", ""))
        self.series.setPlaceholderText("z. B. Test 1 / Diffusor / Akku")
        f.addRow("Name", self.light)
        f.addRow("", self.btn_new_light)
        f.addRow("Testserie", self.series)
        lay.addWidget(g)

        g = QtWidgets.QGroupBox("Messplan (Dateiname / Evaluator)")
        f = QtWidgets.QFormLayout(g)
        self.cct = QtWidgets.QComboBox()
        self.cct.setEditable(True)
        self.cct.addItems(["–", "2700", "3200", "4300", "5500", "5600", "6500"])
        self.bri = QtWidgets.QComboBox()
        self.bri.setEditable(True)
        self.bri.addItems(["–", "10", "25", "50", "75", "100"])
        self.channel = QtWidgets.QComboBox()
        self.channel.addItems([c for c, _ in CHANNELS])
        self.hue = QtWidgets.QSpinBox()
        self.hue.setRange(0, 359)
        self.hue.setSuffix("°")
        self.reflector = QtWidgets.QComboBox()
        self.reflector.addItems(REFLECTORS)
        f.addRow("Soll-CCT (K)", self.cct)
        f.addRow("Helligkeit (%)", self.bri)
        f.addRow("Kanal", self.channel)
        f.addRow("Hue", self.hue)
        f.addRow("Reflektor", self.reflector)
        self.channel.currentIndexChanged.connect(self._channel_changed)
        lay.addWidget(g)

        g = QtWidgets.QGroupBox("Mittelung (Einzel / Konstant)")
        f = QtWidgets.QFormLayout(g)
        self.n_avg = QtWidgets.QSpinBox()
        self.n_avg.setRange(1, 200)
        self.n_avg.setValue(int(settings.value("n_avg", 1)))
        self.n_avg.setToolTip("So viele Einzelmessungen werden zu einem gespeicherten Mittelwert zusammengefasst")
        f.addRow("Messungen je Wert", self.n_avg)
        lay.addWidget(g)

        g = QtWidgets.QGroupBox("Konstantmessung")
        v = QtWidgets.QVBoxLayout(g)
        f = QtWidgets.QFormLayout()
        self.pause = QtWidgets.QDoubleSpinBox()
        self.pause.setRange(0, 3600)
        self.pause.setSuffix(" s")
        self.pause.setValue(float(settings.value("pause", 0)))
        self.pause.setToolTip("Wartezeit zwischen zwei gespeicherten Mittelwerten")
        self.stop_after = QtWidgets.QSpinBox()
        self.stop_after.setRange(0, 100000)
        self.stop_after.setSpecialValueText("endlos")
        self.stop_after.setValue(int(settings.value("stop_after", 0)))
        self.autosave = QtWidgets.QCheckBox("jeden Mittelwert speichern")
        self.autosave.setChecked(settings.value("autosave", "true") == "true")
        f.addRow("Pause", self.pause)
        f.addRow("Stopp nach", self.stop_after)
        v.addLayout(f)
        v.addWidget(self.autosave)
        lay.addWidget(g)

        g = QtWidgets.QGroupBox("Auto-Stabil")
        v = QtWidgets.QVBoxLayout(g)
        f = QtWidgets.QFormLayout()
        self.st_block = QtWidgets.QSpinBox()
        self.st_block.setRange(1, 50)
        self.st_block.setValue(int(settings.value("st_block", 3)))
        self.st_block.setToolTip("Aus so vielen Einzelmessungen wird jeweils ein Mittelwert gebildet")
        self.st_means = QtWidgets.QSpinBox()
        self.st_means.setRange(2, 20)
        self.st_means.setSuffix(" Mittelwerte")
        self.st_means.setValue(int(settings.value("st_means", 3)))
        self.st_means.setToolTip("Stabil ist das Licht erst, wenn so viele aufeinanderfolgende Mittelwerte "
                                 "übereinstimmen")
        self.tol_lux = QtWidgets.QDoubleSpinBox()
        self.tol_lux.setRange(0.1, 50)
        self.tol_lux.setDecimals(1)
        self.tol_lux.setSingleStep(0.5)
        self.tol_lux.setSuffix(" %")
        self.tol_lux.setValue(float(settings.value("stab_tol_lux", 1.5)))
        self.tol_cct = QtWidgets.QDoubleSpinBox()
        self.tol_cct.setRange(1, 2000)
        self.tol_cct.setDecimals(0)
        self.tol_cct.setSingleStep(5)
        self.tol_cct.setSuffix(" K")
        self.tol_cct.setValue(float(settings.value("stab_tol_cct", 25)))
        self.tol_duv = QtWidgets.QDoubleSpinBox()
        self.tol_duv.setRange(0.0001, 0.05)
        self.tol_duv.setDecimals(4)
        self.tol_duv.setSingleStep(0.0005)
        self.tol_duv.setValue(float(settings.value("stab_tol_duv", 0.001)))
        for w in (self.tol_lux, self.tol_cct, self.tol_duv):
            w.setToolTip("Größter erlaubter Unterschied zwischen den verglichenen Mittelwerten (max − min)")
        f.addRow("Messungen je Mittelwert", self.st_block)
        f.addRow("Vergleich über", self.st_means)
        f.addRow("Max. Unterschied Lux", self.tol_lux)
        f.addRow("Max. Unterschied CCT", self.tol_cct)
        f.addRow("Max. Unterschied Duv", self.tol_duv)
        v.addLayout(f)
        self.wait_change = QtWidgets.QCheckBox("Erst Änderung abwarten")
        self.wait_change.setChecked(settings.value("wait_change", "true") == "true")
        self.wait_change.setToolTip("Nach „Fortfahren“ wird erst wieder gesammelt, wenn sich das Licht "
                                    "über die Toleranz hinaus verändert hat.\n"
                                    "Verhindert, dass dieselbe Einstellung doppelt gespeichert wird, wenn du "
                                    "„Fortfahren“ drückst, bevor du das Licht verstellt hast.")
        self.beep = QtWidgets.QCheckBox("Ton beim Speichern")
        self.beep.setChecked(settings.value("beep", "true") == "true")
        v.addWidget(self.wait_change)
        v.addWidget(self.beep)
        hint = QtWidgets.QLabel("<small>Aus den Einzelmessungen werden laufend Mittelwerte gebildet und "
                                "miteinander verglichen. Erst wenn die letzten Mittelwerte übereinstimmen – sich "
                                "also nicht mehr verändern –, gilt das Licht als stabil: der Gesamtmittelwert "
                                "wird gespeichert und die Messung pausiert bis „Fortfahren“.</small>")
        hint.setWordWrap(True)
        v.addWidget(hint)
        lay.addWidget(g)

        g = QtWidgets.QGroupBox("LED-Evaluator-Export")
        v = QtWidgets.QVBoxLayout(g)
        self.folder = settings.value("eval_folder", os.path.expanduser("~/Desktop/HPCS-Export"))
        self.folder_lbl = QtWidgets.QLabel()
        self.folder_lbl.setWordWrap(True)
        self._show_folder()
        v.addWidget(self.folder_lbl)
        self.btn_folder = QtWidgets.QPushButton("Ordner wählen …")
        v.addWidget(self.btn_folder)
        f = QtWidgets.QFormLayout()
        self.auto_export = QtWidgets.QComboBox()
        self.auto_export.addItems(EXPORT_MODES)
        self.auto_export.setCurrentIndex(int(settings.value("auto_export", 1)))
        f.addRow("Auto-Export", self.auto_export)
        v.addLayout(f)
        hint = QtWidgets.QLabel("<small>Je Licht ein Unterordner, Dateien im HPCS-Format "
                                "(3200K_50pct_OHS-hhmmss.csv) – im Evaluator direkt in "
                                "„CSV-Messungen importieren“ ziehen.</small>")
        hint.setWordWrap(True)
        v.addWidget(hint)
        lay.addWidget(g)
        lay.addStretch()
        self.btn_folder.clicked.connect(self._pick_folder)
        for w in body.findChildren(QtWidgets.QComboBox):
            w.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            w.setMinimumContentsLength(8)
        self.setMinimumWidth(290)

    def _channel_changed(self, i):
        hue = CHANNELS[i][1]
        if hue is not None:
            self.hue.setValue(hue)
        self.hue.setEnabled(CHANNELS[i][0] not in ("Weiß", "RGB-Weiß"))

    def _show_folder(self):
        self.folder_lbl.setText(f"Ordner: <b>{self.folder.replace('/', '/&#8203;')}</b>")
        self.folder_lbl.setToolTip(self.folder)

    def _pick_folder(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Export-Ordner für den LED-Evaluator", self.folder)
        if d:
            self.folder = d
            self.s.setValue("eval_folder", d)
            self._show_folder()

    def light_folder(self, light: str) -> str:
        return os.path.join(self.folder, _safe(light)) if light else self.folder

    @staticmethod
    def _num(txt: str):
        try:
            return float(txt.replace(",", "."))
        except ValueError:
            return None

    def meta(self) -> dict:
        ch = self.channel.currentText()
        cct = self._num(self.cct.currentText())
        return {"light": self.light.currentText().strip(), "series": self.series.text().strip(),
                "cct_set": int(cct) if cct else None, "brightness_pct": self._num(self.bri.currentText()),
                "channel": ch, "hue": self.hue.value() if ch not in ("Weiß", "RGB-Weiß") else None,
                "reflector": None if self.reflector.currentText() == "–" else self.reflector.currentText()}

    def tolerance(self) -> Tolerance:
        return Tolerance(lux_pct=self.tol_lux.value(), cct_k=self.tol_cct.value(), duv=self.tol_duv.value())

    def save_settings(self):
        yn = lambda b: "true" if b.isChecked() else "false"
        for k, v in (("series", self.series.text()), ("n_avg", self.n_avg.value()), ("pause", self.pause.value()),
                     ("stop_after", self.stop_after.value()), ("autosave", yn(self.autosave)),
                     ("auto_export", self.auto_export.currentIndex()), ("light", self.light.currentText()),
                     ("st_block", self.st_block.value()), ("st_means", self.st_means.value()),
                     ("stab_tol_lux", self.tol_lux.value()), ("stab_tol_cct", self.tol_cct.value()),
                     ("stab_tol_duv", self.tol_duv.value()),
                     ("wait_change", yn(self.wait_change)), ("beep", yn(self.beep))):
            self.s.setValue(k, v)


RUN_MODES = [("single", "Einzeln", "Misst einmal (Mittel aus „Messungen je Wert“) und speichert."),
             ("constant", "Konstant", "Misst fortlaufend und speichert jeden Mittelwert – oder gezielt mit ★."),
             ("stable", "Auto-Stabil", "Speichert automatisch, sobald die Werte stabil sind, "
                                       "und wartet dann auf „Fortfahren“.")]


class ControlBar(QtWidgets.QFrame):
    """Large, always visible capture controls above the views."""

    def __init__(self):
        super().__init__()
        self.setObjectName("controlBar")
        h = QtWidgets.QHBoxLayout(self)
        h.setContentsMargins(12, 10, 12, 10)
        h.setSpacing(12)

        col = QtWidgets.QVBoxLayout()
        col.setSpacing(4)
        lbl = QtWidgets.QLabel("Messmodus")
        lbl.setObjectName("barCaption")
        col.addWidget(lbl)
        seg = QtWidgets.QHBoxLayout()
        seg.setSpacing(0)
        self.mode_group = QtWidgets.QButtonGroup(self)
        self.mode_buttons: Dict[str, QtWidgets.QPushButton] = {}
        for i, (key, text, tip) in enumerate(RUN_MODES):
            b = QtWidgets.QPushButton(text)
            b.setCheckable(True)
            b.setObjectName("seg")
            b.setProperty("pos", "first" if i == 0 else "last" if i == len(RUN_MODES) - 1 else "mid")
            b.setToolTip(tip)
            self.mode_group.addButton(b, i)
            self.mode_buttons[key] = b
            seg.addWidget(b)
        col.addLayout(seg)
        self.mode_hint = QtWidgets.QLabel()
        self.mode_hint.setObjectName("barCaption")
        self.mode_hint.setWordWrap(True)
        self.mode_hint.setMaximumWidth(330)
        col.addWidget(self.mode_hint)
        col.addStretch()
        h.addLayout(col)

        def big(text, name, tip):
            b = QtWidgets.QPushButton(text)
            b.setObjectName(name)
            b.setToolTip(tip)
            b.setMinimumSize(150, 58)
            b.setCursor(Qt.PointingHandCursor)
            h.addWidget(b)
            return b
        self.btn_start = big("▶  Start", "bigStart", "Messung starten / stoppen  (⌘M)")
        self.btn_save = big("★  Speichern", "bigSave", "Aktuellen Mittelwert jetzt speichern – die Messung läuft weiter  (⌘S)")
        self.btn_continue = big("⏵  Fortfahren", "bigContinue", "Nach einer gespeicherten Messung weitermessen  (⌘↩)")

        col = QtWidgets.QVBoxLayout()
        col.setSpacing(3)
        self.state_lbl = QtWidgets.QLabel()
        self.state_lbl.setObjectName("barState")
        self.state_lbl.setWordWrap(True)
        self.detail_lbl = QtWidgets.QLabel()
        self.detail_lbl.setObjectName("barDetail")
        self.detail_lbl.setTextFormat(Qt.RichText)
        self.detail_lbl.setWordWrap(True)
        self.fill = QtWidgets.QProgressBar()
        self.fill.setObjectName("fill")
        self.fill.setTextVisible(False)
        self.fill.setFixedHeight(8)
        col.addWidget(self.state_lbl)
        col.addWidget(self.fill)
        col.addWidget(self.detail_lbl)
        col.addStretch()
        h.addLayout(col, 1)

    def set_mode(self, key: str):
        self.mode_buttons[key].setChecked(True)
        self.mode_hint.setText(next(t for k, _, t in RUN_MODES if k == key))

    def mode(self) -> str:
        return RUN_MODES[max(0, self.mode_group.checkedId())][0]

    def set_status(self, title: str, detail: str = "", tone: str = ""):
        self.state_lbl.setText(title)
        self.detail_lbl.setText(detail)
        _restyle(self.state_lbl, tone=tone)

    def flash(self):
        _restyle(self, flash="true")
        QtCore.QTimer.singleShot(900, lambda: _restyle(self, flash="false"))


def _restyle(w: QtWidgets.QWidget, **props):
    """Set dynamic properties used by the style sheet and re-apply it."""
    for k, v in props.items():
        w.setProperty(k, v)
    w.style().unpolish(w)
    w.style().polish(w)


class EditDialog(QtWidgets.QDialog):
    def __init__(self, parent, m: Measurement, lights: List[str]):
        super().__init__(parent)
        self.setWindowTitle("Messung bearbeiten")
        f = QtWidgets.QFormLayout(self)
        meta = m.meta
        self.name = QtWidgets.QLineEdit(m.name)
        self.light = QtWidgets.QComboBox()
        self.light.setEditable(True)
        self.light.addItems(lights)
        self.light.setCurrentText(meta.get("light", ""))
        self.series = QtWidgets.QLineEdit(meta.get("series", ""))
        self.cct = QtWidgets.QLineEdit("" if meta.get("cct_set") is None else str(meta["cct_set"]))
        self.bri = QtWidgets.QLineEdit("" if meta.get("brightness_pct") is None else f"{meta['brightness_pct']:g}")
        self.channel = QtWidgets.QComboBox()
        self.channel.addItems([c for c, _ in CHANNELS])
        self.channel.setCurrentText(meta.get("channel", "Weiß"))
        self.hue = QtWidgets.QLineEdit("" if meta.get("hue") is None else str(meta["hue"]))
        self.reflector = QtWidgets.QComboBox()
        self.reflector.addItems(REFLECTORS)
        self.reflector.setCurrentText(meta.get("reflector") or "–")
        self.manual = QtWidgets.QCheckBox("markiert (★)")
        self.manual.setChecked(bool(meta.get("manual")))
        self.note = QtWidgets.QPlainTextEdit(m.note)
        self.note.setMaximumHeight(90)
        for lab, w in (("Name", self.name), ("Licht", self.light), ("Testserie", self.series),
                       ("Soll-CCT (K)", self.cct), ("Helligkeit (%)", self.bri), ("Kanal", self.channel),
                       ("Hue (°)", self.hue), ("Reflektor", self.reflector), ("", self.manual), ("Notiz", self.note)):
            f.addRow(lab, w)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def apply(self, m: Measurement):
        def num(t):
            try:
                return float(t.replace(",", "."))
            except ValueError:
                return None
        m.name = self.name.text().strip() or m.name
        m.note = self.note.toPlainText()
        cct = num(self.cct.text())
        hue = num(self.hue.text())
        m.meta.update(light=self.light.currentText().strip(), series=self.series.text().strip(),
                      cct_set=int(cct) if cct else None, brightness_pct=num(self.bri.text()),
                      channel=self.channel.currentText(), hue=int(hue) if hue is not None else None,
                      reflector=None if self.reflector.currentText() == "–" else self.reflector.currentText(),
                      manual=self.manual.isChecked())


# --------------------------------------------------------------------------------------
class MainWindow(QtWidgets.QMainWindow):
    req_connect = QtCore.Signal(str)
    req_disconnect = QtCore.Signal()
    req_cycle = QtCore.Signal(int, float, int, str)
    req_read_last = QtCore.Signal()
    req_reading = QtCore.Signal(int, float)
    req_finalize = QtCore.Signal(str)
    req_dump = QtCore.Signal(str)
    req_stop_continuous = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1600, 940)
        self.settings = QtCore.QSettings("HPCS320", "Studio")
        self.history = History()
        self.current: Optional[Measurement] = None
        self.items: Dict[int, Measurement] = {}
        self.connected = False
        self.measuring = False
        self.const_running = False
        self.const_saved = 0
        self.const_cycle = 0
        self.last_const: Optional[Measurement] = None
        self.run_mode = self.settings.value("run_mode", "single")
        if self.run_mode not in {k for k, _, _ in RUN_MODES}:
            self.run_mode = "single"
        # auto-stable mode: None | "measuring" | "finalizing" | "paused" (waits for „Fortfahren“)
        self.stable_state: Optional[str] = None
        self.tracker: Optional[StabilityTracker] = None
        self.stable_saved = 0
        self.last_stable_vals: Optional[dict] = None
        self._stable_forced = False
        self._last_live_draw = 0.0

        self.thread = QtCore.QThread(self)
        self.worker = DeviceWorker()
        self.worker.moveToThread(self.thread)
        self.req_connect.connect(self.worker.do_connect)
        self.req_disconnect.connect(self.worker.do_disconnect)
        self.req_cycle.connect(self.worker.do_cycle)
        self.req_read_last.connect(self.worker.do_read_last)
        self.req_reading.connect(self.worker.do_reading)
        self.req_finalize.connect(self.worker.do_finalize)
        self.req_dump.connect(self.worker.do_dump_raw)
        self.req_stop_continuous.connect(self.worker.do_stop_continuous)
        # only bound methods of this (GUI-thread) object → always queued into the GUI thread
        self.worker.ready.connect(self._drain_results)
        self.worker.disconnected.connect(self.on_disconnected)
        self.worker.progress.connect(self.on_progress)
        self.worker.cycle_failed.connect(self.on_cycle_failed)
        self.worker.error.connect(self.on_error)
        self.worker.logline.connect(self.on_logline)
        self.worker.busy.connect(self.on_busy)
        self.thread.start()

        self.next_timer = QtCore.QTimer(self)
        self.next_timer.setSingleShot(True)
        self.next_timer.timeout.connect(self._next_cycle)

        self._build_toolbar()
        self._build_ui()
        self._build_menu()
        self._apply_style()
        self.refresh_ports()
        self.reload_history()
        self.set_app_mode(str(self.settings.value("app_mode", "lab")))

    # -- construction ------------------------------------------------------------------
    def _build_toolbar(self):
        tb = self.addToolBar("Gerät")
        tb.setMovable(False)
        self.port = QtWidgets.QComboBox()
        self.port.setMinimumWidth(230)
        tb.addWidget(QtWidgets.QLabel(" Anschluss: "))
        tb.addWidget(self.port)
        b = QtWidgets.QToolButton()
        b.setText("↻")
        b.setToolTip("Anschlüsse neu suchen")
        b.clicked.connect(self.refresh_ports)
        tb.addWidget(b)
        self.btn_connect = QtWidgets.QPushButton("Verbinden")
        self.btn_connect.clicked.connect(self.toggle_connect)
        tb.addWidget(self.btn_connect)
        tb.addSeparator()
        tb.addWidget(QtWidgets.QLabel(" Integration: "))
        self.mode = QtWidgets.QComboBox()
        self.mode.addItems(["Automatisch", "Fest"])
        self.mode.setCurrentIndex(int(self.settings.value("mode", 0)))
        tb.addWidget(self.mode)
        self.integ = QtWidgets.QDoubleSpinBox()
        self.integ.setRange(0.1, 10000)
        self.integ.setDecimals(1)
        self.integ.setSuffix(" ms")
        self.integ.setValue(float(self.settings.value("integ", 100)))
        tb.addWidget(self.integ)
        self.mode.currentIndexChanged.connect(lambda i: self.integ.setEnabled(i == 1))
        self.integ.setEnabled(self.mode.currentIndex() == 1)
        tb.addSeparator()
        btn_read = QtWidgets.QPushButton("Gerätewert lesen")
        btn_read.setToolTip("Letzte am Gerät ausgelöste Messung abholen und speichern")
        btn_read.clicked.connect(lambda: self.connected and self.req_read_last.emit())
        tb.addWidget(btn_read)
        tb.addSeparator()
        self.app_mode_group = QtWidgets.QButtonGroup(self)
        for i, (txt, tip) in enumerate((("Labor", "Alle Auswertungen, Messreihen, Export"),
                                         ("Set", "Filmset: große Werte, Lichter-Board, Kontrast, ND, Abstand"))):
            b = QtWidgets.QPushButton(txt)
            b.setCheckable(True)
            b.setObjectName("seg")
            b.setProperty("pos", "first" if i == 0 else "last")
            b.setToolTip(tip)
            self.app_mode_group.addButton(b, i)
            tb.addWidget(b)
        self.app_mode_group.idClicked.connect(lambda i: self.set_app_mode("set" if i else "lab"))
        spacer = QtWidgets.QWidget()
        spacer.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        tb.addWidget(spacer)
        self.status = QtWidgets.QLabel("Nicht verbunden ")
        tb.addWidget(self.status)

    def _build_ui(self):
        # capture dock
        self.panel = CapturePanel(self.settings)
        dock = QtWidgets.QDockWidget("Aufnahme", self)
        dock.setObjectName("capture")
        dock.setWidget(self.panel)
        dock.setFeatures(QtWidgets.QDockWidget.DockWidgetMovable | QtWidgets.QDockWidget.DockWidgetClosable)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)
        self.capture_dock = dock
        self.panel.btn_new_light.clicked.connect(self.new_light)
        self.panel.light.currentTextChanged.connect(lambda t: self.settings.setValue("light", t))

        split = QtWidgets.QSplitter()
        left = QtWidgets.QWidget()
        ll = QtWidgets.QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.head = QtWidgets.QLabel()
        self.head.setTextFormat(Qt.RichText)
        self.head.setWordWrap(True)
        ll.addWidget(self.head)
        grid = QtWidgets.QGridLayout()
        grid.setSpacing(5)
        self.tiles = {k: Tile(t, u) for k, t, u in (
            ("lux", "Beleuchtungsstärke", "lx"), ("cct", "Farbtemperatur", "K"), ("duv", "Duv", ""),
            ("ra", "CRI Ra", ""), ("r9", "R9", ""), ("tlci", "TLCI", ""), ("rf", "TM-30 Rf", ""),
            ("rg", "TM-30 Rg", ""), ("ssi", "SSI", ""), ("sdcm", "SDCM", ""))}
        for i, t in enumerate(self.tiles.values()):
            grid.addWidget(t, i // 2, i % 2)
        ll.addLayout(grid)
        self.table = QtWidgets.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Größe", "Wert", "Einheit"])
        self.table.verticalHeader().hide()
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        self.table.setWordWrap(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        ll.addWidget(self.table, 1)
        left.setMinimumWidth(330)

        self.tabs = QtWidgets.QTabWidget()
        self.v_spec = SpectrumView()
        self.v_ssi = SSIView()
        self.v_cie = CIEView()
        self.v_detail = ChromaDetailView()
        self.v_cri = CRIView()
        self.v_tm30 = TM30View()
        self.v_swatch = SwatchView()
        self.v_tlci = TLCIView()
        self.v_time = TimeSeriesView()
        self.v_cmp = CompareView()
        self.v_expo = ExposureView(self.settings)
        self.v_cockpit = CockpitView(self.settings, self.v_expo)
        self.v_filter = FilterTestView(self.settings)
        self.v_cockpit.btn_target.clicked.connect(lambda: self.v_cockpit.set_target_light(self.current))
        self.v_cockpit.btn_big.toggled.connect(self._cockpit_big)
        self.v_filter.btn_ref.clicked.connect(lambda: self.v_filter.set_reference(self.current))
        self.v_expo.iso.currentTextChanged.connect(lambda *_: self.v_cockpit.display(self.current))
        for w, name in ((self.v_cockpit, "Cockpit"), (self.v_spec, "Spektrum"), (self.v_ssi, "SSI"), (self.v_cie, "CIE 1931"),
                        (self.v_detail, "Farbort-Detail"), (self.v_cri, "CRI"), (self.v_tm30, "TM-30"),
                        (self.v_swatch, "Farbproben"), (self.v_tlci, "TLCI"), (self.v_time, "Zeitverlauf"),
                        (self.v_cmp, "Vergleich"), (self.v_expo, "Belichtung && Filter"),
                        (self.v_filter, "Filtertest")):
            self.tabs.addTab(w, name)
        self.tabs.currentChanged.connect(lambda *_: self.update_views())

        right = QtWidgets.QWidget()
        rl = QtWidgets.QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        f = QtWidgets.QFormLayout()
        self.f_light = QtWidgets.QComboBox()
        self.f_series = QtWidgets.QComboBox()
        self.f_star = QtWidgets.QCheckBox("nur markierte (★)")
        f.addRow("Licht", self.f_light)
        f.addRow("Serie", self.f_series)
        f.addRow("", self.f_star)
        rl.addLayout(f)
        self.f_light.currentIndexChanged.connect(lambda *_: self._filter_changed(light=True))
        self.f_series.currentIndexChanged.connect(lambda *_: self._filter_changed())
        self.f_star.toggled.connect(lambda *_: self._filter_changed())
        rl.addWidget(QtWidgets.QLabel("Haken = im Vergleich/Overlay einblenden"))
        self.list = QtWidgets.QListWidget()
        self.list.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.list.currentItemChanged.connect(self.on_select)
        self.list.itemChanged.connect(lambda *_: self.update_views())
        self.list.itemDoubleClicked.connect(lambda *_: self.edit_selected())
        rl.addWidget(self.list, 1)
        g = QtWidgets.QGridLayout()
        btns = [("Bearbeiten …", self.edit_selected), ("Löschen", self.delete_selected),
                ("→ LED-Evaluator", self.export_evaluator), ("PDF-Bericht", self.export_pdf),
                ("CSV (Tabelle)", self.export_csv), ("JSON", self.export_json),
                ("HPCS-CSV importieren", self.import_hpcs), ("JSON importieren", self.import_json)]
        for i, (txt, fn) in enumerate(btns):
            b = QtWidgets.QPushButton(txt)
            b.clicked.connect(fn)
            g.addWidget(b, i // 2, i % 2)
        rl.addLayout(g)
        right.setMinimumWidth(270)

        split.addWidget(left)
        split.addWidget(self.tabs)
        split.addWidget(right)
        self._side_panels = (left, right)
        split.setStretchFactor(1, 1)
        split.setSizes([360, 820, 290])
        self.bar = ControlBar()
        self.bar.set_mode(self.run_mode)
        self.bar.mode_group.idClicked.connect(self._mode_changed)
        self.bar.btn_start.clicked.connect(self.start_stop)
        self.bar.btn_save.clicked.connect(self.save_now)
        self.bar.btn_continue.clicked.connect(self.continue_run)
        self.bar.set_status("Nicht verbunden", "Oben einen Anschluss (oder „Simulator“) wählen und <b>Verbinden</b>.")
        central = QtWidgets.QWidget()
        cl = QtWidgets.QVBoxLayout(central)
        cl.setContentsMargins(6, 6, 6, 0)
        cl.setSpacing(6)
        cl.addWidget(self.bar)
        self.v_set = SetView(self.settings, self.v_expo)
        self.v_set.night_changed.connect(self._apply_style)
        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(split)
        self.stack.addWidget(self.v_set)
        cl.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self._update_controls()

        self.log_dock = QtWidgets.QDockWidget("Kommunikationsprotokoll", self)
        self.log_dock.setObjectName("log")
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        self.log_dock.setWidget(self.log)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.log_dock)
        self.log_dock.hide()
        self.log_dock.visibilityChanged.connect(self._log_visibility)
        self.statusBar().showMessage("Bereit – wähle „Simulator“, um ohne Gerät zu testen.")

    def _build_menu(self):
        mb = self.menuBar()
        f = mb.addMenu("Ablage")
        f.addAction("Neues Licht …", self.new_light, QtGui.QKeySequence("Ctrl+N"))
        f.addSeparator()
        f.addAction("Für LED-Evaluator exportieren …", self.export_evaluator, QtGui.QKeySequence("Ctrl+E"))
        f.addAction("PDF-Bericht …", self.export_pdf)
        f.addAction("CSV-Tabelle exportieren …", self.export_csv)
        f.addAction("JSON exportieren …", self.export_json)
        f.addSeparator()
        f.addAction("HPCS-CSV importieren …", self.import_hpcs)
        f.addAction("JSON importieren …", self.import_json)
        f.addSeparator()
        f.addAction("Alle Kennwerte neu berechnen", self.recompute_all)
        d = mb.addMenu("Gerät")
        d.addAction("Verbinden / Trennen", self.toggle_connect)
        d.addAction("Start / Stopp", self.start_stop, QtGui.QKeySequence("Ctrl+M"))
        d.addAction("Diese Messung speichern", self.save_now, QtGui.QKeySequence("Ctrl+S"))
        d.addAction("Fortfahren (Auto-Stabil)", self.continue_run, QtGui.QKeySequence("Ctrl+Return"))
        d.addSeparator()
        d.addAction("Einzelmessung", self.measure)
        d.addAction("Letzten Gerätewert lesen", lambda: self.connected and self.req_read_last.emit())
        d.addSeparator()
        d.addAction("Rohdatensatz speichern (Diagnose) …", self.dump_raw)
        v = mb.addMenu("Darstellung")
        v.addAction("Labor-Modus", lambda: self.set_app_mode("lab"), QtGui.QKeySequence("Ctrl+1"))
        v.addAction("Set-Modus", lambda: self.set_app_mode("set"), QtGui.QKeySequence("Ctrl+2"))
        v.addSeparator()
        v.addAction(self.capture_dock.toggleViewAction())
        v.addAction(self.log_dock.toggleViewAction())
        h = mb.addMenu("Hilfe")
        h.addAction("Über …", lambda: QtWidgets.QMessageBox.about(
            self, APP_NAME, f"<b>{APP_NAME}</b><br>Mac-Software für das HPCS-320 Spektrometer.<br>"
            "Protokoll aus OHSP 1.50 rekonstruiert. TM-30, SSI und TLCI identisch zum LED Evaluator."))

    def _apply_style(self):
        dark = is_dark(self)
        pg.setConfigOptions(antialias=True)
        tile_bg = "#2a2a2c" if dark else "#f3f4f6"
        bar_bg = "#232325" if dark else "#eef1f5"
        off_bg = "#48484c" if dark else "#c4c8ce"
        off_fg = "#8e8e93" if dark else "#f4f5f7"
        seg_bg = "#3a3a3d" if dark else "#ffffff"
        seg_bd = "#5a5a5e" if dark else "#b8bec7"
        self.setStyleSheet(f"""
            QFrame#tile {{ background: {tile_bg}; border-radius: 8px; }}
            QLabel#tileTitle {{ color: #888; font-size: 11px; }}
            QLabel#tileValue {{ font-size: 22px; font-weight: 600; }}
            QLabel#tileUnit {{ color: #888; font-size: 12px; padding-bottom: 3px; }}
            QFrame#ckTile {{ background: {tile_bg}; border-radius: 10px; }}
            QLabel#ckTitle {{ color: #888; font-size: 11px; }}
            QLabel#ckValue {{ font-size: 30px; font-weight: 700; }}
            QLabel#ckValueSmall {{ font-size: 22px; font-weight: 650; }}
            QLabel#ckUnit {{ color: #888; font-size: 13px; padding-bottom: 4px; }}
            QLabel#ckSub {{ color: #888; font-size: 11px; }}

            QFrame#controlBar {{ background: {bar_bg}; border-radius: 12px; border: 2px solid transparent; }}
            QFrame#controlBar[flash="true"] {{ border: 2px solid #2e9d4e; }}
            QLabel#barCaption {{ color: #888; font-size: 11px; }}
            QLabel#barState {{ font-size: 18px; font-weight: 700; }}
            QLabel#barState[tone="ok"] {{ color: #2e9d4e; }}
            QLabel#barState[tone="wait"] {{ color: #2f7de1; }}
            QLabel#barState[tone="warn"] {{ color: #d98a0b; }}
            QLabel#barDetail {{ font-size: 12px; }}
            QProgressBar#fill {{ border: none; border-radius: 4px; background: {off_bg}; }}
            QProgressBar#fill::chunk {{ border-radius: 4px; background: #2e9d4e; }}

            QPushButton#seg {{ background: {seg_bg}; border: 1px solid {seg_bd}; padding: 7px 14px;
                               font-size: 13px; font-weight: 600; }}
            QPushButton#seg[pos="first"] {{ border-top-left-radius: 7px; border-bottom-left-radius: 7px; }}
            QPushButton#seg[pos="last"] {{ border-top-right-radius: 7px; border-bottom-right-radius: 7px; }}
            QPushButton#seg:checked {{ background: #2f7de1; border-color: #2f7de1; color: white; }}
            QPushButton#seg:disabled {{ color: #888; }}
            QPushButton#seg:checked:disabled {{ background: #6f9fdc; color: #eef; }}

            QPushButton#bigStart, QPushButton#bigSave, QPushButton#bigContinue {{
                color: white; border: none; border-radius: 10px; padding: 8px 20px;
                font-size: 19px; font-weight: 700; }}
            QPushButton#bigStart {{ background: #2e9d4e; }}
            QPushButton#bigStart:hover {{ background: #33ad57; }}
            QPushButton#bigStart[running="true"] {{ background: #d0453a; }}
            QPushButton#bigStart[running="true"]:hover {{ background: #dd5247; }}
            QPushButton#bigSave {{ background: #d99a1e; }}
            QPushButton#bigSave:hover {{ background: #e6a72a; }}
            QPushButton#bigContinue {{ background: #2f7de1; }}
            QPushButton#bigContinue:hover {{ background: #4189ea; }}
            QPushButton#bigContinue[attention="true"] {{ border: 3px solid #ffd54a; }}
            QPushButton#bigStart:pressed, QPushButton#bigSave:pressed, QPushButton#bigContinue:pressed {{
                padding-top: 10px; }}
            QPushButton#bigStart:disabled, QPushButton#bigSave:disabled, QPushButton#bigContinue:disabled {{
                background: {off_bg}; color: {off_fg}; border: none; }}
        """ + (NIGHT_CSS if self._night_on() else ""))

    def _night_on(self) -> bool:
        return (getattr(self, "app_mode", "lab") == "set" and hasattr(self, "v_set")
                and self.v_set.night.isChecked())

    # -- device ------------------------------------------------------------------------
    def refresh_ports(self):
        cur = self.port.currentData() or self.settings.value("port", "")
        self.port.clear()
        for p in list_ports():
            self.port.addItem(p, p)
        self.port.addItem("Simulator (ohne Gerät)", "simulator")
        i = self.port.findData(cur)
        if i >= 0:
            self.port.setCurrentIndex(i)

    def toggle_connect(self):
        if self.connected:
            self.stop_run()
            self.req_disconnect.emit()
        else:
            port = self.port.currentData()
            self.settings.setValue("port", port)
            self.status.setText("Verbinde … ")
            self.req_connect.emit(port)

    def on_connected(self, ident):
        self.connected = True
        self.btn_connect.setText("Trennen")
        integ = getattr(ident, "integration", None)
        auto = getattr(ident, "auto_integration", None)
        txt = f"● {ident.model} ({ident.framing}" + (f", 0x{ident.address:02X}" if ident.framing == "legacy" else "") + ")"
        if integ:
            txt += f"  ·  {integ:.1f} ms" + {True: " · Auto", False: " · Fest"}.get(auto, "")
        if auto is not None:
            # take over the device's setting, so connecting never changes it unasked
            self.mode.setCurrentIndex(0 if auto else 1)
            if not auto and integ:
                self.integ.setValue(integ)
        self.status.setText(txt + " ")
        if ident.model and "320" not in ident.model:
            self.statusBar().showMessage(f"Achtung: Modell „{ident.model}“ – Datensatzformat ist nur für HPCS-320 rekonstruiert.")
        self.bar.set_status("Bereit", f"Verbunden mit {ident.model}. Modus wählen und den grünen Knopf drücken.")
        self._update_controls()

    def on_disconnected(self):
        self.stop_run(quiet=True)
        self.connected = False
        self.btn_connect.setText("Verbinden")
        self.status.setText("Nicht verbunden ")
        self.bar.set_status("Nicht verbunden", "Oben einen Anschluss (oder „Simulator“) wählen und <b>Verbinden</b>.")
        self._update_controls()

    def on_busy(self, b: bool):
        self.measuring = b
        self.btn_connect.setEnabled(not b)
        self._update_controls()

    def _require(self) -> bool:
        if not self.connected:
            self.statusBar().showMessage("Bitte zuerst verbinden (oder Simulator wählen).", 4000)
            return False
        if not self.panel.light.currentText().strip():
            self.statusBar().showMessage("Tipp: Lichtname im Aufnahme-Panel eintragen – Messungen werden danach gruppiert.", 6000)
        return True

    def _device_mode(self) -> int:
        self.settings.setValue("mode", self.mode.currentIndex())
        self.settings.setValue("integ", self.integ.value())
        self.panel.save_settings()
        return MODE_AUTO if self.mode.currentIndex() == 0 else MODE_FIXED

    def _start_cycle(self, tag: str):
        mode = self._device_mode()
        self.req_cycle.emit(mode, self.integ.value(), self.panel.n_avg.value(), tag)

    # -- controls ------------------------------------------------------------------------
    def is_running(self) -> bool:
        return self.const_running or self.stable_state is not None

    def _mode_changed(self, *_):
        key = self.bar.mode()
        self.run_mode = key
        self.settings.setValue("run_mode", key)
        self.bar.set_mode(key)
        self._update_controls()

    def _update_controls(self):
        bar = self.bar
        running = self.is_running()
        mode = self.run_mode
        for b in bar.mode_buttons.values():
            b.setEnabled(not running)
        if running:
            bar.btn_start.setText("■  Stopp")
        else:
            bar.btn_start.setText("▶  Messen" if mode == "single" else "▶  Start")
        _restyle(bar.btn_start, running="true" if running else "false")
        bar.btn_start.setEnabled(self.connected and (running or not self.measuring))

        bar.btn_save.setVisible(mode != "single")
        if self.const_running:
            bar.btn_save.setEnabled(self.last_const is not None)
        elif self.stable_state == "measuring":
            bar.btn_save.setEnabled(self.tracker is not None and self.tracker.fill > 0)
        else:
            bar.btn_save.setEnabled(False)

        bar.btn_continue.setVisible(mode == "stable")
        waiting = self.stable_state == "measuring" and self.tracker is not None and self.tracker.state == WAIT_CHANGE
        bar.btn_continue.setEnabled(self.stable_state == "paused" or waiting)
        bar.btn_continue.setText("⏵  Ohne Änderung" if waiting else "⏵  Fortfahren")
        _restyle(bar.btn_continue, attention="true" if self.stable_state == "paused" else "false")
        bar.fill.setVisible(mode == "stable" and self.stable_state is not None)

    def start_stop(self):
        if self.is_running():
            self.stop_run()
        elif self.run_mode == "single":
            self.measure()
        elif self.run_mode == "constant":
            self.start_constant()
        else:
            self.start_stable()

    def stop_run(self, quiet: bool = False):
        was_const, was_stable = self.const_running, self.stable_state is not None
        self.const_running = False
        self.stable_state = None
        self.next_timer.stop()
        if was_const or was_stable:
            self.worker.cancel()
            self.req_stop_continuous.emit()
        if not quiet and was_const:
            self.bar.set_status("Gestoppt", f"Konstantmessung: {self.const_saved} Mittelwerte gespeichert.")
        elif not quiet and was_stable:
            self.bar.set_status("Gestoppt", f"Auto-Stabil: {self.stable_saved} stabile Werte gespeichert.")
        self._update_controls()

    def measure(self):
        if self.measuring or self.is_running() or not self._require():
            return
        n = self.panel.n_avg.value()
        self.bar.set_status("Misst …", f"Einzelmessung · Mittel aus {n}")
        self._start_cycle("single")

    # -- constant mode -----------------------------------------------------------------
    def start_constant(self):
        if self.is_running() or not self._require():
            return
        self.const_running = True
        self.const_saved = 0
        self.const_cycle = 0
        if not self.panel.series.text().strip():
            self.panel.series.setText(_dt.datetime.now().strftime("Konstant %Y-%m-%d %H:%M"))
        self.bar.set_status("Konstantmessung läuft …", "")
        self._update_controls()
        self._next_cycle()

    def _next_cycle(self):
        if not self.is_running():
            return
        if self.measuring:
            self.next_timer.start(200)
            return
        if self.const_running:
            self.const_cycle += 1
            self._start_cycle("constant")
        elif self.stable_state == "measuring":
            self.req_reading.emit(self._device_mode(), self.integ.value())

    def _drain_results(self):
        while True:
            try:
                item = self.worker.results.get_nowait()
            except queue.Empty:
                return
            if item[0] == "connected":
                self.on_connected(item[1])
            elif item[0] == "cycle":
                self.on_cycle_done(*item[1:])
            elif item[0] == "reading":
                self.on_reading(*item[1:])

    def on_progress(self, i, n, lux, cct):
        if self.const_running:
            self.bar.set_status(f"Konstant · Zyklus {self.const_cycle}",
                                f"Messung {i}/{n}: {lux:.0f} lx · {cct:.0f} K · {self.const_saved} gespeichert")
        elif not self.is_running():
            self.bar.set_status("Misst …", f"Messung {i}/{n}: {lux:.0f} lx · {cct:.0f} K")

    def on_cycle_failed(self, tag):
        if tag == "constant" and self.const_running:
            self.next_timer.start(max(1000, int(self.panel.pause.value() * 1000)))
        elif tag == "reading" and self.stable_state == "measuring":
            self.next_timer.start(1000)
        elif tag == "stable" and self.stable_state == "finalizing":
            self.stable_state = "measuring"
            self.tracker = self._new_tracker(None)
            self.next_timer.start(500)
        elif tag == "single":
            self.bar.set_status("Messung fehlgeschlagen", "Details in der Statuszeile.", "warn")
        self._update_controls()

    def _measurement_name(self, meta: dict, ts: str) -> str:
        parts = [meta.get("light") or ""]
        tok = evaluator_export.plan_tokens(meta)
        if tok:
            parts.append(" ".join(tok))
        parts.append(ts[11:])
        return " · ".join(p for p in parts if p)

    def on_cycle_done(self, m: Measurement, stats, tag):
        m.extra["meta"] = {k: v for k, v in self.panel.meta().items() if v not in (None, "")}
        m.name = self._measurement_name(m.meta, m.timestamp)
        if tag == "stable":
            self._stable_saved(m)
        elif tag == "constant":
            self.last_const = m
            if self.panel.autosave.isChecked():
                m.meta["auto"] = True
                self._store(m, manual=False)
                self.const_saved += 1
            else:
                self.current = m
                self.update_views()
            self.bar.set_status(
                f"Konstant · Zyklus {self.const_cycle} fertig",
                f"{m.device.get('lux', 0):.0f} lx · {m.device.get('cct', 0):.0f} K · Mittel aus {stats.get('n', 1)}"
                f" · <b>{self.const_saved} gespeichert</b>")
            stop = self.panel.stop_after.value()
            if stop and self.const_cycle >= stop:
                self.stop_run()
            elif self.const_running:
                self.next_timer.start(int(self.panel.pause.value() * 1000))
        else:
            m.meta["manual"] = True
            self._store(m, manual=True)
            self.bar.set_status("Gespeichert ✓", f"{m.name} · {m.device.get('lux', 0):.0f} lx · "
                                f"{m.device.get('cct', 0):.0f} K", "ok")
            self.bar.flash()
        self._update_controls()

    def save_now(self):
        """★: constant mode → store the latest result (loop keeps running);
        auto-stable → store the current window average right away."""
        if self.stable_state == "measuring":
            if self.tracker is None or not self.tracker.fill:
                self.statusBar().showMessage("Noch keine Messung im Stabilitätsfenster.", 4000)
                return
            self._finalize_stable(forced=True)
            return
        m = self.last_const
        if m is None or not self.const_running:
            self.statusBar().showMessage("Speichern geht während einer laufenden Konstant- oder Auto-Stabil-Messung.", 4000)
            return
        meta = self.panel.meta()
        if m.id is not None:
            # already auto-saved: store a separate marked copy so the time series stays untouched
            src = m.id
            m = copy.deepcopy(m)
            m.id = None
            m.meta["copy_of"] = src
        m.meta.update(meta)
        m.meta.pop("auto", None)
        m.meta["manual"] = True
        m.name = "★ " + self._measurement_name(m.meta, m.timestamp)
        self._store(m, manual=True)
        self.bar.flash()
        self.statusBar().showMessage(f"Gespeichert: {m.name}", 5000)

    # -- auto-stable mode ----------------------------------------------------------------
    def _new_tracker(self, ref: Optional[dict]) -> StabilityTracker:
        return StabilityTracker(self.panel.st_block.value(), self.panel.st_means.value(), self.panel.tolerance(),
                                wait_change_from=ref)

    def start_stable(self):
        if self.is_running() or not self._require():
            return
        self.stable_saved = 0
        self.tracker = self._new_tracker(None)
        self.stable_state = "measuring"
        if not self.panel.series.text().strip():
            self.panel.series.setText(_dt.datetime.now().strftime("Stabil %Y-%m-%d %H:%M"))
        self.bar.set_status("Vergleiche Mittelwerte …", "Erste Messung läuft.")
        self._update_controls()
        self._next_cycle()

    def continue_run(self):
        if self.stable_state == "paused":
            ref = self.last_stable_vals if self.panel.wait_change.isChecked() else None
            self.tracker = self._new_tracker(ref)
            self.stable_state = "measuring"
            if ref:
                self.bar.set_status("Warte auf Änderung am Licht …", "Licht jetzt verstellen.", "warn")
            else:
                self.bar.set_status("Vergleiche Mittelwerte …", "Messung läuft.")
            self._update_controls()
            self._next_cycle()
        elif self.stable_state == "measuring" and self.tracker is not None and self.tracker.state == WAIT_CHANGE:
            self.tracker.skip_wait()
            self.bar.set_status("Vergleiche Mittelwerte …", "Ohne Änderung – Messung läuft.")
            self._update_controls()

    def on_reading(self, rec, live: Measurement):
        if self.stable_state != "measuring" or self.tracker is None:
            return
        state = self.tracker.add(rec.values, rec)
        live.extra["meta"] = {k: v for k, v in self.panel.meta().items() if v not in (None, "")}
        live.name = "Live (nicht gespeichert)"
        self.current = live
        now = time.monotonic()
        if now - self._last_live_draw > 0.8 or state == STABLE:
            self._last_live_draw = now
            self.update_views()
        self._show_stable_status(rec.values)
        if state == STABLE:
            self._finalize_stable(forced=False)
        else:
            self._update_controls()
            self.next_timer.start(0)

    def _show_stable_status(self, v: dict):
        t, tol = self.tracker, self.panel.tolerance()
        nxt = (f"Messung {t.block_fill}/{t.block} für den nächsten Mittelwert" if t.block_fill
               else "neuer Mittelwert gebildet")
        now_txt = (f"{nxt} · aktuell {v.get('lux', 0):.0f} lx · "
                   f"{v.get('cct', 0):.0f} K · Duv {v.get('duv', 0):+.4f} · {self.stable_saved} gespeichert")

        def chips(d, within_good=True):
            out = []
            for key, label, fmt, unit in (("lux", "Lux", ".1f", " %"), ("cct", "CCT", ".0f", " K"),
                                          ("duv", "Duv", ".4f", "")):
                lim = tol.limits()[key]
                inside = d[key] <= lim
                col = ("#2e9d4e" if inside else "#d98a0b") if within_good else ("#888" if inside else "#2f7de1")
                out.append(f"<span style='color:{col}'><b>{label} {d[key]:{fmt}}{unit}</b></span> / {lim:{fmt}}{unit}")
            return " · ".join(out)

        total = t.means * t.block
        self.bar.fill.setMaximum(total)
        if t.state == WAIT_CHANGE:
            self.bar.fill.setValue(0)
            d = t.change_dev() or {"lux": 0.0, "cct": 0.0, "duv": 0.0}
            self.bar.set_status("Warte auf Änderung am Licht …",
                                f"Unterschied zum zuletzt gespeicherten Wert: {chips(d, within_good=False)}<br>"
                                f"Eine Änderung zählt, wenn 2 Mittelwerte in Folge darüber liegen.<br>{now_txt}",
                                "warn")
            return
        self.bar.fill.setValue(min(total, len(t.blocks) * t.block + t.block_fill))
        means = t.block_means
        if means:
            seq = " → ".join(f"{m['lux']:.0f} lx / {m['cct']:.0f} K" for m in means)
            line1 = f"Mittelwerte: {seq}"
        else:
            line1 = "Erster Mittelwert wird gebildet …"
        line2 = f"Unterschied der Mittelwerte: {chips(t.spread())}" if len(means) > 1 else ""
        if t.dropped:
            line2 = ("<span style='color:#d98a0b'><b>↺ Neuer Mittelwert weicht ab – Licht verändert sich noch, "
                     "Vergleich beginnt neu</b></span>" + (f"<br>{line2}" if line2 else ""))
        detail = "<br>".join(x for x in (line1, line2, now_txt) if x)
        self.bar.set_status(f"Vergleiche Mittelwerte … {len(means)}/{t.means} stimmen überein", detail)

    def _finalize_stable(self, forced: bool):
        recs = list(self.tracker.all_items() if forced else self.tracker.items)
        self.stable_state = "finalizing"
        self._stable_forced = forced
        self.next_timer.stop()
        if self.measuring:
            self.worker.cancel()            # a reading still in flight is not needed any more
        self.worker.inbox.put(recs)
        self.req_finalize.emit("stable")
        self.bar.set_status("Speichere Mittelwert …", f"Mittel aus {len(recs)} Messungen")
        self._update_controls()

    def _stable_saved(self, m: Measurement):
        tol = self.panel.tolerance()
        m.meta["manual"] = True
        m.meta["stable"] = {"forced": bool(self._stable_forced), "per_mean": self.panel.st_block.value(),
                            "means": self.panel.st_means.value(), "max_diff_lux_pct": tol.lux_pct,
                            "max_diff_cct_k": tol.cct_k, "max_diff_duv": tol.duv}
        self._store(m, manual=True)
        self.stable_saved += 1
        self.last_stable_vals = values_of(m.device)
        if self.panel.beep.isChecked():
            QtWidgets.QApplication.beep()
        self.bar.flash()
        how = "manuell gespeichert" if self._stable_forced else "stabil – gespeichert"
        detail = (f"<b>{m.device.get('lux', 0):.0f} lx · {m.device.get('cct', 0):.0f} K · "
                  f"Duv {m.device.get('duv', 0):+.4f}</b> · Mittel aus {m.n_avg} Messungen"
                  + ("" if self._stable_forced else f" ({self.panel.st_means.value()} übereinstimmende Mittelwerte)")
                  + f" · {self.stable_saved} gespeichert<br>"
                  "Licht verstellen und <b>Fortfahren</b> drücken (⌘↩).")
        if self.stable_state == "finalizing":
            self.stable_state = "paused"
            self.bar.set_status(f"✓ {how.capitalize()}", detail, "ok")
        else:
            self.bar.set_status(f"✓ {how.capitalize()}", f"{m.name}", "ok")

    def _store(self, m: Measurement, manual: bool):
        self.history.add(m)
        mode = self.panel.auto_export.currentIndex()
        if mode == 2 or (mode == 1 and manual):
            try:
                folder = self.panel.light_folder(m.meta.get("light", ""))
                path = evaluator_export.export_one(m, folder)
                self.statusBar().showMessage(f"Gespeichert + exportiert: {path}", 5000)
            except Exception as e:
                self.on_error(f"Auto-Export fehlgeschlagen: {e}")
        self._ensure_light(m.meta.get("light", ""))
        self.reload_history(select_id=m.id)

    # -- lights --------------------------------------------------------------------------
    def lights(self) -> List[str]:
        names = {m.meta.get("light", "") for m in self.history.all()}
        names |= set(json.loads(self.settings.value("lights", "[]")))
        return sorted(n for n in names if n)

    def _ensure_light(self, name: str):
        if not name:
            return
        known = set(json.loads(self.settings.value("lights", "[]")))
        if name not in known:
            known.add(name)
            self.settings.setValue("lights", json.dumps(sorted(known)))

    def new_light(self):
        name, ok = QtWidgets.QInputDialog.getText(self, "Neues Licht", "Name des Lichts (z. B. Nanlux Evoke 150C):")
        name = name.strip()
        if not ok or not name:
            return
        if self.is_running():
            self.stop_run()
        self._ensure_light(name)
        self.panel.series.setText(_dt.datetime.now().strftime("Test %Y-%m-%d"))
        self.last_const = None
        self.last_stable_vals = None
        self._update_controls()
        self._refresh_light_combos()
        self.panel.light.setCurrentText(name)
        i = self.f_light.findText(name)
        if i >= 0:
            self.f_light.setCurrentIndex(i)
        self.statusBar().showMessage(f"Neues Licht „{name}“ – alle folgenden Messungen werden diesem Licht zugeordnet.", 6000)

    def _refresh_light_combos(self):
        names = self.lights()
        cur = self.panel.light.currentText() or self.settings.value("light", "")
        self.panel.light.blockSignals(True)
        self.panel.light.clear()
        self.panel.light.addItems(names)
        self.panel.light.setCurrentText(cur)
        self.panel.light.blockSignals(False)
        fcur = self.f_light.currentText()
        self.f_light.blockSignals(True)
        self.f_light.clear()
        self.f_light.addItems(["Alle Lichter"] + names + ["(ohne Licht)"])
        i = self.f_light.findText(fcur)
        self.f_light.setCurrentIndex(i if i >= 0 else 0)
        self.f_light.blockSignals(False)

    # -- history -------------------------------------------------------------------------
    def _filtered(self, all_ms: List[Measurement], series_too=True) -> List[Measurement]:
        fl = self.f_light.currentText()
        out = []
        for m in all_ms:
            light = m.meta.get("light", "")
            if fl == "(ohne Licht)" and light:
                continue
            if fl not in ("", "Alle Lichter", "(ohne Licht)") and light != fl:
                continue
            if series_too and self.f_series.currentIndex() > 0 and m.series != self.f_series.currentText():
                continue
            if self.f_star.isChecked() and not m.meta.get("manual"):
                continue
            out.append(m)
        return out

    def _filter_changed(self, light=False):
        if light:
            self._refresh_series_combo()
        self.reload_history()

    def _refresh_series_combo(self):
        ms = self._filtered(self.history.all(), series_too=False)
        series = sorted({m.series for m in ms if m.series})
        cur = self.f_series.currentText()
        self.f_series.blockSignals(True)
        self.f_series.clear()
        self.f_series.addItems(["Alle Serien"] + series)
        i = self.f_series.findText(cur)
        self.f_series.setCurrentIndex(i if i >= 0 else 0)
        self.f_series.blockSignals(False)

    def reload_history(self, select_id: Optional[int] = None):
        self._refresh_light_combos()
        self._refresh_series_combo()
        checked = {self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                   if self.list.item(i).checkState() == Qt.Checked}
        all_ms = self.history.all()
        shown = self._filtered(all_ms)
        self.items = {m.id: m for m in all_ms}
        self.list.blockSignals(True)
        self.list.clear()
        for m in reversed(shown):
            d = m.device
            line2 = f"{d.get('cct', 0):.0f} K · {d.get('lux', 0):.0f} lx · Ra {d.get('ra', 0):.0f}"
            if m.n_avg > 1:
                line2 += f" · Ø{m.n_avg}"
            it = QtWidgets.QListWidgetItem(f"{m.name}\n{line2}")
            it.setData(Qt.UserRole, m.id)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if m.id in checked else Qt.Unchecked)
            tip = [f"Licht: {m.meta.get('light', '–')}", f"Serie: {m.series or '–'}", m.timestamp]
            if m.note:
                tip.append(m.note)
            it.setToolTip("\n".join(tip))
            if m.meta.get("manual"):
                f = it.font()
                f.setBold(True)
                it.setFont(f)
            self.list.addItem(it)
        self.list.blockSignals(False)
        target = select_id if select_id is not None else (self.current.id if self.current else None)
        found = False
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == target:
                self.list.blockSignals(True)
                self.list.setCurrentRow(i)
                self.list.blockSignals(False)
                found = True
                break
        if select_id is not None and select_id in self.items:
            self.current = self.items[select_id]
        elif not found and self.current is None and self.list.count():
            self.list.setCurrentRow(0)
            self.current = self.items.get(self.list.item(0).data(Qt.UserRole))
        # time-series groups: per light + series
        groups: Dict[str, List[Measurement]] = {}
        for m in self._filtered(all_ms, series_too=False):
            if self.f_star.isChecked() and not m.meta.get("manual"):
                continue
            if m.meta.get("copy_of") and not self.f_star.isChecked():
                continue  # marked copy of an auto-saved point – would duplicate it
            key = " – ".join(filter(None, [m.meta.get("light", ""), m.series])) or "(ohne Serie)"
            groups.setdefault(key, []).append(m)
        groups = dict(sorted(groups.items(), key=lambda kv: kv[1][-1].timestamp, reverse=True))
        self.v_time.set_groups(groups)
        self.update_views()

    def on_select(self, item, _prev=None):
        if item is not None:
            self.current = self.items.get(item.data(Qt.UserRole))
            self.update_views()

    def selected(self) -> List[Measurement]:
        return [self.items[i.data(Qt.UserRole)] for i in self.list.selectedItems() if i.data(Qt.UserRole) in self.items]

    def overlays(self) -> List[Measurement]:
        out = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            m = self.items.get(it.data(Qt.UserRole))
            if it.checkState() == Qt.Checked and m is not None and m is not self.current:
                out.append(m)
        return out

    def edit_selected(self):
        sel = self.selected() or ([self.current] if self.current else [])
        if not sel or sel[0].id is None:
            return
        m = sel[0]
        dlg = EditDialog(self, m, self.lights())
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return
        dlg.apply(m)
        self.history.update(m)
        self._ensure_light(m.meta.get("light", ""))
        self.reload_history(select_id=m.id)

    def delete_selected(self):
        sel = self.selected()
        if not sel:
            return
        if QtWidgets.QMessageBox.question(self, "Löschen", f"{len(sel)} Messung(en) löschen?") != QtWidgets.QMessageBox.Yes:
            return
        for m in sel:
            self.history.delete(m.id)
        self.current = None
        self.reload_history()

    def recompute_all(self):
        ms = self.history.all()
        prog = QtWidgets.QProgressDialog("Kennwerte werden neu berechnet …", "Abbrechen", 0, len(ms), self)
        prog.setWindowModality(Qt.WindowModal)
        for i, m in enumerate(ms):
            if prog.wasCanceled():
                break
            self.history.recompute(m)
            prog.setValue(i + 1)
            QtWidgets.QApplication.processEvents()
        self.current = None
        self.reload_history()

    # -- export / import -----------------------------------------------------------------
    def _targets(self) -> List[Measurement]:
        sel = self.selected()
        return sel or ([self.current] if self.current else [])

    def export_evaluator(self):
        sel = self.selected()
        shown = [self.items[self.list.item(i).data(Qt.UserRole)] for i in range(self.list.count())]
        if not sel and not shown:
            return
        if len(sel) <= 1:
            choice = QtWidgets.QMessageBox.question(
                self, "LED-Evaluator-Export",
                f"Alle {len(shown)} angezeigten Messungen exportieren?\n(„Nein“ = nur die ausgewählte Messung)",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No | QtWidgets.QMessageBox.Cancel)
            if choice == QtWidgets.QMessageBox.Cancel:
                return
            ms = shown if choice == QtWidgets.QMessageBox.Yes else (sel or [self.current])
        else:
            ms = sel
        ms = [m for m in ms if m is not None]
        by_light: Dict[str, List[Measurement]] = {}
        for m in ms:
            by_light.setdefault(m.meta.get("light", ""), []).append(m)
        written = []
        for light, group in by_light.items():
            written += evaluator_export.export_files(sorted(group, key=lambda x: x.timestamp),
                                                     self.panel.light_folder(light))
        self.statusBar().showMessage(f"{len(written)} Datei(en) exportiert nach {self.panel.folder}", 8000)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(
            self.panel.light_folder(next(iter(by_light))) if len(by_light) == 1 else self.panel.folder))

    def export_csv(self):
        ms = self._targets()
        if not ms:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "CSV exportieren", os.path.expanduser("~/Desktop/messungen.csv"), "CSV (*.csv)")
        if path:
            export.to_csv(ms, path)
            self.statusBar().showMessage(f"{len(ms)} Messung(en) exportiert: {path}", 6000)

    def export_json(self):
        ms = self._targets()
        if not ms:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "JSON exportieren", os.path.expanduser("~/Desktop/messungen.json"), "JSON (*.json)")
        if path:
            export.to_json(ms, path)
            self.statusBar().showMessage(f"{len(ms)} Messung(en) exportiert: {path}", 6000)

    def export_pdf(self):
        """Detailed report: the selected measurement, or a series report for several selected ones."""
        ms = sorted(self._targets(), key=lambda x: x.timestamp)
        if not ms:
            return
        details = True
        if len(ms) > 1:
            choice = QtWidgets.QMessageBox.question(
                self, "PDF-Bericht",
                f"Bericht über {len(ms)} Messungen.\n\nDetailseiten (Farbort, CRI, TM-30, SSI, TLCI, Spektraldaten …) "
                f"für jede einzelne Messung anhängen?\n„Nein“ = nur Übersicht der Messreihe.",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No | QtWidgets.QMessageBox.Cancel)
            if choice == QtWidgets.QMessageBox.Cancel:
                return
            details = choice == QtWidgets.QMessageBox.Yes
        light = ms[0].meta.get("light") or ""
        name = _safe(f"Messbericht {light}".strip() if len(ms) > 1 else ms[0].name)
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "PDF-Bericht", os.path.expanduser(f"~/Desktop/{name}.pdf"),
                                                        "PDF (*.pdf)")
        if not path:
            return
        QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            pages = export.to_pdf(ms, path, title=light, details=details)
        except Exception as e:
            self.on_error(f"PDF-Bericht fehlgeschlagen: {e}")
            return
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self.statusBar().showMessage(f"Bericht gespeichert ({pages} Seiten): {path}", 8000)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

    def import_hpcs(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, "HPCS-CSV importieren", os.path.expanduser("~/Desktop"), "CSV (*.csv *.txt)")
        if not paths:
            return
        light = self.panel.light.currentText().strip()
        last, errors = None, []
        for p in sorted(paths):
            try:
                m = evaluator_export.import_hpcs_csv(p)
                m.meta.update(light=light, series=self.panel.series.text().strip())
                self.history.add(m)
                last = m.id
            except Exception as e:
                errors.append(f"{os.path.basename(p)}: {e}")
        if errors:
            self.on_error("Import teilweise fehlgeschlagen: " + "; ".join(errors[:5]))
        self.reload_history(select_id=last)

    def import_json(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "JSON importieren", os.path.expanduser("~/Desktop"), "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            last = None
            for d in data if isinstance(data, list) else [data]:
                m = Measurement.from_json(json.dumps(d))
                m.source = "import"
                last = self.history.add(m)
            self.reload_history(select_id=last)
        except Exception as e:
            self.on_error(f"Import fehlgeschlagen: {e}")

    def dump_raw(self):
        if not self.connected:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Rohdatensatz speichern",
                                                        os.path.expanduser("~/Desktop/hpcs320_record.bin"))
        if path:
            self.req_dump.emit(path)

    # -- misc ----------------------------------------------------------------------------
    def _log_visibility(self, visible: bool):
        self.worker.log_enabled = bool(visible)

    def on_error(self, msg: str):
        self.statusBar().showMessage(msg, 10000)
        self.log.appendPlainText(f"!! {msg}")

    def on_logline(self, line: str):
        self.log.appendPlainText(line)

    def set_app_mode(self, mode: str):
        """'lab' = full analysis UI, 'set' = film-set tools (SetView)."""
        mode = "set" if mode == "set" else "lab"
        self.app_mode = mode
        self.settings.setValue("app_mode", mode)
        self.app_mode_group.button(1 if mode == "set" else 0).setChecked(True)
        self.stack.setCurrentIndex(1 if mode == "set" else 0)
        self._apply_style()
        if mode == "set":
            if self.capture_dock.isVisible():
                self._dock_before_set = True
                self.capture_dock.hide()
        elif getattr(self, "_dock_before_set", False):
            self._dock_before_set = False
            self.capture_dock.show()
        self.update_views()

    def _cockpit_big(self, on: bool):
        for w in self._side_panels:
            w.setVisible(not on)
        if on:
            self._dock_was_visible = self.capture_dock.isVisible()
            self.capture_dock.hide()
        elif getattr(self, "_dock_was_visible", True):
            self.capture_dock.show()
        self.v_cockpit.btn_big.setText("Seitenleisten zeigen" if on else "Großansicht")

    def update_views(self):
        m = self.current
        if getattr(self, "app_mode", "lab") == "set":
            self.v_set.display(m)
            return
        ov = self.overlays()
        w = self.tabs.currentWidget()
        # only the visible tab is redrawn – TM-30 swatches etc. are not free
        if w is self.v_spec:
            self.v_spec.display(m, ov)
        elif w is self.v_cie:
            self.v_cie.display(m, ov)
        elif w is self.v_detail:
            self.v_detail.display(m, ov)
        elif w is self.v_cmp:
            self.v_cmp.display(m, ov)
        elif w is not self.v_time and hasattr(w, "display"):
            w.display(m)
        self._update_values(m)

    def _update_values(self, m: Optional[Measurement]):
        if m is None:
            for t in self.tiles.values():
                t.set(None)
            self.table.setRowCount(0)
            self.head.setText("")
            return
        d, c = m.device, m.metrics
        ri = m.ri_device
        meta = m.meta
        star = "★ " if meta.get("manual") else ""
        avg = m.extra.get("avg") or {}
        sub = f"Mittel aus {avg['n']} Messungen" if avg.get("n", 1) > 1 else "Einzelmessung"
        if m.id is None:
            sub += " · <span style='color:#d98a0b'>live, nicht gespeichert</span>"
        self.head.setText(f"<b>{star}{meta.get('light') or m.name}</b><br><small>{m.timestamp} · "
                          f"{m.series or 'ohne Serie'} · {sub}</small>")

        def sd(key):
            s = avg.get(key)
            return f"  (σ {s['std']:.3g})" if isinstance(s, dict) and s.get("std") else ""
        self.tiles["lux"].set(d.get("lux"), "{:.0f}", f"berechnet aus Spektrum: {c.lux:.0f} lx{sd('lux')}")
        self.tiles["cct"].set(d.get("cct"), "{:.0f}", f"berechnet: {c.cct or 0:.0f} K{sd('cct')}")
        self.tiles["duv"].set(d.get("duv"), "{:+.4f}", f"berechnet: {c.duv or 0:+.4f}{sd('duv')}")
        self.tiles["ra"].set(d.get("ra"), "{:.1f}", f"berechnet: {c.ra or 0:.1f}")
        self.tiles["r9"].set(ri[8] if len(ri) > 8 else None, "{:.0f}")
        self.tiles["tlci"].set(c.tlci, "{:.0f}", "TLCI-2012 (EBU Tech 3355)")
        self.tiles["rf"].set(c.tm30_rf, "{:.0f}")
        self.tiles["rg"].set(c.tm30_rg, "{:.0f}")
        self.tiles["ssi"].set(c.ssi, "{:.0f}", f"Academy SSI gegen {c.ssi_ref_label} · gegen 3200 K: "
                              f"{c.ssi_3200 or 0:.0f} · gegen D55: {c.ssi_d55 or 0:.0f}")
        self.tiles["sdcm"].set(d.get("sdcm"), "{:.1f}")
        rows = export.summary_rows(m)
        rows += [(f"R{i + 1}", f"{v:.1f}", "") for i, v in enumerate(ri[:15])]
        for key, label, unit in (("lux", "Lux", "lx"), ("cct", "CCT", "K"), ("duv", "Duv", "")):
            s = avg.get(key)
            if isinstance(s, dict):
                rows.append((f"{label} min / max (Mittelung)", f"{s['min']:.4g} / {s['max']:.4g}", unit))
        rows += [("— Kontrollrechnung aus Spektrum —", "", ""),
                 ("Lux (berechnet)", f"{c.lux:.1f}", "lx"),
                 ("CCT (berechnet)", f"{c.cct or 0:.0f}", "K"),
                 ("Ra (berechnet)", f"{c.ra or 0:.1f}", ""),
                 ("Messbereich", f"{int(m.wavelengths[0])}–{int(m.wavelengths[-1])}", "nm"),
                 ("Gerätezeit", f"{d.get('device_date', '')} {d.get('device_time', '')}", ""),
                 ("Firmware", str(d.get("version", "")), "")]
        if meta.get("cct_set") or meta.get("brightness_pct") is not None:
            rows.insert(0, ("Messplan", " ".join(evaluator_export.plan_tokens(meta)), ""))
        self.table.setRowCount(len(rows))
        for r, (a, b, u) in enumerate(rows):
            for col, txt in enumerate((a, b, u)):
                it = QtWidgets.QTableWidgetItem(txt)
                if col == 1:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, col, it)

    def closeEvent(self, e):
        self.panel.save_settings()
        self.const_running = False
        self.stable_state = None
        self.next_timer.stop()
        self.worker.cancel()
        QtCore.QMetaObject.invokeMethod(self.worker, "do_disconnect", Qt.BlockingQueuedConnection)
        self.thread.quit()
        self.thread.wait(2000)
        super().closeEvent(e)


def main():
    # native crashes: write the Python stack of every thread to a log file
    from .storage import DATA_DIR
    os.makedirs(DATA_DIR, exist_ok=True)
    crash_log = open(os.path.join(DATA_DIR, "crash.log"), "a", buffering=1)
    crash_log.write(f"--- start {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    faulthandler.enable(file=crash_log, all_threads=True)
    QtWidgets.QApplication.setApplicationName(APP_NAME)
    app = QtWidgets.QApplication(sys.argv)
    w = MainWindow()
    w.show()

    def excepthook(t, v, tb):
        msg = "".join(traceback.format_exception(t, v, tb))
        sys.__stderr__.write(msg)
        w.log.appendPlainText(msg)
        w.statusBar().showMessage(f"Fehler: {v}", 10000)

    sys.excepthook = excepthook
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
