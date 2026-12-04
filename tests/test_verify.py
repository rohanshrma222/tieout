"""Stage D tests: pipeline stage 4.

The claim this project is built on is a negative one — a number that is not
in the source does not reach the output — and a negative claim needs tests
that try to break it. So the first test here fabricates a figure and demands
it be dropped, and several others try to get a wrong figure past
verification by making it look right: the same number in the comparative
column, a figure printed on the facing page, a note reference welded onto a
value.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tieout.ingest import Document, Page, RASTER_DPI
from tieout.schema import Column, DroppedFact, Field13, Flag, RawFact, Statement
from tieout.verify import (
    ColumnBasis,
    Outcome,
    VerifiedFact,
    figure_columns,
    resolve_column,
    verify_fact,
    verify_reading,
    year_columns,
    year_of,
)

from conftest import CURRENT_X, PRIOR_X, heading, make_document, make_page, row


def _raw(
    field: Field13,
    value: str,
    label: str,
    page: int,
    column: Column = Column.CURRENT_YEAR,
) -> RawFact:
    return RawFact(
        field=field,
        value_as_printed=value,
        row_label_as_printed=label,
        page=page,
        column=column,
    )


def _verify(document: Document, raw: RawFact, pages: list[int], **kwargs):
    return verify_fact(
        raw,
        document,
        statement=kwargs.pop("statement", Statement.PROFIT_AND_LOSS),
        candidate_pages=pages,
        fiscal_year=kwargs.pop("fiscal_year", "FY2024"),
        **kwargs,
    )


# --------------------------------------------------------------------------
# The central claim
# --------------------------------------------------------------------------


def test_a_fabricated_figure_is_dropped_and_recorded(pl_page):
    """This is the test plan.md asks to be shown.

    99,999 is not printed anywhere on the page. It is a plausible shape, it
    sits under a real row label, and it is attributed to the right page — the
    whole shape of a confabulated figure. It must not come back as a fact.
    """
    document = make_document(pl_page)
    outcome = _verify(
        document,
        _raw(Field13.REVENUE_FROM_OPERATIONS, "99,999", "Revenue from operations", 273),
        [273],
    )

    assert isinstance(outcome, DroppedFact)
    assert outcome.reason == "not_found_in_document"
    assert outcome.field is Field13.REVENUE_FROM_OPERATIONS
    assert outcome.value_as_printed == "99,999"
    # The record says where it looked, so a drop can be argued with.
    assert "273" in (outcome.detail or "")


def test_a_real_figure_verifies_with_a_box_on_the_cited_page(pl_page):
    document = make_document(pl_page)
    outcome = _verify(
        document,
        _raw(Field13.REVENUE_FROM_OPERATIONS, "153,670", "Revenue from operations", 273),
        [273],
    )

    assert isinstance(outcome, VerifiedFact)
    assert outcome.outcome is Outcome.VERIFIED
    assert outcome.anchor_method == "exact"
    assert outcome.citation.page == 273
    assert outcome.citation.bbox is not None
    assert "Revenue from operations" in outcome.citation.snippet
    assert not outcome.flags


def test_a_note_reference_welded_to_a_figure_does_not_verify(pl_page):
    """'2.18 153,670' are consecutive characters on the page, in that order,
    with only a column gap between them. The verifier must still refuse: the
    figure that string describes is not printed anywhere."""
    document = make_document(pl_page)
    outcome = _verify(
        document,
        _raw(
            Field13.REVENUE_FROM_OPERATIONS,
            "2.18 153,670",
            "Revenue from operations",
            273,
        ),
        [273],
    )
    assert isinstance(outcome, DroppedFact)


# --------------------------------------------------------------------------
# The three outcomes
# --------------------------------------------------------------------------


def test_a_figure_on_the_statements_other_page_is_corrected_not_dropped(
    bs_page, bs_continuation
):
    """A citation to the wrong page of the right statement is a stage-2/3
    page error, not a reading error. Correcting it keeps the two apart; a
    drop would blame the model for something it read correctly."""
    document = make_document(bs_page, bs_continuation)
    outcome = _verify(
        document,
        _raw(Field13.TOTAL_EQUITY, "37,585", "Total liabilities", 271),
        [271, 272],
        statement=Statement.BALANCE_SHEET,
    )

    assert isinstance(outcome, VerifiedFact)
    assert outcome.outcome is Outcome.CORRECTED
    assert outcome.citation.page == 272
    assert Flag.CITATION_CORRECTED in outcome.flags


def test_a_figure_outside_the_statements_pages_is_not_hunted_for(
    bs_page, bs_continuation
):
    """Verification searches the statement's own pages and no further. A
    figure found on an unrelated page would be a coincidence, and treating a
    coincidence as a citation is worse than dropping the fact."""
    document = make_document(bs_page, bs_continuation)
    outcome = _verify(
        document,
        _raw(Field13.TOTAL_EQUITY, "37,585", "Total liabilities", 271),
        [271],
        statement=Statement.BALANCE_SHEET,
    )
    assert isinstance(outcome, DroppedFact)


# --------------------------------------------------------------------------
# Which column did it match?
# --------------------------------------------------------------------------


def test_the_year_column_comes_from_the_page_not_from_the_model(pl_page):
    """1,450.11 is the *prior* year's tax expense. The model says it read the
    current year. The page's own column headings say otherwise, and the page
    wins — this is the answer to "how does verification know which one it
    matched"."""
    document = make_document(pl_page)
    outcome = _verify(
        document,
        _raw(Field13.TOTAL_TAX_EXPENSE, "1,450.11", "Total tax expense", 273),
        [273],
    )

    assert isinstance(outcome, VerifiedFact)
    assert outcome.citation.column is Column.PRIOR_YEAR
    assert outcome.column_basis is ColumnBasis.YEAR_HEADER
    assert outcome.column_disagrees


