import numpy as np

from hpcs.device import MODE_AUTO, Device
from hpcs.stability import COLLECTING, STABLE, WAIT_CHANGE, StabilityTracker, Tolerance


def r(lux, cct=4000.0, duv=0.002):
    return {"lux": lux, "cct": cct, "duv": duv}


def feed(t, luxes, start=0, **kw):
    states = []
    for i, lux in enumerate(luxes):
        states.append(t.add(r(lux, **kw), start + i))
    return states


def test_stable_only_when_means_agree():
    t = StabilityTracker(block=2, means=3, tol=Tolerance(lux_pct=1.0))
    states = feed(t, [800, 802, 801, 799, 800, 803])
    assert states[:5] == [COLLECTING] * 5 and states[5] == STABLE
    assert t.items == list(range(6))
    assert [round(m["lux"], 1) for m in t.block_means] == [801.0, 800.0, 801.5]


def test_fixed_count_is_not_enough_while_drifting():
    """A slow warm-up drift: each block is internally quiet, but the means keep moving."""
    t = StabilityTracker(block=3, means=3, tol=Tolerance(lux_pct=1.0))
    lux = [700 + 6 * i for i in range(30)]          # +0.8 % per reading, ~2.4 % per block
    assert STABLE not in feed(t, lux)
    assert t.dropped >= 1 and len(t.blocks) == 1
    # light settles → three agreeing means → stable
    states = feed(t, [880, 881, 879] * 3, start=100)
    assert states[-1] == STABLE and t.items[0] == 100


def test_slow_drift_within_block_noise_still_detected():
    """Drift smaller than the tolerance per step, but the three means span more than it."""
    t = StabilityTracker(block=2, means=3, tol=Tolerance(lux_pct=1.0))
    assert STABLE not in feed(t, [800, 800, 805, 805, 810, 810, 815, 815])


def test_cct_and_duv_count_too():
    t = StabilityTracker(block=1, means=2, tol=Tolerance(cct_k=20, duv=0.001))
    t.add(r(800, 4000), 0)
    assert t.add(r(800, 4050), 1) == COLLECTING and t.dropped == 1
    assert t.add(r(800, 4055, 0.0045), 2) == COLLECTING and t.dropped == 1
    assert t.add(r(800, 4052, 0.0046), 3) == STABLE


def test_wait_for_change():
    ref = {"lux": 800.0, "cct": 4000.0, "duv": 0.002}
    t = StabilityTracker(block=2, means=2, tol=Tolerance(), wait_change_from=ref)
    assert feed(t, [801, 799, 900, 905, 800, 801])[-1] == WAIT_CHANGE   # one deviating mean is no change
    assert feed(t, [400, 402, 401, 400], start=10)[-1] == COLLECTING     # two in a row → compare from now
    assert t.blocks == []
    assert feed(t, [400, 401, 401, 400], start=20)[-1] == STABLE
    assert t.items == [20, 21, 22, 23]


def test_skip_wait_and_forced_items():
    t = StabilityTracker(block=3, means=2, tol=Tolerance(), wait_change_from=r(800))
    t.skip_wait()
    feed(t, [800, 801, 800, 801])
    assert t.items == [0, 1, 2] and t.all_items() == [0, 1, 2, 3] and t.fill == 4


def test_simulator_noise_stabilises():
    dev = Device.open("simulator")
    dev.connect()
    dev.transport.rng = np.random.default_rng(1)
    t = StabilityTracker(block=3, means=3, tol=Tolerance())
    for i in range(45):
        if t.add(dev.measure(MODE_AUTO).values, i) == STABLE:
            break
    assert t.state == STABLE and len(t.items) == 9
