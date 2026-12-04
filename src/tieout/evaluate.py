"""Score an extraction against hand-made labels. Pipeline-external by design.

This is stage E's engine. Everything upstream of it produces figures; this
module is the only thing in the repo that says whether they are *right*, and
it says so against ``evals/ground_truth.csv`` — a file typed by hand from the
PDFs, with no model involvement at any point (plan.md §4: "This is the part
that must not be faked").

Three properties are deliberate:

1. **It never writes labels.** ``load_labels`` reads and validates; there is no
   code path here that can create or fill a ground-truth row. A missing label
   is a missing label, and the report says how many are missing rather than
   quietly scoring a smaller set.
2. **It reports six metrics, not one.** plan.md §4: "Do not report a single
   accuracy number — the breakdown is the part that shows judgement."
3. **It has no 'misc' bucket.** A miss whose cause cannot be *evidenced* from
   the extraction is marked ``unclassified`` and counted as outstanding work.
   The report prints those as a blocking list, so "every miss categorised" is
   a check rather than a claim.
"""

from __future__ import annotations

import csv
from collections import Counter
from dataclasses import dataclass, field as dc_field
from enum import StrEnum
from pathlib import Path

from .normalise import PER_SHARE_FIELDS, parse_printed
from .schema import (
    Basis,
    Column,
    Extraction,
    Fact,
    Field13,
    Flag,
    Units,
)

#: Two values count as an exact match within this *relative* distance. Not a
#: tolerance band: stage D measured that 5 of 66 normalised values do not
#: round-trip through binary floating point (Shriram Finance's 36,379.52 crore
#: reaches 363795199999.99994), so a strict ``==`` would score a correct figure
#: as wrong for reasons that have nothing to do with extraction.
EXACT_EPSILON = 1e-9

#: plan.md §4's tolerance metric: "within 0.5% (rounding, lakh/crore
#: conversion)". Wide enough to absorb a figure printed to fewer decimals than
#: the label was read at, narrow enough that a scale error never slips through
#: — the smallest scale confusion in play is 100x.
TOLERANCE = 0.005

#: Ratios between the unit multipliers, both directions. A figure whose digits
#: are right and whose magnitude is one of these is a unit error, not a reading
#: error, and plan.md tracks it separately because it is the silent killer.
_SCALE_RATIOS: tuple[float, ...] = tuple(
    sorted(
        {
            a.multiplier / b.multiplier
            for a in Units
            for b in Units
            if a is not b
        }
    )
)

REQUIRED_COLUMNS = ("doc_id", "field", "value_as_printed", "units_as_printed", "page")
OPTIONAL_COLUMNS = ("value_normalised", "column", "basis", "notes")


class LabelError(ValueError):
    """A ground-truth row that cannot be read.

    Raised rather than skipped. A silently dropped label shrinks the
    denominator of every metric in the report, which flatters the result by
    exactly the amount nobody can see.
    """


# --------------------------------------------------------------------------
# Labels
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Label:
    """One hand-read figure: what is printed, where, and in what units."""

    doc_id: str
    field: Field13
    value_as_printed: str
    units_as_printed: Units
    page: int
    column: Column = Column.CURRENT_YEAR
    basis: Basis | None = None
    #: Only set when the labeller also typed the absolute figure. Then it is
    #: cross-checked against the printed value rather than trusted, because a
    #: mistyped label is indistinguishable from an extraction bug downstream.
    stated_normalised: float | None = None
    notes: str = ""
    #: Source row number in the CSV, for error messages a human can act on.
    row: int = 0

    @property
    def key(self) -> tuple[str, Field13]:
        return (self.doc_id, self.field)

    @property
    def expected(self) -> float:
        """The label's value in absolute rupees (or rupees per share)."""
        value, _ = parse_printed(self.value_as_printed)
        if self.field in PER_SHARE_FIELDS:
            return value
        return value * self.units_as_printed.multiplier

    @property
    def arithmetic_disagrees(self) -> bool:
        """Whether a typed absolute value contradicts the printed one.

        This is a check on the labels themselves. It catches a dropped digit or
        a misread scale in ground truth, which is the one error class that no
        amount of care in the pipeline can survive.
        """
        if self.stated_normalised is None:
            return False
        return not _within(self.stated_normalised, self.expected, TOLERANCE)


