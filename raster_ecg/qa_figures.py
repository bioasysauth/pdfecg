"""
qa_figures.py - visual QA of a phase-2 extraction: the scan with the extracted signal drawn on it, next to the signal
on its own axis, one pair of panels per printed row.

    python -m raster_ecg.qa_figures <name>_rectified.png <name>_signals.csv <name>_qc.json <out.png>

Only the ECG rows are shown (not the page header), so the figure carries no printed patient identifiers.
The signal drawn is read back from the CSV (not from the tracer's internal path), so what you see is what was exported.
"""
import argparse
import csv
import json
from collections import defaultdict

import cv2
import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from .layouts import LAYOUTS
from .trace import PX_PER_MV, PX_PER_S


def lead_positions(qc, layout):
    """For each (row, lead): absolute x pixel of the lead's first sample (mirrors how run_phase2 cut the rows)."""
    col_x, trim = qc["column_x_px"], qc["trim_px"]
    pos = {}
    for r, row in enumerate(qc["rows"]):
        x0 = row["x_start"]
        if r >= len(layout.rows):
            pos[(r, layout.rhythm[0])] = x0
            continue
        for c, lead in enumerate(layout.rows[r]):
            lo = max(int(col_x[c] - x0) + (trim if c else 0), 0)
            pos[(r, lead)] = x0 + lo
    return pos


def make_figure(rect_path, csv_path, qc_path, out_path, half_height_px=330):
    rect = cv2.cvtColor(cv2.imread(rect_path), cv2.COLOR_BGR2RGB)
    qc = json.load(open(qc_path))
    layout = LAYOUTS[qc["layout"]]
    samples = defaultdict(list)
    with open(csv_path) as f:
        for lead, t, mv in list(csv.reader(f))[1:]:
            samples[lead].append((float(t), float(mv)))
    pos = lead_positions(qc, layout)
    seps = qc["separators_px"]

    n = len(qc["rows"])
    fig, axes = plt.subplots(2 * n, 1, figsize=(22, 6.2 * n), gridspec_kw={"height_ratios": [3.2, 1.6] * n})
    for r, row in enumerate(qc["rows"]):
        base, x0, x1 = row["baseline_y"], row["x_start"], row["x_end"]
        names = layout.rows[r] if r < len(layout.rows) else layout.rhythm
        ax_img, ax_sig = axes[2 * r], axes[2 * r + 1]
        top, bot = max(base - half_height_px, 0), min(base + half_height_px, rect.shape[0])
        ax_img.imshow(rect[top:bot, x0:x1], extent=(x0, x1, bot, top), aspect="auto", interpolation="antialiased")
        ax_img.set_ylim(bot, top)
        for lead in names:
            if (r, lead) not in pos:
                continue
            t, mv = np.array(samples[lead]).T
            xs = pos[(r, lead)] + t * PX_PER_S
            ax_img.plot(xs, base - mv * PX_PER_MV, color="red", lw=0.9)
            ax_sig.plot((xs - x0) / PX_PER_S, mv, lw=0.9, color="tab:blue")
            ax_sig.text((xs[0] - x0) / PX_PER_S + 0.03, ax_sig.get_ylim()[1], lead, fontsize=10, va="top", weight="bold")
        for s in seps if r < len(layout.rows) else []:
            ax_img.axvline(s, color="green", lw=0.6, ls=":")
            ax_sig.axvline((s - x0) / PX_PER_S, color="green", lw=0.6, ls=":")
        ax_img.set_xticks([]); ax_img.set_yticks([])
        ax_img.set_title(f"row {r + 1}: " + ", ".join(names) + ("  (calibration pulse inferred)"
                         if qc["pulses"][r]["inferred"] else ""), loc="left", fontsize=11)
        ax_sig.set_xlim(0, (x1 - x0) / PX_PER_S)
        ax_sig.set_ylim(-1.6, 1.6)
        ax_sig.set_ylabel("mV")
        ax_sig.grid(alpha=0.3)
        ax_sig.set_xlabel("seconds from row start" if r == n - 1 else "")
    fig.tight_layout()
    fig.savefig(out_path, dpi=70)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    for a in ("rectified", "csv", "qc", "out"):
        ap.add_argument(a)
    a = ap.parse_args()
    make_figure(a.rectified, a.csv, a.qc, a.out)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
