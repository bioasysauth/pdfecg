# PDF to ECG

Turns ECG report PDFs into calibrated signal files. One command per PDF; the result is a plain CSV
(`lead,time_s,amplitude_mV`) and, for vector PDFs, a JSON file with the text printed on the report.

It handles the two kinds of ECG report PDF:

| Kind of PDF | How the signal is obtained | Accuracy |
|---|---|---|
| **Vector report**: the trace is drawn as vector paths inside the PDF | the PDF's own drawing objects are read directly, with no image processing | exact (limited only by what the PDF stores) |
| **Scanned report**: the PDF is a picture of a paper ECG | the printed grid is used as a ruler to straighten and calibrate the page, then the trace is followed | approximate; every file ships with a quality report |

Both kinds produce the same signal file layout. The program
decides which engine to use by itself and **refuses rather than guesses** when a report does not match a layout it knows.

---

## Quick start

The program ships as a container image for Linux (x86-64) and is meant for Ubuntu LTS servers and workstations. The image
is Debian-based; that makes no difference to the host, which only needs a container runtime.

On Ubuntu, install **Docker Engine** from Ubuntu (`sudo apt install docker.io`) or from Docker's own apt repository, and
either add yourself to the `docker` group (`sudo usermod -aG docker $USER`, then log in again) or put `sudo` in front of
the commands below. Avoid the *snap* version of Docker: it is confined and may not be able to read the folders you mount
outside your home directory. Podman works too (`podman` in place of `docker`). On an ARM machine the image must be rebuilt
there.

### 1. Get the image

Build it from this repository (the build also runs the self-tests and fails if they do not pass):

```
docker build -t pdf-to-ecg .
```

or pull it from the project registry (replace the placeholders):

```
docker login <registry>
docker pull <registry>/<group>/<project>/pdf-to-ecg:<tag>
docker tag  <registry>/<group>/<project>/pdf-to-ecg:<tag> pdf-to-ecg
```

### 2. Run it on a PDF

The container needs no network and never copies your data into the image. Mount the folder that holds the PDF
(read-only) and a folder for the results:

```
mkdir -p results
docker run --rm --network none --user "$(id -u):$(id -g)" \
    -v "$PWD/pdfs:/in:ro" -v "$PWD/results:/out" \
    pdf-to-ecg /in/report.pdf /out
```

