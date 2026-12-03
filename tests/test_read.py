"""Stage C tests: pipeline stage 3.

No test here makes a network call or needs credentials. Two doubles stand in
for a model: ``StubProvider``, which reads the text layer by row label, and
``ScriptedProvider``, which returns exactly the facts a test asks for —
including facts that are *not* on the page, which is how the anchoring
behaviour that stage D depends on gets tested without waiting for stage D.

What these tests do not do is measure accuracy. plan.md is explicit that stage
C's gate excludes it: accuracy is stage E's job, against hand-made labels.
"""

from __future__ import annotations

import json

import pymupdf as fitz
import pytest

from tieout.cost import CallCost, CostLedger
from tieout.providers import PROVIDERS, build, fields_for
from tieout.providers.base import Provider, ReadRequest, ReadResult
from tieout.read import plan_document, read_document
from tieout.schema import Column, Field13, RawFact, Statement

# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------

PL_ROWS = [
    "CONSOLIDATED STATEMENT OF PROFIT AND LOSS",
    "(Rs. in crore)",
    "Revenue from operations           15,367.00     13,891.00",
    "Other income                       1,234.56        987.65",
    "Total income                      16,601.56     14,878.65",
    "Finance costs                        456.78        512.34",
    "Depreciation and amortisation expense  789.01      654.32",
    "Total expenses                    12,000.00     11,000.00",
    "Profit before tax                  4,601.56      3,878.65",
    "Total tax expense                  1,150.39        969.66",
    "Profit for the year                3,451.17      2,908.99",
    "Basic earnings per share               82.41        69.47",
]

BS_ROWS = [
    "CONSOLIDATED BALANCE SHEET",
    "(Rs. in crore)",
    "Total equity                      75,000.00     68,000.00",
    "Total borrowings                   9,500.00     10,250.00",
    "Cash and cash equivalents          3,200.00      2,750.00",
    "Trade receivables                  8,100.00      7,400.00",
    "Total assets                      98,765.00     91,200.00",
]


@pytest.fixture
def toy_pdf(tmp_path):
    """Four pages: filler, balance sheet, P&L, filler.

    Page numbers are deliberately not 1 and 2, so a bug that confuses a page
    index with a page number shows up as a failure rather than passing by
    coincidence.
    """
    doc = fitz.open()
    doc.new_page(width=595, height=842).insert_text(
        (72, 100), "Independent Auditor's Report"
    )

    page = doc.new_page(width=595, height=842)
    for i, row in enumerate(BS_ROWS):
        page.insert_text((60, 90 + i * 18), row)

    page = doc.new_page(width=595, height=842)
    for i, row in enumerate(PL_ROWS):
        page.insert_text((60, 90 + i * 18), row)

    doc.new_page(width=595, height=842).insert_text((72, 100), "Notes to accounts")

    path = tmp_path / "toy_fy24.pdf"
    doc.save(path)
    doc.close()
    return path


class ScriptedProvider(Provider):
    """Returns exactly what a test hands it. The honest test double."""

    name = "scripted"
    model = "stub"

    def __init__(self, facts_by_statement: dict[Statement, list[RawFact]]):
        self.facts_by_statement = facts_by_statement
        self.requests: list[ReadRequest] = []

    def read(self, request: ReadRequest) -> ReadResult:
        self.requests.append(request)
        return ReadResult(
            request=request,
            facts=list(self.facts_by_statement.get(request.statement, [])),
            cost=CallCost(
                model=self.model,
                label=request.label,
                input_tokens=1_000,
                output_tokens=100,
                latency_ms=12.0,
                pages=len(request.pages),
            ),
        )


def _fact(field: Field13, value: str, label: str, page: int) -> RawFact:
    return RawFact(
        field=field,
        value_as_printed=value,
        row_label_as_printed=label,
        page=page,
        column=Column.CURRENT_YEAR,
    )


# --------------------------------------------------------------------------
# The provider boundary
# --------------------------------------------------------------------------


