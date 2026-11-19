# PDF to ECG: user manual

Extracts calibrated ECG signals from ECG report PDFs and writes them as CSV files, using **one command for each PDF**.
It handles the two kinds of ECG report PDF:

- **vector reports**: the ECG trace is drawn as vector paths inside the PDF (the exact method; no image processing), and
- **scanned reports**: the PDF is a photo or scan of a paper ECG (raster; the harder case).

Both kinds produce the same signal file layout (`lead,time_s,amplitude_mV`), so anything that reads the files does not
need to know which kind a report was.

It is shipped as a container image for Linux. Throughout this manual `ecg` stands for the command defined in section 2:

```
ecg report.pdf                  detects the kind by itself
ecg report.pdf --vector         force the vector engine
ecg scan.pdf   --raster         force the scan engine
```

Status: signals only for scans. Reading the printed header text of a scan and writing a metadata JSON for it is **not**
implemented yet (vector reports do get a metadata JSON). No OCR software is needed to run anything here.

## 1. Getting the image

On Ubuntu LTS install Docker Engine first (`sudo apt install docker.io`, or Docker's apt repository), add yourself to the
`docker` group (`sudo usermod -aG docker $USER` and log in again) or use `sudo`, and avoid the snap package of Docker (it
cannot reliably read mounted folders outside your home). The image is Debian-based and runs unchanged on Ubuntu hosts;
it is built for x86-64, so rebuild it on an ARM machine.

Either build it from this repository (needs Docker; the build runs the self-tests and fails if they do not pass):

```
docker build -t pdf-to-ecg .
```

or pull it from the project registry (replace the placeholders with your project's registry path and tag):

```
docker login <registry>
docker pull <registry>/<group>/<project>/pdf-to-ecg:<tag>
docker tag  <registry>/<group>/<project>/pdf-to-ecg:<tag> pdf-to-ecg
```

For a server without internet access, move the image as a file:

```
docker save pdf-to-ecg | gzip > pdf-to-ecg.tar.gz        # on a machine that has the image
gunzip -c pdf-to-ecg.tar.gz | docker load                 # on the server
```

The image holds only code and the pinned libraries. No report, scan or result is ever copied into it: folders are mounted
when it runs.

## 2. Running one PDF

The container takes the same arguments as `python -m ecg_extract`: a PDF and an output folder, then options. Mount the
folder that holds the PDF (read-only) at `/in` and a results folder at `/out`:

```
docker run --rm --network none --user "$(id -u):$(id -g)" \
    -v "$PWD/pdfs:/in:ro" -v "$PWD/results:/out" \
    pdf-to-ecg /in/report.pdf /out [options]
```

- `--user "$(id -u):$(id -g)"` makes the result files belong to you instead of to the container's internal user.
- `--network none` is recommended: the program never needs a network, and the data is patient data.
- Create the results folder first (`mkdir -p results`); results go to `/out/<report name>/`, nothing is ever deleted.

To type less, define a shell function once (for example in `~/.bashrc`):

```
ecg() {   # usage: ecg <report.pdf> [options]   -> results in ./results/<report name>/
    local pdf; pdf="$(realpath "$1")"; shift
    mkdir -p results
    docker run --rm --network none --user "$(id -u):$(id -g)" \
        -v "$(dirname "$pdf"):/in:ro" -v "$PWD/results:/out" \
        pdf-to-ecg "/in/$(basename "$pdf")" /out "$@"
}
```

| Option | Meaning |
|---|---|
| (none) | detect the kind of report automatically; for vector reports also choose the layout automatically |
| `--vector` or `--raster` | choose the engine yourself (shorthand for `--mode vector` / `--mode raster`) |
| `--layout <name>` | vector only: name the layout instead of detecting it (see section 3) |
| `--rotate auto\|none\|cw\|ccw\|180` | raster only: how the scan is turned; default `auto` turns a portrait page a quarter turn clockwise |
| `--expect-hr N` | raster only: the heart rate printed on the report, for a sanity comparison in the quality file |
| `--no-png` | vector only: skip the overlay and plot images |

How the automatic choice works: if the PDF's first page has several long black drawn polylines it is a **vector** report;
otherwise, if it has exactly one embedded image, it is a **scan**; otherwise the run stops and explains. (The vector
test comes first on purpose: some vector reports, the UMFCD ones, also embed one image.) Whenever the choice or the
layout is not clear-cut, the run stops with a message instead of guessing.

Typical run times: seconds for a vector report, roughly a minute or two for a scan (not carefully benchmarked).

### Without Docker

The code is plain Python and needs 3.12 or newer. Ubuntu 24.04 LTS has it (`sudo apt install python3-venv` first); Ubuntu
22.04 LTS has Python 3.10, which is too old: use the container there.


```
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m ecg_extract <report.pdf> <out_dir> [options]
```

Run it from the repository root. The self-tests are listed in the README.

## 3. What each kind of report needs

### Vector reports (exact)
Supported layouts, chosen automatically when exactly one fits (or named with `--layout`):

| `--layout` | Report |
|---|---|
| `umfcd` | 12 leads in two column groups (V1-V6, I-aVF) plus one rhythm strip |
| `imsp` | 12 leads in four groups of three plus three rhythm strips |
| `auth_sample1` | 3 rows x 4 columns of 2.5 s, no rhythm strip |
| `auth_sample2` | 3 rows x 4 columns of 2.5 s plus one rhythm strip |
| `auth_sample3` | 12 full-width rows, one per lead |
| `auth_4_pages` | 4-page report, 2 x 10 s at 50 mm/s (limb leads on pages 1-2, chest leads on pages 3-4) |
| `auth_2_pages` | 2-page report, 2 x 10 s at 25 mm/s (limb leads on page 1, chest leads on page 2) |
| `mac600` | GE MAC600/12SL, 3 rows x 4 columns of 2.5 s plus one rhythm strip - drawn as one merged polyline per
  printed row (not one per lead); split into per-lead traces automatically |

A report in any other layout is **refused**, not mislabelled: the engine checks the detected group shapes against the
layout and stops on a mismatch. Adding a layout means adding an entry to `LAYOUTS` in `scripts/vector_ecg_unified.py`
and, for the automatic choice, to `ecg_extract/vector_runner.py` (then rebuild the image).

If a PDF draws its ECG as one polyline per printed row instead of one per lead (the `mac600` convention, with the
leads inside a row separated only by thin tick marks), the refusal message says so explicitly and names the file to
edit - this never guesses a new vendor's lead names, so a human still has to add the entry.

### Scanned reports
One layout only: **3 rows x 4 columns** (I/aVR/V1/V4, II/aVL/V2/V5, III/aVF/V3/V6), a full-width lead II rhythm strip
and one rectangular calibration pulse at the left of every row. The PDF must have one page with exactly one embedded
image. A page that does not match is refused with a message.

## 4. What you get

For a report named `report`, in `results/report/`:

### Vector reports
| File | Content |
|---|---|
| `report_signals.csv` | the signals (format below) |
| `report_metadata.json` | vendor, calibration used and declared, and the fields printed on the report (patient, recording, measurements, device, ...). **Field sets differ per vendor and contain whatever the report prints, including patient identifiers if present.** |
| `report_overlay.png`, `report_signals_plot.png` | the extraction drawn over the page, and the signals as plots, for checking by eye |

The two multi-page layouts produce `limb/` and `precordial/` subfolders (each with its own CSV and images) and one shared
`report_metadata.json` at the top.

### Scanned reports
| File | Content |
|---|---|
| `report_signals.csv` | the signals (format below) |
| `report_qc.json` | quality control (see below): **read it before trusting a file** |
| `report_rectified.png` | the page straightened and resampled so 1 mm = 20 px (shows the whole page, including the printed header) |
| `report_geometry.json` | orientation, skew, grid period and estimated dpi, grid-fit residuals |
| `report_trace_overlay.png` | the traced path over the whole page (includes the header) |

For a side-by-side check figure (scan strip with the exported signal on top, plus the signal on its own axis; ECG
rows only, no header), run the figure module in the same image:

```
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD/results:/out" --entrypoint python pdf-to-ecg \
    -m raster_ecg.qa_figures /out/report/report_rectified.png /out/report/report_signals.csv /out/report/report_qc.json /out/report/figure.png
```

### The signal CSV (both kinds)
Comma-separated, three columns: `lead,time_s,amplitude_mV`, one row per sample, all leads stacked in one long table.
Lead names: `I, II, III, aVR, aVL, aVF, V1 ... V6`, plus rhythm strips (`rhythm`, or `rhythm_1 ... rhythm_3` for IMSP).

**`time_s` restarts at 0 for every lead.** In multi-column layouts the columns of leads are *different moments* of the
recording (for example, in the 3 x 4 layout: I, II, III the first quarter, aVR, aVL, aVF the second, V1-V3 the third,
V4-V6 the fourth), and a rhythm strip covers the whole recording. Do not treat the 12 leads as simultaneous unless the
layout says so. Amplitude is in millivolts. Scans: 500 samples per second per lead, zero level = the row's calibration
pulse baseline, assuming the standard 25 mm/s and 10 mm/mV (cross-checked against the pulse height, not read from the
report).

### The scan quality file (`report_qc.json`)
- `pulses`: per row, the calibration-pulse height as a ratio to 10 mm (about 1.0 when intact) and `inferred: true` if the
  pulse was not visible (torn corner and similar) and the row was placed from the regular row spacing.
- `separators_px`, `separators_inferred`, `column_pitch_px`: where the lead boundaries were placed; a separator hidden
  behind a bold grid line is inferred from the even spacing.
- `rows[...]`: per printed row `rebuilt_fraction` (share filled by interpolation because no usable ink was found),
  `low_confidence` (`true` above 25 percent: **treat that row as unreliable**), `gap_columns`, `despiked_columns`.
- `rhythm_hr`: heart rate from the rhythm strip (`bpm_median`, `n_beats`, `rr_s`), the printed rate and the difference if
  you passed `--expect-hr`, and `suspected_missed_beats` (an R-R interval of about twice the median suggests a lost
  QRS complex; short intervals can be real premature beats).

## 5. Many PDFs

One command per PDF; loop over a folder (here with the `ecg` function from section 2):

```
for f in /data/pdfs/*.pdf; do ecg "$f" || echo "failed: $f"; done
```

A PDF that cannot be processed stops with a message and a non-zero exit code; the loop continues with the next file.
Scans that come out turned differently can be handled per run with `--rotate`. Several containers can run in parallel
(for example with `xargs -P`), each on its own PDF.

## 6. Reading the results

The signal file is a plain CSV in long format, so any CSV reader works. In Python, for example:

```python
import pandas as pd
d = pd.read_csv("results/report/report_signals.csv")
lead_ii = d[d.lead == "II"]                          # one lead
wide = d.pivot_table(index="time_s", columns="lead", values="amplitude_mV")   # one column per lead
```

Because `time_s` restarts at 0 for every lead (see section 4), the wide table aligns each lead's own segment and is **not**
a common recording-time axis; use the long CSV directly when true timing matters.

## 7. Limits you should know about

- **Vector reports:** reliable on the layouts listed above (outputs were compared sample by sample against the original
  extractor's validated results). New layouts must be added; they are never guessed. The heart-rate and calibration
  fields in the metadata come from the report's own text.
- **Scans, one layout only.** On the reference scans a crude check recovered roughly 70-90 percent of the QRS complexes
  in the 12-lead rows (a proxy: some leads genuinely have small complexes). A QRS stroke lying exactly on a bold vertical
  grid line is erased together with the line, and where a baseline lies on a bold horizontal grid line the trace there can
  be lost and replaced by a flat step displaced from the true trace. Those stretches are **wrong, not merely noisy**;
  `rebuilt_fraction` and `low_confidence` exist to find them, and the side-by-side figure shows them.
- **Scan scales are assumed** (25 mm/s, 10 mm/mV); a report recorded at another speed or gain would be mis-scaled.
  Orientation of a scan is a parameter: `auto` cannot tell right-way-up from upside-down.
- Handwriting, white-out and printed text on scans are ignored, not read.

## 8. If something goes wrong

| Message | Meaning and what to do |
|---|---|
| `cannot tell how to process this PDF` | the PDF has no vector ECG traces and not exactly one image on page 1; try `--vector` or `--raster` if you know better |
| `this PDF has no vector ECG traces` | you gave `--vector` for a scan; use `--raster` or leave the mode automatic |
| `single-page vector PDF matches 0 known layouts` | an unknown vector layout: it must be added (section 3) |
| `matches N known layouts` | ambiguous vector layout: name it with `--layout` |
| `layout mismatch: detected ... groups ... but template expects ...` | the layout you named does not fit this report |
| `needs 4 evenly spaced calibration pulses` / `no evenly spaced set of 3 dashed column separators` / `first column would start at` / `had no visible calibration pulse` | a scan that does not fit the one supported layout, or is turned the wrong way: look at `report_rectified.png`, re-run with `--rotate cw`, `ccw`, `180` or `none`, and check the page really is a 3 x 4 report with a rhythm strip |
| `expected exactly one embedded image` | the PDF is not a plain single-image scan |
| `file not found: /in/...` | the PDF's folder is not mounted at `/in`, or the name is wrong (section 2) |
| `Permission denied` writing results | add `--user "$(id -u):$(id -g)"` and make sure the results folder exists and is yours |
| a `fitz API is deprecated` warning | harmless |
| `stopped (exit code 1)` after a scan | the scan engine refused; the message above it says why |

## 9. Privacy

PDFs, scans and everything derived from them come from patient reports. The vector metadata JSON contains whatever the
report prints, including patient identifiers. The scan outputs `_rectified.png` and `_trace_overlay.png` show the printed
header, and a scan may carry an identifier and handwriting; only the check figure is limited to the ECG rows. Keep data
and results out of version control and follow your institution's rules for storage and sharing. Which metadata fields may
be shared onward has not been decided here.

## 10. Credits and related work

Related prior work that handles the same report formats or the same problem (no code from either is known to have been
copied into this package, and the apparent similarity below has not been independently confirmed): **ECG_Extractor**
(https://github.com/matiashautala/ECG_Extractor, MIT licence) organises its code into per-vendor modules under vendor
names (IMSP, UMFCD) that match this package's layout naming, for reasons that have not been traced; and **ecg-digitize**
(https://github.com/Tereshchenkolab/ecg-digitize, MIT licence, Tereshchenko Laboratory, OHSU), against which the scan
engine was benchmarked and from which two ideas were knowingly taken (thresholding until the grid disappears, and the
grid period from autocorrelation). If code from either project is in fact reused here, that project's licence notice
must accompany it.

## 11. Folder contents

```
README.md              overview and quick start
INSTRUCTIONS.md        this file
Dockerfile             the container image
requirements.txt       the pinned libraries
ecg_extract/           the single entry point (detection, vector runner)
scripts/               the vector engine (PDF drawing paths -> signals, metadata from the report text)
raster_ecg/            the scan engine (see raster_ecg/README.md for how it works)
```