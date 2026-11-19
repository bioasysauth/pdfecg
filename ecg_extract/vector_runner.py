"""Run the vector engine (scripts/) on ONE PDF, choosing the report layout automatically when it is unambiguous.

This reproduces what the vector engine's original batch driver did for each file of a fixed sample list (same functions,
same parameters, same output layout), but for any PDF and with the layout selected by the caller or detected here. The
engine itself is not modified.
"""
import os

import pymupdf

import vector_ecg_unified as V          # scripts/ is on sys.path (see ecg_extract/__init__.py)
import vector_helpers as D              # calibration / metadata / report helpers

# Layouts that describe a whole single-page report.
SINGLE_PAGE_LAYOUTS = ("umfcd", "imsp", "auth_sample1", "auth_sample2", "auth_sample3", "mac600")

# Multi-page reports: one source PDF -> parent folder, one subfolder per lead group. Mirrors the
# original batch driver's table. (subgroup name, [(layout, page index), ...], fallback mm/s when the text has none)
MULTIPAGE_FORMATS = {
    "auth_4_pages": {
        "pages": 4,
        "subgroups": [
            ("limb", [("auth_sample4", 0), ("auth_sample4", 1)], 50.0),
            ("precordial", [("auth_sample4_v", 2), ("auth_sample4_v", 3)], 50.0),
        ],
    },
    "auth_2_pages": {
        "pages": 2,
        "subgroups": [
            ("limb", [("auth_sample5", 0)], 25.0),
            ("precordial", [("auth_sample5_v", 1)], 25.0),
        ],
    },
}
MULTIPAGE_TEXT_HINT = "2 x 10s"        # printed on page 1 of both multi-page AUTH formats


def _passes(pdf_path, layout_key, page_index=0):
    """True if the layout's strict group-shape check accepts that page (a mismatch raises in the engine)."""
    try:
        V._detect_leads(pdf_path, layout_key, page_index=page_index)
        return True
    except Exception:
        return False


def choose_layout(pdf_path):
    """Returns ('single', layout_key) or ('multipage', format_key). Raises ValueError when not unambiguous."""
    with pymupdf.open(pdf_path) as doc:
        n_pages, text0 = len(doc), doc[0].get_text()
    if n_pages > 1:
        matches = [k for k, f in MULTIPAGE_FORMATS.items()
                   if f["pages"] == n_pages and MULTIPAGE_TEXT_HINT in text0
                   and all(_passes(pdf_path, lay, pg) for _, pages, _ in f["subgroups"] for lay, pg in pages)]
        if len(matches) == 1:
            return "multipage", matches[0]
        raise ValueError(f"{n_pages}-page vector PDF matches {len(matches)} known multi-page formats {matches}; "
                         f"known: {sorted(MULTIPAGE_FORMATS)}. Use --layout to choose, or add a format.")
    cands = [k for k in SINGLE_PAGE_LAYOUTS if _passes(pdf_path, k, 0)]
    if len(cands) == 1:
        return "single", cands[0]
    hint = ""
    if not cands and V.uses_merged_rows(pdf_path):
        # Recognized the DRAWING TECHNIQUE (one polyline per row, cut at separator tick marks - see
        # mac600) but not this report's specific row/column shape or lead names: a likely new vendor
        # using the same convention, not a PDF with no vector traces at all. Never guesses the lead
        # names themselves - that still needs a human to add a LAYOUTS entry (see mac600 for the
        # pattern: groups/rhythm plus "merged_rows": True).
        hint = (" This PDF appears to use the same one-polyline-per-row drawing technique as the "
                "'mac600' layout (see scripts/vector_ecg_unified.py), but its row/column shape or lead "
                "names don't match any registered layout of that kind. If this is a new vendor, add a "
                'LAYOUTS entry with "merged_rows": True and the correct lead names - do not guess them.')
    raise ValueError(f"single-page vector PDF matches {len(cands)} known layouts {cands}; choose with --layout "
                     f"({', '.join(SINGLE_PAGE_LAYOUTS)}), or add a layout to scripts/vector_ecg_unified.py.{hint}")


