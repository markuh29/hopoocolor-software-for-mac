"""High-level HPCS-320 device API."""
from __future__ import annotations

import glob
import struct
import time
from typing import Callable, List, Optional

from .protocol import Cmd, Identity, Link, LogFn, ProtocolError, pack_integration_us, LEGACY_BAUD
from .record import Record, parse_record

MODE_AUTO = 1      # one single measurement (device picks the integration time)
MODE_FIXED = 2     # OHSP.exe name ("fixed integration"); on the HPCS-320B this
                   # starts the device's continuous "Multi" mode, see MODE_CONTINUOUS
MODE_CONTINUOUS = 2  # verified 2026-11-17: 0E 02 → device measures by itself (~2/s), status p[3]=2

# status p[3]: 0 = idle, 1 = measurement started by the PC, 2 = the device's own
# "Multi" mode is running (verified on the HPCS-320B 2026-11-17). In Multi mode the
# device measures continuously by itself (~2/s) and 0x13 always returns the newest
# result, so we only read along instead of restarting (each restart beeps).
STATE_MULTI = 2


def list_ports() -> List[str]:
    """USB-CDC candidates on macOS (the STM32 VCP shows up as usbmodem)."""
    ports = sorted(glob.glob("/dev/cu.usbmodem*"))
    try:
        from serial.tools import list_ports as lp
        for p in lp.comports():
            if p.vid == 0x0483 and p.device not in ports:
                ports.insert(0, p.device)
    except Exception:
        pass
    return ports


class SerialTransport:
    def __init__(self, port: str):
        import serial
        self.s = serial.Serial(port, LEGACY_BAUD, timeout=0.05, write_timeout=1)

    def write(self, data: bytes) -> int:
        return self.s.write(data)

    def read(self, n: int) -> bytes:
        return self.s.read(n)

    def reset_input_buffer(self) -> None:
        self.s.reset_input_buffer()

    def set_baudrate(self, baud: int) -> None:
        self.s.baudrate = baud

    def close(self) -> None:
        self.s.close()