def test_a_current_year_figure_is_labelled_current(pl_page):
    document = make_document(pl_page)
    outcome = _verify(
        document,
        _raw(Field13.TOTAL_TAX_EXPENSE, "989.04", "Total tax expense", 273),
        [273],
    )
    assert isinstance(outcome, VerifiedFact)
    assert outcome.citation.column is Column.CURRENT_YEAR
    assert not outcome.column_disagrees


def test_a_continuation_page_falls_back_to_the_leftmost_column(bs_continuation):
    """No units header and no year headings, so there is no evidence on the
    page. The leftmost figure column is taken as the current year — true of
    all eight corpus filings — and the basis records that it is a convention
    rather than something the page said."""
    document = make_document(bs_continuation)
    outcome = verify_fact(
        _raw(Field13.TOTAL_EQUITY, "37,585", "Total liabilities", 272),
        document,
        statement=Statement.BALANCE_SHEET,
        candidate_pages=[272],
        fiscal_year="FY2024",
    )
    assert isinstance(outcome, VerifiedFact)
    assert outcome.citation.column is Column.CURRENT_YEAR
    assert outcome.column_basis is ColumnBasis.LEFTMOST_COLUMN


def test_a_page_with_no_columns_at_all_passes_the_models_claim_through():
    page = make_page(
        5,
        # Prose above, one figure below: no year heading and no second numeric
        # column, so the page offers nothing to decide the column with.
        [*heading(80.0, ("Summary of the consolidated results", 200.0))],
        [*heading(100.0, ("Total income", 100.0), ("1,234", 300.0))],
    )
    document = make_document(page)
    outcome = verify_fact(
        _raw(Field13.TOTAL_INCOME, "1,234", "Total income", 5, Column.PRIOR_YEAR),
        document,
        statement=Statement.PROFIT_AND_LOSS,
        candidate_pages=[5],
        fiscal_year="FY2024",
    )
    assert isinstance(outcome, VerifiedFact)
    assert outcome.column_basis is ColumnBasis.MODEL_CLAIM
    assert outcome.citation.column is Column.PRIOR_YEAR
    # An unchecked claim must not read as a disagreement either way.
    assert not outcome.column_disagrees


# --------------------------------------------------------------------------
# Year headings
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "token,expected",
    [
        ("2024", 2024),
        ("2024,", 2024),
        ("2023-24", 2024),
        ("2023/24", 2024),
        ("31-3-2024", 2024),
        ("31/03/2024", 2024),
        # A fiscal span names the year it ends in: a column headed 2023-24 is
        # the FY2024 column. Reading it as 2023 swaps every figure in the
        # document for its comparative.
        ("2022-23", 2023),
        ("1952.33", None),
        ("11958.50", None),
        ("Particulars", None),
        ("31", None),
    ],
)
def test_year_of(token, expected):
    assert year_of(token) == expected


