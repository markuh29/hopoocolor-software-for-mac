"""Cockpit gel suggestions and the filter test (hpcs/filters.py)."""
import numpy as np

from hpcs import colorimetry, filters
from hpcs.storage import Measurement

WL = np.arange(380, 781, dtype=float)


def planck(t):
    h, c, k = 6.626e-34, 2.998e8, 1.381e-23
    lam = WL * 1e-9
    s = 1 / (lam ** 5 * (np.exp(h * c / (lam * k * t)) - 1))
    return s / s.max() * 0.05          # W/m²/nm, a few thousand lux


def meas(s, name="m"):
    m = colorimetry.compute(WL, s)
    return Measurement(timestamp="2026-11-17 12:00:00", name=name, device={}, ri_device=[],
                       wavelengths=WL.copy(), spectrum_w=s, metrics=m)


def test_ct_correction_single_and_pair():
    ct = filters.ct_correction(3200, 5600)
    assert ct["gels"] == ["Full CTB (LEE 201)"] and abs(ct["rest"]) < 5
    ct = filters.ct_correction(5600, 3200)        # +134 mired: 1/2 + 1/8 CTO beats 3/4 CTO alone
    assert ct["gels"] == ["1/2 CTO (LEE 205)", "1/8 CTO (LEE 223)"] and abs(ct["rest"]) < 3
    assert filters.ct_correction(5600, 5650)["gels"] == []


def test_match_plan_relative_to_target_light():
    plan = filters.match_plan(4000, 0.006, 4000, target_duv=0.006)
    assert plan["pack"] == []
    plan = filters.match_plan(4000, 0.0045, 4000, target_duv=0.0)
    assert plan["gm"]["kind"] == "Minus Green"


def test_neutral_density_filter():
    ref = meas(planck(3200))
    a = filters.filter_analysis(ref, meas(planck(3200) * 0.5))
    assert abs(a["t_v"] - 0.5) < 0.01 and abs(a["stops"] - 1) < 0.03
    assert a["verdict"][0].startswith("farbneutral")
    assert a["cut_on"] is None and a["cut_off"] is None


def test_long_pass_edge_and_shape_only():
    ref = meas(planck(5600))
    t = np.where(WL < 420, 0.02, 0.9)
    a = filters.filter_analysis(ref, meas(planck(5600) * t))
    assert 415 <= a["cut_on"] <= 425
    assert filters.bands_dict(a)["UV-Rand"] < 0.05
    assert a["mired"] > 0                       # removing blue warms the light
    b = filters.filter_analysis(ref, meas(planck(5600) * t), shape_only=True)
    assert abs(b["t_v"] - 1) < 0.01


def test_warming_filter_verdict():
    ref = meas(planck(5600))
    a = filters.filter_analysis(ref, meas(planck(3200)))
    assert a["mired"] > 100 and any("wärmt" in v for v in a["verdict"])
    assert "Wellenlaenge_nm" in filters.transmission_csv(a, "ohne", "mit")
