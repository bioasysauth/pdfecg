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


def main():
    with tempfile.TemporaryDirectory() as d:
        p = lambda n: os.path.join(d, n)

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
