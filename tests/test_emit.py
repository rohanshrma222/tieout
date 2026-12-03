"""Stage D tests: pipeline stage 6, and the gate itself.

Stage D's exit gate is a property of the emitted output rather than of any
one function: zero unverified figures in the JSON, across every document. The
last test in this file asserts exactly that over whatever corpus is present,
so the gate cannot quietly stop holding between now and stage F.
"""

from __future__ import annotations

import csv
import json

import pytest

from tieout.emit import (
    EmitError,
    build_extraction,
    derive_basis,
    derive_fiscal_year,
    fact_rows,
    period_end_for,
    write_csv,
    write_extraction,
)
from tieout.schema import Basis, Extraction, Statement, Units

from conftest import make_document, make_page, row

from test_normalise import _crore, _verified
from tieout.normalise import UnitsSource, normalise_fact
from tieout.schema import Field13


def _fact():
    return normalise_fact(
        _verified(Field13.REVENUE_FROM_OPERATIONS, "153,670"),
        units=_crore(),
        units_source=UnitsSource.PAGE,
    )


def _extraction(pl_page, **kwargs):
    document = make_document(pl_page)
    defaults = dict(
        doc_id="toy_fy24",
        document=document,
        facts=[_fact()],
        dropped=[],
        statement_pages={Statement.PROFIT_AND_LOSS: [273]},
        source_units=Units.INR_CRORE,
        source=None,
    )
    defaults.update(kwargs)
    return build_extraction(**defaults)


# --------------------------------------------------------------------------
# Document metadata
# --------------------------------------------------------------------------


def test_period_end_is_the_end_of_the_indian_fiscal_year():
    assert period_end_for("FY2024").isoformat() == "2024-03-31"
    assert period_end_for("FY2025").isoformat() == "2025-03-31"


def test_a_malformed_fiscal_year_raises_rather_than_guessing():
    with pytest.raises(EmitError):
        period_end_for("2024")


def test_the_fiscal_year_is_derived_from_the_page_when_there_is_no_source(pl_page):
    document = make_document(pl_page)
    assert (
        derive_fiscal_year(document, {Statement.PROFIT_AND_LOSS: [273]}) == "FY2024"
    )


def test_a_document_with_no_year_and_no_source_row_is_refused():
    """Better a failed document than a file full of figures attributed to a
    year nobody established."""
    page = make_page(1, row(100.0, "Revenue from operations", current="15,367.00", prior="13,891.00"))
    with pytest.raises(EmitError):
        build_extraction(
            doc_id="mystery",
            document=make_document(page),
            facts=[],
            dropped=[],
            statement_pages={Statement.PROFIT_AND_LOSS: [1]},
            source_units=Units.INR_CRORE,
            source=None,
        )


def test_a_document_with_no_units_header_is_refused(pl_page):
    with pytest.raises(EmitError):
        _extraction(pl_page, source_units=None)


def test_the_basis_is_read_off_the_located_pages(pl_page):
    """Stage 2 aims at the consolidated statements and stage 3's prompt
    refuses a standalone page, but neither is proof. Reading a standalone
    statement as consolidated is a whole-document error, so the emitted basis
    is what the page says."""
    document = make_document(pl_page)
    assert (
        derive_basis(document, {Statement.PROFIT_AND_LOSS: [273]})
        is Basis.CONSOLIDATED
    )

    standalone = make_page(
        9,
        row(60.0, "STANDALONE STATEMENT OF PROFIT AND LOSS"),
        row(100.0, "Revenue from operations", current="15,367.00", prior="13,891.00"),
    )
    assert (
        derive_basis(make_document(standalone), {Statement.PROFIT_AND_LOSS: [9]})
        is Basis.STANDALONE
    )


# --------------------------------------------------------------------------
# What gets written
# --------------------------------------------------------------------------


