"""Pipeline stage 3 — read.

Takes the pages stage 2 located, hands them to a provider, and attaches a
citation to every figure the provider says it saw. Nothing here judges whether
a figure is *right*: that is stage 4's job, and stage E's to measure. What this
stage guarantees is narrower and is the precondition for both: every fact that
leaves here names a page, a row label and the exact characters printed, and
carries a bounding box whenever that string is genuinely on that page.

Two deliberate decisions, both answering cross-questions in plan.md:

*One call per statement, not per page.* plan.md says "one page per call to
start", and ``--batch page`` does exactly that. The default is per statement
because the units header lives above the figures: a statement that runs onto a
second page has its "(Rs. in crore)" only on the first, and a per-page call
reading page 2 cannot see it. Splitting pages converts a visible units header
into a null, and a null units header is the input to the worst failure mode in
this project.

*Anchoring happens here, not in stage 4.* plan.md puts bbox derivation in
stage D, but stage C's own exit gate asks for facts carrying a bbox. Rather
than pick one, the matcher lives in ``anchor.py`` and both stages call it —
stage 3 to cite, stage 4 to verify. The model is never asked for coordinates.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from . import corpus
from .anchor import AnchorMethod, anchor, lines as page_lines
from .cost import CostLedger
from .ingest import RASTER_DPI, Document, ingest
from .locate import LocateResult, locate
from .cache import ReadCache
from .providers import PageInput, Provider, ReadRequest, ReadResult, fields_for
from .schema import Citation, Field13, RawFact, Statement

log = logging.getLogger(__name__)

#: How many located pages per statement to send. Stage B returns at most 2.
MAX_PAGES_PER_STATEMENT = 2


class AnchoredFact(BaseModel):
    """A raw fact plus where its printed string actually is.

    Stage 3's output unit. Kept here rather than in ``schema.py`` because the
    stage-A contract was frozen on purpose and this is an intermediate shape
    between stages, not part of the emitted output — ``Fact`` is what reaches
    a reader, and stage 5 builds those.
    """

    model_config = ConfigDict(extra="forbid")

    raw: RawFact
    citation: Citation
    #: "exact" — found as printed. "despaced" — found after normalising
    #: separators. "none" — the printed string is not on the cited page, so
    #: there is no bbox and stage 4 will drop this fact.
    anchor_method: AnchorMethod

    @property
    def anchored(self) -> bool:
        return self.citation.bbox is not None

    @property
    def field_name(self) -> Field13:
        return self.raw.field


class StatementReading(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: Statement
    pages: list[int]
    facts: list[AnchoredFact] = Field(default_factory=list)
    note: str | None = None
    error: str | None = None


class DocumentReading(BaseModel):
    """Everything stage 3 produced for one document."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str
    sha256: str
    page_count: int
    provider: str
    model: str
    statements: list[StatementReading] = Field(default_factory=list)
    cost: dict = Field(default_factory=dict)

    @property
    def facts(self) -> list[AnchoredFact]:
        return [f for s in self.statements for f in s.facts]

    @property
    def anchored_count(self) -> int:
        return sum(1 for f in self.facts if f.anchored)

    @property
    def coverage(self) -> str:
        return f"{len(self.facts)}/{len(Field13)}"


@dataclass(slots=True)
class ReadPlan:
    """What a run intends to do, before it spends anything.

    Produced by ``plan_document`` so ``--dry-run`` can print the call count and
    page count without a provider, and so the cost of a corpus run is knowable
    in advance rather than discovered on the bill.
    """

    doc_id: str
    requests: list[ReadRequest] = field(default_factory=list)
    document: Document | None = None
    locate_result: LocateResult | None = None
    missing: list[Statement] = field(default_factory=list)

    @property
    def calls(self) -> int:
        return len(self.requests)

    @property
    def pages(self) -> int:
        return sum(len(r.pages) for r in self.requests)


def plan_document(
    pdf_path: Path | str,
    *,
    batch: str = "statement",
    work: Path | None = None,
    dpi: int = RASTER_DPI,
    max_pages: int = MAX_PAGES_PER_STATEMENT,
    pages_from: str = "locate",
    source: corpus.Source | None = None,
) -> ReadPlan:
    """Ingest, locate, rasterise the located pages, and build the requests.

    ``pages_from="labelled"`` takes the pages from corpus/sources.csv instead
    of running stage 2, so a stage-3 change can be measured without stage 2
    moving underneath it.
    """
    pdf_path = Path(pdf_path)
    source = source or corpus.find(str(pdf_path))
    doc_id = source.doc_id if source else pdf_path.stem

    # First pass: text layer only. Rasterising 3,500 pages to read 4 of them
    # is the reason ingest takes an explicit page list.
    document = ingest(pdf_path, work=work, dpi=dpi, rasterise=False)

    located: dict[Statement, list[int]]
    locate_result: LocateResult | None = None
    if pages_from == "labelled":
        if source is None:
            raise ValueError(
                f"{pdf_path.name}: --pages labelled needs a corpus/sources.csv row"
            )
        located = source.labelled_pages
    else:
        locate_result = locate(document, max_pages=max_pages)
        located = locate_result.statement_pages

    wanted = sorted({p for pages in located.values() for p in pages})
    if wanted:
        # Second pass: render only the pages a provider will actually see.
        document = ingest(
            pdf_path, work=work, dpi=dpi, rasterise=True, pages=wanted
        )

    plan = ReadPlan(
        doc_id=doc_id, document=document, locate_result=locate_result
    )

    for statement in (Statement.BALANCE_SHEET, Statement.PROFIT_AND_LOSS):
        numbers = located.get(statement) or []
        if not numbers:
            plan.missing.append(statement)
            continue

        inputs = [_page_input(document, n) for n in numbers[:max_pages]]
        groups = [[page] for page in inputs] if batch == "page" else [inputs]

        for group in groups:
            plan.requests.append(
                ReadRequest(
                    doc_id=doc_id,
                    statement=statement,
                    pages=tuple(group),
                    fields=fields_for(statement),
                    company=source.company if source else None,
                    fiscal_year=source.fiscal_year if source else None,
                )
            )

    return plan


