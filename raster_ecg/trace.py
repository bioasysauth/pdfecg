"""
trace.py - phase 2 of the raster pipeline: from a rectified page (1 mm = RECT_PX_PER_MM px) to per-lead signals.

    trace_mask -> find_pulses (rows, 1 mV check) -> find_separators (columns) -> trace_row -> split into leads

Each printed row is one continuous polyline that switches lead at the dashed column separators, so a row is traced
as a single path and then cut at the separators. Steep strokes (QRS) are handled by keeping run EXTREMES instead of
run midpoints, so R/S peaks are not clipped.
"""
import itertools
from dataclasses import dataclass

import cv2
import numpy as np
import scipy.signal

from .geometry import RECT_PX_PER_MM

MM_PER_S = 25.0          # assumed paper speed (to be confirmed from the printed header in a later phase)
MM_PER_MV = 10.0         # assumed gain; the calibration pulse height is measured as a check
PX_PER_S = RECT_PX_PER_MM * MM_PER_S
PX_PER_MV = RECT_PX_PER_MM * MM_PER_MV


# ----------------------------------------------------------------------------------------------- trace mask
def _line_cover(ink, axis, win, stride, frac):
    """Columns (axis 0) / rows (axis 1) inked over more than `frac` of a long window = grid lines, which are
    continuous, whereas the trace occupies only a small share of any single column or row."""
    out = np.zeros(ink.shape, bool)
    n = ink.shape[0] if axis == 0 else ink.shape[1]
    for s in range(0, max(n - win, 1) + stride, stride):
        a, b = s, min(s + win, n)
        if b - a < win // 2:
            continue
        blk = ink[a:b] if axis == 0 else ink[:, a:b]
        on = blk.mean(axis=0 if axis == 0 else 1) > frac
        on = cv2.dilate(on.astype(np.uint8).reshape(-1, 1), np.ones((5, 1), np.uint8)).ravel().astype(bool)
        lo = a + (stride // 2 if a > 0 else 0)
        hi = b - (stride // 2 if b < n else 0)
        if axis == 0:
            out[lo:hi] |= on[None, :]
        else:
            out[:, lo:hi] |= on[:, None]
    return out


def ink_map(rect):
    """Boolean map of everything darker than the local paper tone (grid, trace, text, handwriting)."""
    g = cv2.cvtColor(rect, cv2.COLOR_BGR2GRAY).astype(np.float32)
    dark = np.clip(cv2.GaussianBlur(g, (0, 0), 30) - cv2.GaussianBlur(g, (0, 0), 0.8), 0, None)
    return dark / np.percentile(dark, 99.5) > 0.35


def trace_mask(rect, min_blob=60):
    """Returns (bridged, light): boolean masks of everything that is not paper, grid line or grid dot (the trace
    plus pulses, labels, separators, header text and handwriting; those are told apart later by position).
    `bridged` has small gaps closed (for tracing); `light` is only lightly cleaned (for shape matching)."""
    ink = ink_map(rect)
    vcols = _line_cover(ink, 0, 1200, 300, 0.4)
    hrows = _line_cover(ink, 1, 600, 150, 0.8)
    k3 = np.ones((3, 3), np.uint8)
    vd = cv2.dilate(vcols.astype(np.uint8), k3).astype(bool)
    hd = cv2.dilate(hrows.astype(np.uint8), k3).astype(bool)
    # Only remove line pixels that have no other ink right next to them across the line. Where the trace leaves a
    # line (or runs along one and then rises off it), the connecting pixels are kept, so the trace is not cut.
    outside = (ink & ~vd & ~hd).astype(np.uint8)
    keep_h = hd & cv2.dilate(outside, np.ones((9, 1), np.uint8)).astype(bool)     # ink just above/below a horizontal line
    keep_v = vd & cv2.dilate(outside, np.ones((1, 9), np.uint8)).astype(bool)     # ink just left/right of a vertical line
    rest = ink & ~((vd & ~keep_v) | (hd & ~keep_h))
    n, lab, st, _ = cv2.connectedComponentsWithStats(rest.astype(np.uint8), connectivity=8)
    keep = np.zeros(n, bool)
    keep[1:] = st[1:, cv2.CC_STAT_AREA] >= min_blob            # drops dots and specks
    light = cv2.morphologyEx(keep[lab].astype(np.uint8), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    # bridge the gaps left where strokes crossed a removed grid line: vertical strokes lose ~10 px at every
    # horizontal line, horizontal runs at every vertical line (this also fills hollow shapes narrower than the
    # kernel, such as narrow calibration pulses, so shape matching uses the lightly processed mask instead)
    bridged = cv2.morphologyEx(light, cv2.MORPH_CLOSE, np.ones((25, 1), np.uint8))     # (rows, cols): vertical bridge
    bridged = cv2.morphologyEx(bridged, cv2.MORPH_CLOSE, np.ones((1, 25), np.uint8))   # horizontal bridge
    return bridged.astype(bool), light.astype(bool)


# ----------------------------------------------------------------------------------------------- rows
@dataclass
class Pulse:
    x0: int
    x1: int
    top: int
    base: int
    inferred: bool = False       # True when not seen on the page and placed from the regular row pitch

    @property
    def height_px(self):
        return self.base - self.top


def _pulse_candidates(mask, expect, tol, search_frac, thick=7, widths=(30, 40, 50, 60, 70), min_score=0.3):
    """Rectangular calibration pulses found by matching their OUTLINE (top bar + two sides, ~1 mV tall) against the
    mask at the left edge. Matching the shape (not connected components) copes with a pulse that is merged with
    leftover grid remnants or whose side lies on a grid line and was partly erased. Top and baseline are then
    measured from the ink. Returns Pulse candidates sorted by y."""
    H, W = mask.shape
    xmax = int(W * search_frac)
    region = mask[:, :xmax].astype(np.float32)
    th = int(round(expect))
    score = np.zeros((H - th + 1, xmax - (widths[-1] + 2 * thick) + 1), np.float32)
    for w in widths:
        # signed template: +1/N on the outline, -1/M on the interior, so a pulse (empty inside) scores high while
        # a filled blob (text, logo) cancels out
        outline = np.zeros((th, w + 2 * thick), np.float32)
        outline[:thick, :] = 1; outline[:, :thick] = 1; outline[:, -thick:] = 1
        inside = 1 - outline
        inside[-thick * 2:, :] = 0            # the baseline runs through the bottom of the pulse; ignore that strip
        t = outline / outline.sum() - inside / inside.sum()
        res = cv2.matchTemplate(region, t, cv2.TM_CCORR)
        score = np.maximum(score, res[:score.shape[0], :score.shape[1]])
    # strongest, mutually separated peaks
    out, work = [], score.copy()
    for _ in range(12):
        y, x = np.unravel_index(int(work.argmax()), work.shape)
        if work[y, x] < min_score:
            break
        work[max(0, y - 60):y + 60, max(0, x - 80):x + 80] = 0
        # measure: top bar = ink-richest row near the template top; baseline = ink-richest row near its bottom,
        # counted over the pulse's own columns (top) / a wider span (baseline continues left and right of it)
        xs = slice(x, x + widths[-1] + 2 * thick)
        rows_top = mask[max(0, y - 25):y + 25, xs].sum(axis=1)
        top = max(0, y - 25) + int(rows_top.argmax())
        lo = y + int((1 - tol) * expect)
        rows_base = mask[lo:y + int((1 + tol) * expect) + 12, max(0, x - 60):x + widths[-1] + 2 * thick + 60].sum(axis=1)
        if rows_base.size == 0 or rows_base.max() == 0:
            continue
        base = lo + int(rows_base.argmax())
        if (1 - tol) * expect <= base - top <= (1 + tol) * expect + 12:
            out.append(Pulse(int(x), int(x + widths[-1] + 2 * thick), int(top), int(base)))
    # one candidate per printed row: merge candidates sharing a baseline (different template widths), keeping the
    # one whose height is closest to 1 mV
    out.sort(key=lambda p: (p.base, abs(p.height_px - expect)))
    merged = []
    for p in out:
        if not merged or abs(p.base - merged[-1].base) > 40:
            merged.append(p)
    merged.sort(key=lambda p: p.top)
    return merged


def find_pulses(masks, n_rows, expect=1.0 * PX_PER_MV, tol=0.3, search_frac=0.16, max_missing=2,
                pitch_range=(550, 1100)):
    """Calibration pulses (rectangular, ~1 mV = 10 mm high), one per printed row, evenly spaced in y.

    `masks`: one or more masks (e.g. lightly and heavily cleaned); candidates from all are merged. Non-pulses at
    the left edge (logo, text) are excluded by requiring evenly spaced rows with a plausible pitch. If up to
    `max_missing` pulses are not visible (torn corner, merged strokes), the missing ones are inferred from the row
    pitch and flagged (Pulse.inferred); the caller must verify them (see verify_inferred_rows).
    Returns [] if no consistent set exists."""
    if isinstance(masks, np.ndarray):
        masks = [masks]
    cands = []
    for m in masks:
        cands += _pulse_candidates(m, expect, tol, search_frac)
    cands = [p for p in cands if p.top > 0]
    cands.sort(key=lambda p: (p.base, abs(p.height_px - expect)))
    merged = []
    for p in cands:
        if not merged or abs(p.base - merged[-1].base) > 40:
            merged.append(p)
    cands = sorted(merged, key=lambda p: p.base)

    def best_window(k):
        best, best_cost = [], 1e9
        for s in range(0, len(cands) - k + 1):
            grp = cands[s:s + k]
            d = np.diff([p.base for p in grp])
            if len(d) and not all(pitch_range[0] <= v <= pitch_range[1] for v in d):
                continue
            cv_ = (d.std() / d.mean()) if len(d) > 1 and d.mean() > 0 else 0.0
            if cv_ >= 0.08:
                continue
            cost = cv_ + float(np.mean([abs(p.height_px - expect) for p in grp])) / expect
            if cost < best_cost:
                best, best_cost = grp, cost
        return best

    full = best_window(n_rows)
    if full:
        return full
    for k in range(n_rows - 1, max(n_rows - 1 - max_missing, 1), -1):
        grp = best_window(k)
        if len(grp) >= 2:
            pitch = float(np.median(np.diff([p.base for p in grp])))
            x0, x1 = int(np.median([p.x0 for p in grp])), int(np.median([p.x1 for p in grp]))
            out = list(grp)
            for _ in range(n_rows - k):                    # missing pulses are assumed to be at the bottom
                base = int(out[-1].base + pitch)
                out.append(Pulse(x0, x1, int(base - expect), base, inferred=True))
            return out
    return []


def verify_inferred_rows(mask, pulses, x_from, x_to, search=40, half_band=12, min_cover=0.5):
    """An inferred row is only accepted if a long, near-continuous trace really exists near its predicted position:
    most columns must have ink somewhere in a thin band around the row (a wandering baseline qualifies, an empty
    gap or grid-only area does not). The baseline y is then snapped to the densest ink row in that band.
    Returns the list of rows that failed (empty = all ok)."""
    failed = []
    for i, p in enumerate(pulses):
        if not p.inferred:
            continue
        covers = []
        for c in range(p.base - search, p.base + search + 1):
            covers.append(float(mask[c - half_band:c + half_band + 1, x_from:x_to].any(axis=0).mean()))
        c_best = p.base - search + int(np.argmax(covers))
        if max(covers) < min_cover:
            failed.append(i)
            continue
        rows = mask[c_best - half_band:c_best + half_band + 1, x_from:x_to].sum(axis=1)
        p.base = c_best - half_band + int(rows.argmax())
        p.top = p.base - int(round(PX_PER_MV))
    return failed


# ----------------------------------------------------------------------------------------------- columns
def separator_profile(ink, baselines, below=(50, 170)):
    """Per-column ink count in the band just BELOW each 12-lead row's baseline, summed over those rows. The dashed
    separators extend well past the baseline, while lead labels, pulses and handwriting sit above it, so only the
    dashes (and the bold grid columns, handled by the caller) show up here. Returns (profile, lattice_columns)."""
    prof = np.zeros(ink.shape[1], np.float32)
    for b in baselines:
        band = cv2.dilate(ink[b + below[0]:b + below[1]].astype(np.uint8), np.ones((1, 3), np.uint8)).astype(np.int8)
        for x in range(band.shape[1]):
            d = np.diff(np.r_[0, band[:, x], 0])
            lens = np.where(d == -1)[0] - np.where(d == 1)[0]
            prof[x] += np.count_nonzero((lens >= 12) & (lens <= 60))     # dash-length runs only: an S wave is one long run
    # bold grid columns: inked over a large share of the page height. They look exactly like a separator, so they
    # are masked out (a separator that happens to lie on one is inferred from the even spacing instead)
    lattice = cv2.dilate((ink.mean(axis=0) > 0.35).astype(np.uint8).reshape(1, -1), np.ones((1, 17), np.uint8))[0].astype(bool)
    return prof, lattice


def pulse_right_edge(mask, pulse, span=130, min_cover=0.35):
    """x of the right-hand stroke of a calibration pulse: the rightmost column (within `span` px of the pulse's left
    side) that is inked over a good share of the pulse height. The first lead column starts here."""
    h = max(pulse.base - pulse.top, 1)
    cover = mask[pulse.top:pulse.base, pulse.x0:pulse.x0 + span].sum(axis=0) / h
    cols = np.where(cover >= min_cover)[0]
    return int(pulse.x0 + cols.max()) if len(cols) else int(pulse.x1)


def find_separators(ink, baselines, expected_pitch, n_sep, x_min=0, pitch_tol=0.02, half_width=3, min_rel=0.25,
                    x_first=None, x_first_tol=70, max_inferred=1):
    """x positions of the n_sep dashed vertical separators between lead columns, found as an evenly spaced set.

    The dashes are located in the band below the baselines (see separator_profile), the bold grid columns are
    masked, and a comb (start x, spacing) is fitted to all n_sep separators at once. A separator hidden behind a
    grid line scores nothing but does not stop the fit; its position then comes from the even spacing and is
    reported as inferred. Returns (xs, inferred_flags, profile); xs is empty if no credible set exists."""
    prof, lattice = separator_profile(ink, baselines)
    prof = cv2.GaussianBlur(prof.reshape(-1, 1), (0, 0), 1.5).ravel()
    prof[lattice] = 0
    prof[:int(x_min)] = 0
    ref = float(np.percentile(prof[prof > 0], 99)) if (prof > 0).any() else 0.0
    if ref == 0:
        return [], [], prof

    def local(x):                                  # strongest value near x
        lo, hi = max(int(x) - half_width, 0), min(int(x) + half_width + 1, len(prof))
        return float(prof[lo:hi].max()) if hi > lo else 0.0

    best, best_val = None, -1.0
    lo_p, hi_p = int(expected_pitch * (1 - pitch_tol)), int(expected_pitch * (1 + pitch_tol))
    x_lo, x_hi = (int(x_min), int(x_min + expected_pitch * (1 + pitch_tol))) if x_first is None else \
                 (int(x_first - x_first_tol), int(x_first + x_first_tol) + 1)
    for p in range(lo_p, hi_p + 1):
        for x0 in range(x_lo, x_hi):
            if x0 + (n_sep - 1) * p >= len(prof):
                break
            # evidence from the dashes, minus a prior against spacings far from the nominal column width (a 1 % miss
            # costs 0.1 of a clear dash's worth, 5 % costs half of one)
            val = sum(local(x0 + k * p) for k in range(n_sep)) - 10.0 * ref * abs(p - expected_pitch) / expected_pitch
            if val > best_val:
                best, best_val = (x0, p), val
    # evidence floor: with a position prior from the pulse, one visible dash set is enough; without it, two
    floor = (1 if x_first is not None else 2) * min_rel * ref
    if best is None or best_val < floor:
        return [], [], prof
    x0, p = best
    xs, inferred = [], []
    for k in range(n_sep):
        x = x0 + k * p
        lo, hi = max(x - half_width, 0), min(x + half_width + 1, len(prof))
        seen = local(x) >= min_rel * ref
        xs.append(int(lo + int(np.argmax(prof[lo:hi]))) if seen else int(x))
        inferred.append(not seen)
    if sum(inferred) > max_inferred:
        return [], [], prof
    return xs, inferred, prof


# ----------------------------------------------------------------------------------------------- tracing
def remove_label_blobs(crop, light, y_lo, x_start, base, label_x, reach=130, max_w=140, max_h=80, clear=20):
    """Blank lead-label glyphs (I, aVR, V1, ...) inside a row crop. A label is a compact blob floating above the
    baseline just right of a column start; tall QRS strokes, and trace pieces that touch the baseline, are not
    removed. `label_x` lists the x positions where a column starts."""
    for x0 in label_x:
        xa, xb = max(int(x0) - 2, x_start), min(int(x0) + reach, x_start + crop.shape[1])
        if xb <= xa:
            continue
        sub = light[y_lo:y_lo + crop.shape[0], xa:xb].astype(np.uint8)
        n, lab, st, _ = cv2.connectedComponentsWithStats(sub, connectivity=8)
        for i in range(1, n):
            x, y, w, h, _ = st[i]
            if w <= max_w and h <= max_h and (y + h + y_lo) <= base - clear:     # compact and entirely above the baseline
                crop[:, xa - x_start:xb - x_start] &= ~(lab == i)
    return crop


def _runs(col):
    d = np.diff(np.r_[0, col.astype(np.int8), 0])
    return list(zip(np.where(d == 1)[0], np.where(d == -1)[0] - 1))


def row_crop(mask, y_lo, y_hi, x_start, x_end, base, half_band=80):
    """The part of the mask belonging to one printed row: connected components of the window that touch a band
    around the row's baseline. Handwriting, header text and other rows are whole components elsewhere, so they
    drop out; the trace (connected to its own baseline) stays."""
    crop = mask[y_lo:y_hi, x_start:x_end].astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(crop, connectivity=8)
    b0, b1 = max(base - half_band - y_lo, 0), base + half_band - y_lo
    touch = np.unique(lab[b0:b1])
    keep = np.zeros(n, bool)
    keep[touch[touch > 0]] = True
    return keep[lab]


def trace_row(mask, y_lo, y_hi, x_start, x_end, y_start, long_run=14, max_jump=120, jump_relax=0.3,
              max_run_frac=0.6, crop=None):
    """Trace one printed row as a continuous path. Returns (y per x in [x_start, x_end), baseline) with NaN at gaps.

    Per column the run nearest to the previous point is followed. A real trace never teleports: if the nearest run
    is more than `max_jump` px away (relaxed by `jump_relax` px per column spent in a gap), it is handwriting, a label
    or a page edge, and the column is left as a gap to be interpolated. Short runs give their centre; long runs
    (steep strokes) give an END: the first/last column of a stroke the end nearest the neighbouring point, the
    columns in between the end farthest from the local baseline, so R/S peaks keep their full height."""
    n = x_end - x_start
    runs = [None] * n
    prev = float(y_start)
    since = 0                                    # columns since the path was last followed
    src = crop if crop is not None else mask[y_lo:y_hi, x_start:x_end]
    full = max_run_frac * (y_hi - y_lo)
    ref = float(y_start)                         # slowly updated baseline estimate
    for i in range(n):
        rr = [r for r in _runs(src[:, i]) if r[1] - r[0] < full]       # a run spanning the window is a page-edge/crease line
        since += 1
        if since > 20 and abs(prev - ref) > 100:
            prev = ref                           # a spike always returns to baseline: do not wait for it far away
        if not rr:
            continue
        # follow the run nearest to the previous point, with a mild pull toward the baseline estimate: the real trace
        # returns to its baseline, whereas leftover grid-line remnants lying at a fixed offset do not
        def _dist(r, ref_y):
            return 0 if r[0] + y_lo <= ref_y <= r[1] + y_lo else min(abs(r[0] + y_lo - ref_y), abs(r[1] + y_lo - ref_y))
        best = min(rr, key=lambda r: _dist(r, prev) + 0.5 * _dist(r, ref))
        t, b = best[0] + y_lo, best[1] + y_lo
        dist = 0 if t <= prev <= b else min(abs(t - prev), abs(b - prev))
        if dist > max_jump + jump_relax * since:
            continue
        runs[i] = (t, b)
        since = 0
        prev = (t + b) / 2 if (b - t) < long_run else (t if abs(t - prev) < abs(b - prev) else b)
        if (b - t) < long_run:
            ref += 0.02 * ((t + b) / 2 - ref)    # follow slow baseline wander using short (non-stroke) runs only

    mid = np.array([np.nan if r is None else (r[0] + r[1]) / 2 for r in runs])
    y = mid.copy()
    # local baseline = running median of the centres of short runs
    short_mid = np.array([m if (r is not None and r[1] - r[0] < long_run) else np.nan for m, r in zip(mid, runs)])
    ser = np.where(np.isnan(short_mid), np.nan, short_mid)
    base = np.full(n, np.nan)
    w = 150
    for i in range(0, n, 25):
        seg = ser[max(0, i - w):i + w]
        seg = seg[~np.isnan(seg)]
        if len(seg):
            base[i:i + 25] = np.median(seg)
    base = np.where(np.isnan(base), np.nanmedian(ser) if np.any(~np.isnan(ser)) else y_start, base)

    i = 0
    while i < n:
        if runs[i] is None or runs[i][1] - runs[i][0] < long_run:
            i += 1
            continue
        j = i
        while j + 1 < n and runs[j + 1] is not None and runs[j + 1][1] - runs[j + 1][0] >= long_run:
            j += 1
        left = y[i - 1] if i > 0 and not np.isnan(y[i - 1]) else base[i]
        right = mid[j + 1] if j + 1 < n and not np.isnan(mid[j + 1]) else base[j]
        for k in range(i, j + 1):
            t, b = runs[k]
            if k == i:
                y[k] = t if abs(t - left) < abs(b - left) else b
            elif k == j:
                y[k] = t if abs(t - right) < abs(b - right) else b
            else:
                y[k] = t if abs(t - base[k]) > abs(b - base[k]) else b
        i = j + 1
    return y, base


def despike(y, limits=((5, 2.0), (3, 1.2)), pad=3):
    """Remove leftover vertical grid/page-edge remnants from a traced path. A real QRS cannot swing more than about
    2 mV within 10 ms (5 columns) or 1.2 mV within 6 ms (3 columns): a one-pixel-wide remnant jumps that much in a
    single column. Offending columns, plus `pad` either side, become gaps for fill_gaps to bridge.
    `limits` is ((window_columns, max_peak_to_peak_mV), ...). Returns (path, n_removed)."""
    y = np.asarray(y, float).copy()
    n = len(y)
    bad = np.zeros(n, bool)
    for win, max_mv in limits:
        max_pp_px = max_mv * PX_PER_MV
        for i in range(0, n - win + 1):
            seg = y[i:i + win]
            if np.isnan(seg).all():
                continue
            if np.nanmax(seg) - np.nanmin(seg) > max_pp_px:
                bad[max(i - pad, 0):i + win + pad] = True
    y[bad] = np.nan
    return y, int(bad.sum())


def fill_gaps(y, base=None, ramp=6, far=40, long_gap=12):
    """Fill NaN gaps (columns lost where the trace crossed a removed grid line). Returns (filled, n_filled, longest).

    A short gap, or one between two points near the baseline, is bridged linearly. A LONG gap that starts or ends
    far from the baseline (the trace was in the middle of a tall spike when the ink was lost) must not be bridged
    peak-to-peak with a straight line: the signal drops back to the baseline (over `ramp` columns), holds it, and
    rises to the other end, as an ECG spike does."""
    y = np.asarray(y, float)
    n = len(y)
    ok = ~np.isnan(y)
    if ok.sum() < 2:
        return y, 0, n
    x = np.arange(n)
    filled = np.interp(x, x[ok], y[ok])
    if base is not None:
        i = 0
        while i < n:
            if ok[i]:
                i += 1
                continue
            j = i
            while j < n and not ok[j]:
                j += 1
            if i > 0 and j < n and (j - i) > long_gap:
                a, b = y[i - 1], y[j]
                ba, bb = base[i - 1], base[min(j, n - 1)]
                if abs(a - ba) > far or abs(b - bb) > far:
                    seg = np.empty(j - i)
                    for k in range(j - i):
                        left = k / ramp if k < ramp else 1.0
                        right = (j - i - 1 - k) / ramp if (j - i - 1 - k) < ramp else 1.0
                        wl, wr = min(left, 1.0), min(right, 1.0)
                        base_k = base[i + k]
                        seg[k] = base_k + (a - base_k) * (1 - wl) * (1 if k < ramp else 0) \
                                 + (b - base_k) * (1 - wr) * (1 if (j - i - 1 - k) < ramp else 0)
                    filled[i:j] = seg
            i = j
    gaps, run = [], 0
    for v in ok:
        if not v:
            run += 1
        elif run:
            gaps.append(run); run = 0
    if run:
        gaps.append(run)
    return filled, int((~ok).sum()), (max(gaps) if gaps else 0)

