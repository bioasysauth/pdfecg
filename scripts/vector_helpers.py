"""
vector_helpers.py - helper functions used by the single entry point (ecg_extract) when it runs the vector engine:
calibration detection from the PDF's own text, metadata writing, a per-lead summary and the signals plot.
"""
import collections

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from ecg_metadata import build_metadata, write_metadata_json, get_page_lines, detect_declared_calibration


def plot_signals(samples, out_path):
    by_lead = collections.defaultdict(list)
    for lead, t, mv in samples:
        by_lead[lead].append((t, mv))
    leads = sorted(by_lead.keys())
    ncols = 3
    nrows = (len(leads) + ncols - 1) // ncols
    fig, axes = plt.subplots(nrows, ncols, figsize=(4.5 * ncols, 2.2 * nrows), squeeze=False)
    for ax, lead in zip(axes.flat, leads):
        pts = sorted(by_lead[lead])
        ax.plot([p[0] for p in pts], [p[1] for p in pts], "r-", linewidth=0.8)
        ax.set_title(lead, fontsize=9)
        ax.axhline(0, color="gray", linewidth=0.3)
    for ax in axes.flat[len(leads):]:
        ax.axis("off")
    plt.tight_layout()
    plt.savefig(out_path, dpi=110)
    plt.close(fig)
    return by_lead


def _report(base, label, samples, status, prefix, make_png):
    line = f"{base} [{label}]: status={status}, samples={len(samples)}"
    if samples:
        by_lead = collections.defaultdict(list)
        for lead, t, mv in samples:
            by_lead[lead].append((t, mv))
        if make_png:
            plot_signals(samples, prefix + "_signals_plot.png")
        lead_summary = ", ".join(
            f"{l}(n={len(by_lead[l])})" for l in sorted(by_lead)
        )
        line += f"\n    {lead_summary}"
    print(line)


def _detect_calibration(pdf_path, page_index, fallback_s, fallback_mv=10.0):
    """Reads the PDF's own declared calibration from its text layer and
    returns (used_s, used_mv, note).

    mm_per_s: auto-detection DRIVES extraction (falls back to the hardcoded
    value, loudly, only if nothing was found) - safe because mm_per_s has
    never varied by lead-group/block on any file seen so far.

    mm_per_mV: auto-detection only CONFIRMS the fallback - extraction
    always uses `fallback_mv`, and a detected value that disagrees is
    reported but NOT applied. This is deliberate: at least one file
    (one UMFCD file) prints a different mm/mV for its rhythm strip than its
    main 12-lead grid, and get_text()'s reading order can surface either
    one first - trusting whichever appears first would silently apply the
    wrong gain to the main leads. Per-block gain handling is a real,
    separate design question, paused pending the user's decision - do not
    let mm_per_mV auto-detection drive extraction until that's resolved.
    """
    lines, _ = get_page_lines(pdf_path, page_index)
    detected_s, detected_mv = detect_declared_calibration(lines)

    notes = []
    used_s = fallback_s
    if detected_s is None:
        notes.append(f"mm_per_s NOT DETECTED from text - fell back to hardcoded {fallback_s}mm/s")
    else:
        used_s = detected_s
        if abs(detected_s - fallback_s) > 1e-6:
            notes.append(f"mm_per_s detected {detected_s} DIFFERS from previous hardcoded {fallback_s} - using detected value")

    used_mv = fallback_mv
    if detected_mv is not None and abs(detected_mv - fallback_mv) > 1e-6:
        notes.append(f"mm_per_mV detected {detected_mv} DIFFERS from expected {fallback_mv} - "
                     f"NOT applied (per-block gain question still open), kept {fallback_mv}")

    return used_s, used_mv, ("; ".join(notes) if notes else None)


def _write_metadata(pdf_path, rel, layout_keys, pages, mm_per_s, out_path):
    try:
        meta = build_metadata(pdf_path, layout_keys, pages,
                               mm_per_s_used=mm_per_s, mm_per_mV_used=10.0,
                               source_pdf_rel=rel)
        write_metadata_json(meta, out_path)
        return "OK"
    except Exception as e:
        return f"EXCEPTION: {type(e).__name__}: {e}"
