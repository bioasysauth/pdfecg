"""
vector_ecg_unified.py

Generalizes pdf_vector_ecg_extract(1).ipynb's vector-PDF extraction to work
correctly across all three vendors (UMFCD, IMSP, AUTH). The original
notebook hardcoded everything to UMFCD/BTL CardioPoint's specific
geometry (rotation=90, exactly 2 stacked-column groups); none of that
generalized to IMSP or AUTH. Full derivation of each fix lives in project
memory "project-ecg-vector-pipeline".

What's unchanged from the original notebook: grouping traces by raw_y0
(with a gap threshold) and ordering each group's members by raw_x0. This
turns out to be the right axis to group/order along for all three
vendors tested, regardless of rotation - UMFCD/IMSP group by raw_y0
because rotation=90 makes raw_y the horizontal (column/time-segment)
axis; AUTH groups by raw_y0 because rotation=0 makes raw_y the vertical
(row) axis directly. Same code, different reason, both correct.

What's fixed here:

1. Coordinate transform is rotation-aware (used for BOTH calibration and
   visualization), not hardcoded to rotation=90. get_drawings() returns
   points in the page's UNROTATED mediabox frame. For rotation=90, the
   correct transform is a swap AND a flip on the axis that becomes
   horizontal (the original docstring only mentions the swap - missing
   the flip caused a left-right mirror, verified via overlay on UMFCD:
   V6's trace landed exactly on aVF's real ink and vice versa). For
   rotation=0, no swap or flip is needed - applying the rotation=90
   transform anyway (what the original code always did, unconditionally)
   scrambles time and amplitude together, and was the main cause of
   AUTH's garbled original calibrated output (inconsistent per-lead
   durations, implausible clipped mV ranges).

2. Rhythm-vs-column classification uses whichever raw axis is HORIZONTAL
   after the transform (i.e. width), not always raw y-span. Y-span only
   indicates "full width" when rotation=90. For rotation=0, width shows
   up in x-span instead - using y-span there measures amplitude, and can
   misclassify a normal high-amplitude lead as a fake rhythm strip.
   Verified on AUTH Sample 1 (V4/V5/V6 spans just clear a 1.5x-median
   y-span cutoff, pulling ordinary leads into fake "rhythm_N" groups)
   and Sample 2 (the real rhythm strip has xspan=708.5 vs. 177.0 for
   every normal lead - a clean 4x on the correct axis - while its
   y-span, 37.3, is smaller than several normal leads').

3. GROUP_GAP lowered from 50 to 12 (still comfortably above the largest
   same-row spread seen, ~5, and below the tightest real inter-group gap
   seen, ~19, on AUTH Sample 3's tightly-packed 12-row layout). 50 was
   too loose to separate Sample 3's 12 rows at all - they merged into 2
   groups instead of 12.

4. Lead naming replaced with an explicit per-vendor/per-sample layout
   template (LAYOUTS below) instead of the original's
   "right_column_leads if gi==0 else left_column_leads", which only
   ever understood exactly 2 groups and produced colliding/missing names
   for IMSP (4 groups) and AUTH (2-4 groups depending on sample). Each
   template lists, per group in ascending raw_y0 order, the ordered list
   of lead names within that group (in ascending raw_x0 order). A
   mismatch between detected group shape and the template raises a clear
   error instead of silently mislabeling or crashing with a KeyError
   downstream (the original's failure mode on AUTH Sample 3).

This module still requires knowing which vendor/layout a given PDF is -
it does not attempt to auto-detect the layout from geometry alone (that
would risk silently mislabeling an unseen layout). Layout selection is
an explicit caller-provided string, mirroring how ECG_Extractor's
existing per-vendor raster/SVG modules already work.
"""

import csv
import numpy as np
import fitz  # PyMuPDF
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

MIN_SEGMENTS = 500
GROUP_GAP = 12