def test_the_json_validates_against_the_frozen_contract(pl_page, tmp_path):
    extraction = _extraction(pl_page)
    path = write_extraction(extraction, tmp_path)
    assert path.name == "toy_fy24.json"

    # Round-tripped through the stage-A model, so a change to either side
    # that breaks the other fails here rather than in stage E.
    reloaded = Extraction.model_validate_json(path.read_text(encoding="utf-8"))
    assert reloaded.document.sha256 == extraction.document.sha256
    assert [f.field for f in reloaded.facts] == [f.field for f in extraction.facts]
    assert reloaded.document.source_units is Units.INR_CRORE


def test_dropped_facts_are_written_alongside_the_facts(pl_page, tmp_path):
    from tieout.schema import DroppedFact

    dropped = [
        DroppedFact(
            field=Field13.OTHER_INCOME,
            value_as_printed="99,999",
            page=273,
            reason="not_found_in_document",
            detail="p273 searched",
        )
    ]
    extraction = _extraction(pl_page, dropped=dropped)
    payload = json.loads(
        write_extraction(extraction, tmp_path).read_text(encoding="utf-8")
    )
    # The miss rate is readable from the artefact itself, without running
    # anything. That is the point of keeping them.
    assert payload["dropped"][0]["reason"] == "not_found_in_document"
    assert payload["dropped"][0]["value_as_printed"] == "99,999"


def test_the_csv_carries_the_citation(pl_page, tmp_path):
    extraction = _extraction(pl_page)
    path = write_csv([extraction], tmp_path / "facts.csv")
    rows = list(csv.DictReader(path.read_text(encoding="utf-8").splitlines()))
    assert len(rows) == 1
    assert rows[0]["doc_id"] == "toy_fy24"
    assert rows[0]["field"] == "revenue_from_operations"
    assert rows[0]["page"] == "273"
    assert rows[0]["verified"] == "true"
    assert len(rows[0]["bbox"].split(",")) == 4
    # The printed string survives into the CSV: a reader can compare it with
    # the normalised value without opening the JSON.
    assert rows[0]["value_as_printed"] == "153,670"


def test_the_csv_is_empty_but_valid_when_nothing_was_emitted(pl_page, tmp_path):
    extraction = _extraction(pl_page, facts=[])
    path = write_csv([extraction], tmp_path / "facts.csv")
    assert path.read_text(encoding="utf-8").splitlines()[0].startswith("doc_id,")
    assert not fact_rows(extraction)


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------

from tieout import corpus  # noqa: E402
from tieout.extract import extract_document  # noqa: E402
from tieout.providers import build  # noqa: E402

needs_corpus = pytest.mark.skipif(
    not (corpus.PDF_DIR / "infy_fy24.pdf").exists(),
    reason="corpus PDFs not present; run scripts/fetch.py",
)


@needs_corpus
@pytest.mark.parametrize("source", corpus.load(), ids=lambda s: s.doc_id)
def test_every_emitted_fact_is_verified_and_citable(source, tmp_path):
    """Stage D's exit gate, as an assertion.

    Run with the stub provider, so this measures the *pipeline's* property and
    not a model's accuracy: whatever reaches the JSON must be verified, carry
    a page, carry a box, and carry the line it was read from. A provider that
    invented figures would show up here as dropped facts, never as emitted
    ones.
    """
    outcome = extract_document(
        source.pdf_path, provider=build("stub"), work=tmp_path
    )
    extraction = outcome.extraction

    assert extraction.facts, f"{source.doc_id}: nothing emitted at all"
    for fact in extraction.facts:
        assert fact.verified, f"{source.doc_id}: {fact.field} is unverified"
        assert fact.citation.bbox is not None, f"{source.doc_id}: {fact.field} has no box"
        assert fact.citation.page >= 1
        assert fact.citation.snippet.strip()
        assert fact.confidence is not None

    # And the document metadata is derived, not assumed.
    assert extraction.document.sha256 == source.sha256
    assert extraction.document.fiscal_year == source.fiscal_year
    assert extraction.document.basis is Basis.CONSOLIDATED
