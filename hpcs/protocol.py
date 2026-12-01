"""Low-level serial protocol of the HPCS-320 / OHSP-350 family.

Reverse-engineered from OHSP.exe v1.50 (2021-09-29). Two framings exist; the
Windows software tries the *framed* variant first and falls back to *legacy*.

Legacy (115200 8N1):
    TX  [addr, cmd, payload...]                (no checksum is sent)
    RX  [addr, cmd, payload...]                (fixed length per command)
    addr = 0x32 (real HPCS-320B, found 2026-11-17), then 0x8C / 0x25 as in OHSP.exe

Framed (921600 8N1):
    TX/RX  [0xFC, lenHi, lenLo, cmd, payload[len], xor(bytes[1:])]

The device is an STM32 USB-CDC virtual COM port (VID 0x0483, PID 0x5741), so on
macOS it appears as /dev/cu.usbmodem* without any driver.
"""
from __future__ import annotations

import struct
import time
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

LEGACY_BAUD = 115200
FRAMED_BAUD = 921600
LEGACY_ADDRESSES = (0x32, 0x8C, 0x25)  # 0x32 answers on the real HPCS-320B
FRAME_HEADER = 0xFC


class Cmd:
    IDENTIFY = 0x00          # legacy identify (framed uses IDENTIFY_FRAMED)
    IDENTIFY_FRAMED = 0xFA
    SET_INTEGRATION = 0x01   # payload: int32 LE, microseconds
    SET_INTEG_MODE = 0x02    # payload: 1 byte flag
    STATUS = 0x03            # -> state (1 = result ready), busy flag
    GET_INTEGRATION = 0x05   # -> uint32 LE microseconds, 1 byte flag
    READ_INFO = 0x0B         # -> 60 bytes device info
    START = 0x0E             # payload: 1 byte mode (1 = auto integration, 2 = fixed)
    READ_RESULT = 0x13       # -> measurement record (len-prefixed)
    STOP = 0x25              # leave remote mode / stop
    READ_PARAMS = 0x26       # -> parameter block (196 bytes on model >= 500)
    READ_CLOCK = 0x2A        # -> device clock / status (19 bytes)


class ProtocolError(Exception):
    pass


class Transport(Protocol):
    """Minimal byte transport (pyserial.Serial or the simulator)."""

    def write(self, data: bytes) -> int: ...
    def read(self, n: int) -> bytes: ...
    def reset_input_buffer(self) -> None: ...
    def set_baudrate(self, baud: int) -> None: ...
    def close(self) -> None: ...


LogFn = Callable[[str, bytes], None]


def xor_checksum(data: bytes) -> int:
    c = 0
    for b in data:
        c ^= b
    return c


def build_frame(cmd: int, payload: bytes = b"") -> bytes:
    body = bytes([(len(payload) >> 8) & 0xFF, len(payload) & 0xFF, cmd]) + payload
    return bytes([FRAME_HEADER]) + body + bytes([xor_checksum(body)])


@dataclass
class Identity:
    model: str
    framing: str          # "framed" or "legacy"
    address: int          # legacy address byte (0 for framed)
    extra: bytes          # remaining identify bytes (firmware/version info)


