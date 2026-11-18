# raster_ecg

Extracts calibrated 12-lead ECG signals from **scanned (raster) paper ECG reports** and writes them in the same
long format as the vector-PDF engine: `lead,time_s,amplitude_mV`. This is the scan engine of the combined package: for how to install and run everything (including the single
`python -m ecg_extract` command, or the container, that replaces the two steps below), see `../INSTRUCTIONS.md`. This file describes how it works and where it is weak.

## Overview

```
scan PDF --run_phase1--> rectified page (1 mm = 20 px) --run_phase2--> signals CSV + quality file
                                                                       --qa_figures--> check figure
```

| Module | Role |
|---|---|
| `geometry.py` | phase 1: load the embedded image, orient, deskew, estimate the grid, rectify |
| `trace.py` | phase 2 building blocks: grid removal, calibration pulses, separators, row tracing, despiking, gap filling |
| `layouts.py` | registry of known report layouts |
| `run_phase1.py`, `run_phase2.py` | command-line drivers (run as `python -m raster_ecg.run_phase1 ...`) |
| `qa_figures.py` | side-by-side figure for visual checking |
| `tests/` | synthetic ground-truth tests (no real scans needed) |

## Phase 1: geometry (`geometry.py`)

The printed grid is used as the measuring instrument.

1. The embedded image is taken out of the PDF losslessly (no re-rendering). Images with an alpha channel are handled.
2. Orientation is a parameter. `auto` only turns a portrait page a quarter turn clockwise; it cannot distinguish
   right-way-up from upside-down.
3. Skew is estimated separately for the vertical and horizontal line families (the rotation at which their profiles
   are sharpest) and the average is removed.
4. The 5 mm cell size is estimated from the autocorrelation of the line profiles, averaged over short bands so residual
   tilt cannot smear it. If a sub-multiple of the strongest period is nearly as strong, it is preferred (avoids picking a
   10 mm harmonic).
5. Bold grid lines are located in each image band with a comb fit (about 40 evenly spaced lines scored at once, so
   trace, text and handwriting cannot win) and refined to sub-pixel position.
6. A homography plus a third-degree polynomial residual makes those lines a perfect lattice. (A thin-plate-spline
   residual was tried and rejected: it fitted detection noise and made straight lines wavy.)
7. The page is resampled to 20 px per mm in both directions. A 1 mm / 5 mm sub-grid check is reported.

Typical result on 300 dpi scans: skew of a few degrees, grid period about 59 px per 5 mm, lattice residual about
0.1-0.35 mm rms. That residual measure has a floor of about 0.2-0.3 mm on synthetic data, so values in that range
should not be read as better or worse.

## Phase 2: layout and signals (`trace.py`, `run_phase2.py`)

1. **Grid removal (on a mask; the image is untouched).** Bold lines are columns or rows inked over most of a long
   window (the trace occupies only a small part of any column or row); the 1 mm dots are dropped as small blobs. A line
   pixel is removed only if no other ink lies right beside it across the line, so a trace that leaves or follows a grid
   line stays connected. Small gaps are bridged. Trace and grid cannot be separated by darkness (they are similar in tone),
   so structure is used.
2. **Rows from the calibration pulses.** Each row begins with a rectangular pulse about 10 mm high. Pulses are found by
   matching their outline (top bar and two sides, empty inside) at the left edge, which still works when a side lies on
   a grid line. The chosen set must be evenly spaced rows with a plausible spacing (this excludes logos and header text).
   Up to two missing pulses are inferred from the row spacing, accepted only if a long near-continuous baseline really
   exists there, and flagged `inferred`.
3. **Columns from the dashed separators.** Dashes are counted in the band just *below* the baselines (labels, pulses and
   handwriting are above it) as the number of dash-length vertical runs per column, so deep S waves (one long run) and
   bold grid columns (masked) do not count. A comb of evenly spaced separators is fitted, anchored at the right edge of
   the pulse plus one column width, with a prior toward the nominal spacing. A separator hidden behind a grid line is
   placed from the even spacing and flagged (`separators_inferred`). (Counting runs in the cleaned mask instead locks
   onto the lead *labels*, placing every boundary about 0.14 s late.)
