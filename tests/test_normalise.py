"""Stage D tests: pipeline stage 5.

Units are the most dangerous thing in this pipeline. A figure read correctly
and scaled wrongly is out by a factor of 100 or 10,000,000 and looks entirely
reasonable; there is no downstream check that catches it, because every
cross-foot still balances. So most of this file is about units: that they come
from the page, that a word containing a scale word by accident does not count,
that a continuation page inherits and says it inherited, and that a figure
with no units at all is dropped rather than assumed.
"""

from __future__ import annotations

import pytest

from tieout.normalise import (
    UnitsFound,
    UnitsIndex,
    UnitsSource,
    UnparseableValue,
    normalise_fact,
    normalise_report,
    parse_printed,
    units_in_line,
    units_on_page,
)
from tieout.schema import (
    Column,
    Confidence,
    Field13,
    Flag,
    RawFact,
    Statement,
    Units,
)
from tieout.verify import ColumnBasis, Outcome, VerifiedFact, verify_reading

from conftest import make_document, make_page, row

from test_verify import _raw, _reading


# --------------------------------------------------------------------------
# Printed values
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "printed,value,negated",
    [
        ("153,670", 153670.0, False),
        # Indian lakh grouping and western grouping, both on Infosys page 273.
        ("1,58,381", 158381.0, False),
        ("11958.50", 11958.5, False),
        ("0.14", 0.14, False),
        ("(1,234.56)", -1234.56, True),
        ("-456.78", -456.78, True),
        ("1 58 381", 158381.0, False),
        ("1,234.56*", 1234.56, False),
    ],
)
def test_parse_printed(printed, value, negated):
    assert parse_printed(printed) == (pytest.approx(value), negated)


@pytest.mark.parametrize("printed", ["-", "", "   ", "n/a", "Nil", "1,2,3.4.5"])
def test_unparseable_values_are_rejected(printed):
    """A dash is how a Schedule III statement prints a nil line. It is not a
    zero: the row exists and the amount is nothing, which is a different claim
    and not one the thirteen fields can carry. Rejecting it here turns it into
    a recorded drop instead of a silent 0.0 in a spreadsheet."""
    with pytest.raises(UnparseableValue):
        parse_printed(printed)


def test_the_sign_is_resolved_here_and_not_in_verification():
    """Parentheses are part of the printed string, so stage 4 must match them
    literally; stripping them earlier would let '1,234' verify against a
    printed '(1,234)' — the same figure with the opposite meaning."""
    positive, _ = parse_printed("1,234")
    negative, from_parens = parse_printed("(1,234)")
    assert positive == -negative
    assert from_parens


# --------------------------------------------------------------------------
# Units detection
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line,units",
    [
        ("(In ₹ crore)", Units.INR_CRORE),
        ("(In ₹ crore, except equity share and per equity share data)", Units.INR_CRORE),
        ("(Rs. in crores)", Units.INR_CRORE),
        # The rupee glyph extracts as a stray letter in five of the eight
        # corpus filings - C, I, H, v and a backtick - so detection keys on
        # the scale word and ignores the currency mark entirely.
        ("C in crore", Units.INR_CRORE),
        ("(I crore)", Units.INR_CRORE),
        ("v crore", Units.INR_CRORE),
        ("` in crore", Units.INR_CRORE),
        ("(Rs. In Lakhs)", Units.INR_LAKH),
        ("Rs. in lacs", Units.INR_LAKH),
        ("(H in million)", Units.INR_MILLION),
        ("Amounts in thousands", Units.INR_THOUSAND),
        ("Rs. in '000", Units.INR_THOUSAND),
    ],
)
def test_units_in_line(line, units):
    assert units_in_line(line) is units


@pytest.mark.parametrize(
    "line",
    [
        # The regression that justifies the word boundaries: 'Place' contains
        # 'lac'. This line is in the signature block of Narayana
        # Hrudayalaya's balance sheet, which also declares millions, so
        # without boundaries that page appears to report in two scales.
        "Place: Bengaluru",
        "Particulars",
        "Consolidated Statement of Profit and Loss",
        "Total income 1,58,381 1,49,468",
        "Place of signature: Mumbai",
    ],
)
def test_lines_that_are_not_units_headers(line):
    assert units_in_line(line) is None


def test_a_data_row_is_not_read_as_a_units_header():
    page = make_page(
        10,
        row(60.0, "Rs. in crore", current="15,367.00", prior="13,891.00"),
    )
    # It mentions a scale and it is short, but it carries figures, so it is a
    # row of data and not a header.
    assert units_on_page(page) is None