def load_labels(path: Path | str) -> list[Label]:
    """Read ``evals/ground_truth.csv``.

    Validates hard: an unknown field name, an unparseable figure or a missing
    unit is an error, not a warning. The alternative is a report whose
    denominator depends on typos.
    """
    path = Path(path)
    if not path.exists():
        raise LabelError(
            f"no ground truth at {path}. Stage E cannot be scored without it, "
            f"and it must be typed by hand from the PDFs - see "
            f"evals/ground_truth.template.csv"
        )

    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames or []
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if missing:
            raise LabelError(f"{path}: missing columns {missing}")
        labels = [_label(row, index) for index, row in enumerate(reader, start=2)]

    found = [label for label in labels if label is not None]
    seen: Counter[tuple[str, Field13]] = Counter(label.key for label in found)
    dupes = sorted(f"{d}/{f}" for (d, f), n in seen.items() if n > 1)
    if dupes:
        raise LabelError(f"{path}: duplicate labels for {dupes}")
    return found


def blank_rows(path: Path | str) -> int | None:
    """How many rows of the labelling sheet have no figure typed yet.

    Reported rather than inferred from the label count, because "40 of 50
    labelled" and "40 labels" are different claims and only the first one is
    honest about a half-finished sheet.

    ``None`` when there is no sheet at all. Returning 0 there would say "no
    rows are blank" about a file that does not exist, which is the same
    mistake as a cost report dividing a stub's zero by eight documents.
    """
    path = Path(path)
    if not path.exists():
        return None
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return sum(
            1
            for row in csv.DictReader(fh)
            if not (row.get("value_as_printed") or "").strip()
        )


def _label(row: dict[str, str], index: int) -> Label | None:
    def cell(name: str) -> str:
        return (row.get(name) or "").strip()

    # A row with no figure typed yet is a gap in the labelling, not an error:
    # the template ships pre-gridded with every cell empty, so a half-filled
    # sheet must load. The report counts the gaps.
    if not cell("value_as_printed"):
        return None

    try:
        field13 = Field13(cell("field"))
    except ValueError as exc:
        raise LabelError(
            f"row {index}: unknown field {cell('field')!r}; must be one of "
            f"{sorted(f.value for f in Field13)}"
        ) from exc

    try:
        units = Units(cell("units_as_printed"))
    except ValueError as exc:
        raise LabelError(
            f"row {index}: unknown units {cell('units_as_printed')!r}; must be "
            f"one of {sorted(u.value for u in Units)}. The units a statement "
            f"prints are part of the label, not an inference."
        ) from exc

    try:
        page = int(cell("page"))
    except ValueError as exc:
        raise LabelError(f"row {index}: page {cell('page')!r} is not a number") from exc
    if page < 1:
        raise LabelError(f"row {index}: page {page} is not a 1-indexed page number")

    try:
        parse_printed(cell("value_as_printed"))
    except ValueError as exc:
        raise LabelError(
            f"row {index}: cannot read {cell('value_as_printed')!r} as a figure"
        ) from exc

    stated: float | None = None
    if cell("value_normalised"):
        try:
            stated = float(cell("value_normalised").replace(",", ""))
        except ValueError as exc:
            raise LabelError(
                f"row {index}: value_normalised "
                f"{cell('value_normalised')!r} is not a number"
            ) from exc

    column = Column(cell("column")) if cell("column") else Column.CURRENT_YEAR
    basis = Basis(cell("basis")) if cell("basis") else None

    doc_id = cell("doc_id")
    if not doc_id:
        raise LabelError(f"row {index}: doc_id is empty")

    return Label(
        doc_id=doc_id,
        field=field13,
        value_as_printed=cell("value_as_printed"),
        units_as_printed=units,
        page=page,
        column=column,
        basis=basis,
        stated_normalised=stated,
        notes=cell("notes"),
        row=index,
    )


