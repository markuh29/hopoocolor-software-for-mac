"""Film-set tools: light board (all lights against a reference), contrast, ND, distance/dimmer.

Pure Python on Measurements, no Qt – tested in tests/test_settools.py.
"""
from __future__ import annotations

import json
import math
import os
from typing import List, Optional

from . import colorimetry, filters, storage
from .colorimetry import duv_to_cc
from .storage import Measurement

LIGHT_PRESETS = ["Key", "Fill", "Back", "Spitze", "Practical", "Fenster", "Hintergrund", "Ambient"]
FULL_STOPS = [1.0, 1.4, 2.0, 2.8, 4.0, 5.6, 8.0, 11.0, 16.0, 22.0]
DEFAULT_C = 250.0

# kind of light – decides which adjustments make sense
KINDS = [("punkt", "Punktlicht (Fresnel, Par, kleines Panel)"),
         ("flaeche", "Fläche (Softbox, Frame, großes Panel)"),
         ("ambient", "Ambient / Fenster / Raum (kein Abstand)")]
AMBIENT_NAMES = ("ambient", "fenster", "raum", "tageslicht", "sonne", "himmel")


def default_props(name: str) -> dict:
    """Per-light settings that the meter cannot know: kind, lamp→subject distance (m), dimmer (%)."""
    n = name.lower()
    kind = "ambient" if any(a in n for a in AMBIENT_NAMES) else "punkt"
    return {"kind": kind, "dist": None, "dim": None}

# traffic light for "does this light match the reference" – same limits as the cockpit
MATCH_GOOD = (6.0, 5.0)     # mired, CC
MATCH_OKAY = (20.0, 10.0)


def f_number(lux: float, iso: float, t: float, c: float = DEFAULT_C) -> Optional[float]:
    """Incident-light aperture (= T-stop on a cine lens): N² = E·t·S / C."""
    if not lux or lux <= 0 or iso <= 0 or t <= 0:
        return None
    return math.sqrt(lux * t * iso / c)


def lux_for(n: float, iso: float, t: float, c: float = DEFAULT_C) -> float:
    return n * n * c / (iso * t)


def stops(a: float, b: float) -> Optional[float]:
    """How many stops a is brighter than b."""
    return math.log2(a / b) if a and b and a > 0 and b > 0 else None


def stop_label(n: float) -> str:
    """Nearest full stop plus thirds, e.g. 'T4 +⅓'."""
    if not n:
        return "–"
    ev = 2 * math.log2(n)
    base = round(ev)
    thirds = round((ev - base) * 3)
    near = math.sqrt(2) ** base
    full = min(FULL_STOPS, key=lambda s: abs(s - near))
    return f"{full:g}" + {-1: " −⅓", 1: " +⅓", 0: ""}.get(thirds, "")


def nd_for(n_measured: float, n_target: float) -> dict:
    """ND filter to shoot at n_target when the light gives n_measured.

    stops > 0: too bright → ND (0.3 per stop, rounded down so you never under-expose by more
    than ⅙ stop); the rest is closed on the lens. stops < 0: too dark."""
    s = 2 * math.log2(n_measured / n_target)
    out = {"stops": s, "nd": 0.0, "nd_stops": 0, "rest": s}
    if s > 0:
        k = int(math.floor(s + 1 / 6))
        out.update(nd=round(0.3 * k, 1), nd_stops=k, rest=s - k)
    return out


def distance_for(lux_now: float, lux_target: float, d_now: float) -> Optional[float]:
    """Inverse-square law – a point-source approximation, rough for large soft sources."""
    if not (lux_now and lux_target and d_now) or lux_now <= 0 or lux_target <= 0:
        return None
    return d_now * math.sqrt(lux_now / lux_target)


def dimmer_for(lux_now: float, lux_target: float, dim_now: float) -> Optional[float]:
    """New dimmer % for a linear dimming curve."""
    if not lux_now or lux_now <= 0:
        return None
    return dim_now * lux_target / lux_now


def adjust_plan(lux_now: float, lux_goal: float, kind: str = "punkt",
                dist: Optional[float] = None, dim: Optional[float] = None) -> Optional[dict]:
    """How to bring one light from lux_now to lux_goal, depending on what the light is.

    stops > 0 = the light has to get brighter. distance only for lamps with a known distance
    (never for ambient), dimmer only when the current dimmer setting is known. If the dimmer
    would have to go above 100 %, distance_full is the distance needed at full power."""
    if not lux_now or not lux_goal or lux_now <= 0 or lux_goal <= 0:
        return None
    s = math.log2(lux_goal / lux_now)
    out = {"stops": s, "ok": abs(s) < 1 / 6, "distance": None, "rough": kind == "flaeche",
           "dimmer": None, "dimmer_short": False, "distance_full": None, "nd": None, "nd_stops": 0}
    has_dist = kind != "ambient" and dist and dist > 0
    if has_dist:
        out["distance"] = distance_for(lux_now, lux_goal, dist)
    if dim and dim > 0:
        d = dimmer_for(lux_now, lux_goal, dim)
        if d is not None and 100 < d <= 100 * 2 ** (1 / 6):    # less than ⅙ stop short – full power is fine
            d = 100.0
        out["dimmer"] = d
        if d is not None and d > 100:
            out["dimmer_short"] = True
            if has_dist:
                out["distance_full"] = distance_for(lux_now * 100 / dim, lux_goal, dist)
    if s < 0:
        k = int(math.floor(-s + 1 / 6))
        out["nd_stops"] = k
        out["nd"] = round(0.3 * k, 1) if k else None
    return out


