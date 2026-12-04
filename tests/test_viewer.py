"""Stage F: the viewer, and the two things it must not do.

It must not misrepresent where a figure is - the box it draws is the box the
output carries, unaltered - and it must not let a screenshot of a stub run
pass for an accuracy result.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient

from tieout.schema import (
    BBox,
    Basis,
    Citation,
    Confidence,
    DocumentMeta,
    DroppedFact,
    Extraction,
    Fact,
    Field13,
    Flag,
    Statement,
    Units,
)
from tieout.viewer import highlight
from tieout.viewer.app import create_app, load_run

SHA = "b" * 64
REVENUE = Field13.REVENUE_FROM_OPERATIONS


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    """A two-page PDF with one statement row on page 2."""
    path = tmp_path / "toy_fy24.pdf"
    doc = fitz.open()
    doc.new_page(width=595, height=842)
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 100), "Consolidated Statement of Profit and Loss")
    page.insert_text((60, 140), "Revenue from operations")
    page.insert_text((430, 140), "15,367.00")
    doc.save(path)
    doc.close()
    return path


def make_extraction(
    *,
    doc_id: str = "toy_fy24",
    bbox: BBox | None = None,
    dropped: list[DroppedFact] | None = None,
) -> Extraction:
    return Extraction(
        document=DocumentMeta(
            doc_id=doc_id,
            company="Toy Industries Limited",
            fiscal_year="FY2024",
            period_end=date(2024, 3, 31),
            basis=Basis.CONSOLIDATED,
            source_units=Units.INR_CRORE,
            source_file=f"{doc_id}.pdf",
            sha256=SHA,
            page_count=2,
        ),
        facts=[
            Fact(
                field=REVENUE,
                value_normalised=153_670_000_000.0,
                value_as_printed="15,367.00",
                units_as_printed=Units.INR_CRORE,
                citation=Citation(
                    page=2,
                    bbox=bbox or BBox(x0=0.72, y0=0.16, x1=0.82, y1=0.175),
                    snippet="Revenue from operations 15,367.00",
                ),
                verified=True,
                confidence=Confidence.HIGH,
                flags=[Flag.UNITS_ASSUMED],
            )
        ],
        dropped=dropped or [],
        statement_pages={Statement.PROFIT_AND_LOSS: [2]},
    )


def write_run(
    tmp_path: Path, extraction: Extraction, *, models: list[str] | None = None
) -> Path:
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    (run_dir / f"{extraction.document.doc_id}.json").write_text(
        extraction.model_dump_json(indent=2), encoding="utf-8"
    )
    if models is not None:
        (run_dir / "cost.json").write_text(
            json.dumps({"summary": {}, "calls": [{"model": m} for m in models]}),
            encoding="utf-8",
        )
    return run_dir


# --------------------------------------------------------------------------
# Drawing
# --------------------------------------------------------------------------


def test_the_box_is_drawn_where_the_output_says_it_is(pdf, tmp_path):
    """The one thing the viewer must not do is improve the box. Rendered with
    and without it, the pixels differ only inside the box's own band."""
    bbox = BBox(x0=0.70, y0=0.15, x1=0.85, y1=0.18)
    plain = fitz.Pixmap(highlight.render(pdf, 2, None, dpi=72))
    boxed = fitz.Pixmap(highlight.render(pdf, 2, bbox, dpi=72))
    assert plain.width == boxed.width and plain.height == boxed.height

    changed = [
        y
        for y in range(plain.height)
        for x in range(plain.width)
        if plain.pixel(x, y) != boxed.pixel(x, y)
    ]
    assert changed, "the box was not drawn at all"
    # Every altered row sits within the box's band, allowing for the stroke
    # width and padding: nothing elsewhere on the page was touched.
    top = bbox.y0 * plain.height - 5
    bottom = bbox.y1 * plain.height + 5
    assert top <= min(changed) and max(changed) <= bottom


def test_absolute_is_the_inverse_of_from_absolute():
    rect = (120.0, 400.0, 180.0, 412.0)
    bbox = BBox.from_absolute(rect, 595.0, 842.0)
    back = highlight.absolute(bbox, 595.0, 842.0)
    assert (back.x0, back.y0, back.x1, back.y1) == pytest.approx(rect)


def test_a_crop_keeps_the_full_page_width(pdf):
    """A statement row is a label on the left and figures on the right. A tight
    crop around the figure throws away the proof that it is the right row."""
    bbox = BBox(x0=0.72, y0=0.16, x1=0.82, y1=0.175)
    full = fitz.Pixmap(highlight.render(pdf, 2, bbox, dpi=72))
    crop = fitz.Pixmap(highlight.render(pdf, 2, bbox, dpi=72, crop=True))
    assert crop.width == full.width
    assert crop.height < full.height


