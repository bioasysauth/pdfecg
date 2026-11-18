"""
run_phase2.py - extract per-lead signals from a rectified page (output of run_phase1).

    python -m raster_ecg.run_phase2 <name>_rectified.png <out_dir> [--layout 3x4+rhythm] [--expect-hr 57]

Writes into <out_dir> (outside git): <name>_signals.csv (lead,time_s,amplitude_mV), <name>_qc.json and
<name>_trace_overlay.png (extracted path drawn on the page, 1/3 scale) for visual QA.
"""
import argparse
import csv
import json
import os

import cv2
import numpy as np
import scipy.signal

from . import trace as T
from .layouts import LAYOUTS


def heart_rate(mv, expect=None):
    """Median-RR heart rate from one lead, detecting QRS complexes by SLOPE energy (QRS is by far the steepest part
    of an ECG; T waves and noise are slow), so polarity and T-wave height do not matter."""
    win = max(int(0.04 * T.PX_PER_S), 3)
    slope = np.abs(np.gradient(scipy.signal.medfilt(mv, 5)))
    energy = np.convolve(slope, np.ones(win) / win, mode="same")
    pk, _ = scipy.signal.find_peaks(energy, height=0.4 * np.percentile(energy, 99.5),
                                    distance=int(0.3 * T.PX_PER_S))
    rr = np.diff(pk) / T.PX_PER_S
    if len(rr) < 2:
        return None, pk
    return {"bpm_median": round(60 / float(np.median(rr)), 1), "bpm_mean": round(60 / float(rr.mean()), 1),
            "n_beats": int(len(pk)), "rr_s": [round(float(r), 3) for r in rr], "method": "slope energy"}, pk


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rectified")
    ap.add_argument("out_dir")
    ap.add_argument("--layout", default="3x4+rhythm", choices=sorted(LAYOUTS))
    ap.add_argument("--expect-hr", type=float, default=None, help="printed heart rate, for the QC comparison")
    a = ap.parse_args()
    lay = LAYOUTS[a.layout]
    name = os.path.basename(a.rectified).replace("_rectified.png", "")
    os.makedirs(a.out_dir, exist_ok=True)

    rect = cv2.imread(a.rectified)
    H, W = rect.shape[:2]
    mask, light = T.trace_mask(rect)

    pulses = T.find_pulses([light, mask], lay.n_rows)
    if len(pulses) != lay.n_rows:
        raise SystemExit(f"layout {lay.name!r} needs {lay.n_rows} evenly spaced calibration pulses at the left edge "
                         f"(at most 2 may be missing), found a consistent set of 0. Not guessing; check the page "
                         f"orientation / add a layout.")
    pitch = lay.col_seconds * T.PX_PER_S
    pulse_x0 = int(np.median([p.x0 for p in pulses]))
    block_rows = [p for p in pulses[:len(lay.rows)]]
    seen_rows = [p.base for p in block_rows if not p.inferred] or [p.base for p in block_rows]
    # the first column starts at the right edge of the calibration pulse, so the first separator is one column
    # width further right; this anchors the search when separators are hidden behind bold grid lines
    pulse_right = int(np.median([T.pulse_right_edge(light, p) for p in block_rows if not p.inferred] or [pulse_x0 + 50]))
    seps, seps_inferred, _ = T.find_separators(T.ink_map(rect), seen_rows, pitch, lay.n_columns - 1,
                                               x_min=pulse_x0 + 0.6 * pitch, x_first=pulse_right + pitch,
                                               max_inferred=lay.n_columns - 2)
    if len(seps) != lay.n_columns - 1:
        raise SystemExit(f"no evenly spaced set of {lay.n_columns - 1} dashed column separators near "
                         f"{pitch:.0f}px spacing found. Not guessing; check the page / add a layout.")
    sp = float(np.median(np.diff(seps)))
    col_x = [seps[0] - sp + k * sp for k in range(lay.n_columns + 1)]       # column boundaries (px)
    if not (pulse_x0 - 40 <= col_x[0] <= pulse_x0 + 450):
        raise SystemExit(f"first column would start at x={col_x[0]:.0f}, not just after the calibration pulses "
                         f"(x~{pulse_x0}). Not guessing; check the page / add a layout.")

    bad = T.verify_inferred_rows(mask, pulses, int(col_x[0]) + 60, int(col_x[0]) + 2500)
    if bad:
        raise SystemExit(f"row(s) {bad} had no visible calibration pulse and no baseline ink where the row pitch "
                         f"predicts one. Not guessing.")
    qc = {"layout": lay.name, "pulses": [], "separators_px": seps, "separators_inferred": seps_inferred,
          "column_pitch_px": round(sp, 1),
          "column_x_px": [round(float(v), 1) for v in col_x], "trim_px": 8, "rows": []}
    rows_y = [p.base for p in pulses]
    row_names = list(lay.rows) + [lay.rhythm]
    samples, paths = [], []
    TRIM = 8
    for r, p in enumerate(pulses):
        qc["pulses"].append({"row": r, "height_px": p.height_px, "inferred": p.inferred,
                             "ratio_to_10mm": None if p.inferred else round(p.height_px / T.PX_PER_MV, 3)})
        nxt = rows_y[r + 1] if r + 1 < len(rows_y) else rows_y[r] + 780
        prv = rows_y[r - 1] if r > 0 else rows_y[r] - 780
        y_lo, y_hi = int(rows_y[r] - 0.5 * (rows_y[r] - prv) + 5), int(rows_y[r] + 0.5 * (nxt - rows_y[r]) - 5)
        # rows start at the first column, just after the pulse's right stroke (starting inside it would trace the pulse)
        x_start = max(int(col_x[0]) + 4, pulse_right + 8)
        is_rhythm = r >= len(lay.rows)
        x_end = min(int(col_x[-1]), W - 1)       # the block ends where the last column ends (no tail past the trace)
        crop = T.row_crop(mask, y_lo, y_hi, x_start, x_end, p.base)
        if not is_rhythm:                        # the dashed separators must not feed the path (the rhythm row has none)
            for s in seps:
                crop[:, max(s - 6 - x_start, 0):max(s + 7 - x_start, 0)] = False
        # lead labels sit just right of each column start and can hijack the path where the baseline is hidden
        T.remove_label_blobs(crop, light, y_lo, x_start, p.base, ([col_x[0]] + list(seps)) if not is_rhythm else [col_x[0]])
        y, base = T.trace_row(mask, y_lo, y_hi, x_start, x_end, p.base, crop=crop)
        y, n_despiked = T.despike(y)
        yf, n_nan, longest = T.fill_gaps(y, base)
        paths.append((x_start, yf))
        qc["rows"].append({"row": r, "x_start": x_start, "x_end": x_end, "y_window": [y_lo, y_hi],
                           "baseline_y": int(p.base), "despiked_columns": n_despiked,
                           "gap_columns": n_nan, "longest_gap_px": longest, "n_columns": int(x_end - x_start),
                           "rebuilt_fraction": round(n_nan / max(x_end - x_start, 1), 3),
                           "low_confidence": bool(n_nan / max(x_end - x_start, 1) > 0.25)})
        mv_row = (p.base - yf) / T.PX_PER_MV
        if is_rhythm:
            segs = [(lay.rhythm[0], 0, len(yf))]
        else:
            segs = [(row_names[r][c], int(col_x[c] - x_start) + (TRIM if c else 0),
                     int(col_x[c + 1] - x_start) - TRIM) for c in range(lay.n_columns)]
        for lead, lo, hi in segs:
            lo, hi = max(lo, 0), min(hi, len(yf))
            for i in range(lo, hi):
                samples.append((lead, round((i - lo) / T.PX_PER_S, 5), round(float(mv_row[i]), 5)))
            if lead == "rhythm":
                hr, pk = heart_rate(mv_row[lo:hi], a.expect_hr)
                qc["rhythm_hr"] = hr
                if hr:
                    med = float(np.median(hr["rr_s"]))
                    # an interval of ~2x the median means a QRS in between was not recovered (e.g. its stroke lay
                    # exactly on a grid line and was erased with it); short ones can be real premature beats
                    hr["suspected_missed_beats"] = [round(float(pk[i] / T.PX_PER_S), 2) for i, r in enumerate(hr["rr_s"])
                                                    if r > 1.7 * med]
                    if a.expect_hr:
                        hr["printed_bpm"] = a.expect_hr
                        hr["median_vs_printed_bpm"] = round(hr["bpm_median"] - a.expect_hr, 1)

    with open(os.path.join(a.out_dir, f"{name}_signals.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["lead", "time_s", "amplitude_mV"])
        w.writerows(samples)
    with open(os.path.join(a.out_dir, f"{name}_qc.json"), "w") as f:
        json.dump(qc, f, indent=2)

    ov = cv2.resize(rect, (W // 3, H // 3), interpolation=cv2.INTER_AREA)
    for x_start, yf in paths:
        pts = np.c_[(x_start + np.arange(len(yf))) / 3, yf / 3].astype(np.int32)
        cv2.polylines(ov, [pts], False, (0, 0, 255), 1)
    cv2.imwrite(os.path.join(a.out_dir, f"{name}_trace_overlay.png"), ov)
    print(json.dumps({k: v for k, v in qc.items() if k != "rows"}, indent=2))
    for r in qc["rows"]:
        print(r)
    print(f"wrote {len(samples)} samples")


if __name__ == "__main__":
    main()
