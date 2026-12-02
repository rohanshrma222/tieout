"""Stage A tests: the data contract.

These are not trivial smoke tests. The schema is frozen before any extraction
code exists, so these tests are what stop it drifting - in particular the two
invariants the whole project rests on: a fact cannot be high-confidence without
being verified, and no fact exists without a citation.
"""

from __future__ import annotations

import datetime as dt

import pytest
from pydantic import ValidationError

from tieout.schema import (
    BBox,
    Basis,
    Citation,
    Column,
    Confidence,
    DocumentMeta,
    DroppedFact,
    Extraction,
    Fact,
    Field13,
    Statement,
    Units,
)

SHA = "a" * 64


def _meta(**over) -> DocumentMeta:
    kwargs = dict(
        doc_id="infy_fy24",
        company="Infosys Limited",
        fiscal_year="FY2024",
        period_end=dt.date(2024, 3, 31),
        basis=Basis.CONSOLIDATED,
        source_units=Units.INR_CRORE,
        source_file="infy_fy24.pdf",
        sha256=SHA,
        page_count=284,
    )
    kwargs.update(over)
    return DocumentMeta(**kwargs)


def _fact(**over) -> Fact:
    kwargs = dict(
        field=Field13.REVENUE_FROM_OPERATIONS,
        value_normalised=1_536_700_000_000.0,
        value_as_printed="153,670",
        units_as_printed=Units.INR_CRORE,
        citation=Citation(page=214, snippet="Revenue from operations 153,670 146,767"),
        verified=True,
        confidence=Confidence.HIGH,
    )
    kwargs.update(over)
    return Fact(**kwargs)


# -- the two invariants ----------------------------------------------------


def test_unverified_fact_cannot_be_high_confidence():
    """The one thing this project exists to make impossible."""
    with pytest.raises(ValidationError, match="unverified"):
        _fact(verified=False, confidence=Confidence.HIGH)


def test_unverified_fact_may_be_emitted_at_low_confidence():
    fact = _fact(verified=False, confidence=Confidence.LOW)
    assert fact.verified is False


def test_a_fact_cannot_exist_without_a_citation():
    with pytest.raises(ValidationError):
        Fact(
            field=Field13.OTHER_INCOME,
            value_normalised=1.0,
            value_as_printed="1",
            units_as_printed=Units.INR_CRORE,
            verified=True,
            confidence=Confidence.HIGH,
        )


def test_citation_requires_a_nonempty_snippet():
    """Stage 4 cannot verify a figure without the printed string."""
    with pytest.raises(ValidationError):
        Citation(page=214, snippet="")


# -- units ----------------------------------------------------------------


@pytest.mark.parametrize(
    "units,multiplier",
    [
        (Units.INR_ABSOLUTE, 1),
        (Units.INR_THOUSAND, 1_000),
        (Units.INR_LAKH, 100_000),
        (Units.INR_MILLION, 1_000_000),
        (Units.INR_CRORE, 10_000_000),
    ],
)
def test_unit_multipliers(units, multiplier):
    assert units.multiplier == multiplier


def test_crore_and_lakh_differ_by_a_hundred():
    """The sleeper bug: lakh/crore confusion is a 100x error that still looks
    plausible, which is why unit-error rate is a separate metric."""
    assert Units.INR_CRORE.multiplier == Units.INR_LAKH.multiplier * 100


# -- fields ----------------------------------------------------------------


def test_thirteen_fields_exactly():
    assert len(Field13) == 13


def test_every_field_has_a_statement_and_a_label():
    for f in Field13:
        assert f.statement in (Statement.PROFIT_AND_LOSS, Statement.BALANCE_SHEET)
        assert f.label


def test_statement_split_is_ten_and_three():
    pl = [f for f in Field13 if f.statement is Statement.PROFIT_AND_LOSS]
    bs = [f for f in Field13 if f.statement is Statement.BALANCE_SHEET]
    assert (len(pl), len(bs)) == (10, 3)


# -- bboxes ----------------------------------------------------------------


def test_bbox_rejects_inverted_and_empty_rectangles():
    with pytest.raises(ValidationError):
        BBox(x0=0.5, y0=0.1, x1=0.4, y1=0.2)
    with pytest.raises(ValidationError):
        BBox(x0=0.5, y0=0.1, x1=0.5, y1=0.2)


def test_bbox_rejects_out_of_page_coordinates():
    with pytest.raises(ValidationError):
        BBox(x0=0.0, y0=0.0, x1=1.4, y1=0.5)


def test_bbox_from_absolute_is_fractional():
    bbox = BBox.from_absolute((100, 200, 300, 230), page_width=600, page_height=800)
    assert bbox.as_tuple() == pytest.approx((1 / 6, 0.25, 0.5, 0.2875))


# -- document metadata -----------------------------------------------------


def test_fiscal_year_must_agree_with_period_end():
    """A mismatch here usually means the prior-year column was read as current."""
    with pytest.raises(ValidationError, match="does not match"):
        _meta(fiscal_year="FY2024", period_end=dt.date(2023, 3, 31))


def test_doc_id_is_constrained_because_it_joins_to_ground_truth():
    with pytest.raises(ValidationError):
        _meta(doc_id="Infosys FY24")


def test_sha256_must_look_like_a_digest():
    with pytest.raises(ValidationError):
        _meta(sha256="deadbeef")


# -- extraction ------------------------------------------------------------


def test_duplicate_fields_are_rejected():
    with pytest.raises(ValidationError, match="duplicate"):
        Extraction(document=_meta(), facts=[_fact(), _fact()])


def test_coverage_counts_against_all_thirteen_fields():
    extraction = Extraction(document=_meta(), facts=[_fact()])
    assert extraction.coverage == pytest.approx(1 / 13)


def test_dropped_facts_are_recorded_not_discarded():
    """The hallucination rate is counted from here."""
    extraction = Extraction(
        document=_meta(),
        facts=[],
        dropped=[
            DroppedFact(
                field=Field13.FINANCE_COSTS,
                value_as_printed="15,367.00",
                page=214,
                reason="not_found_in_document",
            )
        ],
    )
    assert extraction.coverage == 0.0
    assert extraction.dropped[0].reason == "not_found_in_document"


def test_extraction_round_trips_through_json():
    extraction = Extraction(
        document=_meta(),
        facts=[_fact(citation=Citation(
            page=214,
            snippet="Revenue from operations 153,670 146,767",
            bbox=BBox(x0=0.62, y0=0.31, x1=0.74, y1=0.33),
            column=Column.CURRENT_YEAR,
        ))],
        statement_pages={Statement.PROFIT_AND_LOSS: [214], Statement.BALANCE_SHEET: [212]},
    )
    again = Extraction.model_validate_json(extraction.model_dump_json())
    assert again == extraction


def test_schema_rejects_unknown_fields():
    """extra='forbid' is what makes the model's structured output fail loudly
    rather than quietly dropping something we did not expect."""
    with pytest.raises(ValidationError):
        Extraction(document=_meta(), facts=[], nonsense=1)
