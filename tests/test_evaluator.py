"""Export compatibility with the LED Evaluator (read-only use of its parser) + averaging."""
import os
import sys
import tempfile

import numpy as np
import pytest

from hpcs.average import average_records
from hpcs.evaluator_export import file_name, import_hpcs_csv, to_hpcs_csv, export_files
from hpcs.simulator import SimulatedDevice
from hpcs.device import Device
from hpcs.storage import Measurement

EVAL = os.environ.get("LED_EVALUATOR", os.path.join(os.path.dirname(__file__), "../../../../Eigene Blogs/led_evaluator"))


def _measurements(n=3, cct=4000):
    sim = SimulatedDevice()
    sim.integration_us = 5_000
    sim.cct_hint = cct
    dev = Device(sim)
    dev.connect()
    return [dev.measure() for _ in range(n)]


def test_average_records():
    recs = _measurements(4)
    avg, stats = average_records(recs)
    assert stats["n"] == 4
    assert avg.values["lux"] == pytest.approx(np.mean([r.values["lux"] for r in recs]))
    assert np.allclose(avg.spectrum, np.mean([r.spectrum for r in recs], axis=0))
    assert stats["lux"]["std"] >= 0 and len(stats["lux"]["values"]) == 4


def _meas():
    avg, stats = average_records(_measurements(2, 3200))
    m = Measurement.from_record(avg, meta={"light": "Test LED", "series": "S1", "cct_set": 3200,
                                           "brightness_pct": 50, "channel": "Weiß"}, stats=stats)
    m.timestamp = "2026-11-14 15:04:11"
    return m


def test_filename_and_roundtrip():
    m = _meas()
    assert file_name(m) == "3200K_50pct_OHS-150411.csv"
    with tempfile.TemporaryDirectory() as d:
        (p,) = export_files([m], d)
        back = import_hpcs_csv(p)
    assert back.device["lux"] == pytest.approx(m.device["lux"], abs=0.01)
    assert back.device["cct"] == pytest.approx(round(m.device["cct"]))
    assert np.allclose(back.spectrum_w, m.spectrum_w, rtol=1e-4, atol=1e-9)
    assert back.metrics.tlci == pytest.approx(m.metrics.tlci, abs=0.05)


@pytest.mark.skipif(not os.path.isdir(EVAL), reason="LED Evaluator nicht vorhanden")
def test_evaluator_parser_reads_export():
    sys.dont_write_bytecode = True  # never write into the evaluator folder
    sys.path.insert(0, EVAL)
    try:
        from led_eval.csv_import import parse_measurement_csv
        from led_eval.upload_matching import capture_time_from_filename, _filename_hints
    finally:
        sys.path.remove(EVAL)
    m = _meas()
    parsed = parse_measurement_csv(to_hpcs_csv(m).encode("utf-8"))
    assert not parsed.warnings, parsed.warnings
    assert len(parsed.spectrum) == 401
    assert parsed.metrics["lux"] == pytest.approx(m.device["lux"], abs=0.01)
    assert parsed.metrics["cct_k"] == round(m.device["cct"])
    assert parsed.metrics["r9"] == round(m.ri_device[8])
    assert parsed.metrics["start_wave_nm"] == 380 and parsed.metrics["end_wave_nm"] == 780
    assert parsed.spectrum[550] == pytest.approx(m.spectrum_w[170] * 1000, rel=1e-5)
    name = file_name(m)
    assert capture_time_from_filename(name) == "15:04:11"
    hints = _filename_hints(name)
    assert hints["cct"] == 3200 and hints["brightness"] == 50
    m.meta.update(channel="Blau", hue=240, reflector="BDR-W55", cct_set=None, brightness_pct=100)
    hints = _filename_hints(file_name(m))
    assert hints["channel"] == "Blue" and hints["hue"] == 240 and hints["reflector"] == "BDR-W55"


def test_pdf_report(tmp_path):
    """Detailed report: 9 pages for an averaged measurement, series overview + details for several."""
    from hpcs import export
    dev = Device.open("simulator")
    dev.connect()
    ms = []
    for cct in (5600, 3200):
        dev.transport.cct_hint = cct
        avg, stats = average_records([dev.measure() for _ in range(3)])
        m = Measurement.from_record(avg, stats=stats)
        m.extra["meta"] = {"light": "Testlicht", "cct_set": cct, "brightness_pct": 100}
        ms.append(m)
    assert export.to_pdf(ms[0], str(tmp_path / "one.pdf")) == 9
    assert export.to_pdf(ms, str(tmp_path / "series.pdf"), details=False) == 2
    assert export.to_pdf(ms, str(tmp_path / "all.pdf")) == 2 + 2 * 9
    assert (tmp_path / "all.pdf").read_bytes()[:4] == b"%PDF"
