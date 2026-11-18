"""Synthetic ground-truth test for raster_ecg.geometry (run: python -m raster_ecg.tests.test_geometry).

Builds a page with a known grid (5 mm cell = 59 px, 1 mm dots), a fake ECG trace and text blobs as distractors,
then applies a known rotation + perspective and checks that the pipeline recovers scale and lattice.
"""
import numpy as np
import cv2

from raster_ecg import geometry as g

CELL = 59.0          # 5 mm in px  (=> 11.8 px/mm, ~300 dpi)


def make_page(h=2400, w=3400, seed=0):
    rng = np.random.default_rng(seed)
    img = np.full((h, w), 235, np.uint8)
    for x in np.arange(0, w, CELL):
        cv2.line(img, (int(round(x)), 0), (int(round(x)), h), 90, 3)
    for y in np.arange(0, h, CELL):
        cv2.line(img, (0, int(round(y))), (w, int(round(y))), 90, 3)
    for x in np.arange(0, w, CELL / 5):
        for y in np.arange(0, h, CELL / 5):
            cv2.circle(img, (int(round(x)), int(round(y))), 2, 60, -1)     # real scans: clearly visible dots
    # fake ECG rows: baseline wander + spikes, and text blobs
    for base in (700, 1200, 1700, 2150):
        xs = np.arange(100, w - 100)
        ys = base + 6 * np.sin(xs / 40.0) + rng.normal(0, 1.0, len(xs))
        ys[::230] -= 90
        cv2.polylines(img, [np.c_[xs, ys].astype(np.int32)], False, 30, 3)
    for i in range(12):
        cv2.putText(img, "Vent. Rate 57 bpm", (200 + 250 * i, 150 + 25 * (i % 4)), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 20, 2)
    img = cv2.GaussianBlur(img, (0, 0), 1.0)
    noise = rng.normal(0, 6, img.shape)
    return np.clip(img + noise, 0, 255).astype(np.uint8)


def distort(img, rot_deg=2.7, keystone=0.012):
    h, w = img.shape
    R = cv2.getRotationMatrix2D((w / 2, h / 2), rot_deg, 1.0)
    img = cv2.warpAffine(img, R, (w, h), borderValue=235)
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = np.float32([[w * keystone, h * keystone], [w, 0], [w, h], [0, h * (1 - keystone)]])
    M = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(img, M, (w, h), borderValue=235)


def main():
    page = distort(make_page())
    bgr = cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)

    mask = g.dark_mask(bgr)
    av, ah = g.estimate_skew(mask)
    print(f"estimated skew vertical {av:+.2f}, horizontal {ah:+.2f} (rotation applied 2.7 deg, plus keystone)")
    assert abs((av + ah) / 2 + 2.7) < 0.8, "skew estimate off (it returns the CORRECTING angle, so ~ -2.7)"

    deskewed = g.deskew(bgr, (av + ah) / 2)      # same order as the real pipeline: skew first, then period
    cell, _ = g.estimate_cell_px(g.dark_mask(deskewed))
    print(f"estimated cell {cell:.2f}px (true {CELL}) -> dpi {cell / 5 * 25.4:.1f}")
    assert abs(cell - CELL) / CELL < 0.03, "grid period estimate off by more than 3 %"

    res = g.rectify(deskewed)
    m = res.metrics
    print({k: m[k] for k in ("dpi_estimate", "lattice_rms_mm_vertical", "lattice_rms_mm_horizontal",
                             "minor_grid_acf_1mm", "major_grid_acf_5mm")})
    assert abs(m["dpi_estimate"] - CELL / 5 * 25.4) < 8, "dpi estimate off"
    assert m["lattice_rms_mm_vertical"] < 0.35 and m["lattice_rms_mm_horizontal"] < 0.35, "lattice residual too large"
    # Noise gives ~0 or negative here; the synthetic page gives ~0.17, real scans 0.38-0.44.
    assert m["minor_grid_acf_1mm"] > 0.1, "1 mm sub-grid not detected"
    print("OK")


if __name__ == "__main__":
    main()