# --------------------------------------------------------------------------
# Failure categories
# --------------------------------------------------------------------------


class Category(StrEnum):
    """plan.md stage E3's expected categories, plus the ones stage D produces.

    ``UNCLASSIFIED`` is not a bucket. It is the list of misses whose cause the
    code cannot evidence, which a human must then read and assign. The report
    prints it as outstanding work and the exit gate is it being empty.
    """

    UNIT_HEADER_MISSED = "unit_header_missed"
    PRIOR_YEAR_COLUMN = "prior_year_column_confusion"
    WRONG_PAGE_LOCATED = "wrong_page_located"
    CITATION_WRONG_PAGE = "citation_wrong_page"
    BANK_FORMAT = "bank_format_statement"
    OCR_DRIFT = "scanned_page_ocr_drift"
    FOOTNOTE_QUALIFIED = "footnote_qualified_figure"
    MERGED_CELLS = "merged_table_cells"
    LABEL_DISAGREEMENT = "label_arithmetic_disagrees"
    REFUSED = "refused_by_verification"
    NOT_ATTEMPTED = "not_attempted"
    UNCLASSIFIED = "unclassified"


class Result(StrEnum):
    EXACT = "exact"
    WITHIN_TOLERANCE = "within_tolerance"
    WRONG_VALUE = "wrong_value"
    WRONG_SCALE = "wrong_scale"
    DROPPED = "dropped"
    MISSING = "missing"


#: Results that count as a hit for the headline number.
_HITS = frozenset({Result.EXACT, Result.WITHIN_TOLERANCE})


@dataclass(frozen=True, slots=True)
class Scored:
    """One label, and what the extraction did with it."""

    label: Label
    result: Result
    fact: Fact | None = None
    got: float | None = None
    cited_page: int | None = None
    category: Category | None = None
    #: Why the category was assigned, in words. Goes straight into FAILURES.md,
    #: so it has to stand on its own without the code beside it.
    evidence: str = ""
    dropped_reason: str | None = None

    @property
    def hit(self) -> bool:
        return self.result in _HITS

    @property
    def citation_correct(self) -> bool | None:
        if self.cited_page is None:
            return None
        return self.cited_page == self.label.page

    def to_row(self) -> dict[str, object]:
        return {
            "doc_id": self.label.doc_id,
            "field": self.label.field.value,
            "result": self.result.value,
            "category": self.category.value if self.category else "",
            "expected": self.label.expected,
            "got": "" if self.got is None else self.got,
            "expected_printed": self.label.value_as_printed,
            "got_printed": self.fact.value_as_printed if self.fact else "",
            "expected_units": self.label.units_as_printed.value,
            "got_units": self.fact.units_as_printed.value if self.fact else "",
            "label_page": self.label.page,
            "cited_page": "" if self.cited_page is None else self.cited_page,
            "column": self.fact.citation.column.value if self.fact else "",
            "flags": (
                ";".join(f.value for f in self.fact.flags) if self.fact else ""
            ),
            "dropped_reason": self.dropped_reason or "",
            "evidence": self.evidence,
            "label_notes": self.label.notes,
        }


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------


def _within(got: float, expected: float, tolerance: float) -> bool:
    if expected == 0.0:
        return abs(got) <= tolerance
    return abs(got - expected) / abs(expected) <= tolerance


def _scale_ratio(got: float, expected: float) -> float | None:
    """The unit multiplier that would reconcile ``got`` with ``expected``."""
    if expected == 0.0 or got == 0.0:
        return None
    ratio = got / expected
    for candidate in _SCALE_RATIOS:
        if _within(ratio, candidate, TOLERANCE):
            return candidate
    return None


