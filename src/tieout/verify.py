"""Pipeline stage 4 — verify.

The stage the whole project exists for. A figure the model returned is only
allowed onward if its printed characters can be found in the source. Nothing
here trusts the model's own account of where it looked: the page is searched,
the box is derived from word coordinates, and the year column is read off the
page's own headings rather than taken from the model's claim.

Three outcomes, per plan.md stage D:

``verified``   the printed string is on the page the model cited.
``corrected``  it is not on that page but is on another page of the same
               statement, so the citation is rewritten and flagged. This is a
               citation error, not a reading error, and conflating the two
               would misattribute a stage-2/stage-3 page mix-up to the model's
               arithmetic.
``dropped``    it is nowhere in the statement's pages. The figure does not
               leave the pipeline; a ``DroppedFact`` is recorded instead, so
               the miss is counted rather than hidden.

Matching is deliberately not "does the page contain these digits". It is
``anchor.anchor``, the same matcher stage 3 used to cite, which requires a
consecutive run of words on one printed line and refuses to weld two table
columns together. The sharpest question in plan.md is the false-negative rate
of exactly this rule — a stricter matcher drops good data and *improves* the
accuracy score while quietly reducing coverage, which is why coverage is one
of the six metrics and why `anchor_method` is recorded per fact.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from .anchor import AnchorMethod, Anchored, anchor, lines as page_lines
from .ingest import Document, Page
from .ocr import OcrEngine, ocr_page
from .read import DocumentReading
from .schema import Citation, Column, DroppedFact, Flag, RawFact, Statement

log = logging.getLogger(__name__)


class Outcome(StrEnum):
    VERIFIED = "verified"
    CORRECTED = "corrected"
    DROPPED = "dropped"


class ColumnBasis(StrEnum):
    """How the year column was decided. Recorded because "which column did it
    match" is a cross-question in plan.md and because the three bases have
    visibly different trustworthiness."""

    YEAR_HEADER = "year_header"
    """Matched against the page's own year headings — the only one that is
    evidence rather than convention."""

    LEFTMOST_COLUMN = "leftmost_column"
    """No usable year heading on the page, so the leftmost figure column was
    taken as the current year. True of all 8 corpus documents, but it is a
    convention and not a fact about the page."""

    MODEL_CLAIM = "model_claim"
    #: The box is not in any figure column - typically the note-reference
    #: column. The figure is printed and verifies; it is just not a figure.
    OUTSIDE_COLUMNS = "outside_columns"
    """Neither a year heading nor a figure column could be found. The model's
    claim is passed through, unchecked, and confidence is capped."""


# --------------------------------------------------------------------------
# Year columns
# --------------------------------------------------------------------------

#: A fiscal span, '2023-24' or '2023/24', which names the year it *ends* in.
_SPAN = re.compile(r"^(?:19|20)\d{2}\s*[-/]\s*(\d{2})[.,;:]?$")
#: A bare year, '2024' or '2024,'.
_BARE = re.compile(r"^((?:19|20)\d{2})[.,;:]?$")
#: A full date, '31-3-2024' or '31/03/2024'. Matched strictly, to the end
#: of the token: L&T's balance sheet prints figures like '1952.33' inside
#: the header band, and a loose search for four digits reads those as
#: years and invents two columns thirteen years apart.
_DATE = re.compile(r"^\d{1,2}[-/.]\d{1,2}[-/.]((?:19|20)\d{2})[.,;:]?$")

#: Year headings sit above the figures. Searching the whole page would find the
#: comparatives inside a note, so only the top of the page is considered.
HEADER_BAND = 0.45

#: A word is figure-shaped if it is mostly digits. Used to find the table's
#: columns when the page prints no year heading (a continuation page).
_FIGURE_WORD = re.compile(r"^[(₹Rs.]*-?\d[\d,.\s]*\)?$")

#: Two numeric words belong to the same column if their centres are within this
#: many points. Measured on the corpus: column centres are 60-100pt apart and
#: right-aligned figures inside one column vary by under 25pt.
COLUMN_TOLERANCE_PT = 30.0


def year_of(token: str) -> int | None:
    """The year a heading token names, or None.

    ``'2024'`` and ``'31-3-2024'`` are 2024. ``'2023-24'`` is also 2024: an
    Indian fiscal year is named by the calendar year it ends in, so a column
    headed 2023-24 is the FY2024 column. Getting this backwards swaps every
    figure in the document for its comparative, which is why it is one
    function with its own test rather than an inline regex.
    """
    token = token.strip()
    span = _SPAN.match(token)
    if span:
        return 2000 + int(span.group(1))
    for pattern in (_BARE, _DATE):
        hit = pattern.match(token)
        if hit:
            return int(hit.group(1))
    return None


@dataclass(frozen=True, slots=True)
class YearColumn:
    year: int
    centre: float


def year_columns(page: Page) -> tuple[YearColumn, ...]:
    """The page's year column headings, left to right.

    Takes the *lowest* qualifying line in the header band, because a statement
    page often carries the year twice — once in the title ("as at March 31,
    2024") and once over the columns — and only the second one has an x
    position that means anything.
    """
    cutoff = page.height * HEADER_BAND
    best: tuple[YearColumn, ...] = ()

    for y, words in page_lines(page):
        if y > cutoff:
            break
        found: list[YearColumn] = []
        for word in words:
            year = year_of(word.text)
            if year is None:
                continue
            centre = (word.x0 + word.x1) / 2.0
            if found and abs(found[-1].centre - centre) < COLUMN_TOLERANCE_PT:
                continue  # 'March 31, 2024' can tokenise into two year-ish words
            found.append(YearColumn(year=year, centre=centre))
        if _is_comparative(found):
            best = tuple(sorted(found, key=lambda c: c.centre))

    return best


def _is_comparative(found: list[YearColumn]) -> bool:
    """Whether a line's year tokens look like a comparative column heading.

    The two columns of an Indian statement are consecutive years - FY2024
    against FY2023 - so a line offering 2024 and 2023 is a heading, while a
    line offering 1952 and 1965 is a row of figures that happens to begin
    with four digits. L&T's balance sheet contains exactly that row, inside
    the header band, and without this rule it decides the page's columns.
    """
    years = sorted({c.year for c in found})
    return any(b - a == 1 for a, b in zip(years, years[1:]))


def figure_columns(page: Page) -> tuple[float, ...]:
    """Centres of the page's numeric columns, left to right.

    The fallback for a continuation page, which prints figures under no
    heading at all. Only rows carrying two or more figures are counted, so a
    note reference standing alone does not invent a column.
    """
    counts: dict[float, int] = {}
    for _y, words in page_lines(page):
        numeric = [w for w in words if _FIGURE_WORD.match(w.text)]
        if len(numeric) < 2:
            continue
        for word in numeric:
            centre = (word.x0 + word.x1) / 2.0
            for key in counts:
                if abs(key - centre) <= COLUMN_TOLERANCE_PT:
                    counts[key] += 1
                    break
            else:
                counts[centre] = 1

    dense = sorted(
        (c for c, n in counts.items() if n >= 3), key=lambda c: -counts[c]
    )[:2]
    return tuple(sorted(dense))


def resolve_column(
    page: Page,
    bbox_centre_x: float,
    *,
    fiscal_year: str | None,
    claimed: Column,
) -> tuple[Column, ColumnBasis]:
    """Which year's column a box sits in.

    This is the answer to "the same figure appears twice on the page — how
    does verification know which one it matched?". It knows by geometry: the
    box has an x position, the page's year headings have x positions, and the
    nearest heading wins. The model's claim is used only when the page offers
    no evidence at all.
    """
    columns = year_columns(page)
    if len(columns) >= 2:
        nearest = min(columns, key=lambda c: abs(c.centre - bbox_centre_x))
        if _outside_every_column(columns, bbox_centre_x):
            return claimed, ColumnBasis.OUTSIDE_COLUMNS
        target = _fiscal_year_end(fiscal_year)
        if target is None:
            target = max(c.year for c in columns)
        is_current = nearest.year == target
        return (
            Column.CURRENT_YEAR if is_current else Column.PRIOR_YEAR,
            ColumnBasis.YEAR_HEADER,
        )

    figures = figure_columns(page)
    if len(figures) >= 2:
        # Convention, not evidence: every filing in the corpus prints the
        # current year first. Recorded as LEFTMOST_COLUMN so a reader can tell
        # this apart from a page that actually said so.
        nearest_index = min(
            range(len(figures)), key=lambda i: abs(figures[i] - bbox_centre_x)
        )
        return (
            Column.CURRENT_YEAR if nearest_index == 0 else Column.PRIOR_YEAR,
            ColumnBasis.LEFTMOST_COLUMN,
        )

    return claimed, ColumnBasis.MODEL_CLAIM


def _outside_every_column(
    columns: tuple["YearColumn", ...], centre_x: float
) -> bool:
    """Whether a box sits outside the figure columns entirely.

    Nearest-column-wins answers "which of these" but never "none of these",
    and a statement row has a column that is neither: the note reference.
    Infosys prints ``Revenue from operations 2.18 153,670 146,767``, and a
    model that returns ``2.18`` produces a figure that is genuinely on the
    page, in the right row, and verifies - then resolves to the current-year
    column because 2024's heading is the nearest one. Measured on that page:
    the note sits 84pt from the nearest heading while the two headings are
    59.5pt apart.

    The page's own column spacing is the scale, so there is no tuned constant
    here: a box further from every heading than the headings are from each
    other is not in a figure column. Widths differ per filing and the test
    travels with them.
    """
    spacing = min(
        abs(a.centre - b.centre)
        for i, a in enumerate(columns)
        for b in columns[i + 1 :]
    )
    if spacing <= 0:
        return False
    nearest = min(abs(c.centre - centre_x) for c in columns)
    return nearest > spacing


def _fiscal_year_end(fiscal_year: str | None) -> int | None:
    if not fiscal_year:
        return None
    digits = re.search(r"\d{4}", fiscal_year)
    return int(digits.group()) if digits else None


# --------------------------------------------------------------------------
# Verification
# --------------------------------------------------------------------------


@dataclass(slots=True)
class VerifiedFact:
    """A fact that survived stage 4, with everything stage 5 needs to normalise
    it and everything stage E needs to score it."""

    raw: RawFact
    citation: Citation
    outcome: Outcome
    anchor_method: AnchorMethod
    column_basis: ColumnBasis
    statement: Statement
    flags: list[Flag] = field(default_factory=list)

    @property
    def column_disagrees(self) -> bool:
        """The model named one year column; the page says another."""
        return (
            self.column_basis is not ColumnBasis.MODEL_CLAIM
            and self.citation.column is not self.raw.column
        )


@dataclass(slots=True)
class VerifyReport:
    doc_id: str
    verified: list[VerifiedFact] = field(default_factory=list)
    dropped: list[DroppedFact] = field(default_factory=list)
    statement_pages: dict[Statement, list[int]] = field(default_factory=dict)
    ocr_pages: list[int] = field(default_factory=list)

    @property
    def considered(self) -> int:
        return len(self.verified) + len(self.dropped)

    def count(self, outcome: Outcome) -> int:
        return sum(1 for f in self.verified if f.outcome is outcome)

    @property
    def column_disagreements(self) -> list[VerifiedFact]:
        return [f for f in self.verified if f.column_disagrees]

    def summary(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "considered": self.considered,
            "verified": self.count(Outcome.VERIFIED),
            "corrected": self.count(Outcome.CORRECTED),
            "dropped": len(self.dropped),
            "column_disagreements": len(self.column_disagreements),
            "ocr_pages": sorted(self.ocr_pages),
        }


def verify_fact(
    raw: RawFact,
    document: Document,
    *,
    statement: Statement,
    candidate_pages: list[int],
    fiscal_year: str | None = None,
    ocr: OcrEngine | None = None,
    dpi: int | None = None,
    ocr_pages: list[int] | None = None,
) -> VerifiedFact | DroppedFact:
    """Verify one figure. The cited page first, then the statement's others."""
    ordered = [raw.page] + [p for p in candidate_pages if p != raw.page]
    searched: list[str] = []

    for number in ordered:
        try:
            page = document.page(number)
        except IndexError:
            searched.append(f"p{number} out of range")
            continue

        flags: list[Flag] = []
        if not page.has_text_layer:
            page_or_none = _ocr(document, page, ocr, dpi, ocr_pages)
            if page_or_none is None:
                searched.append(f"p{number} has no text layer and no OCR engine")
                continue
            page = page_or_none
            flags.append(Flag.OCR_VERIFIED)

        found = anchor(
            page, raw.value_as_printed, row_label=raw.row_label_as_printed
        )
        if found is None:
            searched.append(f"p{number} searched")
            continue

        if number != raw.page:
            flags.append(Flag.CITATION_CORRECTED)

        return _build(
            raw,
            page,
            found,
            statement=statement,
            outcome=(
                Outcome.VERIFIED if number == raw.page else Outcome.CORRECTED
            ),
            fiscal_year=fiscal_year,
            flags=flags,
        )

    return DroppedFact(
        field=raw.field,
        value_as_printed=raw.value_as_printed,
        page=raw.page,
        reason="not_found_in_document",
        detail="; ".join(searched) or "no candidate pages",
    )


def _build(
    raw: RawFact,
    page: Page,
    found: Anchored,
    *,
    statement: Statement,
    outcome: Outcome,
    fiscal_year: str | None,
    flags: list[Flag],
) -> VerifiedFact:
    centre_x = (found.bbox.x0 + found.bbox.x1) / 2.0 * page.width
    column, basis = resolve_column(
        page, centre_x, fiscal_year=fiscal_year, claimed=raw.column
    )
    return VerifiedFact(
        raw=raw,
        citation=Citation(
            page=page.number,
            bbox=found.bbox,
            snippet=found.snippet,
            column=column,
        ),
        outcome=outcome,
        anchor_method=found.method,
        column_basis=basis,
        statement=statement,
        flags=flags,
    )


def _ocr(
    document: Document,
    page: Page,
    engine: OcrEngine | None,
    dpi: int | None,
    ocr_pages: list[int] | None,
) -> Page | None:
    if engine is None:
        return None
    try:
        image: Path | None = document.raster_path(page.number)
    except RuntimeError:
        image = None
    if image is None or not image.exists():
        log.info("page %d has no raster, cannot OCR", page.number)
        return None

    from .ingest import RASTER_DPI

    replaced = ocr_page(page, image, engine, dpi=dpi or RASTER_DPI)
    if ocr_pages is not None and page.number not in ocr_pages:
        ocr_pages.append(page.number)
    return replaced


def verify_reading(
    reading: DocumentReading,
    document: Document,
    *,
    fiscal_year: str | None = None,
    ocr: OcrEngine | None = None,
    dpi: int | None = None,
) -> VerifyReport:
    """Run stage 4 over everything stage 3 read for one document."""
    report = VerifyReport(doc_id=reading.doc_id)

    for statement_reading in reading.statements:
        pages = list(statement_reading.pages)
        report.statement_pages[statement_reading.statement] = pages

        for fact in statement_reading.facts:
            outcome = verify_fact(
                fact.raw,
                document,
                statement=statement_reading.statement,
                candidate_pages=pages,
                fiscal_year=fiscal_year,
                ocr=ocr,
                dpi=dpi,
                ocr_pages=report.ocr_pages,
            )
            if isinstance(outcome, DroppedFact):
                report.dropped.append(outcome)
            else:
                report.verified.append(outcome)

    _drop_duplicates(report)
    return report


def _drop_duplicates(report: VerifyReport) -> None:
    """One field, one fact. A two-page statement can have the same line item
    read twice — a subtotal repeated on the continuation page — and
    ``Extraction`` forbids duplicate fields. The verified-on-its-own-page copy
    wins over a corrected one; otherwise the first wins, which is the earlier
    page.
    """
    kept: dict[object, VerifiedFact] = {}
    for fact in report.verified:
        key = fact.raw.field
        incumbent = kept.get(key)
        if incumbent is None:
            kept[key] = fact
            continue
        if (
            incumbent.outcome is not Outcome.VERIFIED
            and fact.outcome is Outcome.VERIFIED
        ):
            loser, kept[key] = incumbent, fact
        else:
            loser = fact
        report.dropped.append(
            DroppedFact(
                field=loser.raw.field,
                value_as_printed=loser.raw.value_as_printed,
                page=loser.citation.page,
                reason="schema_invalid",
                detail=(
                    "duplicate reading of the same field; kept the copy on "
                    f"p{kept[key].citation.page}"
                ),
            )
        )
    report.verified = list(kept.values())


__all__ = [
    "COLUMN_TOLERANCE_PT",
    "ColumnBasis",
    "HEADER_BAND",
    "Outcome",
    "VerifiedFact",
    "VerifyReport",
    "YearColumn",
    "figure_columns",
    "resolve_column",
    "verify_fact",
    "verify_reading",
    "year_columns",
    "year_of",
]
