"""Stability detection for the auto-stable capture mode.

Single readings are grouped into blocks of `block` readings; every full block
gives one *mean*. The light counts as stable only when the last `means` block
means agree with each other: for lux, CCT and Duv the difference between the
largest and the smallest of these means (lux relative, in %) must stay within
the tolerance. As long as the light is still drifting (warm-up, dimming ramp)
consecutive means keep moving apart and the comparison starts over with the
newest means. A fixed number of readings is never enough on its own.

The saved value is the average of all readings in the compared blocks.

After a save the tracker can wait for a change first: block means have to
differ from the last saved values by more than the tolerance on two
consecutive blocks before a new comparison starts. That prevents saving the same
setting twice when "Fortfahren" is pressed before the light was adjusted.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

KEYS = ("lux", "cct", "duv")


@dataclass
class Tolerance:
    """Maximum difference between the compared means (lux in %, CCT in K, Duv absolute)."""
    lux_pct: float = 1.5
    cct_k: float = 25.0
    duv: float = 0.001

    def limits(self) -> Dict[str, float]:
        return {"lux": self.lux_pct, "cct": self.cct_k, "duv": self.duv}

    def ratio(self, dev: Dict[str, float]) -> float:
        """Largest difference relative to its tolerance (≤ 1 = within tolerance)."""
        lim = self.limits()
        return max(dev[k] / max(lim[k], 1e-12) for k in KEYS)

    def deviation(self, v: Dict[str, float], ref: Dict[str, float]) -> Dict[str, float]:
        """Difference of v to ref in tolerance units."""
        lux_ref = abs(ref.get("lux", 0.0)) or 1e-9
        return {"lux": abs(v["lux"] - ref["lux"]) / lux_ref * 100.0,
                "cct": abs(v["cct"] - ref["cct"]),
                "duv": abs(v["duv"] - ref["duv"])}

    def spread(self, vals: List[Dict[str, float]]) -> Dict[str, float]:
        """Max − min of a list of values in tolerance units."""
        if len(vals) < 2:
            return {k: 0.0 for k in KEYS}
        lux_mean = abs(sum(v["lux"] for v in vals) / len(vals)) or 1e-9
        out = {k: max(v[k] for v in vals) - min(v[k] for v in vals) for k in KEYS}
        out["lux"] = out["lux"] / lux_mean * 100.0
        return out


def values_of(rec_values: Dict[str, Any]) -> Dict[str, float]:
    return {k: float(rec_values.get(k) or 0.0) for k in KEYS}


def mean_values(vals: List[Dict[str, float]]) -> Dict[str, float]:
    n = max(1, len(vals))
    return {k: sum(v[k] for v in vals) / n for k in KEYS}


WAIT_CHANGE, COLLECTING, STABLE = "wait_change", "collecting", "stable"


class StabilityTracker:
    def __init__(self, block: int, means: int, tol: Tolerance,
                 wait_change_from: Optional[Dict[str, float]] = None, change_blocks: int = 2):
        self.block = max(1, int(block))
        self.means = max(2, int(means))
        self.tol = tol
        self.ref = wait_change_from
        self.change_blocks = max(1, change_blocks)
        self._changed_in_row = 0
        self.state = WAIT_CHANGE if wait_change_from else COLLECTING
        self._cur: List[Tuple[Dict[str, float], Any]] = []        # readings of the unfinished block
        self.blocks: List[Tuple[Dict[str, float], List[Any]]] = []  # (block mean, payloads) being compared
        self.last_mean: Optional[Dict[str, float]] = None           # newest completed block mean
        self.dropped = 0          # how many older means were discarded by the newest block
        self.readings = 0

    # -- feeding ---------------------------------------------------------------------
    def add(self, rec_values: Dict[str, Any], item: Any = None) -> str:
        self.readings += 1
        if self.state == STABLE:
            return self.state
        self._cur.append((values_of(rec_values), item))
        if len(self._cur) < self.block:
            return self.state
        mean = mean_values([v for v, _ in self._cur])
        items = [it for _, it in self._cur]
        self._cur = []
        self.last_mean = mean
        self.dropped = 0

        if self.state == WAIT_CHANGE:
            if self.tol.ratio(self.tol.deviation(mean, self.ref)) > 1.0:
                self._changed_in_row += 1
            else:
                self._changed_in_row = 0
            if self._changed_in_row >= self.change_blocks:
                self.state = COLLECTING     # light was changed → compare fresh means from now on
            return self.state

        self.blocks.append((mean, items))
        # keep only the newest means that still agree with each other
        while len(self.blocks) > 1 and self.tol.ratio(self.tol.spread([m for m, _ in self.blocks])) > 1.0:
            self.blocks.pop(0)
            self.dropped += 1
        while len(self.blocks) > self.means:
            self.blocks.pop(0)
        if len(self.blocks) >= self.means:
            self.state = STABLE
        return self.state

    def skip_wait(self):
        """Start comparing without waiting for a change ("Ohne Änderung")."""
        if self.state == WAIT_CHANGE:
            self.state = COLLECTING
            self._changed_in_row = 0
            self._cur = []

    # -- inspection ------------------------------------------------------------------
    @property
    def block_means(self) -> List[Dict[str, float]]:
        return [m for m, _ in self.blocks]

    @property
    def items(self) -> List[Any]:
        """Payloads of all readings in the compared blocks (what gets averaged on save)."""
        return [it for _, its in self.blocks for it in its]

    def all_items(self) -> List[Any]:
        """Compared blocks plus the unfinished block (for a forced save)."""
        return self.items + [it for _, it in self._cur]

    @property
    def fill(self) -> int:
        return len(self.items) + len(self._cur)

    @property
    def block_fill(self) -> int:
        return len(self._cur)

    def spread(self) -> Dict[str, float]:
        return self.tol.spread(self.block_means)

    def change_dev(self) -> Optional[Dict[str, float]]:
        """While waiting for a change: difference of the newest mean (or current block) to the saved values."""
        if self.ref is None:
            return None
        v = self.last_mean
        if self._cur:
            v = mean_values([x for x, _ in self._cur])
        return self.tol.deviation(v, self.ref) if v else None
