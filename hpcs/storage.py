"""Measurement model + SQLite history."""
from __future__ import annotations

import datetime as _dt
import json
import os
import sqlite3
from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np

from . import colorimetry
from .record import Record

DATA_DIR = os.path.expanduser("~/Library/Application Support/HPCS320")


@dataclass
class Measurement:
    timestamp: str
    name: str
    device: dict                    # values reported by the instrument
    ri_device: List[float]
    wavelengths: np.ndarray
    spectrum_w: np.ndarray          # W/m²/nm
    metrics: colorimetry.Metrics
    source: str = "device"
    note: str = ""
    id: Optional[int] = None
    raw_hex: str = ""
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_record(cls, rec: Record, name: str = "", meta: Optional[dict] = None,
                    stats: Optional[dict] = None) -> "Measurement":
        scale = colorimetry.guess_spectral_scale(rec.wavelengths, rec.spectrum, rec.values.get("lux", 0))
        s_w = rec.spectrum * scale
        now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        m = colorimetry.compute(rec.wavelengths, s_w)
        meta = {k: v for k, v in (meta or {}).items() if v not in (None, "")}
        if not name:
            name = " ".join(filter(None, [meta.get("series"), now]))
        meas = cls(timestamp=now, name=name, device=dict(rec.values, model=rec.model,
                   version=rec.version, device_date=rec.date, device_time=rec.time),
                   ri_device=list(rec.ri), wavelengths=rec.wavelengths, spectrum_w=s_w,
                   metrics=m, raw_hex=rec.raw.hex())
        meas.extra["spectral_scale"] = scale
        meas.extra["meta"] = meta
        if stats and stats.get("n", 1) > 1:
            meas.extra["avg"] = stats
        return meas

    @property
    def meta(self) -> dict:
        return self.extra.setdefault("meta", {})

    @property
    def series(self) -> str:
        return (self.extra.get("meta") or {}).get("series", "")

    @property
    def n_avg(self) -> int:
        return int((self.extra.get("avg") or {}).get("n", 1))

    # -- serialisation -----------------------------------------------------------
    def to_json(self) -> str:
        return json.dumps(dict(timestamp=self.timestamp, name=self.name, device=self.device,
                               ri_device=self.ri_device, wavelengths=self.wavelengths.tolist(),
                               spectrum_w=self.spectrum_w.tolist(), metrics=self.metrics.as_dict(),
                               source=self.source, note=self.note, raw_hex=self.raw_hex,
                               extra=self.extra), ensure_ascii=False)

    @classmethod
    def from_json(cls, s: str, id_: Optional[int] = None) -> "Measurement":
        d = json.loads(s)
        m = colorimetry.Metrics.from_dict(d["metrics"])
        return cls(timestamp=d["timestamp"], name=d["name"], device=d["device"],
                   ri_device=d["ri_device"], wavelengths=np.array(d["wavelengths"]),
                   spectrum_w=np.array(d["spectrum_w"]), metrics=m, source=d.get("source", "device"),
                   note=d.get("note", ""), id=id_, raw_hex=d.get("raw_hex", ""),
                   extra=d.get("extra", {}))


class History:
    def __init__(self, path: Optional[str] = None):
        os.makedirs(DATA_DIR, exist_ok=True)
        self.db = sqlite3.connect(path or os.path.join(DATA_DIR, "measurements.db"))
        self.db.execute("create table if not exists measurement(id integer primary key autoincrement,"
                        " ts text, name text, data text)")
        self.db.commit()
        self._cache = None  # id -> Measurement, loaded lazily

    def add(self, m: Measurement) -> int:
        cur = self.db.execute("insert into measurement(ts,name,data) values(?,?,?)",
                              (m.timestamp, m.name, m.to_json()))
        self.db.commit()
        m.id = cur.lastrowid
        if self._cache is not None:
            self._cache[m.id] = m
        return m.id

    def update(self, m: Measurement) -> None:
        self.db.execute("update measurement set name=?, data=? where id=?", (m.name, m.to_json(), m.id))
        self.db.commit()
        if self._cache is not None:
            self._cache[m.id] = m

    def delete(self, id_: int) -> None:
        self.db.execute("delete from measurement where id=?", (id_,))
        self.db.commit()
        if self._cache is not None:
            self._cache.pop(id_, None)

    def recompute(self, m: Measurement) -> None:
        """Re-run the spectrum calculations (e.g. after adding new metrics)."""
        m.metrics = colorimetry.compute(m.wavelengths, m.spectrum_w)
        self.update(m)

    def all(self) -> List[Measurement]:
        if self._cache is None:
            self._cache = {}
            for id_, data in self.db.execute("select id, data from measurement order by id"):
                try:
                    self._cache[id_] = Measurement.from_json(data, id_)
                except Exception:
                    pass
        return list(self._cache.values())