# ----------------------------------------------------------------------
# Per-vendor/per-sample layout templates.
#
# Each template is a list of groups in ascending raw_y0 order; each group
# is a list of lead names in ascending raw_x0 order. "rhythm" entries are
# matched against however many rhythm traces were classified (in ascending
# raw_y0 order), independent of the column groups.
# ----------------------------------------------------------------------
LAYOUTS = {
    "umfcd": {
        "group_gap": 12,
        "groups": [
            ["V1", "V2", "V3", "V4", "V5", "V6"],
            ["I", "II", "III", "aVR", "aVL", "aVF"],
        ],
        "rhythm": ["rhythm"],
    },
    "imsp": {
        "group_gap": 12,
        "groups": [
            ["V4", "V5", "V6"],
            ["V1", "V2", "V3"],
            ["aVR", "aVL", "aVF"],
            ["I", "II", "III"],
        ],
        "rhythm": ["rhythm_1", "rhythm_2", "rhythm_3"],
    },
    "auth_sample1": {  # Resting ECG / 4 x 2.5s
        # group_gap=30: the V4/V5/V6-column segment's bounding box sits
        # ~24pt away (in raw_y0) from its row-siblings (I/II/III-column
        # etc within the same physical row) - verified via exact rect
        # dump - so this needs a looser gap than sample3's tightly-packed
        # rows (which need <19 to stay separated). One global constant
        # can't satisfy both; group_gap is per-layout for this reason.
        "group_gap": 30,
        "groups": [
            ["I", "aVR", "V1", "V4"],
            ["II", "aVL", "V2", "V5"],
            ["III", "aVF", "V3", "V6"],
        ],
        "rhythm": [],
    },
    "auth_sample2": {  # Resting ECG / 4 x 2.5s + 1 Rhythm
        "group_gap": 30,
        "groups": [
            ["I", "aVR", "V1", "V4"],
            ["II", "aVL", "V2", "V5"],
            ["III", "aVF", "V3", "V6"],
        ],
        "rhythm": ["rhythm"],
    },
    "auth_sample3": {  # Resting ECG / 12 Rhythm (12 leads, each its own full-width row)
        "group_gap": 12,
        "groups": [
            ["I"], ["II"], ["III"], ["aVR"], ["aVL"], ["aVF"],
            ["V1"], ["V2"], ["V3"], ["V4"], ["V5"], ["V6"],
        ],
        "rhythm": [],
    },
    "auth_sample4": {  # Resting ECG / 2 x 10s 50mm/s - pages 0 AND 1 (both
        # show I,II,III,aVR,aVL,aVF; confirmed via rendered page images -
        # 50mm/s needs double the page width of a normal 10s strip, so
        # the same lead group is split across 2 pages, not 2 different
        # lead sets)
        "group_gap": 12,
        "groups": [["I"], ["II"], ["III"], ["aVR"], ["aVL"], ["aVF"]],
        "rhythm": [],
    },
    "auth_sample4_v": {  # same file, pages 2 AND 3: V1-V6 (confirmed via
        # rendered page images), same page-split-for-width reason
        "group_gap": 12,
        "groups": [["V1"], ["V2"], ["V3"], ["V4"], ["V5"], ["V6"]],
        "rhythm": [],
    },
    "auth_sample5": {  # Resting ECG / 2 x 10s, 25mm/s (fits one page per
        # lead group, unlike sample4's 50mm/s) - page 0: I,II,III,aVR,aVL,aVF.
        # Confirmed via rendered page image; an earlier guess of
        # "I,II,V1+rhythm" here was wrong (based on the ORIGINAL buggy
        # code's output, not verified structure) and has been corrected
        # after actually running the new grouping logic.
        "group_gap": 12,
        "groups": [["I"], ["II"], ["III"], ["aVR"], ["aVL"], ["aVF"]],
        "rhythm": [],
    },
    "auth_sample5_v": {  # same file, page 1: V1-V6 (confirmed via rendered
        # page image)
        "group_gap": 12,
        "groups": [["V1"], ["V2"], ["V3"], ["V4"], ["V5"], ["V6"]],
        "rhythm": [],
    },
    "mac600": {  # GE MAC600 / 12SL, "4 by 2.5s + 1 rhythm ld" - structurally
        # the same groups as auth_sample2, but this vendor draws each
        # printed row's 4 leads as ONE continuous polyline instead of one
        # per lead (see _maybe_split_merged_rows); group_gap=30 for the
        # same reason as auth_sample1/2 (confirmed empirically - see
        # project memory). merged_rows=True is what SCOPES the row-split
        # fallback to this layout alone: without it, a report.pdf-like
        # file would also structurally "pass" as auth_sample2 (identical
        # group shape), making automatic layout choice ambiguous.
        "merged_rows": True,
        "group_gap": 30,
        "groups": [
            ["I", "aVR", "V1", "V4"],
            ["II", "aVL", "V2", "V5"],
            ["III", "aVF", "V3", "V6"],
        ],
        "rhythm": ["rhythm"],
    },
}