def _imported_modules(module) -> set[str]:
    """Every module name a module imports, by reading its AST.

    Parsed rather than grepped so that prose mentioning a provider in a
    docstring does not fail the test, and an import hidden inside a function
    does not pass it.
    """
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(module))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_no_provider_sdk_reaches_the_interface_or_the_orchestration():
    """The swappable-model claim in the README has to be structurally true,
    not aspirational. Exactly one module in the project may import a model
    SDK; if the interface or the stage-3 orchestration does, the claim is
    false."""
    import ast
    import inspect

    from tieout import providers, read as read_module
    from tieout.providers import base, claude, stub

    for module in (base, stub, read_module, providers):
        assert "anthropic" not in _imported_modules(module), module.__name__

    # And the one module that is allowed to import it does so lazily, inside a
    # method, so importing it needs neither the SDK nor a key.
    top_level = {
        alias.name
        for node in ast.parse(inspect.getsource(claude)).body
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "anthropic" not in top_level


def test_importing_the_claude_provider_needs_no_credentials(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

    from tieout.providers.claude import ClaudeProvider

    provider = ClaudeProvider()
    # Constructing must not touch the network or the credential chain; the
    # client is built on first use.
    assert provider.describe() == {
        "provider": "claude",
        "model": "claude-opus-5-5",
    }


def test_registry_builds_each_provider_by_name():
    assert set(PROVIDERS) == {"claude", "stub"}
    assert build("stub").name == "stub"
    with pytest.raises(KeyError):
        build("gpt-whatever")


def test_fields_for_splits_the_thirteen_without_overlap():
    pl = fields_for(Statement.PROFIT_AND_LOSS)
    bs = fields_for(Statement.BALANCE_SHEET)
    assert len(pl) == 10 and len(bs) == 3
    assert not set(pl) & set(bs)
    assert set(pl) | set(bs) == set(Field13)


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------


def test_plan_makes_one_call_per_statement_by_default(toy_pdf, tmp_path):
    plan = plan_document(toy_pdf, work=tmp_path / "work")
    assert plan.calls == 2
    labels = {r.label for r in plan.requests}
    assert labels == {"toy_fy24:balance_sheet", "toy_fy24:profit_and_loss"}


def test_plan_per_page_mode_makes_one_call_per_page(toy_pdf, tmp_path):
    plan = plan_document(toy_pdf, batch="page", work=tmp_path / "work")
    assert plan.calls == plan.pages
    for request in plan.requests:
        assert len(request.pages) == 1


def test_plan_locates_the_right_pages_and_rasterises_only_those(toy_pdf, tmp_path):
    work = tmp_path / "work"
    plan = plan_document(toy_pdf, work=work)
    by_statement = {r.statement: r.page_numbers for r in plan.requests}
    assert by_statement[Statement.BALANCE_SHEET] == (2,)
    assert by_statement[Statement.PROFIT_AND_LOSS] == (3,)

    rasters = sorted(p.name for p in plan.document.raster_dir.glob("page-*.png"))
    # Four-page document, two pages needed. Rendering all four would be the
    # 3,523-page mistake in miniature.
    assert rasters == ["page-0002.png", "page-0003.png"]


def test_plan_passes_the_page_image_and_text_to_the_provider(toy_pdf, tmp_path):
    plan = plan_document(toy_pdf, work=tmp_path / "work")
    page = plan.requests[0].pages[0]
    assert page.image_path is not None and page.image_path.exists()
    assert page.has_text_layer
    assert "CONSOLIDATED" in page.text.upper()


# --------------------------------------------------------------------------
# Reading and anchoring
# --------------------------------------------------------------------------


def test_facts_that_are_on_the_page_get_a_bbox(toy_pdf, tmp_path):
    provider = ScriptedProvider(
        {
            Statement.PROFIT_AND_LOSS: [
                _fact(
                    Field13.REVENUE_FROM_OPERATIONS,
                    "15,367.00",
                    "Revenue from operations",
                    3,
                )
            ],
            Statement.BALANCE_SHEET: [
                _fact(Field13.TOTAL_EQUITY, "75,000.00", "Total equity", 2)
            ],
        }
    )
    reading = read_document(toy_pdf, provider=provider, work=tmp_path / "work")

    assert len(reading.facts) == 2
    assert reading.anchored_count == 2
    for fact in reading.facts:
        assert fact.citation.bbox is not None
        assert fact.anchor_method == "exact"
        assert fact.raw.value_as_printed in fact.citation.snippet


def test_a_fabricated_figure_gets_no_bbox_and_is_marked(toy_pdf, tmp_path):
    """The load-bearing test of stage C.

    A figure the model invents must not acquire coordinates. It is kept, not
    silently dropped, so the pipeline's own miss rate stays measurable — and
    stage 4 is what removes it from the output.
    """
    provider = ScriptedProvider(
        {
            Statement.PROFIT_AND_LOSS: [
                _fact(
                    Field13.REVENUE_FROM_OPERATIONS,
                    "99,999.99",
                    "Revenue from operations",
                    3,
                )
            ]
        }
    )
    reading = read_document(toy_pdf, provider=provider, work=tmp_path / "work")

    assert len(reading.facts) == 1
    fabricated = reading.facts[0]
    assert fabricated.citation.bbox is None
    assert fabricated.anchor_method == "none"
    assert not fabricated.anchored
    assert reading.anchored_count == 0


def test_the_citation_snippet_is_the_whole_printed_row(toy_pdf, tmp_path):
    provider = ScriptedProvider(
        {
            Statement.PROFIT_AND_LOSS: [
                _fact(Field13.OTHER_INCOME, "1,234.56", "Other income", 3)
            ]
        }
    )
    reading = read_document(toy_pdf, provider=provider, work=tmp_path / "work")
    snippet = reading.facts[0].citation.snippet
    # A reader should see the row, not a bare number floating on a page.
    assert "Other income" in snippet and "1,234.56" in snippet


def test_out_of_scope_and_duplicate_facts_are_dropped(toy_pdf, tmp_path):
    """A P&L call that returns a balance-sheet field, or the same field twice,
    is the provider exceeding its request. Stage 4 should not have to police
    that, so the Claude provider filters it."""
    from tieout.providers.claude import ClaudeProvider, PageReading

    provider = ClaudeProvider(client=object())
    request = ReadRequest(
        doc_id="toy_fy24",
        statement=Statement.PROFIT_AND_LOSS,
        pages=(),
        fields=fields_for(Statement.PROFIT_AND_LOSS),
    )
    reading = PageReading(
        facts=[
            _fact(Field13.TOTAL_EQUITY, "75,000.00", "Total equity", 3),
            _fact(Field13.OTHER_INCOME, "1,234.56", "Other income", 3),
            _fact(Field13.OTHER_INCOME, "9,999.99", "Other income", 3),
        ]
    )
    # pages=() means no page number is in scope either, so everything goes -
    # a fact citing a page the request never sent is out of scope by
    # definition.
    assert provider._keep_requested(reading.facts, request) == []

    in_scope = ReadRequest(
        doc_id="toy_fy24",
        statement=Statement.PROFIT_AND_LOSS,
        pages=(_page_stub(3),),
        fields=fields_for(Statement.PROFIT_AND_LOSS),
    )
    kept = provider._keep_requested(reading.facts, in_scope)
    assert [f.field for f in kept] == [Field13.OTHER_INCOME]
    assert kept[0].value_as_printed == "1,234.56"


def _page_stub(number: int):
    from tieout.providers.base import PageInput

    return PageInput(
        number=number,
        image_path=None,
        text="",
        width=595.0,
        height=842.0,
        has_text_layer=False,
    )


def test_a_statement_with_no_located_pages_is_recorded_not_skipped(tmp_path):
    """Silence is the failure mode this project exists to prevent. If stage 2
    found nothing, the output must say so."""
    doc = fitz.open()
    doc.new_page(width=595, height=842).insert_text((72, 100), "Nothing here")
    path = tmp_path / "empty_fy24.pdf"
    doc.save(path)
    doc.close()

    provider = ScriptedProvider({})
    reading = read_document(path, provider=provider, work=tmp_path / "work")

    assert len(reading.statements) == 2
    assert all(s.error for s in reading.statements)
    assert reading.facts == []


# --------------------------------------------------------------------------
# Cost
# --------------------------------------------------------------------------


def test_every_call_lands_in_the_ledger(toy_pdf, tmp_path):
    ledger = CostLedger()
    provider = ScriptedProvider({})
    reading = read_document(
        toy_pdf, provider=provider, ledger=ledger, work=tmp_path / "work"
    )
    assert len(ledger) == 2 == len(provider.requests)
    assert ledger.summary()["calls"] == 2
    assert reading.cost["pages"] == 2


def test_a_provider_failure_is_recorded_and_does_not_abort_the_run(
    toy_pdf, tmp_path
):
    class FailingProvider(Provider):
        name = "failing"
        model = "stub"

        def read(self, request):
            return ReadResult(
                request=request,
                facts=[],
                cost=CallCost(
                    model=self.model,
                    label=request.label,
                    input_tokens=500,
                    latency_ms=50.0,
                    pages=len(request.pages),
                    error="APIConnectionError: simulated",
                ),
            )

    ledger = CostLedger()
    reading = read_document(
        toy_pdf, provider=FailingProvider(), ledger=ledger, work=tmp_path / "work"
    )
    assert len(ledger.failures) == 2
    assert all("simulated" in (s.error or "") for s in reading.statements)
    assert reading.facts == []


def test_reading_serialises_to_json(toy_pdf, tmp_path):
    provider = ScriptedProvider(
        {
            Statement.BALANCE_SHEET: [
                _fact(Field13.TOTAL_EQUITY, "75,000.00", "Total equity", 2)
            ]
        }
    )
    reading = read_document(toy_pdf, provider=provider, work=tmp_path / "work")
    data = json.loads(reading.model_dump_json())
    assert data["doc_id"] == "toy_fy24"
    assert len(data["sha256"]) == 64
    fact = data["statements"][0]["facts"][0]
    assert fact["citation"]["bbox"]["x0"] < fact["citation"]["bbox"]["x1"]
    assert fact["raw"]["value_as_printed"] == "75,000.00"


# --------------------------------------------------------------------------
# The stub provider
# --------------------------------------------------------------------------


def test_the_stub_provider_reads_something_and_says_it_is_a_stub(toy_pdf, tmp_path):
    reading = read_document(
        toy_pdf, provider=build("stub"), work=tmp_path / "work"
    )
    assert reading.provider == "stub"
    assert reading.facts, "the stub should find at least some rows by label"
    for fact in reading.facts:
        # Nothing the stub produces may ever be mistaken for a model reading.
        assert "stub provider" in (fact.raw.model_note or "")
