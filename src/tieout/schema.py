"""Canonical data contract for tieout.

Written at stage A, before any extraction code exists, so that every later
pipeline stage validates against the same models instead of drifting. If a
field needs to change, it changes here and the type checker / validators find
every caller.

Terminology follows plan.md: *pipeline* stages are numbered 1-6, *implementation*
stages are lettered A-F.
"""

from __future__ import annotations

import datetime as _dt
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# --------------------------------------------------------------------------
# Canonical field names
# --------------------------------------------------------------------------


class Field13(StrEnum):
    """The thirteen line items tieout extracts, in Schedule III naming.

    The string values are the canonical field names used everywhere: in the
    emitted JSON, in evals/ground_truth.csv, and in the model prompt. They are
    the join key between extraction and ground truth, so they are frozen.
    """

    # Statement of profit and loss
    REVENUE_FROM_OPERATIONS = "revenue_from_operations"
    OTHER_INCOME = "other_income"
    TOTAL_INCOME = "total_income"
    TOTAL_EXPENSES = "total_expenses"
    FINANCE_COSTS = "finance_costs"
    DEPRECIATION_AND_AMORTISATION = "depreciation_and_amortisation"
    PROFIT_BEFORE_TAX = "profit_before_tax"
    TOTAL_TAX_EXPENSE = "total_tax_expense"
    PROFIT_FOR_THE_YEAR = "profit_for_the_year"
    BASIC_EARNINGS_PER_SHARE = "basic_earnings_per_share"

    # Balance sheet
    TOTAL_EQUITY = "total_equity"
    TOTAL_BORROWINGS = "total_borrowings"
    CASH_AND_CASH_EQUIVALENTS = "cash_and_cash_equivalents"

    @property
    def statement(self) -> "Statement":
        return (
            Statement.BALANCE_SHEET
            if self in _BALANCE_SHEET_FIELDS
            else Statement.PROFIT_AND_LOSS
        )

    @property
    def label(self) -> str:
        """Human-facing label, as printed in a Schedule III statement."""
        return _LABELS[self]


class Statement(StrEnum):
    PROFIT_AND_LOSS = "profit_and_loss"
    BALANCE_SHEET = "balance_sheet"


_BALANCE_SHEET_FIELDS = frozenset(
    {
        Field13.TOTAL_EQUITY,
        Field13.TOTAL_BORROWINGS,
        Field13.CASH_AND_CASH_EQUIVALENTS,
    }
)

_LABELS: dict[Field13, str] = {
    Field13.REVENUE_FROM_OPERATIONS: "Revenue from operations",
    Field13.OTHER_INCOME: "Other income",
    Field13.TOTAL_INCOME: "Total income",
    Field13.TOTAL_EXPENSES: "Total expenses",
    Field13.FINANCE_COSTS: "Finance costs",
    Field13.DEPRECIATION_AND_AMORTISATION: "Depreciation and amortisation expense",
    Field13.PROFIT_BEFORE_TAX: "Profit before tax",
    Field13.TOTAL_TAX_EXPENSE: "Total tax expense",
    Field13.PROFIT_FOR_THE_YEAR: "Profit for the year",
    Field13.BASIC_EARNINGS_PER_SHARE: "Basic earnings per share",
    Field13.TOTAL_EQUITY: "Total equity",
    Field13.TOTAL_BORROWINGS: "Total borrowings (current + non-current)",
    Field13.CASH_AND_CASH_EQUIVALENTS: "Cash and cash equivalents",
}


# --------------------------------------------------------------------------
# Units
# --------------------------------------------------------------------------


class Units(StrEnum):
    """Units as printed in the statement header.

    Normalisation (pipeline stage 5) multiplies the printed value by
    ``Units.multiplier`` to reach absolute rupees. A report that says
    "Rs. in crores" in a header forty rows above the figure will otherwise
    produce an answer wrong by 10,000,000x that still looks plausible, so this
    is part of the output contract rather than a presentation detail.
    """

    INR_ABSOLUTE = "INR_absolute"
    INR_THOUSAND = "INR_thousand"
    INR_LAKH = "INR_lakh"
    INR_MILLION = "INR_million"
    INR_CRORE = "INR_crore"

    @property
    def multiplier(self) -> int:
        return _MULTIPLIERS[self]


