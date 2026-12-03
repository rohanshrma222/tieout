"""Tests for the text-layer matcher.

This is the module the project's central claim rests on: a figure is only
citable if it is actually on the page. Both directions matter — it must find
figures that are there (or true facts get dropped) and must not find figures
that are not (or a fabricated number acquires a bbox and looks verified).
"""

from __future__ import annotations

import pytest

from tieout.anchor import anchor, despace, lines
from tieout.ingest import Page, Word


def _page(rows: list[tuple[float, list[tuple[str, float, float]]]]) -> Page:
    """Build a synthetic page. Each row is (y, [(text, x0, x1), ...])."""
    words = [
        Word(text=text, x0=x0, y0=y, x1=x1, y1=y + 10.0)
        for y, row in rows
        for text, x0, x1 in row
    ]
    text = "\n".join(
        " ".join(t for t, _, _ in row) for _, row in rows
    )
    return Page(number=7, width=600.0, height=800.0, text=text, words=tuple(words))


STATEMENT = _page(
    [
        (100.0, [("(Rs.", 40.0, 70.0), ("in", 72.0, 82.0), ("crore)", 84.0, 120.0)]),
        (
            140.0,
            [
                ("Revenue", 40.0, 110.0),
                ("from", 112.0, 145.0),
                ("operations", 147.0, 220.0),
                ("15,367.00", 400.0, 470.0),
                ("13,891.00", 500.0, 570.0),
            ],
        ),
        (
            160.0,
            [
                ("Other", 40.0, 80.0),
                ("income", 82.0, 130.0),
                ("1,234.56", 400.0, 470.0),
                ("987.65", 510.0, 570.0),
            ],
        ),
        (
            180.0,
            [
                ("Finance", 40.0, 95.0),
                ("costs", 97.0, 135.0),
                ("(1,234.56)", 395.0, 470.0),
                ("(987.65)", 505.0, 570.0),
            ],
        ),
        (
            200.0,
            [
                ("Total", 40.0, 75.0),
                ("income", 77.0, 125.0),
                ("16", 400.0, 415.0),
                ("601.56", 417.0, 470.0),
            ],
        ),
    ]
)


def test_despace_normalises_separators_but_keeps_sign():
    assert despace("15, 367.00") == "15367.00"
    assert despace("15 367.00") == "15367.00"
    assert despace("(1,234.56)") == "(1234.56)"
    # The parentheses carry the sign in a Schedule III statement, so a matcher
    # that dropped them would confirm 1,234.56 against (1,234.56).
    assert despace("(1,234.56)") != despace("1,234.56")


def test_lines_groups_words_by_vertical_position():
    grouped = lines(STATEMENT)
    assert len(grouped) == 5
    _y, first = grouped[0]
    assert " ".join(w.text for w in first) == "(Rs. in crore)"


def test_finds_a_figure_and_returns_a_fractional_bbox():
    found = anchor(STATEMENT, "15,367.00", row_label="Revenue from operations")
    assert found is not None
    assert found.method == "exact"
    assert found.snippet == "Revenue from operations 15,367.00 13,891.00"

    # The box is the figure's cell, not the whole row: x0 is well right of the
    # label, and every coordinate is a fraction of the page.
    x0, y0, x1, y1 = found.bbox.as_tuple()
    assert x0 == pytest.approx(400.0 / 600.0)
    assert x1 == pytest.approx(470.0 / 600.0)
    assert y0 == pytest.approx(140.0 / 800.0)
    assert 0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0


def test_absent_figure_is_not_found():
    # The whole project rests on this one: a number that is not printed on the
    # page must not acquire a citation.
    assert anchor(STATEMENT, "99,999.00", row_label="Revenue from operations") is None


def test_figure_split_across_words_is_still_found():
    # 'Total income' prints as two words, '16' and '601.56'.
    found = anchor(STATEMENT, "16,601.56", row_label="Total income")
    assert found is not None
    assert found.method == "despaced"
    x0, _y0, x1, _y1 = found.bbox.as_tuple()
    assert x0 == pytest.approx(400.0 / 600.0)
    assert x1 == pytest.approx(470.0 / 600.0)


def test_parenthesised_figure_does_not_match_the_bare_one():
    bare = anchor(STATEMENT, "1,234.56", row_label="Other income")
    assert bare is not None
    assert bare.bbox.y0 == pytest.approx(160.0 / 800.0)

    bracketed = anchor(STATEMENT, "(1,234.56)", row_label="Finance costs")
    assert bracketed is not None
    assert bracketed.bbox.y0 == pytest.approx(180.0 / 800.0)


def test_row_label_disambiguates_a_repeated_figure():
    # 1,234.56 is printed on two rows. Without the label the matcher would
    # take whichever came first; with it, it takes the right one.
    found = anchor(STATEMENT, "1,234.56", row_label="Other income")
    assert found is not None
    assert "Other income" in found.snippet


def test_row_label_does_not_gate_a_match():
    # A loosely transcribed label must not reject a figure that is on the page.
    found = anchor(STATEMENT, "15,367.00", row_label="Revenue from ops (total)")
    assert found is not None
    assert "Revenue from operations" in found.snippet


