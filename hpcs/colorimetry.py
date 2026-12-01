"""Independent light-quality calculations from the spectrum.

TM-30, Academy SSI and TLCI follow the LED Evaluator (led_eval/color_metrics.py,
led_eval/tlci.py) so both programs report identical numbers for the same spectrum:
test spectra are aligned to 380–780 nm @ 1 nm, SSI uses the Academy "Default"
reference (Planck < 4000 K, CIE D from 4000 K, at the light's own McCamy CCT).
"""
from __future__ import annotations

import math
import os
import warnings
from dataclasses import dataclass, field, fields
from typing import Dict, List, Optional

import numpy as np

warnings.filterwarnings("ignore", module="colour")
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    import colour  # noqa: E402
    from colour.appearance import VIEWING_CONDITIONS_CIECAM02  # noqa: E402
    from colour.quality import colour_fidelity_index_ANSIIESTM3018  # noqa: E402

from . import tlci as _tlci  # noqa: E402

KM = 683.002  # lm/W
H, C, NA = 6.62607015e-34, 2.99792458e8, 6.02214076e23
FULL = colour.SpectralShape(360, 830, 1)
EVAL = colour.SpectralShape(380, 780, 1)
_CMFS = colour.MSDS_CMFS["CIE 1931 2 Degree Standard Observer"].copy().align(FULL)
_XYZ_BAR = _CMFS.values  # (471, 3)
_WL_FULL = _CMFS.wavelengths
_XYZ_W_D65 = colour.xy_to_XYZ(colour.CCS_ILLUMINANTS["CIE 1931 2 Degree Standard Observer"]["D65"]) * 100

SSI_WAVELENGTHS = np.arange(375, 676)
SSI_BIN_CENTERS = list(range(380, 680, 10))
_SSI_WEIGHTS = np.array([12 / 45, 22 / 45, 32 / 45, 40 / 45, 44 / 45] + [1.0] * 23 + [11 / 15, 3 / 15])
_SSI_INTEGRATION = np.zeros((30, len(SSI_WAVELENGTHS)))
for _i in range(30):
    _SSI_INTEGRATION[_i, 10 * _i: 10 * _i + 11] = [0.5] + [1.0] * 9 + [0.5]

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")