def _is_black(color, tol=0.05):
    """True if color is black-ish, within tol - some PDF generators emit
    near-black (e.g. (0.0039, 0.0, 0.0), a 1/255 rounding artifact) rather
    than exact (0, 0, 0); exact equality silently misses those (this is
    what made IMSP wrongly fail has_vector_traces originally)."""
    if color is None:
        return False
    return max(abs(c) for c in color) < tol


class _SimplePoint:
    """Minimal stand-in for fitz.Point - only .x/.y are read anywhere
    downstream (_trace_points, extract_vector_ecg, save_overlay)."""
    __slots__ = ("x", "y")

    def __init__(self, x, y):
        self.x, self.y = float(x), float(y)


class _SimpleRect:
    """Minimal stand-in for fitz.Rect - only .x0/.y0/.x1/.y1 are read
    downstream (_classify_rhythm, _group_traces)."""
    __slots__ = ("x0", "y0", "x1", "y1")

    def __init__(self, x0, y0, x1, y1):
        self.x0, self.y0, self.x1, self.y1 = float(x0), float(y0), float(x1), float(y1)


def _maybe_split_merged_rows(black_drawings, min_segments):
    """Some vendors (confirmed: a GE MAC600 / 12SL report, "4 by 2.5s + 1
    rhythm ld") draw each printed row's several leads as ONE continuous
    polyline - not one polyline per lead like every other vendor handled
    in this module - with the lead boundaries marked only by separate
    thin tick-mark drawings (a single 'l' segment, effectively zero
    width) sitting directly over each boundary, inside that row's own
    y-range. There is no pen lift in the merged polyline at the
    boundary (verified point-by-point: x increases monotonically straight
    through), so the tick marks are the ONLY way to find where one lead
    ends and the next begins.

    This is engaged only as a fallback (see _find_traces) when the normal
    one-polyline-per-lead detection already found fewer than 6 traces, so
    it can never change behaviour for a vendor that already works. A
    "big" trace with no tick marks over its own y-range (the rhythm
    strip, which needs no column separators) is passed through whole,
    unsplit.
    """
    big = [d for d in black_drawings if len(d['items']) > min_segments]
    ticks = [d for d in black_drawings if len(d['items']) == 1]
    if not ticks:
        return big

    out = []
    for d in big:
        r = d['rect']
        own_ticks = sorted(
            (t for t in ticks if r.y0 - 1 <= t['rect'].y0 and t['rect'].y1 <= r.y1 + 1),
            key=lambda t: t['rect'].x0,
        )
        if not own_ticks:
            out.append(d)  # no column separators over this row: leave it whole
            continue
        pts = _trace_points(d)
        if len(pts) == 0:
            continue
        cuts = [r.x0 - 1.0] + [t['rect'].x0 for t in own_ticks] + [r.x1 + 1.0]
        for lo, hi in zip(cuts[:-1], cuts[1:]):
            sub = pts[(pts[:, 0] >= lo) & (pts[:, 0] < hi)]
            if len(sub) < 2:
                continue
            out.append({
                "color": d["color"],
                "rect": _SimpleRect(sub[:, 0].min(), sub[:, 1].min(),
                                     sub[:, 0].max(), sub[:, 1].max()),
                "items": [("l", _SimplePoint(*sub[i]), _SimplePoint(*sub[i + 1]))
                          for i in range(len(sub) - 1)],
            })
    return out


