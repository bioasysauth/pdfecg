"""
geometry.py - phase 1 of the raster pipeline: get a scan into a calibrated, rectified frame.

    load_scan_image -> orient -> deskew -> rectify

The grid itself is the measuring instrument. The bold (5 mm) grid lines are located with a comb fit per image
band (robust to ECG trace, text and handwriting), a homography plus a smooth thin-plate residual is fitted so that
those lines land on a perfect lattice, and the page is resampled onto that lattice at a fixed resolution
(RECT_PX_PER_MM). After rectification 1 mm = RECT_PX_PER_MM px in both directions, whatever the scan's dpi, skew
or perspective was.

Known limits (phase 1): page orientation is a parameter (defaults to a landscape guess), and the bold lines are
assumed to be 5 mm apart (checked against the 1 mm sub-grid ratio, not yet against the calibration pulse).
"""
from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf
from scipy.interpolate import RBFInterpolator
from scipy.optimize import least_squares

RECT_PX_PER_MM = 20.0
CELL_MM = 5.0


# ----------------------------------------------------------------------------------------------- loading
def load_scan_image(pdf_path, page=0):
    """Extract the embedded raster of a scanned PDF page losslessly (no re-rendering). Returns BGR uint8."""
    doc = pymupdf.open(pdf_path)
    images = doc[page].get_images(full=True)
    if len(images) != 1:
        raise ValueError(f"expected exactly one embedded image on page {page}, found {len(images)}")
    pix = pymupdf.Pixmap(doc, images[0][0])
    if pix.colorspace is not None and pix.colorspace.n > 3:            # CMYK etc. -> RGB
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
    code = {1: cv2.COLOR_GRAY2BGR, 3: cv2.COLOR_RGB2BGR, 4: cv2.COLOR_RGBA2BGR}.get(pix.n)    # 4 = RGB + alpha
    if code is None:
        raise ValueError(f"unsupported embedded image with {pix.n} channels")
    return cv2.cvtColor(arr, code)


_ROT = {"cw": cv2.ROTATE_90_CLOCKWISE, "ccw": cv2.ROTATE_90_COUNTERCLOCKWISE, "180": cv2.ROTATE_180}


def orient(img, rotate="auto"):
    """rotate: 'none' | 'cw' | 'ccw' | '180' | 'auto'. 'auto' only makes a portrait page landscape (clockwise,
    the direction seen on the reference scans) - it cannot tell 0 from 180, so check the preview. Returns (img, used)."""
    if rotate == "auto":
        rotate = "cw" if img.shape[0] > img.shape[1] else "none"
    if rotate == "none":
        return img, rotate
    return cv2.rotate(img, _ROT[rotate]), rotate