def test_units_come_from_the_page_header(pl_page):
    found = units_on_page(pl_page)
    assert found is not None
    assert found.units is Units.INR_CRORE
    assert found.page == 273


def test_a_page_declaring_two_scales_is_recorded_as_conflicting():
    page = make_page(
        11,
        row(40.0, "(Rs. in crore)"),
        row(60.0, "(Rs. in million)"),
        row(80.0, "Revenue from operations", current="15,367.00", prior="13,891.00"),
    )
    found = units_on_page(page)
    assert found is not None
    assert found.conflicting
    # The topmost header still wins, so the behaviour is predictable even
    # when the page is ambiguous.
    assert found.units is Units.INR_CRORE


# --------------------------------------------------------------------------
# Inheritance
# --------------------------------------------------------------------------


def test_a_continuation_page_inherits_units_and_says_so(bs_page, bs_continuation):
    """Infosys prints '(In ₹ crore)' on page 271 and nothing on 272, where
    the balance sheet finishes. Inheriting is right; inheriting silently is
    not, so the fact carries UNITS_ASSUMED."""
    document = make_document(bs_page, bs_continuation)
    index = UnitsIndex.build(document, {Statement.BALANCE_SHEET: [271, 272]})

    own, source = index.resolve(271, Statement.BALANCE_SHEET, model_claim=None)
    assert own.units is Units.INR_CRORE and source is UnitsSource.PAGE

    inherited, source = index.resolve(272, Statement.BALANCE_SHEET, model_claim=None)
    assert inherited.units is Units.INR_CRORE
    assert source is UnitsSource.STATEMENT


def test_the_models_claim_is_the_last_resort_and_is_flagged(bs_continuation):
    document = make_document(bs_continuation)
    index = UnitsIndex.build(document, {Statement.BALANCE_SHEET: [272]})
    found, source = index.resolve(
        272, Statement.BALANCE_SHEET, model_claim=Units.INR_LAKH
    )
    assert found.units is Units.INR_LAKH
    assert source is UnitsSource.MODEL


def test_a_figure_with_no_units_anywhere_is_dropped(bs_continuation):
    """Not guessed at, and not emitted unscaled. A number whose scale is
    unknown is not a number anyone can use."""
    document = make_document(bs_continuation)
    reading = _reading(
        "toy_fy24",
        {
            Statement.BALANCE_SHEET: (
                [272],
                [_raw(Field13.TOTAL_EQUITY, "37,585", "Total liabilities", 272)],
            )
        },
    )
    report = verify_reading(reading, document, fiscal_year="FY2024")
    assert len(report.verified) == 1

    result = normalise_report(report, document)
    assert not result.facts
    assert [d.reason for d in result.dropped] == ["no_units_resolved"]


def test_the_page_wins_when_the_model_disagrees_about_units(pl_page):
    """A model that reports lakh over a page printing crore is wrong by 100x.
    The page is the evidence; the disagreement is recorded so stage E can
    count how often it happens."""
    document = make_document(pl_page)
    raw = RawFact(
        field=Field13.REVENUE_FROM_OPERATIONS,
        value_as_printed="153,670",
        row_label_as_printed="Revenue from operations",
        page=273,
        column=Column.CURRENT_YEAR,
        units_as_printed=Units.INR_LAKH,
    )
    reading = _reading(
        "toy_fy24", {Statement.PROFIT_AND_LOSS: ([273], [raw])}
    )
    report = verify_reading(reading, document, fiscal_year="FY2024")
    result = normalise_report(report, document)

    assert len(result.facts) == 1
    assert result.facts[0].units_as_printed is Units.INR_CRORE
    assert len(result.units_disagreements) == 1
    assert "crore" in result.units_disagreements[0]


# --------------------------------------------------------------------------
# Scaling
# --------------------------------------------------------------------------


def _verified(
    field: Field13,
    printed: str,
    label: str = "Revenue from operations",
    *,
    page: int = 273,
    column: Column = Column.CURRENT_YEAR,
    outcome: Outcome = Outcome.VERIFIED,
    method: str = "exact",
    basis: ColumnBasis = ColumnBasis.YEAR_HEADER,
    flags: list[Flag] | None = None,
    snippet: str | None = None,
) -> VerifiedFact:
    from tieout.schema import BBox, Citation

    return VerifiedFact(
        raw=_raw(field, printed, label, page),
        citation=Citation(
            page=page,
            bbox=BBox(x0=0.7, y0=0.2, x1=0.8, y1=0.21),
            snippet=snippet or f"{label} {printed}",
            column=column,
        ),
        outcome=outcome,
        anchor_method=method,
        column_basis=basis,
        statement=field.statement,
        flags=list(flags or []),
    )