def _find_traces(page, min_segments, try_merged_rows=True):
    """Shared by has_vector_traces() and _detect_leads(), so they can
    never disagree. The merged-row fallback only runs when the direct
    one-polyline-per-lead count is already too low to pass - zero effect
    on umfcd/imsp/auth, which all clear 6 directly. try_merged_rows=False
    is used by _detect_leads() for any layout that doesn't declare
    "merged_rows": True, so a layout with the same group shape as a
    merged-row vendor (here, auth_sample2 vs. mac600) can never also
    "pass" for that vendor's PDF - without this, automatic layout choice
    would be ambiguous between the two."""
    black = [d for d in page.get_drawings() if _is_black(d.get('color'))]
    traces = [d for d in black if len(d['items']) > min_segments]
    if len(traces) < 6 and try_merged_rows:
        split = _maybe_split_merged_rows(black, min_segments)
        if len(split) >= 6:
            return split
    return traces


def has_vector_traces(pdf_path, min_segments=MIN_SEGMENTS, page_index=0):
    """No specific layout is known yet here (this only decides vector vs.
    raster routing), so the merged-row fallback is always tried."""
    doc = fitz.open(pdf_path)
    page = doc[page_index]
    return len(_find_traces(page, min_segments, try_merged_rows=True)) >= 6


def uses_merged_rows(pdf_path, min_segments=MIN_SEGMENTS, page_index=0):
    """True if this PDF only reaches 6+ traces THROUGH the tick-mark split
    (fewer than 6 drawn directly) - i.e. it uses the same "one polyline per
    row, cut at separator ticks" convention as mac600, independent of
    whether its row/column shape matches any registered layout. Lets the
    caller give a useful hint for a genuinely new vendor using this
    technique, instead of the generic "matches 0 known layouts" refusal -
    without ever guessing that vendor's lead names."""
    doc = fitz.open(pdf_path)
    page = doc[page_index]
    black = [d for d in page.get_drawings() if _is_black(d.get('color'))]
    direct = [d for d in black if len(d['items']) > min_segments]
    if len(direct) >= 6:
        return False
    return len(_maybe_split_merged_rows(black, min_segments)) >= 6


def _trace_points(drawing):
    """One point per vertex of the drawn polyline, in path order. Each
    trace's 'items' is a chain of 'l' (line) segments where every
    segment's end point is exactly the next segment's start point
    (verified: zero discontinuities across sampled UMFCD/IMSP/AUTH
    traces) - so only the first segment's start, plus every segment's
    end, are distinct vertices. Appending both endpoints of every
    segment (the previous approach) double-counted every interior
    vertex."""
    items = [item for item in drawing['items'] if item[0] == 'l']
    if not items:
        return np.empty((0, 2))
    pts = [(items[0][1].x, items[0][1].y)]
    pts.extend((item[2].x, item[2].y) for item in items)
    return np.array(pts)


def _get_transform(page):
    """Returns (to_page_xy, is_horizontal_axis_y):
    to_page_xy(raw_x, raw_y) -> (page_x, page_y) in PDF points (unscaled).
    is_horizontal_axis_y says whether raw_y (True) or raw_x (False) ends
    up horizontal on the displayed page - needed for both calibration
    (which raw axis is time vs. amplitude) and rhythm/column width
    classification."""
    rotation = page.rotation
    if rotation == 0:
        return (lambda rx, ry: (rx, ry)), False
    if rotation == 90:
        h = page.mediabox.height
        return (lambda rx, ry: (h - ry, rx)), True
    raise NotImplementedError(
        f"rotation={rotation} not handled - only 0 and 90 have been "
        f"verified (against AUTH, and UMFCD/IMSP respectively)."
    )