def score_label(label: Label, extraction: Extraction | None) -> Scored:
    """Compare one label against what the run produced for that field."""
    if extraction is None:
        return Scored(
            label=label,
            result=Result.MISSING,
            category=Category.NOT_ATTEMPTED,
            evidence="no extraction exists for this document",
        )

    dropped = next((d for d in extraction.dropped if d.field is label.field), None)
    fact = next((f for f in extraction.facts if f.field is label.field), None)

    if fact is None:
        if dropped is not None:
            return Scored(
                label=label,
                result=Result.DROPPED,
                dropped_reason=dropped.reason,
                category=Category.REFUSED,
                evidence=(
                    f"stage 4 refused {dropped.value_as_printed!r} on page "
                    f"{dropped.page} ({dropped.reason})"
                    + (f": {dropped.detail}" if dropped.detail else "")
                ),
            )
        return Scored(
            label=label,
            result=Result.MISSING,
            category=Category.NOT_ATTEMPTED,
            evidence="the model returned no figure for this field",
        )

    got = fact.value_normalised
    expected = label.expected
    cited = fact.citation.page

    if _within(got, expected, EXACT_EPSILON):
        result = Result.EXACT
    elif _within(got, expected, TOLERANCE):
        result = Result.WITHIN_TOLERANCE
    elif _scale_ratio(got, expected) is not None:
        result = Result.WRONG_SCALE
    else:
        result = Result.WRONG_VALUE

    category, evidence = (
        (None, "") if result in _HITS else _classify(label, fact, result, extraction)
    )
    return Scored(
        label=label,
        result=result,
        fact=fact,
        got=got,
        cited_page=cited,
        category=category,
        evidence=evidence,
    )


