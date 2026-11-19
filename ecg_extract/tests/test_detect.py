"""Tests for ecg_extract's decisions, on synthetic PDFs (no patient data needed).

Run: python -m ecg_extract.tests.test_detect
"""
import os
import tempfile

import cv2
import numpy as np
import pymupdf

from ecg_extract.detect import detect_mode
from ecg_extract import vector_runner


def _png(w=400, h=300, seed=0):
    img = np.random.default_rng(seed).integers(0, 255, (h, w, 3), dtype=np.uint8)
    return cv2.imencode(".png", img)[1].tobytes()


def make_pdf(path, vector_traces=0, images=0):
    """A page with `vector_traces` long black polylines (like drawn ECG leads) and `images` embedded images."""
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    for k in range(vector_traces):
        pts = [(40 + i * 0.5, 80 + 60 * k + (i % 7)) for i in range(700)]      # 699 line segments each
        shape = page.new_shape()
        shape.draw_polyline(pts)
        shape.finish(color=(0, 0, 0), closePath=False)
        shape.commit()
    for k in range(images):
        page.insert_image(pymupdf.Rect(20 + 10 * k, 20, 220 + 10 * k, 160), stream=_png(seed=k))
    doc.save(path)
    doc.close()


def make_merged_row_pdf(path, n_rows=3, leads_per_row=4, rhythm=True):
    """n_rows rows, each ONE continuous polyline of leads_per_row concatenated "leads", plus (if
    rhythm) 1 more full-width "rhythm" row - with separator tick marks (single short line segments,
    leads_per_row - 1 of them) over the lead-rows only, mirroring the GE MAC600/12SL structure
    confirmed on a real report (no patient data: all synthetic). Defaults match mac600's own 3x4+
    rhythm shape; other (n_rows, leads_per_row) combinations are used to check that the split/refuse
    logic generalizes to an UNREGISTERED shape instead of being hardcoded to mac600's."""
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    x0, row_width, n = 50.0, 700.0, 800  # n > MIN_SEGMENTS(500)
    seps = [x0 + row_width * k / leads_per_row for k in range(1, leads_per_row)]
    total_rows = n_rows + (1 if rhythm else 0)
    for row in range(total_rows):
        y0 = 80 + row * 100
        # a real row's own drawn y-range comfortably CONTAINS its separator ticks (confirmed on the
        # real file: tick y=[222.5,247.3] inside row y=[206.6,255.5]) - 40pt of amplitude here so a
        # tick can be a proper subset of it, not just a handful of points like make_pdf()'s traces
        pts = [(x0 + row_width * i / (n - 1), y0 + (i % 40)) for i in range(n)]
        shape = page.new_shape()
        shape.draw_polyline(pts)
        shape.finish(color=(0, 0, 0), closePath=False)
        shape.commit()
        if row < n_rows:  # the rhythm row (if any), always last, gets no column separators
            for sx in seps:
                shape = page.new_shape()
                shape.draw_line((sx, y0 + 5), (sx, y0 + 35))
                shape.finish(color=(0, 0, 0), closePath=False)
                shape.commit()
    doc.save(path)
    doc.close()


def make_per_lead_grid_pdf(path, n_groups=3, leads_per_group=4, rhythm=True):
    """The NORMAL convention (auth_sample1/2's own shape): n_groups rows of leads_per_group SEPARATE
    narrow polylines each - one per lead, never merged, no tick marks - plus one full-width rhythm
    polyline if rhythm. Defaults match mac600's group shape exactly. Used to check the OTHER direction
    of the mac600/auth_sample2 ambiguity: a real regression was a per-lead PDF that never needed the
    tick-mark split ALSO matching mac600, just because _assign_names only checks shape, not whether a
    split actually happened - see _detect_leads's merged_rows handling."""
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    col_width, gap, n = 150.0, 20.0, 700
    for row in range(n_groups):
        y0 = 80 + row * 100
        for col in range(leads_per_group):
            x0 = 50 + col * (col_width + gap)
            pts = [(x0 + col_width * i / (n - 1), y0 + (i % 40)) for i in range(n)]
            shape = page.new_shape()
            shape.draw_polyline(pts)
            shape.finish(color=(0, 0, 0), closePath=False)
            shape.commit()
    if rhythm:
        y0 = 80 + n_groups * 100
        pts = [(50 + 700.0 * i / (n - 1), y0 + (i % 40)) for i in range(n)]
        shape = page.new_shape()
        shape.draw_polyline(pts)
        shape.finish(color=(0, 0, 0), closePath=False)
        shape.commit()
    doc.save(path)
    doc.close()