class Link:
    """Speaks one of the two framings over a transport."""

    def __init__(self, transport: Transport, log: Optional[LogFn] = None,
                 timeout: float = 2.0):
        self.t = transport
        self.log = log or (lambda direction, data: None)
        self.timeout = timeout
        self.framing: Optional[str] = None
        self.address: int = LEGACY_ADDRESSES[0]

    # -- raw io ---------------------------------------------------------------
    def _write(self, data: bytes) -> None:
        self.log("TX", data)
        self.t.write(data)

    def _read_exact(self, n: int, timeout: Optional[float] = None) -> bytes:
        deadline = time.monotonic() + (timeout or self.timeout)
        buf = bytearray()
        while len(buf) < n:
            chunk = self.t.read(n - len(buf))
            if chunk:
                buf += chunk
            elif time.monotonic() > deadline:
                if buf:
                    self.log("RX", bytes(buf))
                raise ProtocolError(f"Timeout: {len(buf)}/{n} Bytes empfangen")
        self.log("RX", bytes(buf))
        return bytes(buf)

    # -- framed ---------------------------------------------------------------
    def framed(self, cmd: int, payload: bytes = b"", timeout: Optional[float] = None) -> bytes:
        self.t.reset_input_buffer()
        self._write(build_frame(cmd, payload))
        # skip bytes until the header byte shows up (original retries 10x)
        deadline = time.monotonic() + (timeout or self.timeout)
        while True:
            b = self.t.read(1)
            if b == bytes([FRAME_HEADER]):
                break
            if b:
                self.log("RX", b)
            if time.monotonic() > deadline:
                raise ProtocolError("Keine Antwort (Framed)")
        head = self._read_exact(3, timeout)
        length = (head[0] << 8) | head[1]
        if head[2] != cmd:
            raise ProtocolError(f"Antwort auf falschen Befehl: 0x{head[2]:02X} statt 0x{cmd:02X}")
        rest = self._read_exact(length + 1, timeout)
        body = head + rest[:-1]
        if xor_checksum(body) != rest[-1]:
            raise ProtocolError("Prüfsummenfehler")
        return rest[:-1]

    # -- legacy ---------------------------------------------------------------
    def legacy(self, cmd: int, payload: bytes = b"", reply_len: int = 2,
               timeout: Optional[float] = None, check_echo: bool = True) -> bytes:
        self.t.reset_input_buffer()
        self._write(bytes([self.address, cmd]) + payload)
        reply = self._read_exact(reply_len, timeout)
        if check_echo and reply_len >= 2 and (reply[0] != self.address or reply[1] != cmd):
            raise ProtocolError(f"Unerwartete Antwort {reply[:2].hex(' ')}")
        return reply

    # -- unified command helper ----------------------------------------------
    def command(self, cmd: int, payload: bytes = b"", legacy_reply_len: int = 2,
                timeout: Optional[float] = None) -> bytes:
        """Returns the reply *payload* (header/echo stripped) for both framings."""
        if self.framing == "framed":
            return self.framed(cmd, payload, timeout)
        reply = self.legacy(cmd, payload, legacy_reply_len, timeout)
        return reply[2:]

    def read_record(self, timeout: float = 5.0) -> bytes:
        """Command 0x13: returns the raw measurement record."""
        if self.framing == "framed":
            return self.framed(Cmd.READ_RESULT, b"", timeout)
        self.t.reset_input_buffer()
        self._write(bytes([self.address, Cmd.READ_RESULT]))
        head = self._read_exact(4, timeout)
        length = (head[2] << 8) | head[3]
        if length <= 0 or length > 10000:
            raise ProtocolError(f"Ungültige Datensatzlänge {length}")
        return self._read_exact(length, timeout)

    # -- connection -----------------------------------------------------------
    def identify(self) -> Identity:
        """Framed first (as OHSP.exe), then legacy 0x32 (real device), 0x8C, 0x25."""
        errors = []
        try:
            self.t.set_baudrate(FRAMED_BAUD)
            payload = self.framed(Cmd.IDENTIFY_FRAMED, b"", timeout=0.6)
            self.framing = "framed"
            model = payload[:10].split(b"\0")[0].decode("ascii", "replace").strip()
            return Identity(model, "framed", 0, payload[10:])
        except ProtocolError as e:
            errors.append(f"framed: {e}")
        self.t.set_baudrate(LEGACY_BAUD)
        for addr in LEGACY_ADDRESSES:
            self.address = addr
            try:
                reply = self.legacy(Cmd.IDENTIFY, b"", 16, timeout=0.6)
                self.framing = "legacy"
                model = reply[2:12].split(b"\0")[0].decode("ascii", "replace").strip()
                return Identity(model, "legacy", addr, reply[12:])
            except ProtocolError as e:
                errors.append(f"legacy 0x{addr:02X}: {e}")
        raise ProtocolError("Gerät antwortet nicht (" + "; ".join(errors) + ")")


def pack_integration_us(ms: float) -> bytes:
    return struct.pack("<i", int(round(ms * 1000.0)))