def run_single(pdf_path, layout_key, out_root, make_png=True):
    base = os.path.splitext(os.path.basename(pdf_path))[0]
    out_dir = os.path.join(out_root, base)
    os.makedirs(out_dir, exist_ok=True)
    prefix = os.path.join(out_dir, base)
    mm_per_s, mm_per_mV, calib_note = D._detect_calibration(pdf_path, 0, fallback_s=25.0)
    try:
        samples = V.run(pdf_path, layout_key, prefix, mm_per_s=mm_per_s, mm_per_mV=mm_per_mV, make_overlay=make_png)
        status = "OK"
    except Exception as e:                  # the engine raises a clear message on a layout mismatch
        status, samples = f"EXCEPTION: {type(e).__name__}: {e}", []
    meta_status = D._write_metadata(pdf_path, os.path.basename(pdf_path), [layout_key], [0], mm_per_s,
                                    prefix + "_metadata.json")
    D._report(base, layout_key, samples, status, prefix, make_png)
    if calib_note:
        print(f"    calibration: {calib_note}")
    if meta_status != "OK":
        print(f"    metadata: {meta_status}")
    if status != "OK":
        raise SystemExit(status)
    return {"mode": "vector", "layout": layout_key, "out_dir": out_dir, "samples": len(samples),
            "csv": [prefix + "_signals.csv"], "metadata": prefix + "_metadata.json"}


def run_multipage(pdf_path, format_key, out_root, make_png=True):
    fmt = MULTIPAGE_FORMATS[format_key]
    parent_name = os.path.splitext(os.path.basename(pdf_path))[0]
    parent_dir = os.path.join(out_root, parent_name)
    os.makedirs(parent_dir, exist_ok=True)
    all_layout_keys, all_pages, csvs = [], [], []
    first_mm_per_s, total = None, 0
    for subgroup_name, pages, fallback_mm_per_s in fmt["subgroups"]:
        out_dir = os.path.join(parent_dir, subgroup_name)
        os.makedirs(out_dir, exist_ok=True)
        prefix = os.path.join(out_dir, f"{parent_name}_{subgroup_name}")
        mm_per_s, mm_per_mV, calib_note = D._detect_calibration(pdf_path, pages[0][1], fallback_s=fallback_mm_per_s)
        if first_mm_per_s is None:
            first_mm_per_s = mm_per_s
        try:
            samples = V.run_multipage(pdf_path, pages, prefix, mm_per_s=mm_per_s, mm_per_mV=mm_per_mV,
                                      make_overlay=make_png)
            status = "OK"
        except Exception as e:
            status, samples = f"EXCEPTION: {type(e).__name__}: {e}", []
        label = "+".join(f"{lay}p{idx}" for lay, idx in pages)
        D._report(f"{parent_name}/{subgroup_name}", label, samples, status, prefix, make_png)
        if calib_note:
            print(f"    calibration: {calib_note}")
        if status != "OK":
            raise SystemExit(status)
        total += len(samples)
        csvs.append(prefix + "_signals.csv")
        for lay, idx in pages:
            all_layout_keys.append(lay)
            all_pages.append(idx)
    meta_path = os.path.join(parent_dir, f"{parent_name}_metadata.json")
    meta_status = D._write_metadata(pdf_path, os.path.basename(pdf_path), list(dict.fromkeys(all_layout_keys)),
                                    all_pages, first_mm_per_s, meta_path)
    if meta_status != "OK":
        print(f"{parent_name}: metadata: {meta_status}")
    return {"mode": "vector", "layout": format_key, "out_dir": parent_dir, "samples": total, "csv": csvs,
            "metadata": meta_path}


def run(pdf_path, out_root, layout="auto", make_png=True):
    """Run the vector engine on one PDF. layout: 'auto', a single-page layout key, or a multi-page format key."""
    if not V.has_vector_traces(pdf_path):
        raise ValueError("this PDF has no vector ECG traces, so the vector engine cannot read it. If it is a scanned "
                         "image, use --mode raster (or leave --mode auto).")
    if layout == "auto":
        kind, key = choose_layout(pdf_path)
    elif layout in MULTIPAGE_FORMATS:
        kind, key = "multipage", layout
    elif layout in V.LAYOUTS:
        kind, key = "single", layout
    else:
        raise ValueError(f"unknown layout {layout!r}; choose from {list(V.LAYOUTS) + list(MULTIPAGE_FORMATS)}")
    print(f"vector engine: layout {key!r} ({'chosen automatically' if layout == 'auto' else 'given'})")
    return run_single(pdf_path, key, out_root, make_png) if kind == "single" else \
        run_multipage(pdf_path, key, out_root, make_png)
