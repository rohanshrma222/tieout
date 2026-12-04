"""Pipeline stage 5 — normalise.

Stage 4 proved a figure is printed on the page. This stage turns the printed
string into a number that means something: it finds the units header the
figure belongs under, applies the scale, resolves the sign, and attaches the
qualifications a reader needs in order to trust the number.

The unit is the whole game. Veto reports in lakhs and Narayana Hrudayalaya in
millions; read either as crore and every figure is wrong by a factor of 100 or
10,000,000 while still looking entirely plausible. There is no arithmetic
check that catches it, which is why units are resolved from the page's own
header text rather than from the model's report of it, and why a figure whose
units cannot be established is dropped rather than guessed at.

Two things about this corpus shape the code, both measured rather than assumed:

*The rupee symbol is unreliable and the scale word is not.* Across eight
filings the currency glyph extracts as ``C``, ``I``, ``H``, ``v``, a backtick
and (twice) a correct ``₹``. Every one of them prints the scale word in full:
``crore``, ``Lakhs``, ``million``. So detection ignores the currency mark
entirely and keys on the scale word.

*A continuation page carries no units header.* Infosys prints
``(In ₹ crore)`` on page 271 and nothing on page 272, where the balance sheet
finishes. Units therefore inherit from the statement's other pages, flagged
``UNITS_ASSUMED`` so an inherited unit is visibly weaker evidence than a
printed one.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import StrEnum

from .ingest import Document, Page
from .schema import (
    Column,
    Confidence,
    DroppedFact,
    Fact,
    Field13,
    Flag,
    Statement,
    Units,
)
from .verify import ColumnBasis, Outcome, VerifiedFact, VerifyReport

log = logging.getLogger(__name__)

#: Fields that are not money and must not be scaled. Earnings per share is
#: printed in rupees per share whatever the rest of the statement is in, and
#: multiplying it by a crore produces a number no one can interpret.
PER_SHARE_FIELDS = frozenset({Field13.BASIC_EARNINGS_PER_SHARE})

#: Scale words, each anchored on word boundaries. ``lac``/``lacs`` are the
#: older spelling and still appear in small-cap filings; ``'000`` is the only
#: non-word form in use.
#:
#: The boundaries are not decoration. Without them ``lacs?`` matches the middle
#: of "Place: Bengaluru" - the signature block of Narayana Hrudayalaya's
#: balance sheet - and the page appears to declare both million and lakh. That
#: was caught only because ``units_on_page`` records a conflict instead of
#: silently taking the first match, which is why it still does.
_SCALES: tuple[tuple[str, Units], ...] = (
    (r"\bcrores?\b", Units.INR_CRORE),
    (r"\blakhs?\b", Units.INR_LAKH),
    (r"\blacs?\b", Units.INR_LAKH),
    (r"\bmillions?\b", Units.INR_MILLION),
    (r"\bmn\b", Units.INR_MILLION),
    (r"\bthousands?\b", Units.INR_THOUSAND),
    (r"(?<!\d)'000s?\b", Units.INR_THOUSAND),
)

_SCALE_RE = re.compile(
    "|".join(f"(?P<g{i}>{pattern})" for i, (pattern, _) in enumerate(_SCALES)),
    re.IGNORECASE,
)
_SCALE_UNITS = {f"g{i}": units for i, (_, units) in enumerate(_SCALES)}

#: A units header is a short line. 90 characters admits Infosys's
#: "(In ₹ crore, except equity share and per equity share data)" at 58 and
#: excludes a statement row, which runs to 110 and up once its figures are on
#: it. Length is a weak signal on its own, hence the digit rule below.
MAX_HEADER_CHARS = 90

#: A line carrying a figure is a data row, not a header. Checked because
#: "Cost of software packages and others 2.20 13,515 10,902" would otherwise
#: qualify on length alone if it happened to mention a scale.
_HAS_FIGURE = re.compile(r"\d{1,3}(?:[,  ]\d{2,3})+(?:\.\d+)?|\d+\.\d{2}\b")

#: Markers that say a figure is qualified by something printed elsewhere.
_FOOTNOTE = re.compile(r"refer\s+note|\*|#|†|‡", re.IGNORECASE)
_RESTATED = re.compile(r"restat|re-?present|regroup", re.IGNORECASE)

#: Banking Regulation Act statements, flagged because their line items map to
#: the canonical thirteen through a different vocabulary and stage E reports
#: bank-format misses as their own failure category.
_BANK_CUES = (
    r"interest earned",
    r"interest expended",
    r"capital and liabilities",
    r"reserves and surplus",
    r"provisions and contingencies",
)

#: Characters to strip before parsing a figure: separators, currency marks and
#: the stray letters a rupee glyph extracts as when it sits against a number.
_STRIP = re.compile(r"[,\s    ₹`*#]")


class UnitsSource(StrEnum):
    """Where a fact's units came from. Only ``PAGE`` is evidence about the
    figure itself; everything else is inference of a different strength and is
    flagged ``UNITS_ASSUMED`` in the output."""

    PAGE = "page"
    STATEMENT = "statement"
    DOCUMENT = "document"
    MODEL = "model"


@dataclass(frozen=True, slots=True)
class UnitsFound:
    units: Units
    line: str
    page: int
    conflicting: bool = False
    """True when one page printed two different scales, which no corpus
    document does but Tata Steel comes closest to by mixing crore and million
    across the document."""


# --------------------------------------------------------------------------
# Units detection
# --------------------------------------------------------------------------


def units_in_line(line: str) -> Units | None:
    """The scale a header line declares, ignoring the currency mark."""
    match = _SCALE_RE.search(line)
    if match is None:
        return None
    return _SCALE_UNITS[match.lastgroup]


def units_on_page(page: Page) -> UnitsFound | None:
    """The units header printed on a page, if there is one.

    Takes the topmost qualifying line. The header sits above the figures in
    every filing in the corpus; taking the topmost rather than the first match
    anywhere keeps a stray mention of "crore" in a note at the foot of the
    page from overriding it.
    """
    found: list[UnitsFound] = []
    for line in page.text.splitlines():
        line = line.strip()
        if not line or len(line) > MAX_HEADER_CHARS:
            continue
        if _HAS_FIGURE.search(line):
            continue
        units = units_in_line(line)
        if units is not None:
            found.append(UnitsFound(units=units, line=line, page=page.number))

    if not found:
        return None
    conflicting = len({f.units for f in found}) > 1
    if conflicting:
        log.info(
            "page %d declares more than one scale: %s",
            page.number,
            [f.line for f in found],
        )
    return UnitsFound(
        units=found[0].units,
        line=found[0].line,
        page=found[0].page,
        conflicting=conflicting,
    )


@dataclass(slots=True)
class UnitsIndex:
    """Units for every page stage 2 located, so inheritance is a lookup.

    Built once per document rather than per fact: a two-page statement is
    scanned twice at most, and the result explains itself when a unit turns
    out to be wrong.
    """

    by_page: dict[int, UnitsFound] = field(default_factory=dict)
    statement_pages: dict[Statement, list[int]] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        document: Document,
        statement_pages: dict[Statement, list[int]],
    ) -> "UnitsIndex":
        index = cls(statement_pages={k: list(v) for k, v in statement_pages.items()})
        for pages in statement_pages.values():
            for number in pages:
                if number in index.by_page:
                    continue
                try:
                    page = document.page(number)
                except IndexError:
                    continue
                found = units_on_page(page)
                if found is not None:
                    index.by_page[number] = found
        return index

    def resolve(
        self,
        page: int,
        statement: Statement,
        *,
        model_claim: Units | None,
    ) -> tuple[UnitsFound | None, UnitsSource | None]:
        own = self.by_page.get(page)
        if own is not None:
            return own, UnitsSource.PAGE

        for number in self.statement_pages.get(statement, []):
            found = self.by_page.get(number)
            if found is not None:
                return found, UnitsSource.STATEMENT

        for found in self.by_page.values():
            return found, UnitsSource.DOCUMENT

        if model_claim is not None:
            # Last resort, and the weakest: this is the model's reading of a
            # header that stage 4's text search could not find. Used rather
            # than dropping the fact because a scale the model saw is better
            # evidence than nothing, but it is flagged and capped.
            return (
                UnitsFound(units=model_claim, line="(model report)", page=page),
                UnitsSource.MODEL,
            )

        return None, None

    @property
    def document_units(self) -> Units | None:
        """The scale the document reports in, for ``DocumentMeta``."""
        if not self.by_page:
            return None
        counts: dict[Units, int] = {}
        for found in self.by_page.values():
            counts[found.units] = counts.get(found.units, 0) + 1
        return max(counts, key=lambda u: counts[u])


# --------------------------------------------------------------------------
# Value parsing
# --------------------------------------------------------------------------


class UnparseableValue(ValueError):
    pass


def parse_printed(value: str) -> tuple[float, bool]:
    """``'(1,234.56)'`` -> ``(-1234.56, True)``; the flag means the sign came
    from parentheses.

    Both Indian (``1,58,381``) and western (``153,670``) grouping are handled
    by discarding separators entirely rather than by detecting a convention —
    Infosys prints both three rows apart in the same column, so there is no
    per-document convention to detect.

    The sign is resolved *here*, in stage 5, and not in stage 4. Stage 4's
    question is whether these exact characters are on the page, and the
    parentheses are part of those characters: strip them earlier and a matcher
    would happily confirm ``1,234`` against a printed ``(1,234)``, which is
    the same figure with the opposite meaning.
    """
    text = value.strip()
    if not text:
        raise UnparseableValue("empty value")

    negated = False
    if text.startswith("(") and text.endswith(")"):
        negated = True
        text = text[1:-1]
    text = _STRIP.sub("", text)
    if text.startswith("-") or text.startswith("–"):
        negated = True
        text = text[1:]
    text = text.lstrip("RsRS.").strip() if text[:2].lower() == "rs" else text

    if not re.fullmatch(r"\d+(?:\.\d+)?", text):
        raise UnparseableValue(f"not a figure: {value!r}")

    number = float(text)
    return (-number if negated else number, negated)


# --------------------------------------------------------------------------
# Normalisation
# --------------------------------------------------------------------------


@dataclass(slots=True)
class NormaliseResult:
    doc_id: str
    facts: list[Fact] = field(default_factory=list)
    dropped: list[DroppedFact] = field(default_factory=list)
    units_index: UnitsIndex | None = None
    units_disagreements: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "facts": len(self.facts),
            "dropped": len(self.dropped),
            "high_confidence": sum(
                1 for f in self.facts if f.confidence is Confidence.HIGH
            ),
            "units_disagreements": len(self.units_disagreements),
            "document_units": (
                self.units_index.document_units.value
                if self.units_index and self.units_index.document_units
                else None
            ),
        }


def normalise_fact(
    verified: VerifiedFact,
    *,
    units: UnitsFound,
    units_source: UnitsSource,
    page: Page | None = None,
) -> Fact | DroppedFact:
    """Turn one verified fact into an emittable one."""
    raw = verified.raw
    try:
        value, from_parens = parse_printed(raw.value_as_printed)
    except UnparseableValue as exc:
        return DroppedFact(
            field=raw.field,
            value_as_printed=raw.value_as_printed,
            page=verified.citation.page,
            reason="unparseable_value",
            detail=str(exc),
        )

    per_share = raw.field in PER_SHARE_FIELDS
    effective = Units.INR_ABSOLUTE if per_share else units.units
    normalised = value if per_share else value * units.units.multiplier

    flags = list(dict.fromkeys(verified.flags + raw.flags))
    if from_parens:
        flags.append(Flag.SIGN_FROM_PARENTHESES)
    if units_source is not UnitsSource.PAGE and not per_share:
        flags.append(Flag.UNITS_ASSUMED)
    if _FOOTNOTE.search(verified.citation.snippet):
        flags.append(Flag.FOOTNOTE_QUALIFIED)
    if _RESTATED.search(verified.citation.snippet):
        flags.append(Flag.RESTATED)
    if page is not None and _is_bank_format(page):
        flags.append(Flag.BANK_FORMAT)

    return Fact(
        field=raw.field,
        value_normalised=normalised,
        value_as_printed=raw.value_as_printed,
        units_as_printed=effective,
        citation=verified.citation,
        verified=True,
        confidence=_confidence(verified, units_source),
        flags=list(dict.fromkeys(flags)),
    )


def _confidence(verified: VerifiedFact, units_source: UnitsSource) -> Confidence:
    """High only when every input was evidence rather than inference.

    That means: the printed string was found exactly, on the page the model
    cited, under a units header on that same page, in the current-year column,
    and the page itself labelled that column with a year. Anything softer is
    medium.

    Low is reserved for one case, and it is not "unsure": the box is not in a
    figure column at all. Measured on llama3.1:8b reading the Infosys P&L,
    which returned the note reference ``2.18`` as revenue from operations —
    printed on the page, in the right row, verifying exactly, and nowhere
    near either year column. Medium would have understated that; it is not a
    weak reading of the right cell, it is the wrong cell. Whether it should
    be dropped outright rather than emitted as low is a question for stage E,
    which can measure how often low is simply wrong. Dropping it now would be
    guessing at that answer.

    The current-year condition is the one that is easy to leave out. All
    thirteen fields mean the current year, so a figure the page says sits in
    the comparative column answers the wrong question even though every
    character of it is genuinely printed there. It is emitted, labelled
    ``prior_year``, and it is not the strongest thing the output has.
    """
    if (
        verified.outcome is Outcome.VERIFIED
        and verified.anchor_method == "exact"
        and units_source is UnitsSource.PAGE
        and verified.column_basis is ColumnBasis.YEAR_HEADER
        and verified.citation.column is Column.CURRENT_YEAR
        and Flag.OCR_VERIFIED not in verified.flags
    ):
        return Confidence.HIGH
    if verified.column_basis is ColumnBasis.OUTSIDE_COLUMNS:
        return Confidence.LOW
    return Confidence.MEDIUM


def _is_bank_format(page: Page) -> bool:
    flat = re.sub(r"\s+", " ", page.text.lower())
    return sum(1 for cue in _BANK_CUES if re.search(cue, flat)) >= 2


def normalise_report(
    report: VerifyReport,
    document: Document,
) -> NormaliseResult:
    """Run stage 5 over one document's verified facts."""
    index = UnitsIndex.build(document, report.statement_pages)
    result = NormaliseResult(doc_id=report.doc_id, units_index=index)
    result.dropped.extend(report.dropped)

    for verified in report.verified:
        page_number = verified.citation.page
        found, source = index.resolve(
            page_number,
            verified.statement,
            model_claim=verified.raw.units_as_printed,
        )
        if found is None or source is None:
            result.dropped.append(
                DroppedFact(
                    field=verified.raw.field,
                    value_as_printed=verified.raw.value_as_printed,
                    page=page_number,
                    reason="no_units_resolved",
                    detail=(
                        "no units header on the cited page, elsewhere in the "
                        "statement, or reported by the model"
                    ),
                )
            )
            continue

        claim = verified.raw.units_as_printed
        if claim is not None and claim is not found.units and source is not UnitsSource.MODEL:
            result.units_disagreements.append(
                f"{verified.raw.field.value}: model said {claim.value}, "
                f"page {found.page} prints {found.units.value} "
                f"({found.line!r}) - used the page"
            )

        try:
            page: Page | None = document.page(page_number)
        except IndexError:
            page = None

        outcome = normalise_fact(
            verified, units=found, units_source=source, page=page
        )
        if isinstance(outcome, DroppedFact):
            result.dropped.append(outcome)
        else:
            result.facts.append(outcome)

    return result


__all__ = [
    "MAX_HEADER_CHARS",
    "NormaliseResult",
    "PER_SHARE_FIELDS",
    "UnitsFound",
    "UnitsIndex",
    "UnitsSource",
    "UnparseableValue",
    "normalise_fact",
    "normalise_report",
    "parse_printed",
    "units_in_line",
    "units_on_page",
]