# ----------------------------------------------------------------------------------------------- masks
def dark_mask(img, percentile=93.0, floor=12.0):
    """Binary mask of the darkest ~7 % of pixels relative to the local paper tone (grid lines, trace, text)."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    dark = np.clip(cv2.GaussianBlur(g, (0, 0), 25) - cv2.GaussianBlur(g, (0, 0), 1.0), 0, None)
    return (dark > max(np.percentile(dark, percentile), floor)).astype(np.float32)


# ----------------------------------------------------------------------------------------------- skew
def estimate_skew(mask):
    """Rotation (degrees, cv2 convention) that makes the vertical / horizontal line families axis-aligned.
    Returns (angle_vertical, angle_horizontal)."""
    m = cv2.resize(mask, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    h, w = m.shape
    c = (w / 2, h / 2)

    def sharp(angle, axis):
        r = cv2.warpAffine(m, cv2.getRotationMatrix2D(c, angle, 1.0), (w, h), flags=cv2.INTER_LINEAR)
        return float(np.var(np.diff(r.sum(axis=axis))))

    found = []
    for axis in (0, 1):
        coarse = np.arange(-6, 6.001, 0.2)
        a0 = coarse[int(np.argmax([sharp(a, axis) for a in coarse]))]
        fine = np.arange(a0 - 0.2, a0 + 0.2001, 0.02)
        found.append(float(fine[int(np.argmax([sharp(a, axis) for a in fine]))]))
    return tuple(found)


def deskew(img, angle):
    h, w = img.shape[:2]
    return cv2.warpAffine(img, cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0), (w, h),
                          flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))


# ----------------------------------------------------------------------------------------------- grid period
def estimate_cell_px(mask, lo=20, hi=250):
    """Period (px) of the bold grid lines: strongest autocorrelation peak of the row/column ink profiles in
    [lo, hi] (a 5 mm cell is 20..250 px for roughly 100..1200 dpi)."""
    periods = []
    band = 300           # average the autocorrelation over short bands so residual tilt/keystone cannot smear it
    for axis in (0, 1):
        acs = []
        length = mask.shape[0] if axis == 0 else mask.shape[1]
        for s in range(0, max(length - band, 1), band // 2):
            blk = mask[s:s + band] if axis == 0 else mask[:, s:s + band]
            p = blk.sum(axis=axis).astype(np.float64)
            if p.std() == 0:
                continue
            p -= p.mean()
            ac = np.correlate(p, p, "full")[len(p) - 1:]
            acs.append(ac / ac[0])
        n = min(len(a) for a in acs)
        ac = np.mean([a[:n] for a in acs], axis=0)
        seg = ac[lo:min(hi, n)]
        pk = [i for i in range(1, len(seg) - 1) if seg[i] > seg[i - 1] and seg[i] >= seg[i + 1]]
        best = max(pk, key=lambda i: seg[i])
        # the strongest peak can be a harmonic (10 mm = 2 cells, 15 mm = 3 cells): if the sub-multiple is nearly as
        # strong, the sub-multiple is the real period
        for div in (3, 2):
            cand = int(round((lo + best) / div)) - lo
            if cand >= 2 and cand + 2 < len(seg):
                near = cand - 2 + int(np.argmax(seg[cand - 2:cand + 3]))
                if seg[near] >= 0.7 * seg[best] and near in pk:
                    best = near
                    break
        # sub-pixel by parabola
        y0, y1, y2 = seg[best - 1], seg[best], seg[best + 1]
        periods.append(lo + best + 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2))
    return float(np.mean(periods)), periods


# ----------------------------------------------------------------------------------------------- comb lines
def _comb_fit(p, period, tol=0.05):
    xs = np.arange(len(p), dtype=np.float32)
    best = (-1.0, 0.0, period)
    for b in np.arange(period * (1 - tol), period * (1 + tol) + 1e-6, period * 0.002):
        for a in np.arange(0, b, 0.5):
            pos = a + b * np.arange(0, int((len(p) - a) // b) + 1)
            pos = pos[pos < len(p) - 1]
            s = np.interp(pos, xs, p).mean()
            if s > best[0]:
                best = (s, a, b)
    return best


def comb_observations(mask, axis, band, period, margin=40, refine=None, min_rel=0.35):
    """Grid-line observations. axis=0: vertical lines (x positions, from horizontal bands); axis=1: horizontal
    lines. Returns array of (band-centre coordinate, line position, comb index)."""
    h, w = mask.shape
    refine = refine or max(4, int(period * 0.1))
    other = h if axis == 0 else w
    obs = []
    for s in range(margin, other - band - margin, band):
        prof = mask[s:s + band].sum(0) if axis == 0 else mask[:, s:s + band].sum(1)
        p = cv2.GaussianBlur(prof.reshape(-1, 1).astype(np.float32), (0, 0), 1.2).ravel()
        _, a, b = _comb_fit(p, period)
        k = np.arange(0, int((len(p) - a) // b) + 1)
        pos = a + b * k
        valid = pos < len(p) - 1
        med = np.median(np.interp(pos[valid], np.arange(len(p)), p))
        for ki, x0 in zip(k, pos):
            lo, hi = int(x0 - refine), int(x0 + refine) + 1
            if lo < 0 or hi >= len(p):
                continue
            seg = p[lo:hi]
            wts = np.clip(seg - 0.5 * seg.max(), 0, None)
            if seg.max() < min_rel * med or wts.sum() == 0:
                continue
            obs.append((s + band / 2, (np.arange(lo, hi) * wts).sum() / wts.sum(), ki))
    return np.array(obs)


# ----------------------------------------------------------------------------------------------- rectify
def _apply_h(H, pts):
    q = np.c_[pts, np.ones(len(pts))] @ H.T
    return q[:, :2] / q[:, 2:3]


@dataclass
class Rectified:
    image: np.ndarray
    homography: np.ndarray
    cell_px_source: float
    metrics: dict = field(default_factory=dict)


def _poly_terms(pts, deg, w, h):
    x = pts[:, 0] / w * 2 - 1
    y = pts[:, 1] / h * 2 - 1
    return np.stack([x ** i * y ** j for i in range(deg + 1) for j in range(deg + 1 - i)], axis=1)


def _fit_poly(pts, vals, deg, w, h):
    """Smooth low-order polynomial surface (least squares). Paper curl/keystone is smooth; fitting noise is not."""
    coef, *_ = np.linalg.lstsq(_poly_terms(pts, deg, w, h), vals, rcond=None)
    return lambda q: _poly_terms(np.atleast_2d(q), deg, w, h) @ coef


def rectify(img, cell_px=None, residual="poly3"):
    """Rectify a (deskewed, upright) scan so the bold grid is a perfect lattice at RECT_PX_PER_MM px/mm.
    residual: smooth correction applied on top of the homography: 'none' | 'poly2' | 'poly3' | 'tps'.
    ('tps' overfits line-detection noise and makes straight grid lines wavy; kept only for comparison.)"""
    h, w = img.shape[:2]
    mask = dark_mask(img)
    if cell_px is None:
        cell_px, _ = estimate_cell_px(mask)
    P = cell_px
    band = int(round(P * 1.7))
    Vo = comb_observations(mask, 0, band, P)
    Ho = comb_observations(mask, 1, band, P)
    V = np.c_[Vo[:, 1], Vo[:, 0]]
    Hh = np.c_[Ho[:, 0], Ho[:, 1]]

    Hm = np.diag([1 / P, 1 / P, 1.0])
    for _ in range(10):
        u = _apply_h(Hm, V)[:, 0]; v = _apply_h(Hm, Hh)[:, 1]
        ku, kv = np.round(u), np.round(v)
        keepV, keepH = np.abs(u - ku) < 0.3, np.abs(v - kv) < 0.3

        def res(p):
            M = np.r_[p, 1.0].reshape(3, 3)
            return np.r_[_apply_h(M, V[keepV])[:, 0] - ku[keepV], _apply_h(M, Hh[keepH])[:, 1] - kv[keepH]]

        sol = least_squares(res, Hm.ravel()[:8] / Hm[2, 2], loss="soft_l1", f_scale=0.03)
        Hm = np.r_[sol.x, 1.0].reshape(3, 3)

    rV = (_apply_h(Hm, V)[:, 0] - np.round(_apply_h(Hm, V)[:, 0])) * P
    rH = (_apply_h(Hm, Hh)[:, 1] - np.round(_apply_h(Hm, Hh)[:, 1])) * P
    okV, okH = np.abs(rV) < 0.3 * P, np.abs(rH) < 0.3 * P

    def tps(pts, vals):
        idx = np.random.default_rng(0).choice(len(pts), min(len(pts), 2000), replace=False)
        return RBFInterpolator(pts[idx], vals[idx], kernel="thin_plate_spline", smoothing=30.0, neighbors=50)

    if residual == "none":
        tu = tv = lambda q: np.zeros(len(np.atleast_2d(q)))
    elif residual == "tps":
        tu, tv = tps(V[okV], -rV[okV] / P), tps(Hh[okH], -rH[okH] / P)
    else:
        deg = int(residual[-1])
        tu, tv = _fit_poly(V[okV], -rV[okV] / P, deg, w, h), _fit_poly(Hh[okH], -rH[okH] / P, deg, w, h)

    S = RECT_PX_PER_MM * CELL_MM
    out_w, out_h = int(w / P * S), int(h / P * S)
    Hinv = np.linalg.inv(Hm)

    def to_src(u, v):
        q = np.stack([u.ravel(), v.ravel(), np.ones(u.size)], 1) @ Hinv.T
        return q[:, :2] / q[:, 2:3]

    step = 20
    cuu, cvv = np.meshgrid(np.arange(0, out_w, step) / S, np.arange(0, out_h, step) / S)
    src = to_src(cuu, cvv)
    for _ in range(2):
        src = to_src(cuu - tu(src).reshape(cuu.shape), cvv - tv(src).reshape(cuu.shape))
    mapx = cv2.resize(src[:, 0].reshape(cuu.shape).astype(np.float32), (out_w, out_h), interpolation=cv2.INTER_LINEAR)
    mapy = cv2.resize(src[:, 1].reshape(cuu.shape).astype(np.float32), (out_w, out_h), interpolation=cv2.INTER_LINEAR)
    rect = cv2.remap(img, mapx, mapy, cv2.INTER_CUBIC, borderValue=(255, 255, 255))

    metrics = {
        "cell_px_source": round(P, 3),
        "px_per_mm_source": round(P / CELL_MM, 3),
        "dpi_estimate": round(P / CELL_MM * 25.4, 1),
        "line_obs": {"vertical": int(len(V)), "horizontal": int(len(Hh))},
        "homography_residual_mm": {"vertical": round(float(rV[okV].std() / P * CELL_MM), 3),
                                   "horizontal": round(float(rH[okH].std() / P * CELL_MM), 3)},
        "rectified_px_per_mm": RECT_PX_PER_MM,
        "residual_model": residual,
    }
    metrics.update(validate_rectified(rect))
    return Rectified(rect, Hm, P, metrics)


def validate_rectified(rect):
    """Independent check on the rectified image: re-detect the bold lines (period known) and report their rms
    deviation from a perfect lattice, plus the strength of the 1 mm sub-grid (the 5:1 ratio check)."""
    S = RECT_PX_PER_MM * CELL_MM
    m = dark_mask(rect, percentile=93.0, floor=8.0)
    out = {}
    for axis, name in ((0, "vertical"), (1, "horizontal")):
        o = comb_observations(m, axis, int(S * 1.5), S, margin=60, refine=15)
        pos = o[:, 1]
        phase = (np.angle(np.exp(2j * np.pi * (pos % S) / S).mean()) % (2 * np.pi)) * S / (2 * np.pi)
        d = ((pos - phase + S / 2) % S) - S / 2
        d = d[np.abs(d) < 0.3 * S]
        out[f"lattice_rms_mm_{name}"] = round(float(d.std() / RECT_PX_PER_MM), 3)
        out[f"lattice_p90_mm_{name}"] = round(float(np.percentile(np.abs(d), 90) / RECT_PX_PER_MM), 3)
        # wide-window variant (does not hide lines that are far off): share of lines more than 0.5 / 1 mm off lattice
        ow = comb_observations(m, axis, int(S * 1.5), S, margin=60, refine=int(S * 0.3))
        pw = ow[:, 1]
        phw = (np.angle(np.exp(2j * np.pi * (pw % S) / S).mean()) % (2 * np.pi)) * S / (2 * np.pi)
        dw = np.abs(((pw - phw + S / 2) % S) - S / 2) / RECT_PX_PER_MM
        out[f"lattice_frac_gt0p5mm_{name}"] = round(float((dw > 0.5).mean()), 3)
        out[f"lattice_frac_gt1mm_{name}"] = round(float((dw > 1.0).mean()), 3)
    # 1 mm sub-grid vs 5 mm grid strength: autocorrelation of the CONTINUOUS darkness profile (not the thresholded
    # mask, which can drop faint minor dots), averaged over short bands
    gray = cv2.cvtColor(rect, cv2.COLOR_BGR2GRAY).astype(np.float32)
    dark = np.clip(cv2.GaussianBlur(gray, (0, 0), 25) - gray, 0, None)
    acs, band = [], int(S * 3)
    for s in range(0, dark.shape[0] - band, band):
        p = dark[s:s + band].sum(axis=0).astype(np.float64)
        p -= p.mean()
        ac = np.correlate(p, p, "full")[len(p) - 1:]
        acs.append(ac / ac[0])
    ac = np.mean(acs, axis=0)
    lag1, lag5 = int(round(RECT_PX_PER_MM)), int(round(S))
    out["minor_grid_acf_1mm"] = round(float(ac[lag1 - 2:lag1 + 3].max()), 3)
    out["major_grid_acf_5mm"] = round(float(ac[lag5 - 3:lag5 + 4].max()), 3)
    return out
