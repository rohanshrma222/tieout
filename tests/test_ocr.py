"""Tests for the OCR fallback.

Tesseract is a system binary and is not installed in this project's
environment, so these tests inject a fake engine. That is a real limitation
and it is stated in ``notes/stage-d.md`` rather than hidden behind a skip
marker: the *logic* around OCR is tested, the engine is not, and no scanned
filing has ever been through this path.
"""

from __future__ import annotations

import pytest

from tieout.ingest import Page
from tieout.ocr import DEFAULT_DPI, OcrEngine, TesseractEngine, available_engine, ocr_page


class FixedEngine:
    name = "fixed"

    def __init__(self, found):
        self.found = found

    def words(self, image_path):
        return self.found


def _blank_page() -> Page:
    return Page(number=3, width=595.0, height=842.0, text="", words=())


def test_pixel_boxes_become_pdf_points(tmp_path):
    """A 200 DPI raster is 2.78 px to the point, so OCR boxes must be scaled
    before anything compares them with a text layer. Getting this wrong puts
    every citation box in roughly the right shape and entirely the wrong
    place, which is the kind of error a screenshot flatters."""
    engine = FixedEngine((("1,234", 1000.0, 2000.0, 1100.0, 2030.0),))
    page = ocr_page(_blank_page(), tmp_path / "page.png", engine, dpi=DEFAULT_DPI)

    word = page.words[0]
    assert word.x0 == pytest.approx(360.0)
    assert word.x1 == pytest.approx(396.0)
    assert word.y0 == pytest.approx(720.0)
    # The page's own geometry is untouched, so a fraction of the page means
    # the same thing whichever path produced the box.
    assert (page.width, page.height) == (595.0, 842.0)
    assert page.number == 3


def test_the_dpi_actually_matters(tmp_path):
    engine = FixedEngine((("1,234", 1000.0, 2000.0, 1100.0, 2030.0),))
    at_200 = ocr_page(_blank_page(), tmp_path / "p.png", engine, dpi=200)
    at_100 = ocr_page(_blank_page(), tmp_path / "p.png", engine, dpi=100)
    assert at_100.words[0].x0 == pytest.approx(at_200.words[0].x0 * 2)


def test_the_ocr_page_has_a_text_layer_so_matching_can_proceed(tmp_path):
    engine = FixedEngine(
        (
            ("Revenue", 100.0, 500.0, 300.0, 530.0),
            ("from", 310.0, 500.0, 400.0, 530.0),
            ("operations", 410.0, 500.0, 700.0, 530.0),
            ("15,367.00", 1000.0, 500.0, 1200.0, 530.0),
        )
    )
    page = ocr_page(_blank_page(), tmp_path / "p.png", engine)
    assert page.has_text_layer
    assert "15,367.00" in page.text


def test_an_engine_returning_nothing_is_not_an_error(tmp_path):
    page = ocr_page(_blank_page(), tmp_path / "p.png", FixedEngine(()))
    assert page.words == ()
    assert not page.has_text_layer


def test_a_missing_engine_is_reported_as_none_not_raised():
    """A clean clone has no Tesseract. That must degrade to "scanned pages
    get dropped", never to a crashed run — and it is why ``--ocr`` warns
    instead of failing."""
    engine = available_engine()
    assert engine is None or isinstance(engine, TesseractEngine)


def test_the_tesseract_adapter_satisfies_the_protocol():
    # Checked structurally, so the adapter cannot drift from the interface
    # the rest of stage 4 is written against even while it is unexercised.
    assert isinstance(TesseractEngine(), OcrEngine)
    assert TesseractEngine().name == "tesseract"