_MULTIPLIERS: dict[Units, int] = {
    Units.INR_ABSOLUTE: 1,
    Units.INR_THOUSAND: 1_000,
    Units.INR_LAKH: 100_000,
    Units.INR_MILLION: 1_000_000,
    Units.INR_CRORE: 10_000_000,
}


class Basis(StrEnum):
    """Consolidated vs standalone. Extracting the wrong one is a whole-document
    failure, so it is a required document-level field rather than an inference."""

    CONSOLIDATED = "consolidated"
    STANDALONE = "standalone"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Flag(StrEnum):
    """Qualifications on a fact. Not errors: facts carrying flags are still
    emitted, because a flagged figure a reader can check beats a silent one."""

    RESTATED = "restated"
    FOOTNOTE_QUALIFIED = "footnote_qualified"
    SIGN_FROM_PARENTHESES = "sign_from_parentheses"
    CITATION_CORRECTED = "citation_corrected"
    UNITS_ASSUMED = "units_assumed"
    OCR_VERIFIED = "ocr_verified"
    BANK_FORMAT = "bank_format"


class Column(StrEnum):
    """Which year's column a figure was read from. Prior-year confusion is one
    of the expected failure categories, so the column is recorded explicitly."""

    CURRENT_YEAR = "current_year"
    PRIOR_YEAR = "prior_year"


# --------------------------------------------------------------------------
# Citation
# --------------------------------------------------------------------------

Fraction = Annotated[float, Field(ge=0.0, le=1.0)]


class BBox(BaseModel):
    """Fractional page rectangle, origin top-left, as (x0, y0, x1, y1).

    Fractional rather than absolute so a bbox stays valid whatever DPI the page
    is rastered at. Per plan.md stage C these are *never* taken from the model:
    they are derived in stage D by locating the printed string in the text
    layer (or from the OCR engine's word boxes on a scanned page), where the
    coordinates are exact.
    """

    model_config = ConfigDict(frozen=True)

    x0: Fraction
    y0: Fraction
    x1: Fraction
    y1: Fraction

    @model_validator(mode="after")
    def _ordered(self) -> "BBox":
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            raise ValueError(f"bbox is empty or inverted: {self.as_tuple()}")
        return self

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x1, self.y1)

    @classmethod
    def from_absolute(
        cls,
        rect: tuple[float, float, float, float],
        page_width: float,
        page_height: float,
    ) -> "BBox":
        x0, y0, x1, y1 = rect
        return cls(
            x0=max(0.0, min(1.0, x0 / page_width)),
            y0=max(0.0, min(1.0, y0 / page_height)),
            x1=max(0.0, min(1.0, x1 / page_width)),
            y1=max(0.0, min(1.0, y1 / page_height)),
        )


class Citation(BaseModel):
    """Where a figure was found. No fact is emitted without one."""

    model_config = ConfigDict(frozen=True)

    page: int = Field(ge=1, description="1-indexed PDF page number")
    bbox: BBox | None = Field(
        default=None,
        description="Derived in pipeline stage 4, not reported by the model.",
    )
    snippet: str = Field(
        min_length=1,
        description="The printed line as it appears on the page, e.g. "
        "'Revenue from operations  15,367.00  13,891.00'.",
    )
    column: Column = Column.CURRENT_YEAR


# --------------------------------------------------------------------------
# Facts
# --------------------------------------------------------------------------


class RawFact(BaseModel):
    """What pipeline stage 3 (the model) is allowed to return.

    Deliberately smaller than ``Fact``: the model supplies the printed string
    and where it saw it, and nothing else. It does not supply the normalised
    value, the bbox, or the verification status, because those are the things
    it would be guessing at. Stage 4 and stage 5 compute them.
    """

    model_config = ConfigDict(extra="forbid")

    field: Field13
    value_as_printed: str = Field(
        min_length=1,
        description="Verbatim cell contents, including separators, decimals "
        "and any surrounding parentheses. Stage 4 cannot verify without it.",
    )
    row_label_as_printed: str = Field(
        min_length=1,
        description="Verbatim row label, used to disambiguate which row the "
        "figure came from when the same number appears twice on the page.",
    )
    page: int = Field(ge=1)
    column: Column = Column.CURRENT_YEAR
    units_as_printed: Units | None = Field(
        default=None,
        description="From the statement header if visible on the page; None "
        "means the model could not see one and stage 5 must resolve it.",
    )
    flags: list[Flag] = Field(default_factory=list)
    model_note: str | None = Field(
        default=None,
        description="Free text, e.g. why a field was skipped. Never parsed.",
    )