def lux_of(m: Measurement) -> float:
    return m.device.get("lux") or m.metrics.lux


def compare(m: Measurement, ref: Measurement) -> dict:
    """A light against the reference light: brightness, colour difference, gels, spectral match."""
    cct, duv = filters.cct_of(m), filters.duv_of(m)
    rc, rd = filters.cct_of(ref), filters.duv_of(ref)
    out = {"stops": stops(lux_of(m), lux_of(ref)), "mired": None, "cc": None, "plan": None,
           "ssi": None, "tlmf": None, "tone": None}
    if cct and rc:
        out["mired"] = 1e6 / cct - 1e6 / rc          # + = warmer than the reference
    if duv is not None and rd is not None:
        out["cc"] = duv_to_cc(duv - rd)              # + = greener than the reference
    if cct and rc:
        out["plan"] = filters.match_plan(cct, duv, rc, rd or 0.0)
    try:
        out["ssi"] = colorimetry.ssi_between(m.wavelengths, m.spectrum_w, ref.wavelengths, ref.spectrum_w)
        out["tlmf"] = colorimetry.tlmf(m.wavelengths, m.spectrum_w, ref.wavelengths, ref.spectrum_w)
    except Exception:
        pass
    if out["mired"] is not None:
        dm, dc = abs(out["mired"]), abs(out["cc"] or 0.0)
        out["tone"] = ("good" if dm < MATCH_GOOD[0] and dc < MATCH_GOOD[1] else
                       "okay" if dm < MATCH_OKAY[0] and dc < MATCH_OKAY[1] else "bad")
    return out


# --------------------------------------------------------------------------------------
class LightBoard:
    """Named lights of one set-up, one of them the reference (usually the key light).

    Persisted as JSON next to the history DB so the board survives a restart."""

    def __init__(self, path: Optional[str] = None):
        self.path = path or os.path.join(storage.DATA_DIR, "set_board.json")
        self.lights: List[tuple] = []     # (name, Measurement)
        self.ref: Optional[str] = None
        self.props: dict = {}              # name -> {"kind", "dist", "dim"}

    def names(self) -> List[str]:
        return [n for n, _ in self.lights]

    def get(self, name: str) -> Optional[Measurement]:
        return next((m for n, m in self.lights if n == name), None)

    def put(self, name: str, m: Measurement) -> None:
        """Add or replace (same name) – re-measuring a light after adjusting it is the normal case."""
        for i, (n, _) in enumerate(self.lights):
            if n == name:
                self.lights[i] = (name, m)
                break
        else:
            self.lights.append((name, m))
        self.props.setdefault(name, default_props(name))   # re-measuring keeps distance/dimmer
        if self.ref is None:
            self.ref = name
        self.save()

    def remove(self, name: str) -> None:
        self.lights = [(n, m) for n, m in self.lights if n != name]
        self.props.pop(name, None)
        if self.ref == name:
            self.ref = self.lights[0][0] if self.lights else None
        self.save()

    def clear(self) -> None:
        self.lights, self.ref, self.props = [], None, {}
        self.save()

    def get_props(self, name: str) -> dict:
        return dict(self.props.get(name) or default_props(name))

    def set_props(self, name: str, **kw) -> None:
        if self.get(name) is None:
            return
        p = self.get_props(name)
        p.update(kw)
        self.props[name] = p
        self.save()

    def set_ref(self, name: str) -> None:
        if self.get(name) is not None:
            self.ref = name
            self.save()

    def reference(self) -> Optional[Measurement]:
        return self.get(self.ref) if self.ref else None

    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            data = {"ref": self.ref, "lights": [{"name": n, "m": json.loads(m.to_json()),
                                                 "props": self.get_props(n)} for n, m in self.lights]}
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def load(self) -> "LightBoard":
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            items = data.get("lights", [])
            self.lights = [(d["name"], Measurement.from_json(json.dumps(d["m"]))) for d in items]
            self.props = {d["name"]: {**default_props(d["name"]), **(d.get("props") or {})} for d in items}
            self.ref = data.get("ref") if data.get("ref") in self.names() else (self.names() or [None])[0]
        except (OSError, ValueError, KeyError):
            self.lights, self.ref, self.props = [], None, {}
        return self
