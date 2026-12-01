"""In-process HPCS-320 simulator speaking both framings (for development without hardware)."""
from __future__ import annotations

import datetime as _dt
import struct
import threading
import time

import numpy as np

from . import colorimetry
from .protocol import Cmd, FRAME_HEADER, xor_checksum, build_frame
from .record import build_record


def synthetic_led(cct_hint: float = 4000.0, lux: float = 800.0, rng=None) -> tuple:
    """White phosphor LED-like spectrum, returned in mW/m²/nm over 380..780 nm."""
    rng = rng or np.random.default_rng()
    wl = np.arange(380, 781, dtype=float)
    warm = np.clip((6500 - cct_hint) / 3800, 0, 1)
    blue = np.exp(-0.5 * ((wl - 450) / 9.5) ** 2) * (1.0 - 0.55 * warm)
    phos = np.exp(-0.5 * ((wl - (555 + 45 * warm)) / (55 + 10 * warm)) ** 2) * (0.95 + 0.3 * warm)
    red = np.exp(-0.5 * ((wl - 630) / 22) ** 2) * 0.25 * warm
    s = blue + phos + red
    s *= 1 + 0.01 * rng.standard_normal(len(wl))
    s = np.clip(s, 0, None)
    s *= lux / colorimetry.lux_from_spectrum(wl, s)      # now W/m²/nm
    return wl, s * 1000.0                                  # -> mW/m²/nm