def test_a_data_row_in_the_header_band_does_not_become_a_column_heading():
    """L&T's balance sheet prints figures like 1952.33 and 1965.44 inside the
    top of the page. Four-digit numbers are not years, and two columns 13
    years apart are not a comparative statement."""
    page = make_page(
        526,
        [*heading(60.0, ("Consolidated Balance Sheet as at March 31, 2024", 200.0))],
        row(120.0, "Investments in joint ventures", current="1952.33", prior="1965.44"),
        [
            *heading(
                140.0,
                ("Particulars", 90.0),
                ("31-3-2024", CURRENT_X),
                ("31-3-2023", PRIOR_X),
            )
        ],
    )
    found = year_columns(page)
    assert [c.year for c in found] == [2024, 2023]


def test_the_lowest_heading_wins_over_the_title(pl_page):
    """A statement page carries the year twice — in its title and over its
    columns — and only the second has an x position that means anything."""
    found = year_columns(pl_page)
    assert [c.year for c in found] == [2024, 2023]
    assert found[0].centre == pytest.approx(CURRENT_X, abs=15.0)
    assert found[1].centre == pytest.approx(PRIOR_X, abs=15.0)


def test_figure_columns_ignores_a_lone_note_reference(pl_page):
    """Rows with a single number do not make a column, or the note-reference
    column would become the current year on any page without headings."""
    columns = figure_columns(pl_page)
    assert len(columns) == 2
    assert columns[0] == pytest.approx(CURRENT_X, abs=20.0)


# --------------------------------------------------------------------------
# OCR fallback
# --------------------------------------------------------------------------


class FakeOcr:
    """Returns fixed words in image pixels, so the scaling can be asserted.

    Standing in for Tesseract rather than invoking it: the engine is a system
    binary that is not installed in this project's environment, and a test
    that depends on it would be skipped exactly when it matters.
    """

    name = "fake"

    def __init__(self, found):
        self.found = found
        self.calls = 0

    def words(self, image_path: Path):
        self.calls += 1
        return self.found


def _scanned_document(tmp_path, raster_name="page-0005.png"):
    """A page with no text layer, plus a raster file on disk for OCR to read."""
    page = Page(number=5, width=595.0, height=842.0, text="", words=())
    document = make_document(page)
    document.raster_dir = tmp_path
    (tmp_path / raster_name).write_bytes(b"not really a png")
    return document


def test_a_page_with_no_text_layer_and_no_ocr_engine_drops_the_figure(tmp_path):
    document = _scanned_document(tmp_path)
    outcome = _verify(
        document,
        _raw(Field13.TOTAL_INCOME, "1,234", "Total income", 5),
        [5],
    )
    assert isinstance(outcome, DroppedFact)
    assert "no text layer" in (outcome.detail or "")


def test_ocr_verifies_a_scanned_page_and_marks_it(tmp_path):
    # Pixel boxes at 200 DPI: 1,000 px is 360 pt, so a word at x 1,000-1,100
    # lands at 360-396 pt and the derived bbox is in the same fractional
    # space as one taken from a text layer.
    engine = FakeOcr(
        (
            ("Total", 200.0, 500.0, 300.0, 530.0),
            ("income", 310.0, 500.0, 420.0, 530.0),
            ("1,234", 1000.0, 500.0, 1100.0, 530.0),
        )
    )
    document = _scanned_document(tmp_path)
    outcome = _verify(
        document,
        _raw(Field13.TOTAL_INCOME, "1,234", "Total income", 5),
        [5],
        ocr=engine,
        dpi=RASTER_DPI,
    )

    assert isinstance(outcome, VerifiedFact)
    assert Flag.OCR_VERIFIED in outcome.flags
    assert engine.calls == 1
    x0, _y0, x1, _y1 = outcome.citation.bbox.as_tuple()
    assert x0 == pytest.approx(360.0 / 595.0, abs=1e-3)
    assert x1 == pytest.approx(396.0 / 595.0, abs=1e-3)