def main():
    with tempfile.TemporaryDirectory() as d:
        p = lambda n: os.path.join(d, n)

        # the OTHER direction of the ambiguity: a normal per-lead PDF whose shape happens to match
        # mac600's template exactly must still never pass as mac600, since it never needed (and
        # doesn't have the tick marks for) the merged-row split
        make_per_lead_grid_pdf(p("per_lead_grid.pdf"))
        assert vector_runner._passes(p("per_lead_grid.pdf"), "mac600") is False, \
            "a normal per-lead PDF must not pass for mac600 just because its shape happens to match"

        # a vendor that draws one polyline per printed ROW (not per lead), split at separator tick
        # marks; must be detected as vector, auto-choose "mac600", and never ambiguously also match
        # auth_sample2 even though the split groups end up the same shape (see LAYOUTS["mac600"]'s
        # merged_rows flag, which scopes the split to this layout alone)
        make_merged_row_pdf(p("mac600.pdf"))
        assert detect_mode(p("mac600.pdf"))[0] == "vector"
        assert vector_runner.choose_layout(p("mac600.pdf")) == ("single", "mac600")
        assert vector_runner._passes(p("mac600.pdf"), "mac600") is True
        assert vector_runner._passes(p("mac600.pdf"), "auth_sample2") is False, \
            "a merged-row PDF must not also pass for a same-shaped layout that doesn't declare merged_rows"

        # a DIFFERENT merged-row shape (2 rows x 3 "leads" here, not mac600's 3x4) must be recognized
        # as using the same drawing TECHNIQUE, refused (never guessed), and told apart from a PDF with
        # no vector traces at all - this is the generalization check: the mechanism must not be
        # hardcoded to mac600's specific row/column count
        import vector_ecg_unified as V
        make_merged_row_pdf(p("other_shape.pdf"), n_rows=2, leads_per_row=3, rhythm=False)
        assert V.uses_merged_rows(p("other_shape.pdf")) is True
        try:
            vector_runner.choose_layout(p("other_shape.pdf"))
        except ValueError as e:
            assert "one-polyline-per-row drawing technique" in str(e), e
            assert "do not guess them" in str(e), e
        else:
            raise AssertionError("an unregistered merged-row shape must be refused, not silently mapped to mac600")

        make_pdf(p("vector.pdf"), vector_traces=6)
        assert detect_mode(p("vector.pdf"))[0] == "vector"

        # the case a naive "exactly one image => raster" rule gets wrong: a vector report that also embeds an image
        make_pdf(p("vector_plus_image.pdf"), vector_traces=6, images=1)
        mode, facts = detect_mode(p("vector_plus_image.pdf"))
        assert mode == "vector" and facts["images_on_page0"] == 1, "vector report with an embedded image misrouted"

        make_pdf(p("scan.pdf"), images=1)
        assert detect_mode(p("scan.pdf"))[0] == "raster"

        for name, kw in (("blank.pdf", {}), ("two_images.pdf", {"images": 2})):
            make_pdf(p(name), **kw)
            try:
                detect_mode(p(name))
            except ValueError as e:
                assert "--mode" in str(e), "the refusal should tell the user how to override"
            else:
                raise AssertionError(f"{name}: should have been refused, not guessed")

        # an unknown vector layout must be refused, never mapped onto the nearest known one
        try:
            vector_runner.choose_layout(p("vector.pdf"))
        except ValueError as e:
            assert "matches 0 known layouts" in str(e), e
        else:
            raise AssertionError("a vector PDF that fits no known layout must be refused")
    test_flags()
    print("ALL OK")


def test_flags():
    """--vector / --raster are shorthands for --mode; they cannot be combined with each other or with --mode."""
    from ecg_extract.__main__ import build_parser, resolve_mode
    P = build_parser()
    assert resolve_mode(P.parse_args(["a.pdf", "out"])) == "auto"
    assert resolve_mode(P.parse_args(["a.pdf", "out", "--vector"])) == "vector"
    assert resolve_mode(P.parse_args(["a.pdf", "out", "--raster"])) == "raster"
    assert resolve_mode(P.parse_args(["a.pdf", "out", "--mode", "raster"])) == "raster"
    import contextlib
    import io
    for bad in (["--vector", "--raster"], ["--vector", "--mode", "raster"]):
        try:
            with contextlib.redirect_stderr(io.StringIO()):      # argparse prints its usage error; keep the run quiet
                P.parse_args(["a.pdf", "out"] + bad)
        except SystemExit:
            continue
        raise AssertionError(f"{bad} should be rejected")


if __name__ == "__main__":
    main()