def _classify_rhythm(traces, is_horizontal_axis_y):
    """Split into (column_traces, rhythm_traces) using whichever raw axis
    is horizontal (width) after the transform - NOT always y-span, which
    is only correct when rotation=90 (see module docstring point 2)."""
    if is_horizontal_axis_y:
        widths = [(d['rect'].y1 - d['rect'].y0) for d in traces]
    else:
        widths = [(d['rect'].x1 - d['rect'].x0) for d in traces]
    typical = np.median(widths)
    column_traces = [d for d, w in zip(traces, widths) if w < typical * 1.5]
    rhythm_traces = [d for d, w in zip(traces, widths) if w >= typical * 1.5]
    return column_traces, rhythm_traces


def _group_traces(column_traces, group_gap):
    """Cluster by raw_y0 (gap-threshold), same axis the original notebook
    always used - correct for all vendors tested so far, see module
    docstring. Members within a group ordered by raw_x0."""
    column_traces = sorted(column_traces, key=lambda d: d['rect'].y0)
    groups = []
    for d in column_traces:
        y0 = d['rect'].y0
        if groups and y0 - groups[-1][-1]['rect'].y0 < group_gap:
            groups[-1].append(d)
        else:
            groups.append([d])
    groups.sort(key=lambda g: g[0]['rect'].y0)
    for g in groups:
        g.sort(key=lambda d: d['rect'].x0)
    return groups


def _assign_names(groups, rhythm_traces, layout):
    """Match detected groups/rhythm traces to the layout template by
    position. Raises a clear error on any shape mismatch instead of
    silently mislabeling or crashing downstream with a KeyError."""
    template_groups = layout["groups"]
    if len(groups) != len(template_groups):
        raise ValueError(
            f"layout mismatch: detected {len(groups)} groups "
            f"(sizes {[len(g) for g in groups]}) but template expects "
            f"{len(template_groups)} groups (sizes "
            f"{[len(t) for t in template_groups]})"
        )
    lead_map = {}
    for group, names in zip(groups, template_groups):
        if len(group) != len(names):
            raise ValueError(
                f"layout mismatch: a detected group has {len(group)} "
                f"members but the matching template group {names} has "
                f"{len(names)}"
            )
        for d, name in zip(group, names):
            lead_map[id(d)] = name

    rhythm_traces = sorted(rhythm_traces, key=lambda d: d['rect'].y0)
    template_rhythm = layout["rhythm"]
    if len(rhythm_traces) != len(template_rhythm):
        raise ValueError(
            f"layout mismatch: detected {len(rhythm_traces)} rhythm "
            f"trace(s) but template expects {len(template_rhythm)}"
        )
    for d, name in zip(rhythm_traces, template_rhythm):
        lead_map[id(d)] = name

    return lead_map


def _detect_leads(pdf_path, layout, min_segments=MIN_SEGMENTS, page_index=0):
    """Shared detection step used by both extract_vector_ecg() and
    save_overlay(), so the two can never disagree about which trace is
    which lead. Returns (page, to_page_xy, is_horizontal_axis_y, traces,
    lead_map)."""
    if layout not in LAYOUTS:
        raise ValueError(f"unknown layout {layout!r}, choose from {sorted(LAYOUTS)}")

    doc = fitz.open(pdf_path)
    page = doc[page_index]
    to_page_xy, is_horizontal_axis_y = _get_transform(page)

    if LAYOUTS[layout].get("merged_rows"):
        # This layout's whole premise is the tick-mark split (see mac600):
        # it must NOT also match a normal one-polyline-per-lead PDF whose
        # direct traces happen to form the same group shape (found as a
        # real regression: a normal auth_sample2-shaped file ALSO matched
        # mac600's identical template once its traces were handed to
        # _assign_names, since shape-matching alone can't tell the two
        # apart). So: if direct detection already clears 6 on its own,
        # this PDF is NOT using the merged-row convention, full stop -
        # never fall back to those direct traces for a merged_rows
        # layout, even though _assign_names might coincidentally accept
        # their shape.
        black = [d for d in page.get_drawings() if _is_black(d.get('color'))]
        direct = [d for d in black if len(d['items']) > min_segments]
        if len(direct) >= 6:
            raise ValueError("this PDF already has 6+ directly-drawn long black polylines, so it does "
                              f"not use the merged-row convention that layout {layout!r} requires.")
        traces = _maybe_split_merged_rows(black, min_segments)
    else:
        traces = _find_traces(page, min_segments, try_merged_rows=False)
    if len(traces) < 6:
        raise ValueError("Not enough vector trace objects found - this PDF "
                          "probably doesn't draw its ECG as vector paths.")

    column_traces, rhythm_traces = _classify_rhythm(traces, is_horizontal_axis_y)
    groups = _group_traces(column_traces, LAYOUTS[layout]["group_gap"])
    lead_map = _assign_names(groups, rhythm_traces, LAYOUTS[layout])

    return page, to_page_xy, is_horizontal_axis_y, traces, lead_map


