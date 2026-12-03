"""Pipeline stage 6 — emit.

Writes what stage 5 produced: one JSON file per document validating against
the stage-A ``Extraction`` contract, one CSV across the run for anyone who
would rather open a spreadsheet, and the cost record.

The JSON is the artefact the project's claim is made about, so the shape is
not negotiable: every fact carries its citation, and the facts that did not
survive are written alongside in ``dropped`` rather than omitted. A reader
comparing the two lists can see the pipeline's own miss rate without running
anything, which is the point — "zero unverified figures" is only worth
believing if the figures that were refused are visible too.

The CSV is deliberately flat and deliberately lossy: it carries the page and
the bbox as text so a row can be traced back, but the JSON is the record.
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
import logging
import re
from pathlib import Path

from . import corpus
from .ingest import Document
from .schema import (
    Basis,
    DocumentMeta,
    Extraction,
    Fact,
    Statement,
    Units,
)
from .verify import year_columns

log = logging.getLogger(__name__)

CSV_COLUMNS = (
    "doc_id",
    "field",
    "value_normalised",
    "value_as_printed",
    "units_as_printed",
    "page",
    "column",
    "bbox",
    "verified",
    "confidence",
    "flags",
    "snippet",
)


class EmitError(RuntimeError):
    """Raised when a document cannot be described honestly.

    Deliberately not a fallback. ``DocumentMeta`` requires a fiscal year, a
    period end and the units the document reports in; inventing any of them to
    get a file written would put a plausible lie in the output, which is the
    failure mode this project is built against.
    """


def period_end_for(fiscal_year: str) -> _dt.date:
    """Indian fiscal years end on 31 March, so FY2024 ends 2024-03-31."""
    match = re.fullmatch(r"FY(\d{4})", fiscal_year)
    if not match:
        raise EmitError(f"fiscal year {fiscal_year!r} is not of the form FY2024")
    return _dt.date(int(match.group(1)), 3, 31)


def derive_fiscal_year(
    document: Document, statement_pages: dict[Statement, list[int]]
) -> str | None:
    """The fiscal year the statement pages themselves name.

    Used when a document is not in ``corpus/sources.csv``. Takes the latest
    year printed over a column, since the statement's own current-year column
    is by definition the year it reports.
    """
    years: list[int] = []
    for pages in statement_pages.values():
        for number in pages:
            try:
                page = document.page(number)
            except IndexError:
                continue
            years.extend(c.year for c in year_columns(page))
    return f"FY{max(years)}" if years else None


def derive_basis(
    document: Document, statement_pages: dict[Statement, list[int]]
) -> Basis:
    """Consolidated or standalone, read off the located pages.

    Stage 2 aims at the consolidated statements and stage 3's prompt refuses a
    standalone page, but neither is a guarantee, and reading a standalone
    statement as consolidated is a whole-document error. So the emitted basis
    is what the pages actually say.
    """
    for pages in statement_pages.values():
        for number in pages:
            try:
                page = document.page(number)
            except IndexError:
                continue
            squashed = re.sub(r"[^a-z]+", "", page.text.lower())
            if "consolidated" in squashed:
                return Basis.CONSOLIDATED
    return Basis.STANDALONE


def build_extraction(
    *,
    doc_id: str,
    document: Document,
    facts: list[Fact],
    dropped: list,
    statement_pages: dict[Statement, list[int]],
    source_units: Units | None,
    source: corpus.Source | None = None,
) -> Extraction:
    fiscal_year = (
        source.fiscal_year
        if source
        else derive_fiscal_year(document, statement_pages)
    )
    if not fiscal_year:
        raise EmitError(
            f"{doc_id}: no fiscal year in corpus/sources.csv and none printed "
            "over a column on the located pages"
        )
    if source_units is None:
        raise EmitError(
            f"{doc_id}: no units header found on any located page, so the "
            "document's reporting scale is unknown"
        )

    meta = DocumentMeta(
        doc_id=doc_id,
        company=source.company if source else doc_id,
        fiscal_year=fiscal_year,
        period_end=period_end_for(fiscal_year),
        basis=derive_basis(document, statement_pages),
        source_units=source_units,
        source_file=document.path.name,
        sha256=document.sha256,
        page_count=document.page_count,
    )

    return Extraction(
        document=meta,
        facts=facts,
        dropped=dropped,
        statement_pages={k: list(v) for k, v in statement_pages.items() if v},
    )


def write_extraction(extraction: Extraction, out_dir: Path | str) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{extraction.document.doc_id}.json"
    target.write_text(
        extraction.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    return target


def fact_rows(extraction: Extraction) -> list[dict]:
    rows = []
    for fact in extraction.facts:
        bbox = fact.citation.bbox
        rows.append(
            {
                "doc_id": extraction.document.doc_id,
                "field": fact.field.value,
                "value_normalised": repr(fact.value_normalised),
                "value_as_printed": fact.value_as_printed,
                "units_as_printed": fact.units_as_printed.value,
                "page": fact.citation.page,
                "column": fact.citation.column.value,
                "bbox": (
                    ",".join(f"{v:.4f}" for v in bbox.as_tuple()) if bbox else ""
                ),
                "verified": "true" if fact.verified else "false",
                "confidence": fact.confidence.value,
                "flags": ";".join(f.value for f in fact.flags),
                "snippet": fact.citation.snippet,
            }
        )
    return rows


def write_csv(extractions: list[Extraction], path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(CSV_COLUMNS))
        writer.writeheader()
        for extraction in extractions:
            writer.writerows(fact_rows(extraction))
    return path


def write_run_summary(rows: list[dict], path: Path | str) -> Path:
    """A per-document roll-up of what each stage did.

    Not a metrics report — stage E owns that, against hand-made labels. This
    only says how many figures each stage passed on, which is what tells you a
    run went wrong without opening eight JSON files.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return path


__all__ = [
    "CSV_COLUMNS",
    "EmitError",
    "build_extraction",
    "derive_basis",
    "derive_fiscal_year",
    "fact_rows",
    "period_end_for",
    "write_csv",
    "write_extraction",
    "write_run_summary",
]
