"""Television Lighting Consistency Index (TLCI-2012) and Luminaire Matching Factor (TLMF-2013).

Numpy port of the colour-science implementation (develop branch,
colour/quality/tlci.py; Copyright 2013 Colour Developers, BSD-3-Clause), which is
not yet part of a released colour-science version. It follows EBU Tech 3355:
EBU standard camera, 18 ColorChecker samples, BT.709 display model, CIEDE2000 and
Qa = 100 / (1 + (ΔEa / 3.16)^2.4). TLMF-2013 rates how well a test luminaire matches
a reference luminaire on camera (all 24 samples). Informational only – not part of any score.
"""

from __future__ import annotations

import math
import warnings
from dataclasses import dataclass
from typing import Any

import numpy as np

from . import tlci_data

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    import colour
    from colour.models import oetf_BT709


WAVELENGTHS = np.array(tlci_data.WAVELENGTHS, dtype=float)
TLCI_SAMPLE_COUNT = 18
_CAMERA = np.array(tlci_data.CAMERA_SENSITIVITIES)
_DAYLIGHT_BASIS = np.array(tlci_data.DAYLIGHT_BASIS)
_SAMPLES = np.array(tlci_data.TEST_COLOUR_SAMPLES)
_MATRIX_CAMERA = np.array(tlci_data.MATRIX_CAMERA)
_MATRIX_SATURATION = np.array(tlci_data.MATRIX_SATURATION)
_MATRIX_DISPLAY = np.array(tlci_data.MATRIX_DISPLAY)
_XY_D65 = np.array([0.3127, 0.3290])
_K, _P = 3.16, 2.4
_DISPLAY_GAMMA = 2.4
# Section 2, equation [61]: signals may exceed nominal white up to code 255.
_STUDIO_SWING_WHITE = (255 - 16) / (235 - 16)


def _locus(table) -> tuple[np.ndarray, np.ndarray]:
    data = np.array(table)
    xy = data[:, 1:]
    denominator = -2 * xy[:, 0] + 12 * xy[:, 1] + 3
    uv = np.stack((4 * xy[:, 0] / denominator, 6 * xy[:, 1] / denominator), axis=1)
    return data[:, 0], uv


_LOCI = (
    (*_locus(tlci_data.PLANCKIAN_LOCUS), False),
    (*_locus(tlci_data.DAYLIGHT_LOCUS), True),
)


@dataclass(frozen=True)
class TlciResult:
    tlci: float
    delta_e_average: float
    sample_delta_e: tuple[float | None, ...]
    cct: float
    d: float


def compute_tlci(spectrum: dict[Any, float]) -> TlciResult | None:
    """TLCI-2012 for a measured spectrum covering 380–760 nm, or None."""
    test = _sample_spectrum(spectrum)
    if test is None:
        return None
    try:
        reference, cct, d = _reference_illuminant(test)
        delta_e, invalid = _colour_differences(test, reference)
    except (ValueError, FloatingPointError, ZeroDivisionError):
        return None
    delta_e, invalid = delta_e[:TLCI_SAMPLE_COUNT], invalid[:TLCI_SAMPLE_COUNT]
    used = delta_e[~invalid]
    if used.size == 0 or not np.all(np.isfinite(used)):
        return None
    delta_e_average = float(np.mean(used**4) ** 0.25)
    return TlciResult(
        tlci=100.0 / (1.0 + (delta_e_average / _K) ** _P),
        delta_e_average=delta_e_average,
        sample_delta_e=tuple(
            None if excluded else float(value) for value, excluded in zip(delta_e, invalid)
        ),
        cct=float(cct),
        d=float(d),
    )


@dataclass(frozen=True)
class TlmfResult:
    tlmf: float
    delta_e_average: float


