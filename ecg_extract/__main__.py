"""
python -m ecg_extract <report.pdf> <out_dir> [options]
Author: Kostas Plomaritis (kostas-g33579) <kplomari@gmail.com>

Extracts the ECG signals of one report PDF into <out_dir>/<report name>/ with the same signal format for both kinds of
report (<name>_signals.csv with columns lead,time_s,amplitude_mV).

  --mode auto|vector|raster   auto (default): vector if the PDF draws its ECG as vector paths, raster if it is one
                              scanned image, otherwise stop with an explanation.
  --vector / --raster         shorthand for --mode vector / --mode raster.
  --layout auto|<name>        vector only. auto (default) picks the report layout when exactly one known layout fits
                              and stops otherwise; or name it (umfcd, imsp, auth_sample1/2/3, auth_4_pages,
                              auth_2_pages).
  --rotate auto|none|cw|ccw|180   raster only: how the scan is turned (default auto).
  --expect-hr N               raster only: printed heart rate, used for a sanity comparison in the quality file.
  --no-png                    vector only: skip the overlay/plot images.
"""
import argparse
import os
import subprocess
import sys

from . import REPO_ROOT                      # noqa: F401  (also puts scripts/ on sys.path)
from .detect import detect_mode
from . import vector_runner


def run_raster(pdf, out_root, rotate, expect_hr):
    name = os.path.splitext(os.path.basename(pdf))[0]
    out_dir = os.path.join(out_root, name)
    os.makedirs(out_dir, exist_ok=True)
    print(f"raster engine: {pdf}")
    cmd1 = [sys.executable, "-m", "raster_ecg.run_phase1", pdf, out_dir, "--rotate", rotate]
    cmd2 = [sys.executable, "-m", "raster_ecg.run_phase2", os.path.join(out_dir, f"{name}_rectified.png"), out_dir]
    if expect_hr is not None:
        cmd2 += ["--expect-hr", str(expect_hr)]
    for cmd in (cmd1, cmd2):
        r = subprocess.run(cmd, cwd=REPO_ROOT)
        if r.returncode != 0:
            raise SystemExit(f"raster engine stopped (exit code {r.returncode}); see the message above. "
                             "It refuses rather than guesses when the page does not match a known layout.")
    return {"mode": "raster", "out_dir": out_dir, "csv": [os.path.join(out_dir, f"{name}_signals.csv")],
            "qc": os.path.join(out_dir, f"{name}_qc.json")}


def build_parser():
    ap = argparse.ArgumentParser(prog="python -m ecg_extract", description=__doc__.split("\n\n")[1].strip())
    ap.add_argument("pdf")
    ap.add_argument("out_dir")
    which = ap.add_mutually_exclusive_group()
    which.add_argument("--mode", default="auto", choices=["auto", "vector", "raster"])
    which.add_argument("--vector", action="store_true", help="shorthand for --mode vector (PDF drawn as vector paths)")
    which.add_argument("--raster", action="store_true", help="shorthand for --mode raster (scanned image)")
    ap.add_argument("--layout", default="auto")
    ap.add_argument("--rotate", default="auto", choices=["auto", "none", "cw", "ccw", "180"])
    ap.add_argument("--expect-hr", type=float, default=None)
    ap.add_argument("--no-png", action="store_true")
    return ap


def resolve_mode(args):
    """--vector / --raster are shorthands for --mode vector / raster; with neither the mode is detected."""
    return "vector" if args.vector else "raster" if args.raster else args.mode


def main(argv=None):
    a = build_parser().parse_args(argv)

    pdf = os.path.abspath(a.pdf)
    if not os.path.isfile(pdf):
        raise SystemExit(f"file not found: {pdf}")
    out_root = os.path.abspath(a.out_dir)
    os.makedirs(out_root, exist_ok=True)

    mode = resolve_mode(a)
    if mode == "raster":                         # an explicit choice is respected, but a likely mistake is pointed out
        try:
            if detect_mode(pdf)[0] == "vector":
                print("note: this PDF draws its ECG as vector paths; --vector reads it exactly (no image processing).")
        except ValueError:
            pass
    if mode == "auto":
        try:
            mode, facts = detect_mode(pdf)
        except ValueError as e:
            raise SystemExit(str(e))
        print(f"detected a {mode} report ({facts['pages']} page(s), {facts['images_on_page0']} image(s) and "
              f"{facts['drawings_on_page0']} drawings on page 1)")
    if mode == "raster" and a.layout != "auto":
        print("note: --layout applies to vector reports only; ignored")
    if mode == "vector" and (a.rotate != "auto" or a.expect_hr is not None):
        print("note: --rotate/--expect-hr apply to raster reports only; ignored")

    try:
        result = vector_runner.run(pdf, out_root, a.layout, make_png=not a.no_png) if mode == "vector" else \
            run_raster(pdf, out_root, a.rotate, a.expect_hr)
    except ValueError as e:
        raise SystemExit(str(e))
    print("\ndone:", {k: v for k, v in result.items() if k != "mode"} | {"mode": result["mode"]})


if __name__ == "__main__":
    main()
