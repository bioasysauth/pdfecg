"""Decide how a PDF is processed: vector engine (scripts/) or raster engine (raster_ecg/)."""
import pymupdf

import vector_ecg_unified as V          # scripts/ is on sys.path (see ecg_extract/__init__.py)


def describe(pdf_path):
    """Facts about page 0 used for the decision."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[0]
        return {
            "pages": len(doc),
            "images_on_page0": len(page.get_images(full=True)),
            "drawings_on_page0": len(page.get_drawings()),
            "vector_traces": bool(V.has_vector_traces(pdf_path)),
        }


def detect_mode(pdf_path):
    """Returns ('vector' | 'raster', facts). Raises ValueError (with the facts) when it is neither.

    The vector test comes FIRST and is not "has no image": some vector reports (UMFCD) also embed one image, so
    'exactly one image' alone would send them to the raster engine. A report counts as vector only if its page has
    several long black drawn polylines (the ECG leads). A raster scan has no such drawing and exactly one embedded
    image (what the raster loader requires).
    """
    facts = describe(pdf_path)
    if facts["vector_traces"]:
        return "vector", facts
    if facts["images_on_page0"] == 1:
        return "raster", facts
    raise ValueError(
        "cannot tell how to process this PDF: it has no vector ECG traces and "
        f"{facts['images_on_page0']} embedded image(s) on page 1 (a raster scan needs exactly one). "
        f"Facts: {facts}. Pass --mode vector or --mode raster to override.")