def compute_tlmf(test_spectrum: dict[Any, float], reference_spectrum: dict[Any, float]) -> TlmfResult | None:
    """TLMF-2013: the test luminaire seen by a camera balanced for the reference luminaire."""
    test = _sample_spectrum(test_spectrum)
    reference = _sample_spectrum(reference_spectrum)
    if test is None or reference is None:
        return None
    try:
        delta_e, invalid = _colour_differences(test, reference, normalise_test_luma_only=True)
    except (ValueError, FloatingPointError, ZeroDivisionError):
        return None
    used = delta_e[~invalid]
    if used.size == 0 or not np.all(np.isfinite(used)):
        return None
    delta_e_average = float(np.mean(used**4) ** 0.25)
    return TlmfResult(
        tlmf=100.0 / (1.0 + (delta_e_average / _K) ** _P),
        delta_e_average=delta_e_average,
    )


def _sample_spectrum(spectrum: dict[Any, float]) -> np.ndarray | None:
    clean = {}
    for wavelength, value in (spectrum or {}).items():
        try:
            clean[int(float(wavelength))] = float(value)
        except (TypeError, ValueError):
            continue
    if not clean or min(clean) > WAVELENGTHS[0] or max(clean) < WAVELENGTHS[-1]:
        return None
    known = sorted(clean)
    values = np.interp(WAVELENGTHS, known, [clean[w] for w in known])
    if not np.all(np.isfinite(values)) or values.sum() <= 0:
        return None
    return values


def _planckian(cct: float) -> np.ndarray:
    # Section 1.1.2.1, equation [9], normalised to 100 at 560 nm.
    c_2 = 1.435e7
    return 100 * (560 / WAVELENGTHS) ** 5 * (
        math.expm1(c_2 / (560 * cct)) / np.expm1(c_2 / (WAVELENGTHS * cct))
    )


def _daylight(cct: float) -> np.ndarray:
    # Section 1.1.2.2, equations [10]-[14], with the Appendix 3 vectors.
    x, y = colour.temperature.CCT_to_xy_CIE_D(cct)
    m = 0.02387 + 0.25539 * x - 0.73217 * y
    m_1 = (-1.34674 - 1.77861 * x + 5.90757 * y) / m
    m_2 = (0.03638 - 31.44464 * x + 30.06400 * y) / m
    return _DAYLIGHT_BASIS[:, 0] + m_1 * _DAYLIGHT_BASIS[:, 1] + m_2 * _DAYLIGHT_BASIS[:, 2]


_CMFS = colour.MSDS_CMFS["CIE 1931 2 Degree Standard Observer"]
_CMFS_VALUES = np.array([_CMFS[wavelength] for wavelength in WAVELENGTHS])


def _uv(values: np.ndarray) -> np.ndarray:
    X, Y, Z = values @ _CMFS_VALUES
    denominator = X + 15 * Y + 3 * Z
    return np.array([4 * X / denominator, 6 * Y / denominator])


def _cct_from_uv(uv: np.ndarray) -> tuple[float, np.ndarray, bool]:
    # Section 1.1.1, equations [4]-[8]: normal projection onto the Appendix 2
    # Planckian and daylight loci, which are searched separately.
    candidates = []
    for temperatures, loci, is_daylight in _LOCI:
        start = loci[:-1]
        delta = loci[1:] - start
        lengths = np.linalg.norm(delta, axis=1)
        slopes = np.arctan2(delta[:, 1], delta[:, 0])
        offset = uv - start
        radii = np.linalg.norm(offset, axis=1)
        angles = np.arctan2(offset[:, 1], offset[:, 0])
        internal = (angles - slopes + np.pi) % (2 * np.pi) - np.pi
        factors = radii * np.cos(internal) / lengths
        valid = np.isclose(radii, 0, atol=np.finfo(float).eps, rtol=0) | (
            (np.abs(internal) <= np.pi / 2) & (factors >= 0) & (factors <= 1)
        )
        if not np.any(valid):
            continue
        indices = np.nonzero(valid)[0]
        distances = (radii[indices] * np.sin(internal[indices])) ** 2
        best = indices[int(np.argmin(distances))]
        cct = temperatures[best] + factors[best] * (temperatures[best + 1] - temperatures[best])
        candidates.append(
            (float(np.min(distances)), float(cct), start[best] + factors[best] * delta[best], is_daylight)
        )
    if not candidates:
        # Outside the tabulated range: nearest Appendix 2 sample.
        options = []
        for temperatures, loci, is_daylight in _LOCI:
            distances = np.sum((loci - uv) ** 2, axis=1)
            index = int(np.argmin(distances))
            options.append((float(distances[index]), float(temperatures[index]), loci[index], is_daylight))
        candidates = options
    _, cct, uv_locus, is_daylight = min(candidates, key=lambda candidate: candidate[0])
    return cct, uv_locus, is_daylight