def _crore(page: int = 273) -> UnitsFound:
    return UnitsFound(units=Units.INR_CRORE, line="(Rs. in crore)", page=page)


@pytest.mark.parametrize(
    "units,expected",
    [
        (Units.INR_CRORE, 1.5367e12),
        (Units.INR_LAKH, 1.5367e10),
        (Units.INR_MILLION, 1.5367e11),
        (Units.INR_THOUSAND, 1.5367e8),
        (Units.INR_ABSOLUTE, 153670.0),
    ],
)
def test_the_scale_is_applied(units, expected):
    fact = normalise_fact(
        _verified(Field13.REVENUE_FROM_OPERATIONS, "153,670"),
        units=UnitsFound(units=units, line="header", page=273),
        units_source=UnitsSource.PAGE,
    )
    assert fact.value_normalised == pytest.approx(expected)


def test_earnings_per_share_is_not_scaled():
    """63.39 rupees a share stays 63.39 whatever the statement's scale is.
    Multiplying it by a crore produces a number no one can interpret, and
    Infosys's own header says so: '(In ₹ crore, except ... per equity
    share data)'."""
    fact = normalise_fact(
        _verified(
            Field13.BASIC_EARNINGS_PER_SHARE, "63.39", "Basic earnings per share"
        ),
        units=_crore(),
        units_source=UnitsSource.PAGE,
    )
    assert fact.value_normalised == pytest.approx(63.39)
    assert fact.units_as_printed is Units.INR_ABSOLUTE
    assert Flag.UNITS_ASSUMED not in fact.flags


def test_a_parenthesised_figure_comes_out_negative_and_flagged():
    fact = normalise_fact(
        _verified(Field13.FINANCE_COSTS, "(456.78)", "Finance costs"),
        units=_crore(),
        units_source=UnitsSource.PAGE,
    )
    assert fact.value_normalised == pytest.approx(-4.5678e9)
    assert Flag.SIGN_FROM_PARENTHESES in fact.flags


def test_an_unparseable_figure_is_dropped_not_zeroed():
    dropped = normalise_fact(
        _verified(Field13.OTHER_INCOME, "-", "Other income"),
        units=_crore(),
        units_source=UnitsSource.PAGE,
    )
    assert dropped.reason == "unparseable_value"


# --------------------------------------------------------------------------
# Flags and confidence
# --------------------------------------------------------------------------


def test_high_confidence_needs_every_input_to_be_evidence():
    fact = normalise_fact(
        _verified(Field13.REVENUE_FROM_OPERATIONS, "153,670"),
        units=_crore(),
        units_source=UnitsSource.PAGE,
    )
    assert fact.confidence is Confidence.HIGH
    assert fact.verified


@pytest.mark.parametrize(
    "kwargs,units_source",
    [
        # Found only after normalising separators.
        ({"method": "despaced"}, UnitsSource.PAGE),
        # Cited the wrong page of the right statement.
        ({"outcome": Outcome.CORRECTED}, UnitsSource.PAGE),
        # The page says this figure is the comparative.
        ({"column": Column.PRIOR_YEAR}, UnitsSource.PAGE),
        # The column was a convention rather than a heading.
        ({"basis": ColumnBasis.LEFTMOST_COLUMN}, UnitsSource.PAGE),
        # Read by OCR rather than from a text layer.
        ({"flags": [Flag.OCR_VERIFIED]}, UnitsSource.PAGE),
        # Units inherited from another page.
        ({}, UnitsSource.STATEMENT),
    ],
)
def test_anything_softer_than_evidence_is_medium(kwargs, units_source):
    fact = normalise_fact(
        _verified(Field13.REVENUE_FROM_OPERATIONS, "153,670", **kwargs),
        units=_crore(),
        units_source=units_source,
    )
    assert fact.confidence is Confidence.MEDIUM
    # Still emitted, still verified, still carries a box: medium confidence is
    # a qualification, not a rejection.
    assert fact.verified and fact.citation.bbox is not None