class Fact(BaseModel):
    """A fully resolved, verified fact. This is what reaches the output."""

    model_config = ConfigDict(extra="forbid")

    field: Field13
    value_normalised: float = Field(
        description="Absolute INR, signed. Per-share figures are the exception: "
        "they stay as printed rupees per share."
    )
    value_as_printed: str = Field(min_length=1)
    units_as_printed: Units
    citation: Citation
    verified: bool
    confidence: Confidence
    flags: list[Flag] = Field(default_factory=list)

    @model_validator(mode="after")
    def _verified_facts_are_confident(self) -> "Fact":
        # An unverified fact may still be emitted, but only as low confidence.
        # The reverse - high confidence without verification - is the exact
        # thing this project exists to make impossible.
        if not self.verified and self.confidence is Confidence.HIGH:
            raise ValueError(
                f"{self.field}: unverified facts cannot be high confidence"
            )
        return self


class DroppedFact(BaseModel):
    """A figure the model returned that did not survive pipeline stage 4.

    Dropped facts are recorded, not discarded. The hallucination rate in
    evals/report.md is counted from here, and a dropped-but-correct figure is a
    false negative that costs coverage - the sharpest question in the project.
    """

    model_config = ConfigDict(extra="forbid")

    field: Field13
    value_as_printed: str
    page: int
    reason: Literal[
        "not_found_in_document",
        "unparseable_value",
        "no_units_resolved",
        "schema_invalid",
    ]
    detail: str | None = None


# --------------------------------------------------------------------------
# Document
# --------------------------------------------------------------------------


class DocumentMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_id: str = Field(
        min_length=1,
        pattern=r"^[a-z0-9_]+$",
        description="Stable short id, e.g. 'infy_fy24'. Join key to ground truth.",
    )
    company: str = Field(min_length=1)
    cin: str | None = Field(
        default=None,
        description="Indian Corporate Identity Number, if printed. Optional: "
        "many annual reports do not carry it on the statement pages.",
    )
    fiscal_year: str = Field(pattern=r"^FY\d{4}$", description="e.g. FY2024")
    period_end: _dt.date
    basis: Basis
    source_units: Units
    source_file: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_count: int = Field(ge=1)

    @field_validator("sha256")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()

    @model_validator(mode="after")
    def _fiscal_year_matches_period_end(self) -> "DocumentMeta":
        # Indian fiscal years end 31 March, so FY2024 ends 2024-03-31. A
        # mismatch here usually means the prior-year column was read as current.
        expected = int(self.fiscal_year[2:])
        if self.period_end.year != expected:
            raise ValueError(
                f"{self.fiscal_year} does not match period_end {self.period_end}"
            )
        return self


class Extraction(BaseModel):
    """The emitted artefact: one document's facts plus what was dropped."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    document: DocumentMeta
    facts: list[Fact] = Field(default_factory=list)
    dropped: list[DroppedFact] = Field(default_factory=list)
    statement_pages: dict[Statement, list[int]] = Field(
        default_factory=dict,
        description="What pipeline stage 2 chose, kept so a located-wrong-page "
        "failure can be told apart from a read-the-wrong-number failure.",
    )

    @model_validator(mode="after")
    def _no_duplicate_fields(self) -> "Extraction":
        seen = [f.field for f in self.facts]
        dupes = {f for f in seen if seen.count(f) > 1}
        if dupes:
            raise ValueError(f"duplicate fields in facts: {sorted(dupes)}")
        return self

    @property
    def coverage(self) -> float:
        """Fields emitted divided by the thirteen requested."""
        return len(self.facts) / len(Field13)


__all__ = [
    "BBox",
    "Basis",
    "Citation",
    "Column",
    "Confidence",
    "DocumentMeta",
    "DroppedFact",
    "Extraction",
    "Fact",
    "Field13",
    "Flag",
    "RawFact",
    "Statement",
    "Units",
]