def test_ocr_does_not_rescue_a_figure_that_is_not_on_the_scan(tmp_path):
    """The OCR path must be a fallback, not an amnesty."""
    engine = FakeOcr((("1,234", 1000.0, 500.0, 1100.0, 530.0),))
    document = _scanned_document(tmp_path)
    outcome = _verify(
        document,
        _raw(Field13.TOTAL_INCOME, "9,999", "Total income", 5),
        [5],
        ocr=engine,
        dpi=RASTER_DPI,
    )
    assert isinstance(outcome, DroppedFact)


def test_ocr_is_not_attempted_without_a_raster(tmp_path):
    engine = FakeOcr((("1,234", 1000.0, 500.0, 1100.0, 530.0),))
    document = _scanned_document(tmp_path, raster_name="page-0009.png")
    outcome = _verify(
        document,
        _raw(Field13.TOTAL_INCOME, "1,234", "Total income", 5),
        [5],
        ocr=engine,
        dpi=RASTER_DPI,
    )
    assert isinstance(outcome, DroppedFact)
    assert engine.calls == 0


# --------------------------------------------------------------------------
# A whole document's worth
# --------------------------------------------------------------------------


def _reading(doc_id: str, statements: dict[Statement, tuple[list[int], list[RawFact]]]):
    """A DocumentReading as stage 3 would have produced it."""
    from tieout.read import AnchoredFact, DocumentReading, StatementReading
    from tieout.schema import Citation

    reading = DocumentReading(
        doc_id=doc_id,
        sha256="0" * 64,
        page_count=600,
        provider="scripted",
        model="stub",
    )
    for statement, (pages, facts) in statements.items():
        reading.statements.append(
            StatementReading(
                statement=statement,
                pages=pages,
                facts=[
                    AnchoredFact(
                        raw=raw,
                        # Stage 3's own citation is irrelevant here: stage 4
                        # re-derives everything from the raw fact, which is
                        # what makes it a check rather than a restatement.
                        citation=Citation(
                            page=raw.page,
                            snippet=f"{raw.row_label_as_printed} {raw.value_as_printed}",
                        ),
                        anchor_method="none",
                    )
                    for raw in facts
                ],
            )
        )
    return reading


def test_the_same_field_read_twice_is_emitted_once(bs_page, bs_continuation):
    """``Extraction`` forbids duplicate fields, and a two-page statement
    invites them: a subtotal repeated on the continuation page is the same
    line item read twice. The copy verified on its own cited page is kept and
    the other is recorded as dropped, so the count still adds up."""
    document = make_document(bs_page, bs_continuation)
    reading = _reading(
        "toy_fy24",
        {
            Statement.BALANCE_SHEET: (
                [271, 272],
                [
                    _raw(Field13.TOTAL_EQUITY, "37,585", "Total liabilities", 271),
                    _raw(Field13.TOTAL_EQUITY, "88,116", "Total equity", 271),
                ],
            )
        },
    )

    report = verify_reading(reading, document, fiscal_year="FY2024")
    assert len(report.verified) == 1
    kept = report.verified[0]
    assert kept.outcome is Outcome.VERIFIED
    assert kept.raw.value_as_printed == "88,116"
    assert [d.reason for d in report.dropped] == ["schema_invalid"]
    assert report.considered == 2


def test_a_provider_that_reads_nothing_verifies_nothing(bs_page):
    document = make_document(bs_page)
    reading = _reading(
        "toy_fy24", {Statement.BALANCE_SHEET: ([271], [])}
    )
    report = verify_reading(reading, document, fiscal_year="FY2024")
    assert report.considered == 0
    assert report.summary()["dropped"] == 0


# --------------------------------------------------------------------------
# Against the real corpus. Skipped on a clean clone, which has no PDFs.
# --------------------------------------------------------------------------

from tieout import corpus  # noqa: E402
from tieout.ingest import ingest  # noqa: E402

needs_corpus = pytest.mark.skipif(
    not (corpus.PDF_DIR / "infy_fy24.pdf").exists(),
    reason="corpus PDFs not present; run scripts/fetch.py",
)