Results go to `results/<report name>/`; nothing is ever deleted or overwritten outside that folder. `--user` makes the
files belong to you. Everything after the image name is the command line described under [Options](#options), for
example `... pdf-to-ecg /in/scan.pdf /out --raster --expect-hr 60`.

A shell function that wraps the long command, a loop over many PDFs, running on a server without
internet access (`docker save` / `docker load`) and a table of error messages are in
[`INSTRUCTIONS.md`](INSTRUCTIONS.md).

### Without Docker

Python 3.12 or newer is required: Ubuntu 24.04 LTS has it (install `python3-venv` first: `sudo apt install python3-venv`);
Ubuntu 22.04 LTS ships Python 3.10, which is too old, so use the container there. From the repository root:

```
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m ecg_extract report.pdf results
```
---

## What you get

| File | Vector report | Scanned report | Content |
|---|:-:|:-:|---|
| `<name>_signals.csv` | yes | yes | the signals |
| `<name>_metadata.json` | yes | not yet | calibration used and declared, plus the fields printed on the report |
| `<name>_overlay.png`, `<name>_signals_plot.png` | yes | | the extraction drawn over the page; the signals as plots |
| `<name>_qc.json` | | yes | quality control: **read it before trusting a scan result** |
| `<name>_rectified.png`, `<name>_trace_overlay.png`, `<name>_geometry.json` | | yes | the straightened page, the traced path on it, and the measured geometry |

Multi-page AUTH reports write `limb/` and `precordial/` subfolders, each with its own CSV.

### The signal CSV

```
lead,time_s,amplitude_mV
I,0.000,0.012
I,0.002,0.015
...
```

- One row per sample, all leads stacked in one long table. Amplitude is in millivolts.
- Lead names: `I, II, III, aVR, aVL, aVF, V1 ... V6`, plus rhythm strips (`rhythm`, or `rhythm_1 ... rhythm_3`).
- **`time_s` restarts at 0 for every lead.** In multi-column layouts the columns are *different moments* of the
  recording, and a rhythm strip spans the whole recording. Do not treat 12 leads as simultaneous unless the layout says so.
- Vector reports have the sampling the PDF stores (irregular for some vendors, 500 Hz for others). Scans are written at
  500 samples per second per lead.

---

## Options

```
python -m ecg_extract <report.pdf> <out_dir> [--vector | --raster | --mode auto|vector|raster]
                      [--layout auto|<name>] [--rotate auto|none|cw|ccw|180] [--expect-hr N] [--no-png]
```

| Option | Meaning |
|---|---|
| *(none)* | detect the kind of report; for vector reports also detect the layout |
| `--vector` / `--raster` | choose the engine yourself (shorthand for `--mode vector` / `--mode raster`) |
| `--layout <name>` | vector only: name the layout (`umfcd`, `imsp`, `auth_sample1`, `auth_sample2`, `auth_sample3`, `auth_4_pages`, `auth_2_pages`, `mac600`) |
| `--rotate ...` | scans only: how the scan is turned. `auto` turns a portrait page a quarter turn clockwise |
| `--expect-hr N` | scans only: the heart rate printed on the report, used as a sanity check in `_qc.json` |
| `--no-png` | vector only: skip the overlay and plot images |

**How the engine is chosen.** If the first page has several long black drawn polylines it is a vector report. Otherwise,
if it holds exactly one embedded image it is a scan. Otherwise the run stops and explains why. (The vector test comes
first on purpose: some vector reports also embed one image.)

---

## Supported report layouts

**Vector** (chosen automatically when exactly one layout fits the page's drawn shapes):

| `--layout` | Report |
|---|---|
| `umfcd` | 12 leads in two column groups plus one rhythm strip |
| `imsp` | 12 leads in four groups of three plus three rhythm strips |
| `auth_sample1` | 3 rows x 4 columns of 2.5 s, no rhythm strip |
| `auth_sample2` | 3 rows x 4 columns of 2.5 s plus one rhythm strip |
| `auth_sample3` | 12 full-width rows, one per lead |
| `mac600` | GE MAC600/12SL, 3 rows x 4 columns of 2.5 s + 1 rhythm strip, drawn as one merged polyline per row (split automatically) |
| `auth_4_pages` | 4-page report, 2 x 10 s at 50 mm/s |
| `auth_2_pages` | 2-page report, 2 x 10 s at 25 mm/s |

**Scanned**: one layout, 3 rows x 4 columns (I/aVR/V1/V4, II/aVL/V2/V5, III/aVF/V3/V6) with a full-width lead II rhythm
strip and a calibration pulse at the left of every row.

A report in any other layout is refused, never mislabelled. See [Adding a layout](#adding-a-layout).

---

## How it works

### Vector engine (`scripts/`)

1. Reads the page's drawing objects and keeps the long black polylines (the ECG leads). Most vendors draw one
   polyline per lead; a few (`mac600`) draw one per printed ROW instead, with the lead boundaries marked only by
   separate tick-mark drawings - those are split into per-lead traces automatically before the next step, and only
   for a layout that explicitly declares it, so this can never change behaviour for another vendor's report.
2. Undoes the page rotation, groups the polylines into the layout's column groups and names them as leads. The group
   shapes are checked strictly against the layout; a mismatch stops the run with a clear message.
3. Converts page coordinates to time and millivolts using the calibration printed on the report (mm/s and mm/mV are
   read from the PDF text; a default is used and noted when the text has none).
4. Writes the CSV, the overlay image, and a metadata JSON built from the report's text layer with a per-vendor parser.

### Scan engine (`raster_ecg/`)

The printed grid is the measuring instrument.

1. **Geometry.** Take the embedded image out of the PDF losslessly, orient it, estimate skew, find the 5 mm grid period
   by autocorrelation, locate the bold grid lines with a comb fit, and resample the page onto a perfect lattice
   (1 mm = 20 px) with a homography plus a polynomial residual.
2. **Grid removal on a mask.** Bold lines are removed only where no trace lies beside them, so a trace that follows a
   grid line stays connected.
3. **Rows and columns.** Rows come from the rectangular calibration pulses; lead boundaries come from the dashed
   separators below the baselines. Missing pulses or separators hidden behind a grid line are inferred from the regular
   spacing and flagged.
4. **Tracing.** Each printed row is traced as one continuous path around its own baseline, which drops handwriting,
   header text and neighbouring rows; non-physiological spikes are removed and short gaps bridged.
5. **Calibration.** Zero is the row's pulse baseline; 25 mm/s and 10 mm/mV are assumed (the pulse height is measured and
   cross-checked).

The run stops, writing no signals, when the pulses, separators or layout do not check out. Details, assumptions and known
weaknesses are in [`raster_ecg/README.md`](raster_ecg/README.md).

---

## Repository layout

| Path | Role |
|---|---|
| `ecg_extract/__main__.py` | the command line: parses options, picks the engine, runs it |
| `ecg_extract/detect.py` | decides vector or scan from the PDF's first page |
| `ecg_extract/vector_runner.py` | runs the vector engine on one PDF, choosing the layout automatically when only one fits |
| `ecg_extract/tests/test_detect.py` | tests of the decisions on synthetic PDFs |
| `scripts/vector_ecg_unified.py` | vector engine: the layout table (`LAYOUTS`), trace detection, lead naming, calibration, CSV and overlay output |
| `scripts/ecg_metadata.py` | per-vendor metadata parsers (`parse_imsp`, `parse_umfcd`, `parse_auth`) and detection of the calibration printed on the report |
| `scripts/vector_helpers.py` | calibration lookup, metadata writing, per-lead summary and signal plots used by the runner |
| `raster_ecg/geometry.py` | scan engine, phase 1: orient, deskew, estimate the grid, rectify |
| `raster_ecg/trace.py` | scan engine, phase 2: grid removal, calibration pulses, separators, row tracing, despiking, gap filling |
| `raster_ecg/layouts.py` | registry of known scan layouts |
| `raster_ecg/run_phase1.py`, `run_phase2.py` | the two scan steps as commands (normally called for you by `ecg_extract`) |
| `raster_ecg/qa_figures.py` | side-by-side figure of the scan and the exported signal, for checking by eye |
| `raster_ecg/tests/` | synthetic ground-truth tests (no real scans needed) |
| `requirements.txt` | the pinned libraries |
| `Dockerfile`, `.dockerignore` | the container image and what is kept out of it |
| `INSTRUCTIONS.md` | the complete user manual: every option, output field, error message and limit |

---

## Quality and limits

- **Vector reports** are reliable on the layouts above; their signals were compared sample by sample against an earlier
  validated extractor.
- **Scans are approximate.** A QRS stroke or a baseline lying exactly on a bold grid line can be erased with the line, and
  the trace there is lost; such stretches are *wrong, not merely noisy*. `_qc.json` reports the share of each row that
  had to be filled in (`rebuilt_fraction`) and marks rows above 25 percent as `low_confidence`. Treat those rows as
  unreliable. A rhythm-strip heart-rate estimate and a missed-beat warning are included for a sanity check.
- **Scan scales are assumed** (25 mm/s, 10 mm/mV), and one orientation of the scan is a parameter (`auto` cannot tell
  right-way-up from upside-down).
- Handwriting and printed header text on scans are ignored, not read, and no metadata JSON is produced for scans yet.
- Only the layouts above are supported; others must be added.

## Tests

```
python -m raster_ecg.tests.test_geometry     # synthetic page with a known grid, rotation and perspective
python -m raster_ecg.tests.test_trace        # synthetic row: peak heights, handwriting rejection, separators, despiking
python -m ecg_extract.tests.test_detect      # engine and layout decisions on synthetic PDFs
```

They use synthetic data only and run during `docker build`, so an image that fails them is not produced.
They can be run again in a built image, for example:
`docker run --rm --entrypoint python pdf-to-ecg -m raster_ecg.tests.test_trace`.

As a regression check, the container was run on 12 vector reports and 3 scans and its signal files were compared
with the validated outputs: all 17 were byte-identical.

## Adding a layout

- **Vector:** add an entry to `LAYOUTS` in `scripts/vector_ecg_unified.py` and, for the automatic choice, to
  `SINGLE_PAGE_LAYOUTS` (or `MULTIPAGE_FORMATS`) in `ecg_extract/vector_runner.py`; add a parser in
  `scripts/ecg_metadata.py` if the vendor's text layout is new.
- **Scan:** add a `Layout(...)` entry in `raster_ecg/layouts.py`. A layout of the same general kind may need nothing more;
  a different structure also needs changes in `raster_ecg/run_phase2.py` and `trace.py`.

## Privacy

ECG reports and everything derived from them are patient data. Report text and the metadata JSON can contain patient
identifiers, and scan outputs show the printed header. This repository contains **no** reports, scans or results, and
`.gitignore` and `.dockerignore` keep them out of version control and out of the image. The container runs as an unprivileged
user and needs no network (`--network none` is recommended). Follow your institution's rules for storing and sharing
data and results; which metadata fields may be shared onward is not decided here.

## Licence and third-party software

Licensed under the **GNU Affero General Public License v3.0** (see [`LICENSE`](LICENSE)) - the copyleft route required
because the program uses **PyMuPDF**, which is itself dual-licensed under AGPL-3.0 or a commercial licence from Artifex;
this project does not hold the commercial one. The exact copyright-holder line (institution/lab) has not been filled in
yet; the `LICENSE` file is the official, unmodified licence text as published by the Free Software Foundation. The
program's other third-party libraries (numpy, scipy, matplotlib, opencv-python-headless) are each under their own,
permissive licence. Anyone who redistributes the program, or an image built from it, must comply with the AGPL-3.0 -
in particular, offering the complete corresponding source to anyone who receives the program or uses it over a network.

## Author

Kostas Plomaritis ([kostas-g33579](https://github.com/kostas-g33579))