def test_a_footnote_marker_in_the_row_is_flagged():
    fact = normalise_fact(
        _verified(
            Field13.DEPRECIATION_AND_AMORTISATION,
            "587.60",
            "Depreciation, amortisation and impairment",
            snippet=(
                "(v) Depreciation, amortisation and impairment "
                "(Refer note 17, 18 and 19) 41 587.60 600.69"
            ),
        ),
        units=_crore(),
        units_source=UnitsSource.PAGE,
    )
    assert Flag.FOOTNOTE_QUALIFIED in fact.flags


def test_a_restated_row_is_flagged():
    fact = normalise_fact(
        _verified(
            Field13.TOTAL_INCOME,
            "1,58,381",
            "Total income",
            snippet="Total income (restated) 1,58,381 1,49,468",
        ),
        units=_crore(),
        units_source=UnitsSource.PAGE,
    )
    assert Flag.RESTATED in fact.flags


def test_a_bank_format_page_flags_its_facts():
    page = make_page(
        438,
        row(60.0, "(Rs. in crore)"),
        row(80.0, "Interest earned", note="13", current="283,649.02", prior="170,754.05"),
        row(100.0, "Interest expended", note="15", current="154,138.55", prior="77,779.94"),
        row(120.0, "Provisions and contingencies", current="36,140.38", prior="29,203.77"),
    )
    fact = normalise_fact(
        _verified(
            Field13.FINANCE_COSTS, "154,138.55", "Interest expended", page=438
        ),
        units=_crore(438),
        units_source=UnitsSource.PAGE,
        page=page,
    )
    assert Flag.BANK_FORMAT in fact.flags


# --------------------------------------------------------------------------
# Against the real corpus
# --------------------------------------------------------------------------

from tieout import corpus  # noqa: E402
from tieout.ingest import ingest  # noqa: E402

needs_corpus = pytest.mark.skipif(
    not (corpus.PDF_DIR / "veto_fy24.pdf").exists(),
    reason="corpus PDFs not present; run scripts/fetch.py",
)


@needs_corpus
@pytest.mark.parametrize(
    "doc_id,units",
    [
        ("infy_fy24", Units.INR_CRORE),
        # Read as crore, every Veto figure is wrong by 100x and still looks
        # plausible. This is the test that guards the corpus's reason for
        # including a small-cap filing at all.
        ("veto_fy24", Units.INR_LAKH),
        # A third scale, and the one code tuned for crore or lakh misses.
        ("nh_fy24", Units.INR_MILLION),
        ("hdfcbank_fy24", Units.INR_CRORE),
        ("lt_fy24", Units.INR_CRORE),
    ],
)
def test_the_corpus_scales_are_read_correctly(doc_id, units, tmp_path):
    source = corpus.by_id()[doc_id]
    document = ingest(source.pdf_path, work=tmp_path, rasterise=False)
    index = UnitsIndex.build(document, source.labelled_pages)
    assert index.document_units is units
    # Every located page either prints a header or inherits one; none of them
    # reports a second, conflicting scale.
    assert not any(found.conflicting for found in index.by_page.values())


def test_a_note_reference_is_low_confidence_not_medium():
    """Measured on llama3.1:8b reading the Infosys P&L: it returned the note
    reference '2.18' as revenue from operations. Printed on the page, right
    row, verifies exactly, nowhere near either year column.

    Medium would understate it. This is not a weak reading of the right cell;
    it is the wrong cell. Whether it should be dropped outright is a question
    for stage E, which can measure how often low is simply wrong."""
    from tieout.normalise import _confidence
    from tieout.schema import Citation
    from tieout.verify import ColumnBasis, Outcome

    base = dict(
        outcome=Outcome.VERIFIED,
        anchor_method="exact",
        flags=[],
    )

    class _V:
        def __init__(self, column_basis, column=Column.CURRENT_YEAR):
            self.outcome = base["outcome"]
            self.anchor_method = base["anchor_method"]
            self.flags = []
            self.column_basis = column_basis
            self.citation = Citation(page=273, snippet="x", column=column)

    assert (
        _confidence(_V(ColumnBasis.YEAR_HEADER), UnitsSource.PAGE) is Confidence.HIGH
    )
    assert (
        _confidence(_V(ColumnBasis.OUTSIDE_COLUMNS), UnitsSource.PAGE)
        is Confidence.LOW
    )
    assert (
        _confidence(_V(ColumnBasis.LEFTMOST_COLUMN), UnitsSource.PAGE)
        is Confidence.MEDIUM
    )