def to_full_range(wl: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Resample onto 360..830 nm @1 nm, zero outside the measured range."""
    out = np.zeros(len(_WL_FULL))
    if len(wl) == 0:
        return out
    inside = (_WL_FULL >= wl[0]) & (_WL_FULL <= wl[-1])
    out[inside] = np.interp(_WL_FULL[inside], wl, values)
    return np.clip(out, 0, None)


@dataclass
class Metrics:
    lux: float = 0.0
    X: float = 0.0
    Y: float = 0.0
    Z: float = 0.0
    x: float = 0.0
    y: float = 0.0
    u_prime: float = 0.0
    v_prime: float = 0.0
    cct: Optional[float] = None
    duv: Optional[float] = None
    ra: Optional[float] = None
    ri: List[float] = field(default_factory=list)            # R1..R14
    # TM-30
    tm30_rf: Optional[float] = None
    tm30_rg: Optional[float] = None
    tm30_rcs: List[float] = field(default_factory=list)      # 16 bins, %
    tm30_rhs: List[float] = field(default_factory=list)      # 16 bins, rad
    tm30_rf_bins: List[float] = field(default_factory=list)  # 16 bins
    tm30_rf_samples: List[float] = field(default_factory=list)  # 99 CES
    tm30_sample_bins: List[int] = field(default_factory=list)   # hue bin (0..15) of each CES
    tm30_ref_xy: List[List[float]] = field(default_factory=list)   # bin averages a', b'
    tm30_test_xy: List[List[float]] = field(default_factory=list)
    tm30_sample_rgb_test: List[List[float]] = field(default_factory=list)  # 99 × sRGB 0..1
    tm30_sample_rgb_ref: List[List[float]] = field(default_factory=list)
    tm30_bin_rgb_test: List[List[float]] = field(default_factory=list)
    tm30_bin_rgb_ref: List[List[float]] = field(default_factory=list)
    tm30_ref_spectrum: List[float] = field(default_factory=list)  # 380..780, same luminance scale
    # Academy SSI
    ssi: Optional[float] = None
    ssi_ref_label: str = ""
    ssi_bins_test: List[float] = field(default_factory=list)
    ssi_bins_ref: List[float] = field(default_factory=list)
    ssi_diff: List[float] = field(default_factory=list)
    ssi_3200: Optional[float] = None
    ssi_d55: Optional[float] = None
    # TLCI-2012 (EBU Tech 3355)
    tlci: Optional[float] = None
    tlci_de: List[Optional[float]] = field(default_factory=list)
    # spectral shape / misc
    peak_wl: Optional[float] = None
    fwhm: Optional[float] = None
    dominant_wl: Optional[float] = None
    purity: Optional[float] = None
    centroid_wl: Optional[float] = None
    ppfd: float = 0.0
    pfd_fr: float = 0.0
    ev100: Optional[float] = None
    bands: Dict[str, float] = field(default_factory=dict)  # energy share in %

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}

    @classmethod
    def from_dict(cls, d: dict) -> "Metrics":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


def lux_from_spectrum(wl: np.ndarray, s_w: np.ndarray) -> float:
    full = to_full_range(wl, s_w)
    return float(KM * np.sum(full * _XYZ_BAR[:, 1]))


def _eval_sd(wl: np.ndarray, s: np.ndarray):
    data = {int(w): float(v) for w, v in zip(wl, s)}
    if len(data) < 300 or sum(data.values()) <= 0:
        return None
    return colour.SpectralDistribution(data).align(EVAL)


def compute(wl: np.ndarray, s_w: np.ndarray, with_quality: bool = True) -> Metrics:
    """wl in nm (1 nm steps), s_w spectral irradiance in W/m²/nm."""
    m = Metrics()
    full = to_full_range(wl, s_w)
    if full.max() <= 0:
        return m
    XYZ = KM * (full[:, None] * _XYZ_BAR).sum(axis=0)
    m.X, m.Y, m.Z = map(float, XYZ)
    m.lux = m.Y
    s = XYZ.sum()
    m.x, m.y = float(XYZ[0] / s), float(XYZ[1] / s)
    d = -2 * m.x + 12 * m.y + 3
    m.u_prime, m.v_prime = 4 * m.x / d, 9 * m.y / d
    m.ev100 = math.log2(m.lux / 2.5) if m.lux > 0 else None

    try:
        uv = colour.xy_to_UCS_uv(np.array([m.x, m.y]))
        cct, duv = colour.uv_to_CCT(uv, method="Ohno 2013")
        m.cct, m.duv = float(cct), float(duv)
    except Exception:
        pass

    i_peak = int(np.argmax(full))
    m.peak_wl = float(_WL_FULL[i_peak])
    half = full[i_peak] / 2
    left = i_peak
    while left > 0 and full[left] > half:
        left -= 1
    right = i_peak
    while right < len(full) - 1 and full[right] > half:
        right += 1
    m.fwhm = float(_WL_FULL[right] - _WL_FULL[left])
    m.centroid_wl = float(np.sum(_WL_FULL * full) / np.sum(full))
    try:
        wl_d, _, _ = colour.dominant_wavelength(np.array([m.x, m.y]), np.array([1 / 3, 1 / 3]))
        m.dominant_wl = float(abs(wl_d))
        m.purity = float(colour.excitation_purity(np.array([m.x, m.y]), np.array([1 / 3, 1 / 3])) * 100)
    except Exception:
        pass

    photons = full * (_WL_FULL * 1e-9) / (H * C) / NA * 1e6
    par = (_WL_FULL >= 400) & (_WL_FULL <= 700)
    fr = (_WL_FULL > 700) & (_WL_FULL <= 780)
    m.ppfd = float(photons[par].sum())
    m.pfd_fr = float(photons[fr].sum())

    total = full.sum()
    for name, lo, hi in (("UV <400", 0, 399), ("Blau 400-500", 400, 499), ("Grün 500-600", 500, 599),
                         ("Rot 600-700", 600, 699), ("IR >700", 700, 2000)):
        sel = (_WL_FULL >= lo) & (_WL_FULL <= hi)
        m.bands[name] = float(full[sel].sum() / total * 100)

    if with_quality:
        _quality(m, wl, s_w)
    return m


def _quality(m: Metrics, wl: np.ndarray, s_w: np.ndarray) -> None:
    sd = _eval_sd(wl, s_w)
    if sd is None:
        return
    spectrum = {int(w): float(v) for w, v in zip(sd.wavelengths, sd.values)}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            cri = colour.colour_rendering_index(sd, additional_data=True)
            m.ra = float(cri.Q_a)
            m.ri = [float(cri.Q_as[i].Q_a) for i in sorted(cri.Q_as)]
        except Exception:
            pass
        try:
            _tm30(m, sd)
        except Exception:
            pass
        try:
            _ssi(m, sd, spectrum)
        except Exception:
            pass
    try:
        r = _tlci.compute_tlci(spectrum)
        if r is not None:
            m.tlci = float(r.tlci)
            m.tlci_de = list(r.sample_delta_e)
    except Exception:
        pass


def _tm30(m: Metrics, sd) -> None:
    spec = colour_fidelity_index_ANSIIESTM3018(sd, additional_data=True)
    if not (math.isfinite(spec.R_f) and math.isfinite(spec.R_g)):
        return
    m.tm30_rf, m.tm30_rg = float(spec.R_f), float(spec.R_g)
    m.tm30_rcs = [float(v) for v in np.ravel(spec.R_cs)]  # already in %
    m.tm30_rhs = [float(v) for v in np.ravel(spec.R_hs)]
    m.tm30_rf_bins = [float(v) for v in np.ravel(spec.R_fs)]
    m.tm30_rf_samples = [float(v) for v in np.ravel(spec.R_s)]
    m.tm30_ref_xy = np.asarray(spec.averages_reference, dtype=float).tolist()
    m.tm30_test_xy = np.asarray(spec.averages_test, dtype=float).tolist()
    test_data, ref_data = spec.colorimetry_data
    bins = np.asarray(spec.bins)
    m.tm30_sample_bins = [int(v) for v in np.ravel(bins)]
    m.tm30_sample_rgb_test = _appearance_srgb(test_data.Jpapbp)
    m.tm30_sample_rgb_ref = _appearance_srgb(ref_data.Jpapbp)
    for data, avg, attr in ((test_data, spec.averages_test, "tm30_bin_rgb_test"),
                            (ref_data, spec.averages_reference, "tm30_bin_rgb_ref")):
        j = [float(np.mean(data.Jpapbp[bins == k, 0])) for k in range(16)]
        setattr(m, attr, _appearance_srgb(np.column_stack((j, np.asarray(avg)))))
    # reference SPD scaled to the same illuminance as the test SPD for overlays
    ref = spec.sd_reference.copy().align(EVAL)
    ref_vals = np.asarray(ref.values, dtype=float)
    ref_lux = KM * float(np.sum(ref_vals * _CMFS.copy().align(EVAL).values[:, 1]))
    test_lux = KM * float(np.sum(np.asarray(sd.values) * _CMFS.copy().align(EVAL).values[:, 1]))
    if ref_lux > 0:
        m.tm30_ref_spectrum = (ref_vals * test_lux / ref_lux).tolist()


def _appearance_srgb(jpapbp) -> List[List[float]]:
    jmh = colour.CAM02UCS_to_JMh_CIECAM02(np.asarray(jpapbp, dtype=float))
    xyz = colour.CIECAM02_to_XYZ(
        colour.CAM_Specification_CIECAM02(J=jmh[..., 0], M=jmh[..., 1], h=jmh[..., 2]),
        _XYZ_W_D65, 100, 20, VIEWING_CONDITIONS_CIECAM02["Average"], discount_illuminant=True)
    rgb = np.clip(np.nan_to_num(colour.XYZ_to_sRGB(xyz / 100)), 0, 1)
    return rgb.tolist()


def _ssi_bins(spectrum: Dict[int, float]) -> Optional[np.ndarray]:
    ws = sorted(spectrum)
    if not ws:
        return None
    vals = np.interp(SSI_WAVELENGTHS, ws, [float(spectrum[w]) for w in ws], left=0.0, right=0.0)
    b = _SSI_INTEGRATION @ vals
    tot = float(b.sum())
    if not math.isfinite(tot) or tot <= 0:
        return None
    return b / tot


def ssi_from_spectra(test: Dict[int, float], reference: Dict[int, float]):
    """Academy S-2018-001: (SSI unrounded, test bins, ref bins, weighted smoothed diffs)."""
    tb, rb = _ssi_bins(test), _ssi_bins(reference)
    if tb is None or rb is None:
        return None
    rel = (tb - rb) / (rb + 1 / len(rb))
    weighted = _SSI_WEIGHTS * rel
    padded = np.concatenate(([0.0], weighted, [0.0]))
    smoothed = 0.22 * padded[:-2] + 0.56 * padded[1:-1] + 0.22 * padded[2:]
    return 100 - 32 * math.sqrt(float(np.sum(smoothed ** 2))), tb, rb, smoothed


def _sd_dict(sd) -> Dict[int, float]:
    return {int(w): float(v) for w, v in zip(sd.wavelengths, sd.values)}


def reference_for_ssi(cct: float):
    t = int(round(cct))
    if t < 4000:
        return f"P{t}", _sd_dict(colour.sd_blackbody(t, FULL))
    if t <= 25000:
        sd = colour.sd_CIE_illuminant_D_series(colour.temperature.CCT_to_xy_CIE_D(t)).align(FULL)
        return f"D{t}", _sd_dict(sd)
    return None, None


def _ssi(m: Metrics, sd, spectrum: Dict[int, float]) -> None:
    xy = colour.XYZ_to_xy(colour.sd_to_XYZ(sd))
    cct = colour.xy_to_CCT(xy, method="McCamy 1992")
    if math.isfinite(cct) and cct > 0:
        label, ref = reference_for_ssi(cct)
        if ref:
            r = ssi_from_spectra(spectrum, ref)
            if r:
                m.ssi, tb, rb, diff = r[0], r[1], r[2], r[3]
                m.ssi_ref_label = label
                m.ssi_bins_test, m.ssi_bins_ref, m.ssi_diff = tb.tolist(), rb.tolist(), diff.tolist()
    r = ssi_from_spectra(spectrum, _sd_dict(colour.sd_blackbody(3200, FULL)))
    m.ssi_3200 = r[0] if r else None
    r = ssi_from_spectra(spectrum, _sd_dict(colour.SDS_ILLUMINANTS["D55"].copy().align(FULL)))
    m.ssi_d55 = r[0] if r else None


def tlmf(test_wl, test_s, ref_wl, ref_s) -> Optional[float]:
    """TLMF-2013 – how well 'test' matches 'reference' on camera (EBU Tech 3355)."""
    r = _tlci.compute_tlmf({int(w): float(v) for w, v in zip(test_wl, test_s)},
                           {int(w): float(v) for w, v in zip(ref_wl, ref_s)})
    return float(r.tlmf) if r else None


def ssi_between(test_wl, test_s, ref_wl, ref_s) -> Optional[float]:
    r = ssi_from_spectra({int(w): float(v) for w, v in zip(test_wl, test_s)},
                         {int(w): float(v) for w, v in zip(ref_wl, ref_s)})
    return float(r[0]) if r else None


def guess_spectral_scale(wl: np.ndarray, spectrum: np.ndarray, device_lux: float) -> float:
    """Factor that converts the delivered spectrum to W/m²/nm.

    The HPCS delivers mW/m²/nm (verified on 300 real HPCS-320B exports: lux from the
    spectrum matches the device lux to ±0.7 %); other units are detected via the lux."""
    raw = lux_from_spectrum(wl, spectrum)
    if raw <= 0 or not device_lux or device_lux <= 0:
        return 1e-3
    ratio = device_lux / raw
    for cand in (1e-3, 1.0, 1e-6, 1e3):
        if 0.8 < ratio / cand < 1.25:
            return cand
    return ratio


# --------------------------------------------------------------------------------------
# diagram helpers
# --------------------------------------------------------------------------------------
def planck_locus_xy(t_min=1000, t_max=25000, n=120):
    ts = np.geomspace(t_min, t_max, n)
    return ts, np.array([_planck_xy(t) for t in ts])


def _planck_xy(t: float) -> np.ndarray:
    sd = colour.sd_blackbody(t, FULL)
    XYZ = (sd.values[:, None] * _XYZ_BAR).sum(axis=0)
    return XYZ[:2] / XYZ.sum()


def isotherm_xy(t: float, duv: float) -> np.ndarray:
    """xy of the point at CCT t with the given Duv (Ohno 2013 inverse)."""
    uv = colour.temperature.CCT_to_uv(np.array([t, duv]), method="Ohno 2013")
    return colour.UCS_uv_to_xy(uv)


def spectral_locus_xy():
    XYZ = _XYZ_BAR[(_WL_FULL >= 380) & (_WL_FULL <= 700)]
    return XYZ[:, :2] / XYZ.sum(axis=1, keepdims=True)


def ansi_quadrangles() -> Dict[str, np.ndarray]:
    """ANSI C78.377 nominal CCT quadrangles (centre + 4 corners) from OHSP's chroma.txt."""
    out = {}
    try:
        lines = [ln.strip() for ln in open(os.path.join(DATA_DIR, "chroma.txt"), encoding="latin-1") if ln.strip()]
        n = int(lines[0])
        i = 1
        for _ in range(n):
            name = lines[i]
            k = int(lines[i + 1])
            vals = [float(ln.split("=")[1]) for ln in lines[i + 2: i + 2 + 2 * k]]
            out[name] = np.array(vals).reshape(k, 2)
            i += 2 + 2 * k
    except Exception:
        pass
    return out


def sdcm_ellipses() -> Dict[str, dict]:
    """MacAdam/SDCM ellipse centres and metric coefficients (xy, ×10⁴) from OHSP's sdcm.txt."""
    out = {}
    try:
        lines = [ln.strip() for ln in open(os.path.join(DATA_DIR, "sdcm.txt"), encoding="latin-1") if ln.strip()]
        i = 1
        while i + 3 < len(lines) and lines[i] != "END":
            name = lines[i]
            kv = {}
            for ln in lines[i + 1: i + 4]:
                for part in ln.split():
                    k, v = part.split("=")
                    kv[k] = float(v)
            out[name] = kv
            i += 4
    except Exception:
        pass
    return out


def ellipse_points(cx: float, cy: float, g11: float, g12: float, g22: float, steps: float, n=120):
    """Points of the n-step MacAdam ellipse  g11 dx² + 2 g12 dx dy + g22 dy² = (steps/100)²."""
    G = np.array([[g11, g12], [g12, g22]]) * 1e4
    w, v = np.linalg.eigh(G)
    t = np.linspace(0, 2 * np.pi, n)
    circle = np.stack([np.cos(t), np.sin(t)])
    pts = v @ (circle * (steps / np.sqrt(w))[:, None])
    return cx + pts[0], cy + pts[1]


def sdcm_steps(x: float, y: float, e: dict) -> float:
    dx, dy = x - e["x"], y - e["y"]
    q = e["g11"] * dx * dx + 2 * e["g12"] * dx * dy + e["g22"] * dy * dy
    return float(math.sqrt(max(q, 0) * 1e4))


def wavelength_rgb(wl: float) -> tuple:
    """Approximate visible colour for plotting (0-255)."""
    if wl < 380 or wl > 780:
        return (120, 120, 120)
    if wl < 440:
        r, g, b = -(wl - 440) / 60, 0.0, 1.0
    elif wl < 490:
        r, g, b = 0.0, (wl - 440) / 50, 1.0
    elif wl < 510:
        r, g, b = 0.0, 1.0, -(wl - 510) / 20
    elif wl < 580:
        r, g, b = (wl - 510) / 70, 1.0, 0.0
    elif wl < 645:
        r, g, b = 1.0, -(wl - 645) / 65, 0.0
    else:
        r, g, b = 1.0, 0.0, 0.0
    f = 1.0
    if wl < 420:
        f = 0.3 + 0.7 * (wl - 380) / 40
    elif wl > 700:
        f = 0.3 + 0.7 * (780 - wl) / 80
    return tuple(int(255 * (c * f) ** 0.8) for c in (r, g, b))


# --------------------------------------------------------------------------------------
# Green/magenta correction – same empirical approximation as the LED Evaluator
# (led_eval/scoring.py: DUV_PER_CC_FILTER_NUMBER): 1/8 plus/minus green ≈ |Duv| 0.004 ≈ CC035.
# CC numbers follow the Kodak naming as numbers: CC035 → 3.5, CC075 → 7.5, CC15 → 15, CC30 → 30.
DUV_PER_CC = 0.004 / 3.5

# (fraction, CC number, LEE minus green (magenta), LEE plus green)
GM_GELS = [("1/8", 3.5, "279", "278"), ("1/4", 7.5, "249", "246"),
           ("1/2", 15.0, "248", "245"), ("1/1", 30.0, "247", "244")]


def duv_to_cc(duv: float) -> float:
    """Signed CC number: positive = green cast (needs magenta / Minus Green), negative = magenta cast."""
    return float(duv) / DUV_PER_CC


def cc_quality(cc_abs: float) -> str:
    """LED Evaluator rating of an absolute CC value (app.py quality_label 'cc')."""
    return ("Gut" if cc_abs <= 5 else "Okay" if cc_abs <= 10 else "Mäßig" if cc_abs <= 15
            else "Genügend" if cc_abs <= 20 else "Ungenügend")


def duv_quality(duv_abs: float) -> str:
    """LED Evaluator rating of an absolute Duv (app.py quality_label 'duv')."""
    return ("Sehr gut" if duv_abs < 0.001 else "Gut" if duv_abs < 0.002 else "Okay" if duv_abs < 0.003
            else "Nicht gut" if duv_abs < 0.006 else "Schlecht")


def mired_quality(mired_abs: float) -> str:
    """LED Evaluator rating of a mired deviation (app.py quality_label 'mired')."""
    return ("Sehr gut" if mired_abs < 4 else "Gut" if mired_abs <= 6 else "Okay" if mired_abs < 9
            else "Nicht gut" if mired_abs < 20 else "Schlecht")


def gm_correction(duv: float, max_gels: int = 2) -> dict:
    """Green/magenta filter suggestion for a measured Duv.

    Returns cc (signed), cc_abs, kind ('Minus Green' | 'Plus Green' | None), gels (list of names),
    gel_cc (sum of the chosen gels), residual_cc (signed, what remains after the gels), label ('CC4.0 M')."""
    cc = duv_to_cc(duv)
    a = abs(cc)
    kind = "Minus Green" if cc > 0 else "Plus Green" if cc < 0 else None
    # best combination of up to max_gels different strengths (stacking is common practice)
    best = ((), 0.0)
    combos = [()] + [(g,) for g in GM_GELS]
    if max_gels >= 2:
        combos += [(g1, g2) for i, g1 in enumerate(GM_GELS) for g2 in GM_GELS[i + 1:]]
    for c in combos:                      # ordered by number of gels
        s = sum(g[1] for g in c)
        # an additional gel has to reduce the remaining error by more than 1 CC
        penalty = 1.0 if len(c) > len(best[0]) else 0.0
        if abs(a - s) < abs(a - best[1]) - penalty:
            best = (c, s)
    gels, s = best
    names = []
    for frac, _, minus, plus in gels:
        names.append(f"{frac} {kind} (LEE {minus if cc > 0 else plus})")
    sign = 1 if cc >= 0 else -1
    short = ""
    if gels:
        short = (" + ".join(g[0] for g in gels) + f" {kind} (LEE "
                 + " + ".join(g[2] if cc > 0 else g[3] for g in gels) + ")")
    return {"cc": cc, "cc_abs": a, "kind": kind if gels else None, "gels": names, "short": short, "gel_cc": s,
            "residual_cc": sign * (a - s), "label": f"CC{a:.1f} {'M' if cc > 0 else 'G'}" if a >= 0.05 else "CC0"}
