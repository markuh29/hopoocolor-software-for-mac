"""Command line tools – mainly for the first session with real hardware.

    python -m hpcs ports                 list candidate serial ports
    python -m hpcs probe [--port P]      identify, read settings, measure once,
                                         save raw record + hex log to ./diagnose/
    python -m hpcs gui                   start the GUI (default)
"""
from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
import time

from .device import Device, MODE_AUTO, list_ports
from .protocol import ProtocolError


def cmd_ports(_args) -> int:
    ports = list_ports()
    if not ports:
        print("Kein USB-Modem-Port gefunden. Ist das HPCS-320 per USB angeschlossen und eingeschaltet?")
        return 1
    for p in ports:
        print(p)
    return 0


def cmd_probe(args) -> int:
    port = args.port or (list_ports() or [None])[0]
    if not port:
        print("Kein Port gefunden (oder --port simulator verwenden).")
        return 1
    outdir = os.path.abspath(args.out)
    os.makedirs(outdir, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    logpath = os.path.join(outdir, f"probe-{stamp}.log")
    logf = open(logpath, "w")

    def log(direction, data: bytes):
        line = f"{time.monotonic():.3f} {direction} {data.hex(' ')}"
        logf.write(line + "\n")
        logf.flush()
        if args.verbose:
            print("   ", line[:160] + (" …" if len(line) > 160 else ""))

    def step(title, fn):
        print(f"→ {title} … ", end="", flush=True)
        logf.write(f"# {title}\n")
        try:
            r = fn()
            print("ok")
            return r
        except Exception as e:  # keep going, we want as much info as possible
            print(f"FEHLER: {e}")
            logf.write(f"# error: {e!r}\n")
            return None

    print(f"Port: {port}")
    dev = Device.open(port, log=log)
    ident = step("Identifizieren", dev.connect)
    if not ident:
        print(f"\nDas Gerät hat auf keine Protokollvariante geantwortet. Log: {logpath}")
        return 2
    print(f"   Modell: {ident.model!r}  Protokoll: {ident.framing}"
          + (f"  Adresse: 0x{ident.address:02X}" if ident.framing == "legacy" else "")
          + f"  Zusatz: {ident.extra.hex(' ')}")
    integ = step("Integrationszeit lesen", dev.get_integration)
    if integ:
        print(f"   {integ[0]:.3f} ms (Flag {integ[1]})")
    info = step("Geräteinfo lesen (0x0B)", dev.read_info)
    if info:
        open(os.path.join(outdir, f"info-{stamp}.bin"), "wb").write(info)
    raw_last = step("Gespeicherten Datensatz lesen (0x13)", dev.read_raw_record)
    if raw_last:
        open(os.path.join(outdir, f"record-stored-{stamp}.bin"), "wb").write(raw_last)
        print(f"   {len(raw_last)} Bytes")
    if not args.no_measure:
        rec = step("Messung auslösen (0x0E → 0x03 → 0x13)", lambda: dev.measure(MODE_AUTO))
        if rec:
            open(os.path.join(outdir, f"record-measured-{stamp}.bin"), "wb").write(rec.raw)
            v = rec.values
            print(f"   {rec.model} fw {rec.version}  {rec.date} {rec.time}")
            print(f"   Lux {v['lux']:.1f}  CCT {v['cct']:.0f} K  Duv {v['duv']:+.4f}  Ra {v['ra']:.1f}  "
                  f"R9 {rec.ri[8]:.1f}  x/y {v['x']:.4f}/{v['y']:.4f}")
            print(f"   Spektrum {int(rec.wavelengths[0])}–{int(rec.wavelengths[-1])} nm, "
                  f"max {rec.spectrum.max():.4g}, Integration {v['integration_ms']:.1f} ms")
            from . import colorimetry
            scale = colorimetry.guess_spectral_scale(rec.wavelengths, rec.spectrum, v["lux"])
            calc = colorimetry.lux_from_spectrum(rec.wavelengths, rec.spectrum * scale)
            print(f"   Kontrolle: Spektrum-Einheit ×{scale:g} → {calc:.1f} lx berechnet vs. {v['lux']:.1f} lx Gerät")
    step("Fernsteuerung beenden (0x25)", dev.stop)
    dev.transport.close()
    logf.close()
    print(f"\nAlles gespeichert in {outdir}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="hpcs", description="HPCS-320 Werkzeuge")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("ports")
    p = sub.add_parser("probe")
    p.add_argument("--port", help="z. B. /dev/cu.usbmodem1234 oder 'simulator'")
    p.add_argument("--out", default="diagnose")
    p.add_argument("--no-measure", action="store_true", help="keine Messung auslösen")
    p.add_argument("-v", "--verbose", action="store_true", help="Hex-Verkehr anzeigen")
    sub.add_parser("gui")
    args = ap.parse_args(argv)
    if args.cmd == "ports":
        return cmd_ports(args)
    if args.cmd == "probe":
        return cmd_probe(args)
    from .app import main as gui
    gui()
    return 0


if __name__ == "__main__":
    sys.exit(main())
