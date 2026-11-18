"""Synthetic ground-truth test for raster_ecg.trace (run: python -m raster_ecg.tests.test_trace).

Builds a boolean 'ink' mask for one printed row with a known signal (baseline wander + tall narrow R spikes, deep S
spikes), adds distractors (a handwriting-like blob above the row, a page-edge line spanning the window), traces it and
checks that spike heights and positions are recovered, i.e. that steep strokes are not clipped to run midpoints.
"""
import numpy as np

from raster_ecg import trace as T

H, W = 800, 3000
BASE = 400


def make_row():
    truth = np.full(W, float(BASE))
    xs = np.arange(W)
    truth += 6 * np.sin(xs / 90.0)                              # baseline wander
    spikes = {}                                                  # x -> peak y (up: smaller y)
    for k, x in enumerate(range(300, 2800, 520)):
        up = (k % 2 == 0)
        peak = BASE - 230 if up else BASE + 150                  # 1.15 mV up, 0.75 mV down (at 200 px/mV)
        spikes[x] = peak
        truth[x - 2:x + 3] = peak
    mask = np.zeros((H, W), bool)
    for x in range(W):
        y = int(round(truth[x]))
        mask[y - 2:y + 3, x] = True                              # 5 px thick trace
    for x, peak in spikes.items():                               # fill the vertical stroke between baseline and peak
        lo, hi = sorted((int(round(BASE + 6 * np.sin(x / 90.0))), int(peak)))
        mask[lo:hi + 1, x - 2:x + 3] = True
    mask[40:70, 1000:1300] = True                                # 'handwriting' well above the baseline
    mask[:, 2200] = True                                         # page-edge line spanning the whole window
    return mask, spikes


def main():
    mask, spikes = make_row()
    crop = T.row_crop(mask, 0, H, 0, W, BASE)
    assert not crop[40:70, 1000:1300].any(), "handwriting blob should be dropped by row_crop"
    y, base = T.trace_row(mask, 0, H, 0, W, BASE, crop=crop)
    yf, n_nan, longest = T.fill_gaps(y, base)
    errs = []
    for x, peak in spikes.items():
        got = yf[x - 3:x + 4]
        got_peak = got.min() if peak < BASE else got.max()
        errs.append(abs(got_peak - peak))
        print(f"spike at x={x}: true peak y={peak:.0f}, recovered {got_peak:.0f}")
    print(f"max peak error {max(errs):.1f}px (= {max(errs) / T.PX_PER_MV:.3f} mV), gaps {n_nan}, longest {longest}")
    assert max(errs) <= 6, "spike peaks clipped"
    assert np.nanmax(np.abs(yf[:2100] - (BASE + 6 * np.sin(np.arange(2100) / 90.0)))) < 260
    assert np.abs(yf[2195:2206] - BASE).max() < 30, "page-edge line must not create a spike"
    print("OK")


def test_separators():
    """Dashed separators among bold grid columns, long S-wave-like vertical runs and label blobs; one separator lies
    exactly on a grid column (hidden) and must be inferred from the even spacing, not missed or mislocated."""
    rng = np.random.default_rng(1)
    H, W = 4100, 5600                                 # page as tall as a real one, so dashes cover ~17 % of a column
    ink = np.zeros((H, W), bool)
    for x in range(40, W, 100):                       # bold lattice columns, full height
        ink[:, x - 2:x + 3] = True
    bases = [1300, 2060, 2820]                        # three row baselines
    true_x = [1580, 2840, 4100]                       # evenly spaced (1260 px); the middle one lies on lattice column 2840
    for x in true_x:
        for b in bases:
            for y0 in range(b - 160, b + 200, 55):    # 35 px dashes with 20 px gaps
                ink[y0:y0 + 35, x - 3:x + 3] = True
    for b in bases:                                   # S-wave-like single long vertical runs in the band below baseline
        for x in (700, 2100, 3300, 4700):
            ink[b + 20:b + 190, x:x + 4] = True
    for x in true_x:                                  # label blobs above the baseline, just right of each separator
        for b in bases:
            ink[b - 150:b - 95, x + 12:x + 90] = rng.random((55, 78)) > 0.5
    pulse_right = 330                                 # first column starts here; first separator one column further right
    xs, inferred, _ = T.find_separators(ink, bases, 1250, 3, x_min=900, x_first=pulse_right + 1250, x_first_tol=90,
                                        max_inferred=2)
    print("separators found", xs, "inferred", inferred, "(true", true_x, ")")
    assert len(xs) == 3 and all(abs(a - b) <= 6 for a, b in zip(xs, true_x)), "separator positions off"
    assert inferred[1] is True or inferred[1] == True, "the separator hidden on a grid column must be flagged inferred"


def test_despike():
    y = np.full(400, 300.0)
    y[200] = 300.0 - 2.3 * T.PX_PER_MV                # one-column remnant spike (2.3 mV): not physiological
    y[100:108] = [300, 270, 240, 200, 160, 200, 250, 300]   # a real narrow R (0.7 mV, 8 columns): must survive
    out, n = T.despike(y)
    assert np.isnan(out[200]) and n > 0, "isolated spike not removed"
    assert not np.isnan(out[100:108]).any(), "real R wave must not be removed"
    print("despike OK, removed", n, "columns")


if __name__ == "__main__":
    main()
    test_separators()
    test_despike()
    print("ALL OK")