class Device:
    def __init__(self, transport, log: Optional[LogFn] = None):
        self.transport = transport
        self.link = Link(transport, log)
        self.identity: Optional[Identity] = None
        self.multi_active = False          # last measure() read along with the device's Multi mode
        self.started_continuous = False    # we (not the user on the device) started Multi mode
        self._last_key: Optional[bytes] = None

    @classmethod
    def open(cls, port: str, log: Optional[LogFn] = None) -> "Device":
        if port == "simulator":
            from .simulator import SimulatedDevice
            return cls(SimulatedDevice(), log)
        return cls(SerialTransport(port), log)

    def close(self) -> None:
        try:
            if self.identity:
                self.stop()
        except Exception:
            pass
        self.transport.close()

    # -- commands ---------------------------------------------------------------
    def connect(self) -> Identity:
        self.identity = self.link.identify()
        return self.identity

    def get_integration(self) -> tuple:
        """(ms, auto). auto = last byte: 1 = automatic, 0 = fixed (verified on the HPCS-320B)."""
        p = self.link.command(Cmd.GET_INTEGRATION, legacy_reply_len=7)
        us = struct.unpack_from("<I", p, 0)[0]
        return us / 1000.0, bool(p[4]) if len(p) > 4 else False

    def set_integration(self, ms: float) -> None:
        time.sleep(0.05)  # the Windows tool waits 50 ms before this command
        self.link.command(Cmd.SET_INTEGRATION, pack_integration_us(ms), legacy_reply_len=2)

    def configure_integration(self, auto: bool, ms: float = 0.0) -> None:
        """Auto: device picks the time. Fixed: use `ms` (02 00 + 01 <µs>, verified 2026-11-17).
        Only sends what differs from the device's current state."""
        cur_ms, cur_auto = self.get_integration()
        if cur_auto != auto:
            self.set_integration_flag(auto)
        if not auto and ms > 0 and abs(cur_ms - ms) > 0.0005:
            self.set_integration(ms)

    def set_integration_flag(self, flag: bool) -> None:
        """Command 02: 1 = automatic integration time, 0 = fixed."""
        self.link.command(Cmd.SET_INTEG_MODE, bytes([1 if flag else 0]), legacy_reply_len=2)

    def status(self) -> tuple:
        """Returns (result_ready, busy)."""
        p = self.link.command(Cmd.STATUS, legacy_reply_len=9)
        return p[1] == 1, (p[3] if len(p) > 3 else 1)

    def start(self, mode: int = MODE_AUTO) -> None:
        self.link.command(Cmd.START, bytes([mode]), legacy_reply_len=2)

    def stop(self) -> None:
        self.link.command(Cmd.STOP, legacy_reply_len=2)

    def read_record(self) -> Record:
        raw = self.link.read_record()
        self._last_key = _record_key(raw)
        return parse_record(raw)

    def read_raw_record(self) -> bytes:
        return self.link.read_record()

    def read_info(self) -> bytes:
        # The HPCS-320B answers 0x0B without the usual addr/cmd echo
        # (starts with 98 FF …, 63 bytes), so return the whole reply unchecked.
        if self.link.framing == "legacy":
            return self.link.legacy(Cmd.READ_INFO, b"", 63, check_echo=False)
        return self.link.command(Cmd.READ_INFO, legacy_reply_len=63)

    # -- measurement flow (mirrors OHSP.exe "Testing" thread) -----------------
    def start_continuous(self) -> None:
        """Start the device's Multi mode once (one beep); measure() then only reads along."""
        try:
            self._last_key = _record_key(self.link.read_record())   # don't return the old result
        except ProtocolError:
            pass
        self.start(MODE_CONTINUOUS)
        self.started_continuous = True

    def stop_continuous(self) -> None:
        """End Multi mode, but only if we started it (leave a mode the user started alone)."""
        if self.started_continuous:
            self.started_continuous = False
            self.stop()

    def in_multi(self) -> bool:
        try:
            return self.status()[1] == STATE_MULTI
        except ProtocolError:
            return False

    def _next_multi_record(self, timeout: float, cancelled: Callable[[], bool]) -> Optional[Record]:
        """Wait for the next new result of the device's Multi mode, without starting
        anything. Returns None when Multi mode was ended on the device meanwhile."""
        deadline = time.monotonic() + timeout
        loops = 0
        while True:
            if cancelled():
                raise ProtocolError("Abgebrochen")
            raw = self.link.read_record()
            key = _record_key(raw)
            if key != self._last_key:
                self._last_key = key
                rec = parse_record(raw)
                if not rec.is_empty:          # skip the all-zero placeholder, wait for real data
                    return rec
            loops += 1
            if loops % 10 == 0 and not self.in_multi():
                return None
            if time.monotonic() > deadline:
                raise ProtocolError("Multi-Modus liefert keine neuen Messwerte")
            time.sleep(0.1)

    def measure(self, mode: int = MODE_AUTO, timeout: float = 30.0,
                cancelled: Callable[[], bool] = lambda: False) -> Record:
        self.multi_active = self.in_multi()
        if self.multi_active:
            rec = self._next_multi_record(timeout, cancelled)
            if rec is not None:
                return rec
            self.multi_active = False      # Multi was stopped on the device: measure normally
        integ_ms, _ = self.get_integration()
        self.start(mode)
        deadline = time.monotonic() + max(timeout, integ_ms / 1000 * 4 + 5)
        time.sleep(min(integ_ms / 1000.0, 2.0))
        idle_count = 0
        while True:
            if cancelled():
                raise ProtocolError("Abgebrochen")
            try:
                ready, busy = self.status()
            except ProtocolError:
                ready, busy = False, 1
            if ready:
                break
            idle_count = idle_count + 1 if busy == 0 else 0
            if idle_count >= 10:
                raise ProtocolError("Gerät meldet keine laufende Messung")
            if time.monotonic() > deadline:
                raise ProtocolError("Zeitüberschreitung beim Warten auf das Messergebnis")
            time.sleep(0.1)
        last_err = None
        for _ in range(10):
            try:
                rec = self.read_record()
                if not rec.is_empty:
                    return rec
                last_err = ValueError("Gerät lieferte einen leeren Datensatz")
            except (ProtocolError, ValueError) as e:
                last_err = e
            time.sleep(0.2)
        raise ProtocolError(f"Messergebnis konnte nicht gelesen werden: {last_err}")


def _record_key(raw: bytes) -> bytes:
    """Identifies one result: device values, date/time and spectrum."""
    return bytes(raw[12:2904])
