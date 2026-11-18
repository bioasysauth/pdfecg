"""ecg_extract: one entry point for both ECG extraction pipelines.

    python -m ecg_extract <report.pdf> <out_dir> [--mode auto|vector|raster] [--layout auto|<name>]

* vector: the report was drawn as vector paths (ECG trace = PDF drawing objects). Handled by the engine in scripts/
  (vector_ecg_unified.py, ecg_metadata.py), which is left untouched.
* raster: the report is a scanned image. Handled by the raster_ecg package.

Both write the same signal format: <name>_signals.csv with columns lead,time_s,amplitude_mV.
"""
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCRIPTS = os.path.join(REPO_ROOT, "scripts")
if _SCRIPTS not in sys.path:               # scripts/ is a folder of flat modules, not a package
    sys.path.insert(0, _SCRIPTS)