def test_page_with_no_text_layer_yields_nothing():
    blank = Page(number=1, width=600.0, height=800.0, text="", words=())
    assert anchor(blank, "15,367.00") is None


def test_empty_printed_string_is_rejected():
    assert anchor(STATEMENT, "   ") is None


# --------------------------------------------------------------------------
# Against the real corpus. Skipped on a clean clone, which has no PDFs.
# --------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from tieout.ingest import ingest  # noqa: E402

PDF_DIR = Path(__file__).resolve().parents[1] / "corpus" / "pdf"
needs_corpus = pytest.mark.skipif(
    not (PDF_DIR / "infy_fy24.pdf").exists(),
    reason="corpus PDFs not present; run scripts/fetch.py",
)


@needs_corpus
def test_infosys_revenue_anchors_to_the_current_year_column(tmp_path):
    """The box in this test was checked by eye: page 273 was rendered with the
    rectangle drawn on it, and it sits on 153,670 in the 2024 column, not on
    146,767 in the 2023 column beside it. Pinned here so a change to the
    matcher that quietly shifts a column shows up as a failure."""
    doc = ingest(PDF_DIR / "infy_fy24.pdf", work=tmp_path, rasterise=False)
    found = anchor(
        doc.page(273), "153,670", row_label="Revenue from operations"
    )
    assert found is not None
    assert found.method == "exact"
    assert found.snippet == "Revenue from operations 2.18 153,670 146,767"

    x0, y0, x1, y1 = found.bbox.as_tuple()
    assert 0.77 < x0 < 0.79 and 0.81 < x1 < 0.84
    assert 0.20 < y0 < 0.23


@needs_corpus
def test_indian_and_western_digit_grouping_on_the_same_page(tmp_path):
    """Infosys prints 153,670 and 1,58,381 three rows apart — western grouping
    for one figure and Indian lakh grouping for another, in the same column of
    the same table. Any parser that assumes one convention per document is
    wrong on page 273 alone."""
    doc = ingest(PDF_DIR / "infy_fy24.pdf", work=tmp_path, rasterise=False)
    page = doc.page(273)

    western = anchor(page, "153,670", row_label="Revenue from operations")
    indian = anchor(page, "1,58,381", row_label="Total income")
    assert western is not None and indian is not None

    # Same column, so the two boxes share a right edge to within a character.
    assert abs(western.bbox.x1 - indian.bbox.x1) < 0.01


@needs_corpus
def test_a_note_reference_is_not_mistaken_for_a_figure(tmp_path):
    """L&T prints a note-reference column between the label and the figures.
    Anchoring '14 11958.50' — the note number welded to the figure, which is
    what a naive reader produces — must fail, because that string is not on
    the page. This is the behaviour that caught ten bad transcriptions during
    the stage-C corpus run."""
    doc = ingest(PDF_DIR / "lt_fy24.pdf", work=tmp_path, rasterise=False)
    page = doc.page(526)

    assert anchor(page, "11958.50", row_label="Cash and cash equivalents")
    assert anchor(page, "14 11958.50", row_label="Cash and cash equivalents") is None


# --------------------------------------------------------------------------
# Sign notation and currency marks (added in stage D)
# --------------------------------------------------------------------------

NEGATIVE_ONLY = _page(
    [
        (
            100.0,
            [
                ("Exceptional", 40.0, 120.0),
                ("items", 122.0, 160.0),
                ("(1,234.56)", 395.0, 470.0),
            ],
        )
    ]
)


def test_a_minus_sign_matches_a_printed_parenthesis():
    """A statement prints a negative as (1,234.56); a reader may transcribe
    it as -1,234.56. Same figure, different notation, so it must match — 118
    of the 1,455 figures on the corpus's located pages are parenthesised, and
    refusing this dropped every one of them from a provider that wrote
    minus signs."""
    found = anchor(NEGATIVE_ONLY, "-1,234.56", row_label="Exceptional items")
    assert found is not None
    assert found.method == "despaced"
    assert found.snippet == "Exceptional items (1,234.56)"


def test_dropping_the_sign_still_fails():
    """The notation is normalised; the sign is not. 1,234.56 is a different
    figure from (1,234.56) — one is income and the other is a cost — so this
    must stay a miss."""
    assert anchor(NEGATIVE_ONLY, "1,234.56", row_label="Exceptional items") is None


def test_a_rupee_sign_in_the_transcription_does_not_defeat_a_match():
    found = anchor(STATEMENT, "₹15,367.00", row_label="Revenue from operations")
    assert found is not None
    # The box is the figure's own words, so it does not grow to cover a
    # character the page never printed.
    x0, _y0, x1, _y1 = found.bbox.as_tuple()
    assert x0 == pytest.approx(400.0 / 600.0)
    assert x1 == pytest.approx(470.0 / 600.0)


def test_a_fabricated_figure_is_still_refused_after_all_that_tolerance():
    # Every loosening above is one more way a wrong number could slip
    # through, so the negative case is re-asserted alongside them.
    assert anchor(STATEMENT, "-99,999.00", row_label="Revenue from operations") is None
    assert anchor(NEGATIVE_ONLY, "(1,234.57)", row_label="Exceptional items") is None