def _classify(
    label: Label,
    fact: Fact,
    result: Result,
    extraction: Extraction,
) -> tuple[Category, str]:
    """Assign a cause, or admit there isn't one yet.

    Every branch has to point at something in the record — a flag, a column, a
    page, a reconciling multiplier. Guessing a category would defeat the point
    of having categories, so anything unevidenced returns ``UNCLASSIFIED`` and
    lands on a human's desk.
    """
    if label.arithmetic_disagrees:
        return (
            Category.LABEL_DISAGREEMENT,
            f"the label's own arithmetic disagrees: {label.value_as_printed} "
            f"{label.units_as_printed.value} is {label.expected:,.0f}, but the "
            f"label states {label.stated_normalised:,.0f}. Fix the label first",
        )

    ratio = _scale_ratio(fact.value_normalised, label.expected)
    if ratio is not None:
        return (
            Category.UNIT_HEADER_MISSED,
            f"the digits match and the magnitude is out by {ratio:g}x: read as "
            f"{fact.units_as_printed.value}, printed in "
            f"{label.units_as_printed.value}"
            + (
                " (units were assumed, not read off the page)"
                if Flag.UNITS_ASSUMED in fact.flags
                else ""
            ),
        )

    if fact.citation.column is Column.PRIOR_YEAR:
        return (
            Category.PRIOR_YEAR_COLUMN,
            f"the figure was located in the prior-year column on page "
            f"{fact.citation.page}; the geometry says so, so this is a "
            f"read-the-wrong-column failure and not a transcription error",
        )

    located = {p for pages in extraction.statement_pages.values() for p in pages}
    if located and label.page not in located:
        return (
            Category.WRONG_PAGE_LOCATED,
            f"stage 2 never offered page {label.page}, where the figure is "
            f"printed; it located {sorted(located)}. The read could not have "
            f"been right",
        )

    if Flag.OCR_VERIFIED in fact.flags:
        return (
            Category.OCR_DRIFT,
            f"page {fact.citation.page} has no text layer and was verified "
            f"through OCR, so the characters compared were themselves inferred",
        )

    if Flag.FOOTNOTE_QUALIFIED in fact.flags:
        return (
            Category.FOOTNOTE_QUALIFIED,
            f"the row carries a footnote reference: {fact.citation.snippet!r}",
        )

    if Flag.BANK_FORMAT in fact.flags:
        return (
            Category.BANK_FORMAT,
            "the statement is in Banking Regulation Act Form A/B, where the "
            "Schedule III row name this field is defined by does not exist",
        )

    if fact.citation.page != label.page:
        return (
            Category.CITATION_WRONG_PAGE,
            f"the figure was read from page {fact.citation.page}, but it is "
            f"printed on page {label.page}. Both pages were located, so this "
            f"is most likely the same row read from the standalone statement "
            f"instead of the consolidated one",
        )

    del result
    return (
        Category.UNCLASSIFIED,
        f"read {fact.value_as_printed!r} from page {fact.citation.page} "
        f"({fact.citation.snippet!r}); nothing in the record explains the "
        f"difference. Needs a human verdict - open the page",
    )


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Metrics:
    """plan.md §4's six metrics, with their denominators kept in view.

    Each metric carries the count it was computed from. A rate without its
    denominator is the standard way to make a small sample look like a result.
    """

    labels: int
    exact: int
    within_tolerance: int
    wrong_value: int
    wrong_scale: int
    dropped: int
    missing: int
    citations_checked: int
    citations_correct: int
    facts_emitted: int
    facts_unverified: int
    facts_boxless: int
    refused_not_found: int
    fields_requested: int

    @property
    def hits(self) -> int:
        return self.exact + self.within_tolerance

    def _rate(self, numerator: int, denominator: int) -> float | None:
        return None if denominator == 0 else numerator / denominator

    @property
    def exact_match(self) -> float | None:
        return self._rate(self.exact, self.labels)

    @property
    def tolerance_match(self) -> float | None:
        return self._rate(self.hits, self.labels)

    @property
    def citation_accuracy(self) -> float | None:
        return self._rate(self.citations_correct, self.citations_checked)

    @property
    def hallucination_rate(self) -> float | None:
        """Figures emitted that are not printed in the document.

        Counted from the emitted facts, not from the labels: a fabricated
        figure for an unlabelled field is still a fabricated figure. plan.md
        requires this to be 0 after stage D, which is why it is a count of
        unverified facts rather than an estimate.
        """
        return self._rate(self.facts_unverified, self.facts_emitted)

    @property
    def coverage(self) -> float | None:
        return self._rate(self.facts_emitted, self.fields_requested)

    @property
    def label_coverage(self) -> float | None:
        """Labelled fields the run actually answered."""
        answered = self.labels - self.dropped - self.missing
        return self._rate(answered, self.labels)

    @property
    def unit_error_rate(self) -> float | None:
        return self._rate(self.wrong_scale, self.labels)


def _metrics(
    scored: list[Scored],
    extractions: dict[str, Extraction],
) -> Metrics:
    counts = Counter(s.result for s in scored)
    checked = [s for s in scored if s.citation_correct is not None]
    facts = [f for e in extractions.values() for f in e.facts]
    return Metrics(
        labels=len(scored),
        exact=counts[Result.EXACT],
        within_tolerance=counts[Result.WITHIN_TOLERANCE],
        wrong_value=counts[Result.WRONG_VALUE],
        wrong_scale=counts[Result.WRONG_SCALE],
        dropped=counts[Result.DROPPED],
        missing=counts[Result.MISSING],
        citations_checked=len(checked),
        citations_correct=sum(1 for s in checked if s.citation_correct),
        facts_emitted=len(facts),
        facts_unverified=sum(1 for f in facts if not f.verified),
        facts_boxless=sum(1 for f in facts if f.citation.bbox is None),
        refused_not_found=sum(
            1
            for e in extractions.values()
            for d in e.dropped
            if d.reason == "not_found_in_document"
        ),
        fields_requested=len(extractions) * len(Field13),
    )


