"""Set-mode maths (hpcs/settools.py)."""
import math

from hpcs import settools
from test_filters import meas, planck


def test_f_number_and_inverse():
    # 1000 lx, ISO 800, 1/50 s, C = 250 → N = sqrt(1000·0.02·800/250) = 8
    assert abs(settools.f_number(1000, 800, 1 / 50) - 8.0) < 1e-9
    assert abs(settools.lux_for(8.0, 800, 1 / 50) - 1000) < 1e-6
    assert settools.stop_label(8.0) == "8"
    assert settools.stop_label(2.8) == "2.8"
    assert settools.stop_label(2.8 * 2 ** (1 / 6)) == "2.8 +⅓"


def test_nd():
    nd = settools.nd_for(8.0, 2.8)          # ≈ 3 stops too bright
    assert nd["nd"] == 0.9 and nd["nd_stops"] == 3 and abs(nd["rest"]) < 0.1
    nd = settools.nd_for(2.0, 4.0)          # 2 stops too dark
    assert nd["nd"] == 0 and abs(nd["stops"] + 2) < 1e-9


def test_distance_and_dimmer():
    assert abs(settools.distance_for(1000, 250, 2.0) - 4.0) < 1e-9     # ¼ light → double distance
    assert abs(settools.dimmer_for(1000, 500, 80) - 40) < 1e-9
    assert abs(settools.stops(1000, 250) - 2) < 1e-9


def test_compare_and_board_roundtrip(tmp_path):
    key, fill = meas(planck(5600), "key"), meas(planck(4300) * 0.25, "fill")
    c = settools.compare(fill, key)
    assert abs(c["stops"] - math.log2(fill.metrics.lux / key.metrics.lux)) < 1e-9 and c["stops"] < -1.9
    assert c["mired"] > 40 and c["tone"] == "bad"
    assert any("CTB" in g for g in c["plan"]["pack"])
    b = settools.LightBoard(str(tmp_path / "board.json"))
    b.put("Key", key)
    b.put("Fill", fill)
    b.put("Fill", fill)                        # same name replaces
    assert b.names() == ["Key", "Fill"] and b.ref == "Key"
    b2 = settools.LightBoard(str(tmp_path / "board.json")).load()
    assert b2.names() == ["Key", "Fill"] and b2.ref == "Key"
    assert math.isclose(settools.lux_of(b2.get("Fill")), settools.lux_of(fill), rel_tol=1e-9)
    b2.remove("Key")
    assert b2.ref == "Fill"


def test_light_props_and_adjust_plan(tmp_path):
    b = settools.LightBoard(str(tmp_path / "board.json"))
    key = meas(planck(5600), "key")
    b.put("Key", key)
    b.put("Fenster", meas(planck(6500), "win"))
    assert b.get_props("Fenster")["kind"] == "ambient" and b.get_props("Key")["kind"] == "punkt"
    b.set_props("Key", dist=3.0, dim=80.0)
    b.put("Key", key)                                   # re-measure keeps distance/dimmer
    b2 = settools.LightBoard(str(tmp_path / "board.json")).load()
    assert b2.get_props("Key") == {"kind": "punkt", "dist": 3.0, "dim": 80.0}

    a = settools.adjust_plan(1000, 250, "punkt", 2.0, 80)      # 2 stops darker
    assert abs(a["stops"] + 2) < 1e-9 and abs(a["distance"] - 4.0) < 1e-9 and abs(a["dimmer"] - 20) < 1e-9
    assert a["nd"] == 0.6
    a = settools.adjust_plan(250, 1000, "punkt", 2.0, 50)      # needs 200 % → move closer at full power
    assert a["dimmer_short"] and abs(a["distance_full"] - 2.0 * math.sqrt(0.5)) < 1e-9
    a = settools.adjust_plan(1000, 500, "ambient", 2.0, None)  # ambient: never a distance
    assert a["distance"] is None and a["dimmer"] is None and a["nd"] == 0.3
