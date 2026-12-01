"""CSV / JSON / PDF export."""
from __future__ import annotations

import csv
import json
from typing import List

from .colorimetry import gm_correction
from .storage import Measurement


def _gm_text(duv) -> str:
    """'CC4.0 M: 1/8 Minus Green (LEE 279)' – same Duv-to-CC approximation as the LED Evaluator.
    Plain characters only: the PDF uses Helvetica (no arrows or approx. signs)."""
    if duv is None:
        return "–"
    g = gm_correction(duv)
    return f"{g['label']}: {g['short']}" if g["short"] else f"{g['label']} (kein Filter)"


def summary_rows(m: Measurement) -> List[tuple]:
    """(label, value, unit) – instrument values first, own calculation as cross-check."""
    d, c = m.device, m.metrics
    ri = m.ri_device

    def f(v, n=1):
        return "–" if v is None else f"{v:.{n}f}"

    return [
        ("Beleuchtungsstärke", f(d.get("lux"), 1), "lx"),
        ("Belichtungswert (ISO 100)", f(c.ev100, 2), "EV"),
        ("Farbtemperatur CCT", f(d.get("cct"), 0), "K"),
        ("Duv", f(d.get("duv"), 4), ""),
        ("CIE x / y", f"{d.get('x', 0):.4f} / {d.get('y', 0):.4f}", ""),
        ("CIE u′ / v′", f"{d.get('u_prime', 0):.4f} / {d.get('v_prime', 0):.4f}", ""),
        ("CRI Ra", f(d.get("ra"), 1), ""),
        ("R9 (gesättigtes Rot)", f(ri[8] if len(ri) > 8 else None, 1), ""),
        ("TM-30 Rf / Rg", f"{f(c.tm30_rf)} / {f(c.tm30_rg)}", ""),
        ("SSI (Academy, eigene CCT)", f"{f(getattr(c, 'ssi', None), 0)} ({getattr(c, 'ssi_ref_label', '')})", ""),
        ("SSI gegen 3200 K / D55", f"{f(c.ssi_3200, 0)} / {f(c.ssi_d55, 0)}", ""),
        ("TLCI-2012", f(getattr(c, "tlci", None), 0), ""),
        ("Peak-Wellenlänge", f(d.get("peak_wl"), 1), "nm"),
        ("Dominante Wellenlänge", f(d.get("dominant_wl"), 1), "nm"),
        ("Halbwertsbreite", f(d.get("half_width"), 1), "nm"),
        ("S/P-Verhältnis", f(d.get("sp_ratio"), 2), ""),
        ("Grün/Magenta (CC)", _gm_text(d.get("duv")), ""),
        ("SDCM", f(d.get("sdcm"), 1), ""),
        ("PPFD (400–700 nm)", f(c.ppfd, 2), "µmol/m²/s"),
        ("Integrationszeit", f(d.get("integration_ms"), 1), "ms"),
    ]


def to_json(ms: List[Measurement], path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump([json.loads(m.to_json()) for m in ms], fh, ensure_ascii=False, indent=1)


def to_csv(ms: List[Measurement], path: str) -> None:
    keys = ["lux", "cct", "duv", "x", "y", "u_prime", "v_prime", "ra", "sdcm", "peak_wl",
            "dominant_wl", "purity", "half_width", "sp_ratio", "integration_ms"]
    calc = ["lux", "cct", "duv", "ra", "tm30_rf", "tm30_rg", "ssi", "ssi_3200", "ssi_d55", "tlci", "ppfd", "ev100"]
    wl_all = sorted({int(w) for m in ms for w in m.wavelengths})
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["Name", "Zeit", "Licht", "Serie", "Mittel aus"] + [f"Gerät_{k}" for k in keys] + [f"R{i}" for i in range(1, 16)]
                   + [f"Berechnet_{k}" for k in calc] + [f"{x} nm (W/m²/nm)" for x in wl_all])
        for m in ms:
            spec = dict(zip(m.wavelengths.astype(int), m.spectrum_w))
            ri = (list(m.ri_device) + [""] * 15)[:15]
            w.writerow([m.name, m.timestamp, m.meta.get("light", ""), m.series, m.n_avg] + [m.device.get(k, "") for k in keys] + ri
                       + [getattr(m.metrics, k) if getattr(m.metrics, k) is not None else "" for k in calc]
                       + [f"{spec[x]:.6e}" if x in spec else "" for x in wl_all])


def to_pdf(m, path: str, title: str = "", details: bool = True) -> int:
    """Detailed PDF report (see report.py) for one measurement or a list of measurements."""
    from .report import build_report
    ms = m if isinstance(m, (list, tuple)) else [m]
    return build_report(ms, path, details=details, title=title)
