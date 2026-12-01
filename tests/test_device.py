import numpy as np
import pytest

from hpcs.device import Device
from hpcs.protocol import Link, build_frame, xor_checksum
from hpcs.simulator import SimulatedDevice
from hpcs.record import parse_record, build_record, RECORD_SIZE
from hpcs import colorimetry


@pytest.mark.parametrize("framing,addr", [("legacy", 0x32), ("legacy", 0x8C), ("legacy", 0x25), ("framed", 0)])
def test_identify_and_measure(framing, addr):
    sim = SimulatedDevice(framing=framing, address=addr or 0x8C)
    log = []
    dev = Device(sim, log=lambda d, b: log.append((d, b)))
    ident = dev.connect()
    assert ident.model == "HPCS-320B"
    assert ident.framing == framing
    if framing == "legacy":
        assert ident.address == addr
    dev.set_integration(250)
    assert dev.get_integration()[0] == pytest.approx(250)
    sim.integration_us = 20_000
    rec = dev.measure()
    assert rec.model == "HPCS-320B"
    assert len(rec.spectrum) == 401 and rec.wavelengths[0] == 380
    assert 700 < rec.values["lux"] < 900
    scale = colorimetry.guess_spectral_scale(rec.wavelengths, rec.spectrum, rec.values["lux"])
    assert scale == pytest.approx(1e-3)


def test_frame_roundtrip():
    f = build_frame(0x13, b"\x01\x02")
    assert f[0] == 0xFC and f[1:3] == b"\x00\x02" and f[3] == 0x13
    assert xor_checksum(f[1:-1]) == f[-1]


def test_record_roundtrip():
    spec = np.linspace(0, 1, 401)
    raw = build_record("HPCS-320", 1210, {"lux": 123.0, "cct": 5000, "ra": 95}, list(range(1, 16)),
                       "2026-11-14", "12:34:56", 380, spec)
    assert len(raw) == RECORD_SIZE
    r = parse_record(raw)
    assert r.values["lux"] == pytest.approx(123.0)
    assert r.ri[8] == 9 and r.date == "2026-11-14" and r.time == "12:34:56"
    assert r.wavelengths[-1] == 780


def test_colorimetry_d65_like():
    import colour
    sd = colour.SDS_ILLUMINANTS["D65"].copy().align(colour.SpectralShape(380, 780, 1))
    wl = sd.wavelengths
    s = sd.values / colorimetry.lux_from_spectrum(wl, sd.values) * 1000  # 1000 lx
    m = colorimetry.compute(wl, s)
    assert m.lux == pytest.approx(1000, rel=1e-6)
    assert m.cct == pytest.approx(6504, abs=30)
    assert m.ra > 99


def test_duv_to_cc_matches_evaluator():
    from hpcs.colorimetry import cc_quality, duv_quality, duv_to_cc, gm_correction
    # LED Evaluator: DUV_PER_CC_FILTER_NUMBER = 0.004 / 3.5 (1/8 plus/minus green ≈ |Duv| 0.004 ≈ CC035)
    assert duv_to_cc(0.004) == pytest.approx(3.5)
    assert duv_to_cc(-0.008) == pytest.approx(-7.0)
    g = gm_correction(0.004)
    assert g["gels"] == ["1/8 Minus Green (LEE 279)"] and g["residual_cc"] == pytest.approx(0)
    assert gm_correction(-0.0086)["gels"] == ["1/4 Plus Green (LEE 246)"]
    assert gm_correction(0.0126)["short"] == "1/8 + 1/4 Minus Green (LEE 279 + 249)"
    assert gm_correction(0.0008)["gels"] == []
    assert (cc_quality(5), cc_quality(5.1), duv_quality(0.0019), duv_quality(0.006)) == ("Gut", "Okay", "Gut", "Schlecht")


def test_multi_mode_reads_along_without_restart():
    """Device's own Multi mode: measure() must not send 0x0E and must return new results."""
    sim = SimulatedDevice()
    dev = Device(sim)
    dev.connect()
    sim.multi, sim.multi_period = True, 0.2
    a = dev.measure()
    b = dev.measure()
    assert dev.multi_active
    assert a.raw[12:2904] != b.raw[12:2904]
    assert getattr(sim, "starts_in_multi", 0) == 0
    sim.multi = False                      # Multi ended on the device → normal measurement
    sim.integration_us = 20_000
    c = dev.measure()
    assert not dev.multi_active and c.values["lux"] > 0


def test_app_starts_and_stops_continuous_mode():
    sim = SimulatedDevice()
    sim.multi_period = 0.2
    dev = Device(sim)
    dev.connect()
    dev.start_continuous()
    assert sim.multi and sim.started_multi == 1
    recs = [dev.measure() for _ in range(3)]
    assert dev.multi_active and getattr(sim, "starts_in_multi", 0) == 0
    assert len({r.raw[12:2904] for r in recs}) == 3
    dev.stop_continuous()
    assert not sim.multi
    sim.multi = True                       # started by the user on the device …
    dev.stop_continuous()
    assert sim.multi                       # … is left alone


def test_configure_integration_auto_fixed():
    sim = SimulatedDevice()
    dev = Device(sim)
    dev.connect()
    assert dev.get_integration()[1] is True
    dev.configure_integration(False, 100.0)
    assert dev.get_integration() == (pytest.approx(100.0), False)
    dev.configure_integration(True)
    assert dev.get_integration()[1] is True


def test_average_ignores_empty_placeholder_record():
    """Regression 2026-11-17: one all-zero record in a group of 5 turned a halogen's
    Ra 98 into 79 and CCT 2733 K into 2187 K."""
    from hpcs.average import average_records
    wl0, spec = 380, np.linspace(0.2, 1.0, 401)
    good = parse_record(build_record("HPCS-320B", 1381, {"lux": 52.0, "cct": 2733.0, "x": 0.456, "y": 0.409,
                                                         "ra": 98.4}, [98.0] * 15, "2026-11-17", "21:56:33",
                                     wl0, spec))
    empty = parse_record(build_record("HPCS-320B", 1381, {"integration_ms": 4500.0}, [0.0] * 15,
                                      "2026-11-17", "21:56:29", wl0, np.zeros(401)))
    assert empty.is_empty and not good.is_empty
    avg, stats = average_records([empty, good, good, good, good])
    assert stats["n"] == 4
    assert avg.values["ra"] == pytest.approx(98.4, abs=1e-3)
    assert avg.values["cct"] == pytest.approx(2733.0)
    assert avg.ri[8] == pytest.approx(98.0)
    assert np.allclose(avg.spectrum, spec, atol=1e-6)