def read_document(
    pdf_path: Path | str,
    *,
    provider: Provider,
    ledger: CostLedger | None = None,
    batch: str = "statement",
    work: Path | None = None,
    dpi: int = RASTER_DPI,
    max_pages: int = MAX_PAGES_PER_STATEMENT,
    pages_from: str = "locate",
    cache: "ReadCache | None" = None,
) -> DocumentReading:
    """Run stage 3 over one document.

    ``cache`` makes a rerun free for pages whose answer has not changed. Pass
    None to call the provider every time - which is what the tests do, so that
    a cached answer can never be mistaken for a working one.
    """
    ledger = ledger if ledger is not None else CostLedger()
    plan = plan_document(
        pdf_path,
        batch=batch,
        work=work,
        dpi=dpi,
        max_pages=max_pages,
        pages_from=pages_from,
    )
    document = plan.document
    assert document is not None  # plan_document always ingests

    reading = DocumentReading(
        doc_id=plan.doc_id,
        sha256=document.sha256,
        page_count=document.page_count,
        provider=provider.name,
        model=provider.model,
    )

    for statement in plan.missing:
        reading.statements.append(
            StatementReading(
                statement=statement,
                pages=[],
                error="stage 2 located no pages for this statement",
            )
        )

    by_statement: dict[Statement, StatementReading] = {}
    for request in plan.requests:
        result = None
        if cache is not None:
            result = cache.get(request, provider, document.sha256)
        if result is None:
            result = provider.read(request)
            if cache is not None:
                cache.put(request, provider, document.sha256, result)
        if result.cost is not None:
            ledger.record(result.cost)

        entry = by_statement.get(request.statement)
        if entry is None:
            entry = StatementReading(statement=request.statement, pages=[])
            by_statement[request.statement] = entry
            reading.statements.append(entry)

        entry.pages = sorted(set(entry.pages) | set(request.page_numbers))
        entry.facts.extend(_anchor_facts(result, document))
        entry.note = _join(entry.note, result.note)
        if result.failed:
            entry.error = _join(entry.error, result.cost.error)

    reading.cost = ledger.summary()
    return reading


def _page_input(document: Document, number: int) -> PageInput:
    page = document.page(number)
    try:
        image_path: Path | None = document.raster_path(number)
        if image_path is not None and not image_path.exists():
            image_path = None
    except RuntimeError:
        image_path = None

    rows = tuple(
        " ".join(w.text for w in words).strip()
        for _y, words in page_lines(page)
    )

    return PageInput(
        number=number,
        image_path=image_path,
        text=page.text,
        rows=tuple(row for row in rows if row),
        width=page.width,
        height=page.height,
        has_text_layer=page.has_text_layer,
    )


def _anchor_facts(result: ReadResult, document: Document) -> list[AnchoredFact]:
    """Attach a citation to each raw fact by finding its printed string.

    A fact whose string cannot be found keeps its citation — page and snippet
    are still what the model asserted — but gets no bbox and is marked
    ``anchor_method="none"``. Dropping it here would hide the pipeline's own
    miss rate, which is the number stage E exists to report.
    """
    out: list[AnchoredFact] = []

    for raw in result.facts:
        page = document.page(raw.page)
        found = anchor(
            page, raw.value_as_printed, row_label=raw.row_label_as_printed
        )

        if found is None:
            log.debug(
                "%s: %s = %r not found on page %d",
                result.request.doc_id,
                raw.field.value,
                raw.value_as_printed,
                raw.page,
            )
            citation = Citation(
                page=raw.page,
                bbox=None,
                # The snippet must be non-empty, and the only text we can
                # honestly offer is what the model said it read.
                snippet=f"{raw.row_label_as_printed} {raw.value_as_printed}".strip(),
                column=raw.column,
            )
            out.append(
                AnchoredFact(raw=raw, citation=citation, anchor_method="none")
            )
            continue

        out.append(
            AnchoredFact(
                raw=raw,
                citation=Citation(
                    page=raw.page,
                    bbox=found.bbox,
                    snippet=found.snippet,
                    column=raw.column,
                ),
                anchor_method=found.method,
            )
        )

    return out


def _join(current: str | None, addition: str | None) -> str | None:
    if not addition:
        return current
    return addition if not current else f"{current} | {addition}"
