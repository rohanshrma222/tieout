"""Stage A tests: pipeline stage 1.

Built on a synthetic PDF rather than a corpus document, so the tests run on a
clean clone with no network and no 200 MB of PDFs. The corpus is exercised by
the stage-A exit gate instead (see notes/stage-a.md), not by unit tests.
"""

from __future__ import annotations

import pymupdf as fitz
import pytest

from tieout.ingest import ingest, sha256_file


@pytest.fixture
def toy_pdf(tmp_path):
    """Three pages: two with a text layer, one deliberately image-only, which
    is the shape of the scanned document in the corpus."""
    doc = fitz.open()

    page = doc.new_page(width=595, height=842)  # A4 portrait, points
    page.insert_text((72, 100), "Consolidated Statement of Profit and Loss")
    page.insert_text((72, 130), "Revenue from operations  15,367.00  13,891.00")

    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Total equity and liabilities  98,765.00")

    doc.new_page(width=595, height=842)  # blank: no text layer

    path = tmp_path / "toy.pdf"
    doc.save(path)
    doc.close()
    return path


def test_sha256_is_stable_and_content_addressed(toy_pdf, tmp_path):
    first = sha256_file(toy_pdf)
    assert len(first) == 64 and first == sha256_file(toy_pdf)

    copy = tmp_path / "renamed.pdf"
    copy.write_bytes(toy_pdf.read_bytes())
    assert sha256_file(copy) == first, "digest must follow bytes, not filename"


def test_ingest_reads_page_count_and_text(toy_pdf, tmp_path):
    doc = ingest(toy_pdf, work=tmp_path / "work", rasterise=False)
    assert doc.page_count == 3
    assert "Revenue from operations" in doc.page(1).text
    assert "Total equity and liabilities" in doc.page(2).text


def test_pages_are_one_indexed_like_citations(toy_pdf, tmp_path):
    doc = ingest(toy_pdf, work=tmp_path / "work", rasterise=False)
    assert doc.page(1).number == 1
    with pytest.raises(IndexError):
        doc.page(0)
    with pytest.raises(IndexError):
        doc.page(4)


def test_image_only_page_is_detected_as_having_no_text_layer(toy_pdf, tmp_path):
    doc = ingest(toy_pdf, work=tmp_path / "work", rasterise=False)
    assert doc.page(1).has_text_layer
    assert not doc.page(3).has_text_layer
    assert doc.text_layer_pages == 2


def test_words_carry_coordinates_so_stage_4_can_derive_a_bbox(toy_pdf, tmp_path):
    doc = ingest(toy_pdf, work=tmp_path / "work", rasterise=False)
    words = doc.page(1).words
    assert words, "no words: stage 4 would have nothing to match against"

    figure = next(w for w in words if w.text == "15,367.00")
    assert 0 < figure.x0 < figure.x1 < doc.page(1).width
    assert 0 < figure.y0 < figure.y1 < doc.page(1).height


def test_rasters_are_written_and_cached(toy_pdf, tmp_path):
    work = tmp_path / "work"
    doc = ingest(toy_pdf, work=work, dpi=100)
    first = doc.raster_path(1)
    assert first.exists() and first.stat().st_size > 0

    mtime = first.stat().st_mtime_ns
    again = ingest(toy_pdf, work=work, dpi=100)
    assert again.raster_path(1).stat().st_mtime_ns == mtime, "cache was not reused"


def test_raster_cache_is_keyed_by_dpi(toy_pdf, tmp_path):
    work = tmp_path / "work"
    low = ingest(toy_pdf, work=work, dpi=72)
    high = ingest(toy_pdf, work=work, dpi=200)
    assert low.raster_dir != high.raster_dir
    assert high.raster_path(1).stat().st_size > low.raster_path(1).stat().st_size


def test_rasterising_a_page_subset(toy_pdf, tmp_path):
    doc = ingest(toy_pdf, work=tmp_path / "work", dpi=72, pages=[2])
    assert doc.raster_path(2).exists()
    assert not doc.raster_path(1).exists()


def test_ingest_writes_a_manifest(toy_pdf, tmp_path):
    import json

    work = tmp_path / "work"
    doc = ingest(toy_pdf, work=work, rasterise=False)
    manifest = json.loads((work / doc.sha256 / "ingest.json").read_text())
    assert manifest["page_count"] == 3
    assert manifest["pages_with_text_layer"] == 2
    assert manifest["sha256"] == doc.sha256


def test_missing_pdf_fails_loudly(tmp_path):
    with pytest.raises(FileNotFoundError):
        ingest(tmp_path / "nope.pdf", work=tmp_path / "work")
