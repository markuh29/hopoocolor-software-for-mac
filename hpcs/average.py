"""Combine several single measurements into one averaged record."""
from __future__ import annotations

import math
from typing import List, Tuple

import numpy as np

from .record import Record

STAT_KEYS = ("lux", "cct", "duv", "x", "y", "ra", "integration_ms")


def average_records(recs: List[Record]) -> Tuple[Record, dict]:
    """Arithmetic mean of spectra (on the common wavelength grid), device values and R1–R15.

    Returns the averaged record plus statistics (n, mean/std/min/max per key and the
    individual values) so the spread of the averaged group stays visible."""
    # An all-zero placeholder record would drag every mean towards 0
    # (e.g. halogen Ra 98 → 79 with one empty read out of five).
    recs = [r for r in recs if not r.is_empty]
    if not recs:
        raise ValueError("Keine gültigen Messungen zum Mitteln")
    last = recs[-1]
    if len(recs) == 1:
        return last, {"n": 1}
    w0 = max(int(r.wavelengths[0]) for r in recs)
    w1 = min(int(r.wavelengths[-1]) for r in recs)
    wl = np.arange(w0, w1 + 1, dtype=float)
    spec = np.mean([np.interp(wl, r.wavelengths, r.spectrum) for r in recs], axis=0)
    values = {}
    for k in last.values:
        vs = [r.values.get(k) for r in recs if isinstance(r.values.get(k), (int, float))]
        if vs:
            values[k] = float(np.mean(vs))
    values["wave_start"], values["wave_end"] = float(w0), float(w1)
    n_ri = min(len(r.ri) for r in recs)
    ri = [float(np.mean([r.ri[i] for r in recs])) for i in range(n_ri)]
    stats = {"n": len(recs)}
    for k in STAT_KEYS:
        vs = [float(r.values[k]) for r in recs if k in r.values and math.isfinite(r.values[k])]
        if vs:
            a = np.array(vs)
            stats[k] = {"mean": float(a.mean()), "std": float(a.std(ddof=1)) if len(a) > 1 else 0.0,
                        "min": float(a.min()), "max": float(a.max()), "values": vs}
    rec = Record(model=last.model, version=last.version, values=values, ri=ri, date=last.date,
                 time=last.time, wavelengths=wl, spectrum=spec, raw=last.raw)
    return rec, stats