@dataclass(slots=True)
class EvalReport:
    """Everything the report file and FAILURES.md are written from."""

    scored: list[Scored] = dc_field(default_factory=list)
    overall: Metrics | None = None
    per_document: dict[str, Metrics] = dc_field(default_factory=dict)
    documents: list[str] = dc_field(default_factory=list)
    unlabelled_documents: list[str] = dc_field(default_factory=list)
    #: Blank rows in the labelling sheet. ``None`` means nobody looked, which
    #: is a different statement from "none" and has to render differently -
    #: otherwise a report that never saw the sheet still claims it is full.
    label_gaps: int | None = None
    cost: dict | None = None

    @property
    def misses(self) -> list[Scored]:
        return [s for s in self.scored if not s.hit]

    @property
    def unclassified(self) -> list[Scored]:
        return [s for s in self.misses if s.category is Category.UNCLASSIFIED]

    @property
    def by_category(self) -> list[tuple[Category, int]]:
        counts = Counter(
            s.category for s in self.misses if s.category is not None
        )
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].value))

    @property
    def citation_failures(self) -> list[Scored]:
        """Figures whose value is right and whose cited page is not.

        Deliberately not counted as misses: the number is correct, so folding
        these into the accuracy figure would double-punish them and make the
        headline depend on two different kinds of wrong. They are a separate
        metric and a separate section of FAILURES.md, because a figure a reader
        cannot find at the page given is a failure of the one claim this
        project makes.
        """
        return [s for s in self.scored if s.hit and s.citation_correct is False]

    @property
    def label_problems(self) -> list[Scored]:
        return [s for s in self.scored if s.label.arithmetic_disagrees]

    @property
    def gate_passes(self) -> bool:
        """plan.md stage E's exit gate, as a check rather than a claim.

        Zero hallucinations, every figure boxed, and no miss left without a
        category. A low score passes this gate; an unexplained one does not.
        """
        if self.overall is None or self.overall.labels == 0:
            return False
        return (
            self.overall.facts_unverified == 0
            and self.overall.facts_boxless == 0
            and not self.unclassified
            and not self.label_problems
        )


def evaluate(
    labels: list[Label],
    extractions: dict[str, Extraction],
    *,
    cost: dict | None = None,
) -> EvalReport:
    """Score every label, per document and overall."""
    scored = [score_label(label, extractions.get(label.doc_id)) for label in labels]
    labelled = {label.doc_id for label in labels}
    report = EvalReport(
        scored=scored,
        overall=_metrics(scored, extractions),
        documents=sorted(extractions),
        unlabelled_documents=sorted(set(extractions) - labelled),
        cost=cost,
    )
    for doc_id in sorted(labelled):
        rows = [s for s in scored if s.label.doc_id == doc_id]
        subset = (
            {doc_id: extractions[doc_id]} if doc_id in extractions else {}
        )
        report.per_document[doc_id] = _metrics(rows, subset)
    return report


#: The columns of evals/misses.csv. Fixed, and in this order, because the file
#: is read by eye as much as by code: expected beside got, then where each came
#: from, then the evidence for the category.
MISS_COLUMNS = (
    "doc_id",
    "field",
    "result",
    "category",
    "expected",
    "got",
    "expected_printed",
    "got_printed",
    "expected_units",
    "got_units",
    "label_page",
    "cited_page",
    "column",
    "flags",
    "dropped_reason",
    "evidence",
    "label_notes",
)


def write_misses_csv(report: EvalReport, path: Path | str) -> Path:
    """Every miss, one row each, with its category and the evidence for it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [s.to_row() for s in report.misses]
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(MISS_COLUMNS))
        writer.writeheader()
        writer.writerows(rows)
    return path


__all__ = [
    "Category",
    "EXACT_EPSILON",
    "EvalReport",
    "Label",
    "LabelError",
    "MISS_COLUMNS",
    "Metrics",
    "Result",
    "Scored",
    "TOLERANCE",
    "blank_rows",
    "evaluate",
    "load_labels",
    "score_label",
    "write_misses_csv",
]