def extract_vector_ecg(pdf_path, layout, mm_per_s=25.0, mm_per_mV=10.0,
                        min_segments=MIN_SEGMENTS, page_index=0):
    """Extract calibrated (lead, time_s, amplitude_mV) samples from a
    vector-drawn ECG PDF, for any of the layouts in LAYOUTS."""
    page, to_page_xy, _, traces, lead_map = _detect_leads(
        pdf_path, layout, min_segments, page_index)

    # physical calibration: PDF points are 1/72 inch
    mm_per_pt = 25.4 / 72.0
    s_per_pt = mm_per_pt / mm_per_s
    mV_per_pt = mm_per_pt / mm_per_mV

    samples = []
    for d in traces:
        lead = lead_map[id(d)]
        raw_pts = _trace_points(d)
        if len(raw_pts) == 0:
            continue
        page_x, page_y = to_page_xy(raw_pts[:, 0], raw_pts[:, 1])

        # page_x/page_y are the fully rotation-corrected display
        # coordinates - the same ones save_overlay() plots directly onto
        # the rendered page and has verified line up with the real ink.
        # page_x is always the left-to-right (time) axis and page_y the
        # vertical (amplitude) axis, regardless of source rotation.
        # (Previously this sorted by an unflipped raw axis instead, which
        # for rotation=90 pages (UMFCD/IMSP) is the mirror image of
        # page_x - producing a time-reversed CSV even though the overlay,
        # which did use the real transform, looked correct.)
        order = np.argsort(page_x)
        time_axis = page_x[order]
        amp_axis = page_y[order]

        t0 = time_axis[0]
        amp_baseline = np.median(amp_axis)

        for ta, aa in zip(time_axis, amp_axis):
            t = (ta - t0) * s_per_pt
            mv = (amp_baseline - aa) * mV_per_pt
            samples.append((lead, round(float(t), 5), round(float(mv), 5)))

    return samples


def write_csv(samples, out_path):
    with open(out_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["lead", "time_s", "amplitude_mV"])
        w.writerows(samples)


def save_overlay(pdf_path, layout, out_path, dpi=150, min_segments=MIN_SEGMENTS, page_index=0):
    """Render the page and draw each detected trace on top in its
    assigned lead's color, for visual sanity-checking - the same
    diagnostic technique used to find and verify every fix in this
    module. Uses the exact same detection as extract_vector_ecg() via
    _detect_leads(), so the overlay can never disagree with the CSV
    about which trace is which lead."""
    page, to_page_xy, _, traces, lead_map = _detect_leads(
        pdf_path, layout, min_segments, page_index)

    scale = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale))
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)

    leads = sorted(set(lead_map.values()))
    colors = matplotlib.colormaps["tab20"].resampled(max(len(leads), 1))
    color_of = {lead: colors(i) for i, lead in enumerate(leads)}

    fig, ax = plt.subplots(figsize=(pix.width / 100, pix.height / 100), dpi=100)
    ax.imshow(img)
    for d in traces:
        lead = lead_map[id(d)]
        raw_pts = _trace_points(d)
        if len(raw_pts) == 0:
            continue
        page_x, page_y = to_page_xy(raw_pts[:, 0], raw_pts[:, 1])
        px, py = page_x * scale, page_y * scale
        order = np.argsort(page_x)
        ax.plot(px[order], py[order], color=color_of[lead], linewidth=0.8, label=lead)

    handles, labels = ax.get_legend_handles_labels()
    by_label = dict(zip(labels, handles))
    ax.legend(by_label.values(), by_label.keys(), loc="upper right",
              fontsize=6, ncol=2, framealpha=0.8)
    ax.axis("off")
    plt.tight_layout(pad=0)
    plt.savefig(out_path, dpi=100)
    plt.close(fig)