class SimulatedDevice:
    """Behaves like a pyserial port connected to an HPCS-320."""

    def __init__(self, framing: str = "legacy", address: int = 0x32, model: str = "HPCS-320B"):
        # defaults = the real device (identified 2026-11-17: legacy, addr 0x32, fw 1381)
        self.framing = framing
        self.address = address
        self.model = model
        self.version = 1381
        self.integration_us = 100_000
        self.mode = 1
        self.auto_integ = True      # 05 last byte / 02 flag: 1 = automatic, 0 = fixed
        self._out = bytearray()
        self._lock = threading.Lock()
        self._ready_at = None
        self._result = None
        self.rng = np.random.default_rng()
        self.cct_hint = 4000.0
        self.lux_hint = 800.0       # tests / GUI checks can "change the light" via these two
        self.multi = False          # True = the device's own "Multi" mode runs (set from tests)
        self.multi_period = 0.5
        self._multi_at = 0.0

    # -- Transport interface -------------------------------------------------
    def set_baudrate(self, baud: int) -> None:
        pass

    def reset_input_buffer(self) -> None:
        with self._lock:
            self._out.clear()

    def close(self) -> None:
        pass

    def read(self, n: int) -> bytes:
        with self._lock:
            chunk = bytes(self._out[:n])
            del self._out[:n]
        if not chunk:
            time.sleep(0.01)
        return chunk

    def write(self, data: bytes) -> int:
        if self.framing == "framed":
            if len(data) >= 5 and data[0] == FRAME_HEADER:
                ln = (data[1] << 8) | data[2]
                cmd, payload = data[3], data[4:4 + ln]
                if xor_checksum(data[1:4 + ln]) == data[4 + ln]:
                    reply = self._handle(cmd, payload)
                    if reply is not None:
                        self._emit(build_frame(cmd, reply))
        else:
            if len(data) >= 2 and data[0] == self.address:
                cmd, payload = data[1], data[2:]
                reply = self._handle(cmd, payload)
                if reply is not None:
                    if cmd == Cmd.READ_RESULT:
                        self._emit(bytes([self.address, cmd, len(reply) >> 8, len(reply) & 0xFF]) + reply)
                    else:
                        self._emit(bytes([self.address, cmd]) + reply)
        return len(data)

    # -- device logic -----------------------------------------------------------
    def _emit(self, b: bytes) -> None:
        with self._lock:
            self._out += b

    def _handle(self, cmd: int, payload: bytes):
        if cmd in (Cmd.IDENTIFY, Cmd.IDENTIFY_FRAMED):
            if (cmd == Cmd.IDENTIFY_FRAMED) != (self.framing == "framed"):
                return None
            name = self.model.encode().ljust(10, b"\0")
            return name + struct.pack("<H", self.version) + b"\0\0" if cmd == Cmd.IDENTIFY else name + struct.pack("<I", self.version)
        if cmd == Cmd.SET_INTEGRATION:
            self.integration_us = struct.unpack("<i", payload[:4])[0]
            return b"\x01" if self.framing == "framed" else b""
        if cmd == Cmd.SET_INTEG_MODE:
            self.auto_integ = bool(payload[:1] == b"\x01")
            return b""
        if cmd == Cmd.GET_INTEGRATION:
            return struct.pack("<I", self.integration_us) + bytes([1 if self.auto_integ else 0])
        if cmd == Cmd.START and payload[:1] == b"\x02":
            self.multi, self.started_multi = True, getattr(self, "started_multi", 0) + 1
            return b""
        if cmd == Cmd.START:
            self.mode = payload[0] if payload else 1
            self._ready_at = time.monotonic() + self.integration_us / 1e6 * 2 + 0.3
            self._result = None
            return b""
        if cmd == Cmd.STATUS and self.multi:
            return bytes([0, 1, 0, 2, 0x2D, 0x33, 0x32])
        if cmd == Cmd.READ_RESULT and self.multi:
            now = time.monotonic()
            if self._result is None or now - self._multi_at >= self.multi_period:
                self._result, self._multi_at = self._make_record(), now
            return self._result
        if cmd == Cmd.START and self.multi:
            self.starts_in_multi = getattr(self, "starts_in_multi", 0) + 1
            return b""
        if cmd == Cmd.STATUS:
            ready = self._ready_at is not None and time.monotonic() >= self._ready_at
            busy = 0 if self._ready_at is None else 1
            return bytes([0, 1 if ready else 0, 0, busy, 0, 0, 0])
        if cmd == Cmd.READ_RESULT:
            if self._result is None:
                self._result = self._make_record()
            return self._result
        if cmd == Cmd.STOP:
            self._ready_at = None
            self.multi = False
            return b""
        if cmd == Cmd.READ_INFO:
            return b"\0" * 61
        if cmd == Cmd.READ_PARAMS:
            return b"\0" * 194
        if cmd == Cmd.READ_CLOCK:
            return b"\0" * 17
        return b""

    def _make_record(self) -> bytes:
        # noise roughly like a real handheld spectrometer on a steady LED
        cct = self.cct_hint * (1 + 0.003 * self.rng.standard_normal())
        lux = self.lux_hint * (1 + 0.005 * self.rng.standard_normal())
        wl, s_mw = synthetic_led(cct, lux, self.rng)
        m = colorimetry.compute(wl, s_mw / 1000.0)
        v = dict(lux=m.lux, fc=m.lux / 10.764, cct=m.cct or 0, duv=m.duv or 0, x=m.x, y=m.y,
                 u=m.u_prime, v=m.v_prime * 2 / 3, u_prime=m.u_prime, v_prime=m.v_prime, sdcm=2.1,
                 ra=m.ra or 0, sp_ratio=1.6, dominant_wl=m.dominant_wl or 0, purity=m.purity or 0,
                 half_width=m.fwhm or 0, peak_wl=m.peak_wl or 0, centre_wl=m.peak_wl or 0,
                 centroid_wl=m.centroid_wl or 0, r_ratio=12.0, g_ratio=70.0, b_ratio=18.0,
                 integration_ms=self.integration_us / 1000, peak_signal=42000, dark_signal=900,
                 dark_dac=0)
        ri = list(m.ri) + [80.0]
        now = _dt.datetime.now()
        return build_record(self.model, self.version, v, ri, now.strftime("%Y-%m-%d"),
                            now.strftime("%H:%M:%S"), int(wl[0]), s_mw)
