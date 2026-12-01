"""Parser for the measurement record returned by command 0x13.

Layout for model HPCS-320 (OHSP model code 504, firmware version >= 1020),
reverse-engineered from OHSP.exe (parser at 0x40D460). All values little-endian.

  off   size  field
    0    10   model name (ASCII)
   10     2   firmware version (uint16)
   12    24   reserved / misc
   36  11*4   Lx, Efc(fc), CCT, Duv, x, y, u, v, u', v', SDCM
   80     4   Ra
   84  15*4   R1 .. R15
  144  10*4   S/P, dominant wl, purity, half width, peak wl, centre wl,
              centroid wl, R ratio, G ratio, B ratio
  184     4   integration time (ms; verified on HPCS-320B 2026-11-17: 120.0 = 120 ms)
  188     4   peak signal
  192     4   dark signal
  196     4   dark DAC
  200    11   date "YYYY-MM-DD"
  211     9   time "hh:mm:ss"
  220 671*4   spectral irradiance, 1 nm steps starting at wave_start
 2904     4   wave_start (float, nm)
 2908     4   wave_end   (float, nm)
 = 2912 bytes
 2912 671*4   (HPCS-320B, total 5596 bytes) second spectrum, same grid, different
              spectral weighting – probably the uncalibrated signal. Not parsed,
              kept in Record.raw.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field, asdict
from typing import Dict, List

import numpy as np

N_POINTS = 671
RECORD_SIZE = 2912

SCALARS_A = ["lux", "fc", "cct", "duv", "x", "y", "u", "v", "u_prime", "v_prime", "sdcm"]
SCALARS_B = ["sp_ratio", "dominant_wl", "purity", "half_width", "peak_wl",
             "centre_wl", "centroid_wl", "r_ratio", "g_ratio", "b_ratio"]


@dataclass
class Record:
    model: str
    version: int
    values: Dict[str, float]
    ri: List[float]                 # R1..R15
    date: str
    time: str
    wavelengths: np.ndarray
    spectrum: np.ndarray            # as delivered (unit per device, see README)
    raw: bytes = field(repr=False, default=b"")

    @property
    def is_empty(self) -> bool:
        """True for the all-zero placeholder the device returns while no result exists yet
        (seen on the HPCS-320B as the first Multi-mode read at long integration times)."""
        v = self.values
        no_values = not any(v.get(k) for k in ("lux", "cct", "x", "y"))
        return no_values or not np.any(self.spectrum > 0)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["wavelengths"] = self.wavelengths.tolist()
        d["spectrum"] = self.spectrum.tolist()
        d.pop("raw", None)
        return d


def _cstr(b: bytes) -> str:
    return b.split(b"\0")[0].decode("ascii", "replace").strip()


def parse_record(data: bytes) -> Record:
    if len(data) < RECORD_SIZE:
        raise ValueError(f"Datensatz zu kurz: {len(data)} Bytes (erwartet {RECORD_SIZE})")
    model = _cstr(data[0:10])
    version = struct.unpack_from("<H", data, 10)[0]
    a = struct.unpack_from("<11f", data, 36)
    ra = struct.unpack_from("<f", data, 80)[0]
    ri = list(struct.unpack_from("<15f", data, 84))
    b = struct.unpack_from("<10f", data, 144)
    integ_ms, vpeak, vdark, vdark_dac = struct.unpack_from("<4f", data, 184)
    date = _cstr(data[200:211])
    tm = _cstr(data[211:220])
    spec = np.frombuffer(data, dtype="<f4", count=N_POINTS, offset=220).astype(float)
    w0, w1 = struct.unpack_from("<2f", data, 2904)
    w0, w1 = int(round(w0)), int(round(w1))
    n = max(0, min(N_POINTS, w1 - w0 + 1))
    values = dict(zip(SCALARS_A, a))
    values.update(zip(SCALARS_B, b))
    values.update(ra=ra, integration_ms=integ_ms, peak_signal=vpeak,
                  dark_signal=vdark, dark_dac=vdark_dac,
                  wave_start=float(w0), wave_end=float(w1))
    return Record(model=model, version=version, values=values, ri=ri, date=date,
                  time=tm, wavelengths=np.arange(w0, w0 + n, dtype=float),
                  spectrum=spec[:n].copy(), raw=bytes(data))


def build_record(model: str, version: int, values: Dict[str, float], ri: List[float],
                 date: str, time: str, wave_start: int, spectrum: np.ndarray) -> bytes:
    """Inverse of parse_record (used by the simulator and tests)."""
    buf = bytearray(RECORD_SIZE)
    buf[0:10] = model.encode("ascii")[:10].ljust(10, b"\0")
    struct.pack_into("<H", buf, 10, version)
    struct.pack_into("<11f", buf, 36, *[values.get(k, 0.0) for k in SCALARS_A])
    struct.pack_into("<f", buf, 80, values.get("ra", 0.0))
    struct.pack_into("<15f", buf, 84, *(list(ri) + [0.0] * 15)[:15])
    struct.pack_into("<10f", buf, 144, *[values.get(k, 0.0) for k in SCALARS_B])
    struct.pack_into("<4f", buf, 184, values.get("integration_ms", 0.0),
                     values.get("peak_signal", 0.0), values.get("dark_signal", 0.0),
                     values.get("dark_dac", 0.0))
    buf[200:211] = date.encode("ascii")[:10].ljust(11, b"\0")
    buf[211:220] = time.encode("ascii")[:8].ljust(9, b"\0")
    spec = np.zeros(N_POINTS, dtype="<f4")
    spec[: len(spectrum)] = spectrum[:N_POINTS]
    buf[220:220 + 4 * N_POINTS] = spec.tobytes()
    struct.pack_into("<2f", buf, 2904, float(wave_start), float(wave_start + len(spectrum) - 1))
    return bytes(buf)