@needs_corpus
def test_a_fabricated_infosys_figure_is_dropped(tmp_path):
    """The same test as the synthetic one, on a real filing: 1,53,671 is one
    rupee crore away from Infosys's printed revenue, written in the Indian
    grouping the same page uses three rows lower. Nothing about it looks
    wrong. It is not on the page, so it does not survive."""
    document = ingest(corpus.PDF_DIR / "infy_fy24.pdf", work=tmp_path, rasterise=False)

    real = _verify(
        document,
        _raw(Field13.REVENUE_FROM_OPERATIONS, "153,670", "Revenue from operations", 273),
        [273, 274],
    )
    assert isinstance(real, VerifiedFact)
    assert real.citation.column is Column.CURRENT_YEAR

    fake = _verify(
        document,
        _raw(Field13.REVENUE_FROM_OPERATIONS, "1,53,671", "Revenue from operations", 273),
        [273, 274],
    )
    assert isinstance(fake, DroppedFact)


@needs_corpus
def test_the_prior_year_column_is_recognised_on_a_real_page(tmp_path):
    """146,767 is Infosys's FY2023 revenue, printed beside the FY2024 figure.
    A verifier that only asked "is this string on the page" would confirm it
    as the answer."""
    document = ingest(corpus.PDF_DIR / "infy_fy24.pdf", work=tmp_path, rasterise=False)
    outcome = _verify(
        document,
        _raw(Field13.REVENUE_FROM_OPERATIONS, "146,767", "Revenue from operations", 273),
        [273],
    )
    assert isinstance(outcome, VerifiedFact)
    assert outcome.citation.column is Column.PRIOR_YEAR
    assert outcome.column_basis is ColumnBasis.YEAR_HEADER
    assert outcome.column_disagrees


@needs_corpus
@pytest.mark.parametrize("source", corpus.load(), ids=lambda s: s.doc_id)
def test_every_located_page_names_its_own_year_columns(source, tmp_path):
    """Measured, not assumed: all 22 statement pages in the corpus print a
    comparative year heading over their columns, so the leftmost-column
    fallback never fires on this corpus. It stays because the next filing may
    not, and because a continuation page in a wider corpus will not."""
    document = ingest(source.pdf_path, work=tmp_path, rasterise=False)
    expected = int(source.fiscal_year[2:])
    for pages in source.labelled_pages.values():
        for number in pages:
            found = year_columns(document.page(number))
            assert len(found) >= 2, f"{source.doc_id} p{number}"
            years = [c.year for c in found]
            assert max(years) == expected, f"{source.doc_id} p{number}: {years}"
            # Current year on the left in every Indian filing seen so far.
            assert years[0] == expected, f"{source.doc_id} p{number}: {years}"


def test_a_box_outside_every_figure_column_is_not_a_figure_column(pl_page):
    """The note-reference column. Infosys prints 'Revenue from operations 2.18
    153,670 146,767', and a model that returns 2.18 produces a figure that is
    genuinely on the page, in the right row, and verifies exactly - then
    resolves to current year because 2024's heading is the nearest one.

    Measured on that page: the note sits 84pt from the nearest heading while
    the two headings are 59.5pt apart. The page's own column spacing is the
    scale, so there is no tuned constant to go stale on another filing."""
    columns = year_columns(pl_page)
    assert len(columns) >= 2
    spacing = abs(columns[0].centre - columns[1].centre)

    inside, basis = resolve_column(
        pl_page, columns[0].centre, fiscal_year="FY2024", claimed=Column.CURRENT_YEAR
    )
    assert basis is ColumnBasis.YEAR_HEADER
    assert inside is Column.CURRENT_YEAR

    _, basis = resolve_column(
        pl_page,
        columns[0].centre - spacing * 1.5,
        fiscal_year="FY2024",
        claimed=Column.CURRENT_YEAR,
    )
    assert basis is ColumnBasis.OUTSIDE_COLUMNS


def test_a_figure_just_off_centre_is_still_in_its_column(pl_page):
    """Figures are right-aligned, so a box never sits exactly on the heading's
    centre. The test must not reject the ordinary case."""
    columns = year_columns(pl_page)
    spacing = abs(columns[0].centre - columns[1].centre)
    _, basis = resolve_column(
        pl_page,
        columns[0].centre - spacing * 0.4,
        fiscal_year="FY2024",
        claimed=Column.CURRENT_YEAR,
    )
    assert basis is ColumnBasis.YEAR_HEADER
