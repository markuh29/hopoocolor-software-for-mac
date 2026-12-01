"""Export for the LED Evaluator (led_eval/csv_import.py + upload_matching.py).

One CSV per measurement in the vertical HPCS device format that the evaluator
already reads (``Types,HPCS-320B`` … ``Wava(nm),[mW/m2/nm]`` + 380–780 nm rows).
The file name ends with ``OHS-HHMMSS`` like the device's own exports, so the
evaluator derives the capture time and sorts/matches files chronologically.
Optional plan hints (``3200K``, ``50pct``, ``hue240``, ``BDR-W55``) are placed in
front of it and are picked up by the evaluator's automatic slot assignment.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
from typing import Iterable, List, Optional

from .storage import Measurement

# (label in the HPCS export, key in Measurement.device, decimals)
FIELDS = [
    ("E(lx)", "lux", 2), ("Candle E(fc)", "fc", 2), ("CCT(K)", "cct", 0), ("Duv", "duv", 5),
    ("CIE x", "x", 4), ("CIE y", "y", 4), ("CIE u", "u", 4), ("CIE v", "v", 4),
    ("CIE u'", "u_prime", 4), ("CIE v'", "v_prime", 4), ("SDCM", "sdcm", 2), ("Ra", "ra", 1),
]
FIELDS_2 = [
    ("S/P", "sp_ratio", 3), ("Dominant(nm)", "dominant_wl", 1), ("Purity(%)", "purity", 1),
    ("Half width(nm)", "half_width", 1), ("Peak(nm)", "peak_wl", 1), ("Center(nm)", "centre_wl", 1),
    ("Centroid(nm)", "centroid_wl", 1), ("R ratio(%)", "r_ratio", 1), ("G ratio(%)", "g_ratio", 1),
    ("B ratio(%)", "b_ratio", 1), ("Integral Time(ms)", "integration_ms", 1),
    ("Peak Signal", "peak_signal", 0), ("Dark Signal", "dark_signal", 0),
    ("Compensate level", "dark_dac", 0), ("Start wava(nm)", "wave_start", 0),
    ("End wava(nm)", "wave_end", 0),
]

CHANNEL_TOKENS = {"Rot": "Red", "Gelb": "Yellow", "Grün": "Green", "Cyan": "Cyan", "Blau": "Blue",
                  "Magenta": "Magenta", "RGB-Weiß": "RGBWhite"}


def _fmt(v, dec: int) -> str:
    if v is None or v == "":
        return ""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{f:.{dec}f}" if dec else f"{round(f):d}"


def to_hpcs_csv(m: Measurement) -> str:
    d = m.device
    describe = (m.name + (f" – {m.note}" if m.note else "")).replace(",", " ").replace("\n", " ")
    avg = m.extra.get("avg") or {}
    if avg.get("n", 1) > 1:
        describe += f" (Mittel aus {avg['n']})"
    rows = [("Types", d.get("model") or "HPCS-320"), ("version", str(d.get("version", ""))),
            ("Describe", describe)]
    rows += [(lab, _fmt(d.get(k), dec)) for lab, k, dec in FIELDS]
    ri = list(m.ri_device) + [None] * 15
    rows += [(f"R{i + 1}", _fmt(ri[i], 0)) for i in range(15)]
    rows += [(lab, _fmt(d.get(k), dec)) for lab, k, dec in FIELDS_2]
    lines = [f"{a},{b}" for a, b in rows]
    lines.append("Wava(nm),[mW/m2/nm]")
    for w, s in zip(m.wavelengths, m.spectrum_w):
        if 380 <= w <= 780:
            lines.append(f"{int(w)},{s * 1000.0:.6f},")
    return "\r\n".join(lines) + "\r\n"


def _timestamp(m: Measurement) -> _dt.datetime:
    try:
        return _dt.datetime.strptime(m.timestamp, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return _dt.datetime.now()


def plan_tokens(meta: dict) -> List[str]:
    t = []
    if meta.get("cct_set"):
        t.append(f"{int(meta['cct_set'])}K")
    if meta.get("brightness_pct") is not None:
        t.append(f"{int(round(float(meta['brightness_pct'])))}pct")
    ch = meta.get("channel") or ""
    if ch in CHANNEL_TOKENS:
        t.append(CHANNEL_TOKENS[ch])
    if meta.get("hue") is not None and ch not in ("", "Weiß"):
        t.append(f"hue{int(meta['hue']) % 360}")
    if meta.get("reflector"):
        t.append(re.sub(r"\s+", "", meta["reflector"]))
    return t


def file_name(m: Measurement, with_plan: bool = True) -> str:
    ts = _timestamp(m).strftime("%H%M%S")
    tokens = plan_tokens(m.extra.get("meta") or {}) if with_plan else []
    return "_".join(tokens + [f"OHS-{ts}"]) + ".csv"


def export_files(ms: Iterable[Measurement], folder: str, with_plan: bool = True) -> List[str]:
    os.makedirs(folder, exist_ok=True)
    written = []
    for m in ms:
        name = file_name(m, with_plan)
        path = os.path.join(folder, name)
        k = 2
        while os.path.exists(path) and (path in written or _existing_differs(path, m)):
            path = os.path.join(folder, name[:-4] + f"-{k}.csv")
            k += 1
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(to_hpcs_csv(m))
        written.append(path)
    return written


def _existing_differs(path: str, m: Measurement) -> bool:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read() != to_hpcs_csv(m).replace("\r\n", "\n")
    except Exception:
        return True


def export_one(m: Measurement, folder: str) -> Optional[str]:
    paths = export_files([m], folder)
    return paths[0] if paths else None


def _num(s: str) -> Optional[float]:
    s = s.strip().replace(" ", "")
    if not s:
        return None
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    try:
        return float(s.rstrip("%"))
    except ValueError:
        return None


def import_hpcs_csv(path: str) -> Measurement:
    """Read a vertical HPCS export (device software or this program) into a Measurement."""
    import numpy as np
    from . import colorimetry

    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    delim = ";" if text.count(";") > text.count(",") else ","
    labels = {lab.lower(): (k, dec) for lab, k, dec in FIELDS + FIELDS_2}
    device, ri, spec, info = {}, {}, {}, {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.split(delim)]
        if len(cells) < 2 or not cells[0]:
            continue
        key = cells[0].lower()
        if key.isdigit() and 300 <= int(key) <= 1100:
            v = _num(cells[1])
            if v is not None:
                spec[int(key)] = v
        elif key in labels:
            v = _num(cells[1])
            if v is not None:
                device[labels[key][0]] = v
        elif re.fullmatch(r"r(\d{1,2})", key):
            v = _num(cells[1])
            if v is not None:
                ri[int(key[1:])] = v
        else:
            info[key] = cells[1]
    if len(spec) < 50:
        raise ValueError("Keine Spektraldaten gefunden")
    wl = np.array(sorted(spec), dtype=float)
    s_w = np.array([spec[int(w)] for w in wl]) * 1e-3     # mW → W
    device["model"] = info.get("types", "HPCS")
    device["version"] = info.get("version", "")
    base = os.path.splitext(os.path.basename(path))[0]
    mt = re.search(r"(?<!\d)(\d{2})(\d{2})(\d{2})(?!\d)", base)
    day = _dt.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d")
    ts = f"{day} {mt.group(1)}:{mt.group(2)}:{mt.group(3)}" if mt else f"{day} 00:00:00"
    m = Measurement(timestamp=ts, name=base, device=device,
                    ri_device=[ri.get(i, 0.0) for i in range(1, 16)], wavelengths=wl, spectrum_w=s_w,
                    metrics=colorimetry.compute(wl, s_w), source="import", note=info.get("describe", ""))
    m.extra["meta"] = {}
    return m