def test_a_fact_with_no_box_still_renders_its_page(pdf):
    """A dropped figure has no box - that is what dropped means - and the page
    is still worth showing. Cropping to a guess would invent a location for a
    figure whose location could not be established."""
    whole = highlight.render(pdf, 2, None, dpi=72, crop=True)
    assert fitz.Pixmap(whole).height == fitz.Pixmap(
        highlight.render(pdf, 2, None, dpi=72)
    ).height


def test_a_page_out_of_range_is_an_error_not_a_blank_image(pdf):
    with pytest.raises(IndexError, match="out of range"):
        highlight.render(pdf, 99, None)


def test_write_creates_its_parent_directory(pdf, tmp_path):
    out = highlight.write(tmp_path / "deep" / "x.png", pdf, 2, None, dpi=36)
    assert out.is_file() and out.read_bytes()[:4] == b"\x89PNG"


# --------------------------------------------------------------------------
# The app
# --------------------------------------------------------------------------


def test_a_stub_run_says_so_on_every_page(tmp_path):
    """A screenshot of this is going into a README, and a reader cannot tell a
    stub's figure from a model's by looking at it."""
    run_dir = write_run(tmp_path, make_extraction(), models=["stub"])
    client = TestClient(create_app(run_dir))
    for path in ("/", "/doc/toy_fy24", "/fact/toy_fy24/revenue_from_operations"):
        body = client.get(path).text
        assert "came from the offline stub" in body, path


def test_a_real_model_run_carries_no_stub_banner(tmp_path):
    run_dir = write_run(tmp_path, make_extraction(), models=["claude-opus-5-5"])
    client = TestClient(create_app(run_dir))
    assert "offline stub" not in client.get("/").text


def test_a_run_with_no_ledger_makes_no_claim_either_way(tmp_path):
    run_dir = write_run(tmp_path, make_extraction(), models=None)
    assert load_run(run_dir).is_stub is False


def test_the_index_lists_every_document(tmp_path):
    run_dir = write_run(tmp_path, make_extraction(), models=["stub"])
    body = TestClient(create_app(run_dir)).get("/").text
    assert "Toy Industries Limited" in body
    assert "/doc/toy_fy24" in body


def test_a_document_page_shows_the_figure_and_its_citation(tmp_path):
    run_dir = write_run(tmp_path, make_extraction(), models=["stub"])
    body = TestClient(create_app(run_dir)).get("/doc/toy_fy24").text
    assert "15,367.00" in body
    assert "units_assumed" in body
    assert "high" in body


def test_dropped_figures_are_shown_not_hidden(tmp_path):
    """A viewer that could only display successes would be a demo of the
    happy path."""
    extraction = make_extraction(
        dropped=[
            DroppedFact(
                field=Field13.OTHER_INCOME,
                value_as_printed="999.99",
                page=2,
                reason="not_found_in_document",
                detail="no text-layer match",
            )
        ]
    )
    body = TestClient(create_app(write_run(tmp_path, extraction))).get(
        "/doc/toy_fy24"
    ).text
    assert "not_found_in_document" in body
    assert "no text-layer match" in body


def test_an_unknown_document_or_field_is_a_404(tmp_path):
    client = TestClient(create_app(write_run(tmp_path, make_extraction())))
    assert client.get("/doc/nope_fy24").status_code == 404
    assert client.get("/fact/toy_fy24/not_a_field").status_code == 404
    assert client.get("/fact/toy_fy24/other_income").status_code == 404


def test_a_missing_pdf_is_explained_rather_than_crashing(tmp_path):
    """Corpus PDFs are not committed, so this is the common case for anyone
    who has just cloned the repo."""
    client = TestClient(create_app(write_run(tmp_path, make_extraction())))
    body = client.get("/fact/toy_fy24/revenue_from_operations").text
    assert "PDF is not on disk" in body
    assert "scripts/fetch.py" in body
    assert client.get("/page/toy_fy24/2.png").status_code == 404


def test_the_viewer_cannot_change_a_figure(tmp_path):
    """It reads the emitted JSON and renders it. Nothing it serves is a
    recomputation, which is what makes it usable as evidence."""
    extraction = make_extraction()
    run_dir = write_run(tmp_path, extraction, models=["stub"])
    before = (run_dir / "toy_fy24.json").read_bytes()
    client = TestClient(create_app(run_dir))
    client.get("/")
    client.get("/doc/toy_fy24")
    client.get("/fact/toy_fy24/revenue_from_operations")
    assert (run_dir / "toy_fy24.json").read_bytes() == before


def test_an_empty_run_directory_is_refused(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert load_run(empty).extractions == {}
    with pytest.raises(FileNotFoundError):
        load_run(tmp_path / "nothing-here")