4. **Tracing.** Each printed row is one continuous polyline that switches lead at the separators, so a row is traced as a
   single path restricted to the connected ink around its own baseline (this drops handwriting, header text and other
   rows). Per image column the ink run nearest the previous point is followed, with a pull toward the baseline estimate.
   Steep strokes (QRS) contribute their ends rather than their midpoints, so R and S waves are not clipped. A candidate
   too far from the previous point is not followed (a trace does not teleport); a run spanning most of the window is a
   page-edge line and is ignored; after a short gap the expectation returns to the baseline. Separator columns and lead
   label glyphs are removed from the row before tracing.
5. **Despiking and gap filling.** Windows swinging more than 2 mV in 10 ms or 1.2 mV in 6 ms (not physiological) are
   removed. Short gaps are bridged linearly; a long gap that starts or ends far from the baseline drops back to the
   baseline and holds it instead of drawing a peak-to-peak line.
6. **Calibration and cutting.** Zero is the row's pulse baseline; 10 mm/mV and 25 mm/s are assumed. Rows are cut at the
   separators (8 px trimmed each side; the printed line jumps between leads there) and every lead's time starts at 0.

The run **refuses** (and writes no signals) when pulses, separators or layout do not check out.

## Outputs

See `../INSTRUCTIONS.md` for the file list, the CSV format and the quality-file fields. In short: `_signals.csv`
(500 samples per second per lead), `_qc.json` (pulse ratios, inferred pulses and separators, per-row rebuilt fraction
and low-confidence flag, heart rate from the rhythm strip, suspected missed beats), `_geometry.json`.

## Assumptions

- 25 mm/s and 10 mm/mV (the pulse height is measured and supports 10 mm/mV; speed is not read from the report).
- The bold grid lines are 5 mm apart (supported by the pulse height and by the 1 mm : 5 mm sub-grid ratio).
- Exactly one embedded image per PDF page, with the layout registered in `layouts.py`.

## Known limitations

- A QRS stroke lying exactly on a bold vertical grid line is erased with the line and can be lost. On the reference
  scans a crude check against the beat times of the rhythm strip recovered roughly 70-90 percent of the QRS complexes in
  the 12-lead rows (a proxy: some leads genuinely have small complexes). Premature beats legitimately produce short R-R
  intervals.
- A baseline lying exactly on a bold horizontal grid line is erased with it; the path can then follow a different leftover
  line, giving flat steps displaced from the true trace. Those stretches are wrong, not merely noisy. They are reported as
  `rebuilt_fraction` / `low_confidence`. Recovering the trace under grid lines (for example by subtracting an estimated
  periodic grid from the grayscale image) is the most valuable next improvement.
- Leads come out about 2.42-2.46 s long on the reference scans (a column pitch of 1237-1252 px against a nominal 1250,
  minus the trimmed margins); whether the small deficit is real or a scale effect is unresolved until the paper speed is
  read from the header.
- The printed header text and any handwritten notes are not read; no metadata JSON is produced.

## Adding a layout

`layouts.py` holds `Layout(name, rows, rhythm, col_seconds, rhythm_seconds)`: the lead names per column for each row of
the standard block, the rhythm strip names, and the time covered by one column and by the rhythm strip. A layout of the
same general kind (the standard block of equal columns separated by dashed lines, followed by rhythm strips, one pulse per
row) may only need a new entry. A different structure (for example no dashed separators, or the rhythm strip above the
block) will also need changes in `run_phase2.py` and `trace.py`, which currently assume the separators and pulses of the
registered layout. The run is designed to stop with a message when a page matches no registered layout.

## Tests

```
python -m raster_ecg.tests.test_geometry     # synthetic page: known grid, rotation and perspective
python -m raster_ecg.tests.test_trace        # synthetic row: spike heights, handwriting and page-edge rejection,
                                             # separators (including one hidden on a grid column), despiking
```

## Requirements

Python 3.12 or newer; numpy, scipy, opencv-python-headless and PyMuPDF are needed for the scan engine; matplotlib is
used for the check figures and by the vector engine (`../requirements.txt`, pinned). No OCR software is needed.