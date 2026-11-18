"""
run_phase1.py - rectify a scanned ECG PDF onto a calibrated grid and write diagnostics.

    python -m raster_ecg.run_phase1 <scan.pdf> <out_dir> [--rotate auto|none|cw|ccw|180]

Writes into <out_dir> (keep it outside git - scans are patient data):
    <name>_rectified.png   page resampled so 1 mm = 20 px in both directions
    <name>_geometry.json   orientation used, skew, grid period/dpi, homography, residuals
"""
import argparse
import json
import os

import cv2

from . import geometry as g


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("out_dir")
    ap.add_argument("--rotate", default="auto", choices=["auto", "none", "cw", "ccw", "180"])
    a = ap.parse_args()

    name = os.path.splitext(os.path.basename(a.pdf))[0]
    os.makedirs(a.out_dir, exist_ok=True)

    img = g.load_scan_image(a.pdf)
    img, used = g.orient(img, a.rotate)
    mask = g.dark_mask(img)
    av, ah = g.estimate_skew(mask)
    angle = (av + ah) / 2
    img = g.deskew(img, angle)
    res = g.rectify(img)

    info = {
        "source": os.path.basename(a.pdf),
        "rotate_used": used,
        "skew_deg": {"vertical_lines": round(av, 2), "horizontal_lines": round(ah, 2), "applied": round(angle, 2)},
        "homography": res.homography.round(8).tolist(),
        **res.metrics,
    }
    cv2.imwrite(os.path.join(a.out_dir, f"{name}_rectified.png"), res.image)
    with open(os.path.join(a.out_dir, f"{name}_geometry.json"), "w") as f:
        json.dump(info, f, indent=2)
    print(json.dumps({k: v for k, v in info.items() if k != "homography"}, indent=2))


if __name__ == "__main__":
    main()