def _reference_illuminant(test: np.ndarray) -> tuple[np.ndarray, float, float]:
    uv = _uv(test)
    cct, uv_locus, is_daylight = _cct_from_uv(uv)
    # Section 1.1.2: Planckian below 3400 K, daylight above 5000 K, and in between
    # a linear mix of fixed P3400 and D5000 (section 1.1.2.3, equation [15]).
    if cct < 3400:
        reference = _planckian(cct)
    elif is_daylight:
        reference = _daylight(cct)
    else:
        weight = min(1.0, max(0.0, (cct - 3400) / (5000 - 3400)))
        reference = (1 - weight) * _planckian(3400) + weight * _daylight(5000)
    # Section 1.1.1, equation [8]; d < 0 is towards green (published sign; the EBU
    # application shows the opposite sign).
    d = float(np.linalg.norm(uv - uv_locus) / 0.0054)
    if uv[0] < uv_locus[0]:
        d = -d
    if 4000 <= cct < 5000:
        # Section 1.1.2.3, equations [16]-[17].
        d += 0.9 * (5000 - cct) / 1000 if d > 0 else -0.9 * (cct - 4000) / 1000
    return reference, cct, d


def _camera_signals(illuminant: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    # Sections 1.2 and 1.3.1: camera signals of all samples and of a 90 % reflector,
    # each source normalised to equal camera green.
    weighted = _CAMERA * illuminant[:, None]
    k = 1 / weighted[:, 1].sum()
    return (_SAMPLES @ weighted) * k, 0.9 * weighted.sum(axis=0) * k


def _colour_differences(
    test: np.ndarray, reference: np.ndarray, normalise_test_luma_only: bool = False
) -> tuple[np.ndarray, np.ndarray]:
    samples_test, neutral_test = _camera_signals(test)
    samples_reference, neutral_reference = _camera_signals(reference)
    if normalise_test_luma_only:
        # TLMF: the reference balance is applied to both sources, then the test
        # source is normalised to unity camera luma.
        neutral_matrix = (neutral_test / neutral_reference) @ _MATRIX_CAMERA.T
        luma = float(neutral_matrix @ _MATRIX_DISPLAY[1])
        balanced = (samples_test / neutral_reference / luma, samples_reference / neutral_reference)
    else:
        # TLCI: each source is white balanced on its own neutral reflector.
        balanced = (samples_test / neutral_test, samples_reference / neutral_reference)
    lab_values, clipped_values = [], []
    for rgb in balanced:
        # Section 1.3.2, equations [20]-[25].
        rgb_matrix = rgb @ _MATRIX_CAMERA.T
        rgb_saturation = rgb_matrix @ _MATRIX_SATURATION.T
        clipped_values.append(np.any(rgb_matrix < 0, axis=-1) | np.any(rgb_saturation < 0, axis=-1))
        # Sections 1.3.3, 1.4.1 and 1.4.2, equations [26]-[29].
        rgb_prime = np.clip(oetf_BT709(np.clip(rgb_saturation, 0, None)), None, _STUDIO_SWING_WHITE)
        xyz = (rgb_prime**_DISPLAY_GAMMA) @ _MATRIX_DISPLAY.T
        # Section 1.5, equations [30]-[33].
        lab_values.append(colour.XYZ_to_Lab(xyz, _XY_D65))
    # Section 1.5, equations [34]-[54]: CIEDE2000.
    delta_e = colour.delta_E(lab_values[0], lab_values[1], method="CIE 2000")
    return np.asarray(delta_e), clipped_values[0] | clipped_values[1]
