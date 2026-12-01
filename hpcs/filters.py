"""Filter maths: gels to match a light (cockpit) and the measured effect of a filter (filter test).

Pure functions on Measurements, no Qt – tested in tests/test_filters.py.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional

import numpy as np

from . import colorimetry
from .colorimetry import GM_GELS, duv_to_cc, gm_correction

# Colour-temperature conversion gels (LEE), mired shift (+ = warmer)
CT_GELS = [("Full CTO (LEE 204)", 159), ("3/4 CTO (LEE 285)", 124), ("1/2 CTO (LEE 205)", 109),
           ("1/4 CTO (LEE 206)", 64), ("1/8 CTO (LEE 223)", 26), ("1/8 CTB (LEE 218)", -18),
           ("1/4 CTB (LEE 203)", -35), ("1/2 CTB (LEE 202)", -78), ("Full CTB (LEE 201)", -137)]

# Bands for the filter test. The HPCS-320 measures 380–780 nm only, so "UV" means the
# visible violet edge 380–400 nm – real UV below 380 nm is invisible to the instrument.
FILTER_BANDS = [("UV-Rand", 380, 400), ("Violett", 400, 450), ("Blau", 450, 495), ("Grün", 495, 570),
                ("Gelb", 570, 590), ("Orange", 590, 620), ("Rot", 620, 700), ("Tiefrot", 700, 781)]

EXTRA_GEL_MIRED = 5.0   # a second gel has to reduce the remaining error by more than this


def cct_of(m) -> Optional[float]:
    return m.device.get("cct") or m.metrics.cct


def duv_of(m) -> Optional[float]:
    d = m.device.get("duv")
    return d if d is not None else m.metrics.duv


def ct_correction(cct: float, target_cct: float, max_gels: int = 2) -> dict:
    """CTO/CTB gels (up to two, same direction, same gel may be doubled) for cct → target_cct."""
    shift = 1e6 / target_cct - 1e6 / cct
    side = [g for g in CT_GELS if (g[1] > 0) == (shift > 0)]
    combos = [()] + [(g,) for g in side]
    if max_gels >= 2:
        combos += [(a, b) for i, a in enumerate(side) for b in side[i:]]
    best = ((), 0.0)
    for c in combos:                      # ordered by number of gels
        s = float(sum(g[1] for g in c))
        penalty = EXTRA_GEL_MIRED * (len(c) - len(best[0])) if len(c) > len(best[0]) else 0.0
        if abs(shift - s) < abs(shift - best[1]) - penalty:
            best = (c, s)
    gels, s = best
    names = [g[0] for g in gels]
    return {"shift": shift, "gels": names, "gel_mired": s, "rest": shift - s,
            "short": " + ".join(names) if names else "kein Konversionsfilter",
            "direction": "wärmer" if shift > 0 else "kälter"}


def match_plan(cct: Optional[float], duv: Optional[float], target_cct: float,
               target_duv: float = 0.0) -> dict:
    """Gel pack to bring a light (cct, duv) onto a target (target_cct, target_duv)."""
    out = {"ct": None, "gm": None, "pack": []}
    if cct and cct > 0 and target_cct and target_cct > 0:
        out["ct"] = ct_correction(cct, target_cct)
        out["pack"] += out["ct"]["gels"]
    if duv is not None:
        out["gm"] = gm_correction(duv - target_duv)
        out["pack"] += out["gm"]["gels"]
    return out


def nearest_ct_gel(mired: float) -> str:
    """Name of the conversion gel that a filter with this mired shift behaves like."""
    g = min(CT_GELS, key=lambda g: abs(g[1] - mired))
    return g[0].split(" (")[0]


def nearest_gm_gel(cc: float) -> str:
    g = min(GM_GELS, key=lambda g: abs(g[1] - abs(cc)))
    return f"{g[0]} {'Plus Green' if cc > 0 else 'Minus Green'}"


# --------------------------------------------------------------------------------------
def _on_grid(wl_ref, wl, s):
    return np.interp(np.asarray(wl_ref, float), np.asarray(wl, float), np.asarray(s, float),
                     left=np.nan, right=np.nan)


def _smooth(v, n=5):
    v = np.asarray(v, float)
    ok = np.isfinite(v)
    if ok.sum() < n:
        return v
    k = np.ones(n)
    num = np.convolve(np.where(ok, v, 0.0), k, "same")
    den = np.convolve(ok.astype(float), k, "same")
    with np.errstate(invalid="ignore", divide="ignore"):
        out = num / den
    return np.where(ok, out, np.nan)


def transmission(ref, filt, shape_only: bool = False, floor: float = 0.01):
    """Spectral transmission filt/ref on the reference grid.

    Points where the reference has less than `floor` of its peak are NaN – dividing noise by
    noise gives meaningless numbers there. With shape_only the filtered spectrum is first scaled
    to the reference illuminance, so only the colour effect remains (no ND part).
    Returns (wavelengths, T as fraction, scale applied to the filtered spectrum)."""
    wl = np.asarray(ref.wavelengths, float)
    r = np.asarray(ref.spectrum_w, float)
    f = _on_grid(wl, filt.wavelengths, filt.spectrum_w)
    scale = 1.0
    if shape_only and filt.metrics.lux > 0:
        scale = ref.metrics.lux / filt.metrics.lux
    f = f * scale
    peak = np.nanmax(r) if len(r) else 0.0
    with np.errstate(invalid="ignore", divide="ignore"):
        t = np.where(r > floor * peak, f / r, np.nan)
    return wl, t, scale


def _edges(wl, t):
    """50 % edges of a long-pass (UV/blue cut) and short-pass (IR/red cut) filter, if any."""
    ts = _smooth(t)
    ok = np.isfinite(ts)
    if ok.sum() < 20:
        return None, None
    top = np.nanpercentile(ts, 95)
    if top <= 0:
        return None, None
    half = 0.5 * top
    w, v = wl[ok], ts[ok]
    cut_on = cut_off = None
    if v[:5].mean() < half:
        i = int(np.argmax(v >= half))
        if v[i] >= half and i > 0:
            cut_on = float(np.interp(half, [v[i - 1], v[i]], [w[i - 1], w[i]]))
    if v[-5:].mean() < half:
        j = len(v) - 1 - int(np.argmax(v[::-1] >= half))
        if v[j] >= half and j < len(v) - 1:
            cut_off = float(np.interp(half, [v[j + 1], v[j]], [w[j + 1], w[j]]))
    return cut_on, cut_off


def filter_analysis(ref, filt, shape_only: bool = False) -> dict:
    """Everything the filter-test view shows: transmission curve, per band, edges, colour shift."""
    wl, t, scale = transmission(ref, filt, shape_only)
    r = np.asarray(ref.spectrum_w, float)
    f = _on_grid(wl, filt.wavelengths, filt.spectrum_w) * scale
    bands = []
    for name, a, b in FILTER_BANDS:
        sel = (wl >= a) & (wl < b) & np.isfinite(f)
        rs, fs = r[sel].sum(), f[sel].sum()
        share = rs / r[np.isfinite(f)].sum() * 100 if r.sum() > 0 else 0.0
        bands.append({"name": name, "from": a, "to": b,
                      "t": (fs / rs) if rs > 0 and share >= 0.2 else None, "share": share})
    lux_r, lux_f = ref.metrics.lux, filt.metrics.lux * scale
    t_v = lux_f / lux_r if lux_r > 0 else None
    ts = _smooth(t)
    imin = int(np.nanargmin(ts)) if np.isfinite(ts).any() else None
    cut_on, cut_off = _edges(wl, t)
    out = {"wl": wl, "t": t, "scale": scale, "bands": bands, "t_v": t_v,
           "stops": (-math.log2(t_v) if t_v and t_v > 0 else None),
           "nd": (-math.log10(t_v) if t_v and t_v > 0 else None),
           "t_min": (float(ts[imin]) if imin is not None else None),
           "wl_min": (float(wl[imin]) if imin is not None else None),
           "cut_on": cut_on, "cut_off": cut_off,
           "mired": None, "cc": None, "ssi": None}
    c_r, c_f = cct_of(ref), cct_of(filt)
    if c_r and c_f:
        out["mired"] = 1e6 / c_f - 1e6 / c_r          # + = filter warms
    d_r, d_f = duv_of(ref), duv_of(filt)
    if d_r is not None and d_f is not None:
        out["cc"] = duv_to_cc(d_f - d_r)              # + = filter adds green
    try:
        out["ssi"] = colorimetry.ssi_between(filt.wavelengths, filt.spectrum_w, ref.wavelengths, ref.spectrum_w)
    except Exception:
        pass
    vis = [b["t"] for b in bands if b["t"] is not None and 400 <= b["from"] < 700]
    spread = (max(vis) - min(vis)) / np.mean(vis) if len(vis) >= 3 and np.mean(vis) > 0 else None
    out["spread"] = spread
    out["verdict"] = _verdict(out)
    return out


def _verdict(a: dict) -> List[str]:
    lines = []
    mired, cc, spread = a["mired"], a["cc"], a["spread"]
    neutral = (mired is None or abs(mired) < 5) and (cc is None or abs(cc) < 2) and (spread is None or spread < 0.1)
    if neutral:
        lines.append("farbneutral – wirkt praktisch nur auf die Helligkeit (wie ein ND-Filter)")
    else:
        if mired is not None and abs(mired) >= 5:
            lines.append(f"{'wärmt' if mired > 0 else 'kühlt'} um {abs(mired):.0f} mired "
                         f"(≈ {nearest_ct_gel(mired)})")
        if cc is not None and abs(cc) >= 2:
            lines.append(f"verschiebt nach {'Grün' if cc > 0 else 'Magenta'} um CC{abs(cc):.1f} "
                         f"(≈ {nearest_gm_gel(cc)})")
    if a["cut_on"]:
        lines.append(f"sperrt kurzwellig: 50-%-Kante bei {a['cut_on']:.0f} nm")
    if a["cut_off"]:
        lines.append(f"sperrt langwellig: 50-%-Kante bei {a['cut_off']:.0f} nm")
    uv = a["bands"][0]["t"] if a["bands"] else None
    if uv is not None and not a["cut_on"] and uv < 0.85 * (a["t_v"] or 1):
        lines.append(f"dämpft den UV-Rand 380–400 nm auf {uv * 100:.0f} %")
    return lines


def compare_rows(ref, filt) -> List[tuple]:
    """(label, before, after, format) for the before/after table of the filter test."""
    ri = lambda m, i: m.ri_device[i] if len(m.ri_device) > i else None  # noqa: E731
    return [("Lux", ref.device.get("lux") or ref.metrics.lux, filt.device.get("lux") or filt.metrics.lux, "{:.0f}"),
            ("CCT (K)", cct_of(ref), cct_of(filt), "{:.0f}"),
            ("Duv", duv_of(ref), duv_of(filt), "{:+.4f}"),
            ("Ra", ref.device.get("ra"), filt.device.get("ra"), "{:.1f}"),
            ("R9", ri(ref, 8), ri(filt, 8), "{:.0f}"),
            ("TLCI", ref.metrics.tlci, filt.metrics.tlci, "{:.0f}"),
            ("TM-30 Rf", ref.metrics.tm30_rf, filt.metrics.tm30_rf, "{:.0f}"),
            ("TM-30 Rg", ref.metrics.tm30_rg, filt.metrics.tm30_rg, "{:.0f}"),
            ("SSI", ref.metrics.ssi, filt.metrics.ssi, "{:.0f}")]


def transmission_csv(a: dict, ref_name: str, filt_name: str) -> str:
    lines = [f"# Referenz (ohne Filter): {ref_name}", f"# mit Filter: {filt_name}",
             "Wellenlaenge_nm;Transmission_%"]
    for w, v in zip(a["wl"], a["t"]):
        lines.append(f"{w:.0f};{'' if not np.isfinite(v) else f'{v * 100:.2f}'}")
    return "\n".join(lines) + "\n"


def bands_dict(a: dict) -> Dict[str, Optional[float]]:
    return {b["name"]: b["t"] for b in a["bands"]}