def run(pdf_path, layout, out_prefix, mm_per_s=25.0, mm_per_mV=10.0, dpi=150, page_index=0,
        make_overlay=True):
    """Convenience entry point: extracts, then writes
    '{out_prefix}_signals.csv' and, if make_overlay, '{out_prefix}_overlay.png'
    side by side. Returns the extracted samples."""
    samples = extract_vector_ecg(pdf_path, layout, mm_per_s=mm_per_s, mm_per_mV=mm_per_mV,
                                  page_index=page_index)
    write_csv(samples, f"{out_prefix}_signals.csv")
    if make_overlay:
        save_overlay(pdf_path, layout, f"{out_prefix}_overlay.png", dpi=dpi, page_index=page_index)
    return samples


def extract_vector_ecg_multipage(pdf_path, pages, mm_per_s=25.0, mm_per_mV=10.0):
    """For a set of pages that are physically one continuous recording
    split across pages purely due to page-width limits (e.g. AUTH Sample
    4's 50mm/s pages, where I/II/III/aVR/aVL/aVF span pages 0-1 and
    V1-V6 span pages 2-3 - confirmed NOT duplicates: point-by-point
    comparison showed most points differ, and each page's own physical
    width already converts to ~5s at that file's mm_per_s, 2 pages =
    ~10s matching the report's own "2x10s" title), concatenate them into
    ONE continuous timeline per lead instead of each page resetting to
    t=0 under the same lead name.

    pages: list of (layout, page_index) tuples, in chronological order.
    All pages must share the same lead-name set (this is NOT checked
    automatically - passing pages with different leads would silently
    interleave unrelated leads' timelines).

    Each page's time axis is offset by the running total of the actual
    extracted duration of the pages before it (that page's own max
    sample time) PLUS one sample interval. Without the extra interval,
    each page's first sample (t=0) landed on the previous page's last
    timestamp, duplicating one timestamp per lead at every page seam.
    """
    all_samples = []
    offset = 0.0
    for layout, page_index in pages:
        samples = extract_vector_ecg(pdf_path, layout, mm_per_s=mm_per_s,
                                      mm_per_mV=mm_per_mV, page_index=page_index)
        page_max_t = max((t for _, t, _ in samples), default=0.0)
        all_samples.extend((lead, round(t + offset, 5), mv) for lead, t, mv in samples)
        # one sample interval = median positive time step within a lead
        by_lead = {}
        for lead, t, _ in samples:
            by_lead.setdefault(lead, []).append(t)
        steps = [d for ts in by_lead.values() for d in np.diff(ts) if d > 0]
        dt = float(np.median(steps)) if steps else 0.0
        offset += page_max_t + dt
    return all_samples


def run_multipage(pdf_path, pages, out_prefix, mm_per_s=25.0, mm_per_mV=10.0, dpi=150,
                   make_overlay=True):
    """Writes ONE combined '{out_prefix}_signals.csv' spanning all pages
    (see extract_vector_ecg_multipage), plus, if make_overlay, a SEPARATE
    '{out_prefix}_page{N}_overlay.png' for each individual page (overlays
    stay per-page, since each maps to one physical PDF page - only the
    CSV is stitched into a single continuous lead)."""
    samples = extract_vector_ecg_multipage(pdf_path, pages, mm_per_s=mm_per_s, mm_per_mV=mm_per_mV)
    write_csv(samples, f"{out_prefix}_signals.csv")
    if make_overlay:
        for layout, page_index in pages:
            save_overlay(pdf_path, layout, f"{out_prefix}_page{page_index}_overlay.png",
                         dpi=dpi, page_index=page_index)
    return samples
