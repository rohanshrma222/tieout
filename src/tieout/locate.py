"""Pipeline stage 2 - locate the consolidated statement pages.

Deliberately lexical, with no model in the loop. A 300-page annual report is
roughly 150k tokens; sending all of it to find two pages is slow, expensive and
*less* accurate, because the real statements get confused with the ten-year
summary, the segment note and the standalone section. Scoring pages on cue
phrases is free, deterministic, reproducible across runs, and unit-testable
against hand-checked page numbers.

Three things make this harder than grepping for a heading, all of them found by
reading the corpus rather than guessed:

1. **Headings are letter-spaced.** HDFC Bank's consolidated P&L heading extracts
   as ``C O N S O L I D AT E D  P R O F I T  A N D  L O S S  A C C O U N T``,
   so every cue is matched against a de-spaced copy of the page as well.
2. **Headings are not where you expect.** That same heading extracts *last* on
   its page, below the directors' signatures. Position is never used as evidence.
3. **Banks are not Schedule III.** A bank files under the Banking Regulation Act
   with completely different statement names and line items, so the P&L cue is
   ``Interest earned`` / ``Interest expended``, not ``Revenue from operations``.

The output is deliberately recall-biased: a missed page loses every fact on it,
while a spurious page costs one model call and is then dropped by stage 4.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ingest import Document, Page
from .schema import Statement

# --------------------------------------------------------------------------
# Cues
# --------------------------------------------------------------------------

# Matched against the de-spaced page, so letter-spaced headings still hit.
# "Statement of Profit and Loss" and "Profit and Loss Account" are the Schedule
# III and Banking Regulation Act names for the same statement.
HEADING_PL = (
    "consolidatedstatementofprofitandloss",
    "consolidatedprofitandlossaccount",
    "consolidatedstatementofprofitorloss",
)
HEADING_BS = ("consolidatedbalancesheet",)

# The same headings for the statements we must NOT pick. Standalone statements
# are typically a near-identical table a hundred pages earlier, which is exactly
# why picking "the second one" is not a strategy.
HEADING_PL_STANDALONE = (
    "standalonestatementofprofitandloss",
    "standaloneprofitandlossaccount",
)
HEADING_BS_STANDALONE = ("standalonebalancesheet",)

# A note that re-presents the P&L another way quotes the heading verbatim and
# repeats most of its line items. Infosys note 2.27, "Function-wise
# classification of Consolidated Statement of Profit and Loss", even carries the
# identical revenue figure. It is not the statutory statement, and it is the one
# page in the corpus that outscored a real one before this cue existed.
DERIVED_PRESENTATION = (
    "classificationofconsolidatedstatementofprofitandloss",
    "functionwiseclassification",
    "summaryofconsolidatedstatementofprofitandloss",
    "extractoftheconsolidatedstatementofprofitandloss",
)

# The statutory P&L foots to a total of income and a total of expenses. A
# function-wise or segment re-presentation does not: it totals something else
# ("Total operating expenses", "Gross profit"). This is the cheapest honest way
# to tell the real statement from a restatement of it.
STATUTORY_TOTALS = (
    r"total income",
    r"total revenue",
    r"total expenses",
)

# Running headers. Several filings label every page of a section this way, which
# is a strong and very cheap signal.
RUNNING_CONSOLIDATED = ("consolidatedaccounts", "consolidatedfinancialstatements")
RUNNING_STANDALONE = ("standaloneaccounts", "standalonefinancialstatements")

# Line items, matched against the whitespace-collapsed page. These carry most of
# the weight: a heading tells you what a page is called, line items tell you it
# is actually a statement and not a note referring to one.
LINE_ITEMS_PL = (
    r"revenue from operations?",
    r"other income",
    r"total income",
    r"total expenses",
    r"finance costs?",
    r"depreciation and amorti[sz]ation",
    r"profit before tax",
    r"tax expense",
    r"profit for the (?:year|period)",
    r"earnings per (?:equity )?share",
    r"total comprehensive income",
)
LINE_ITEMS_BS = (
    r"non[- ]current assets",
    r"current liabilities",
    r"equity share capital",
    r"other equity",
    r"total equity",
    r"total assets",
    r"total liabilities",
    r"property, plant and equipment",
    r"cash and cash equivalents",
    r"trade (?:receivables|payables)",
)

# Banking Regulation Act, Form A (balance sheet) and Form B (P&L). A bank filing
# contains almost none of the Schedule III cues above, so without these the bank
# document scores zero and is simply missed.
LINE_ITEMS_PL_BANK = (
    r"interest earned",
    r"interest expended",
    r"operating expenses",
    r"provisions and contingencies",
    r"appropriations",
)
LINE_ITEMS_BS_BANK = (
    r"capital and liabilities",
    r"reserves and surplus",
    r"deposits",
    r"borrowings",
    r"contingent liabilities",
)

# A real statement page is dense with figures like 1,23,456.78 or 15,367.00.
# Prose about a statement is not. This is what keeps auditors' reports and the
# notes out of the results even when they quote the heading verbatim.
FIGURE = re.compile(r"\(?\d{1,3}(?:[,\u00a0 ]\d{2,3})+(?:\.\d{1,2})?\)?")

MIN_FIGURES = 15
"""Below this many figures a page is prose, whatever it calls itself."""


# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PageScore:
    """Why a page was or was not chosen. Kept rather than reduced to a number
    so a wrong answer can be explained instead of re-derived."""

    page: int
    score: float
    figures: int
    reasons: tuple[str, ...] = ()

    def __str__(self) -> str:
        return f"p{self.page} score={self.score:+.1f} figures={self.figures} {', '.join(self.reasons)}"


@dataclass(slots=True)
class LocateResult:
    statement_pages: dict[Statement, list[int]] = field(default_factory=dict)
    scores: dict[Statement, list[PageScore]] = field(default_factory=dict)

    def pages(self, statement: Statement) -> list[int]:
        return self.statement_pages.get(statement, [])

    def top(self, statement: Statement, n: int = 5) -> list[PageScore]:
        return self.scores.get(statement, [])[:n]


# --------------------------------------------------------------------------


def _despace(text: str) -> str:
    """Collapse a page to lowercase alphanumerics only.

    This is what makes ``C O N S O L I D AT E D`` and ``Consolidated`` the same
    string. It also removes punctuation, so ``Profit & Loss`` and
    ``Profit and Loss`` still differ - handled by listing both spellings.
    """
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _flatten(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower())


def _count(patterns: tuple[str, ...], flat: str) -> list[str]:
    return [p for p in patterns if re.search(p, flat)]


def score_page(page: Page, statement: Statement) -> PageScore:
    """Score one page as a candidate for one statement."""
    flat = _flatten(page.text)
    squashed = _despace(page.text)
    figures = len(FIGURE.findall(page.text))

    reasons: list[str] = []
    score = 0.0

    if statement is Statement.PROFIT_AND_LOSS:
        headings, anti_headings = HEADING_PL, HEADING_PL_STANDALONE
        items, bank_items = LINE_ITEMS_PL, LINE_ITEMS_PL_BANK
    else:
        headings, anti_headings = HEADING_BS, HEADING_BS_STANDALONE
        items, bank_items = LINE_ITEMS_BS, LINE_ITEMS_BS_BANK

    if any(h in squashed for h in headings):
        score += 6.0
        reasons.append("consolidated-heading")
    if any(h in squashed for h in anti_headings):
        score -= 6.0
        reasons.append("standalone-heading")

    if statement is Statement.PROFIT_AND_LOSS:
        if any(h in squashed for h in DERIVED_PRESENTATION):
            score -= 6.0
            reasons.append("derived-presentation")
        totals = _count(STATUTORY_TOTALS, flat)
        if totals:
            score += 1.5 * min(len(totals), 2)
            reasons.append(f"{len(totals)} statutory totals")

    if any(h in squashed for h in RUNNING_CONSOLIDATED):
        score += 2.0
        reasons.append("consolidated-running-header")
    if any(h in squashed for h in RUNNING_STANDALONE):
        score -= 3.0
        reasons.append("standalone-running-header")

    hits = _count(items, flat)
    if hits:
        score += min(len(hits), 6)
        reasons.append(f"{len(hits)} schedule-iii cues")

    bank_hits = _count(bank_items, flat)
    if bank_hits:
        score += min(len(bank_hits), 5)
        reasons.append(f"{len(bank_hits)} bank-format cues")

    # Density gate, applied as a penalty rather than a filter so that the score
    # list still explains why a plausible-looking page lost.
    if figures < MIN_FIGURES:
        score -= 4.0
        reasons.append(f"only {figures} figures")
    elif figures >= 40:
        score += 1.0
        reasons.append(f"{figures} figures")

    return PageScore(page=page.number, score=score, figures=figures, reasons=tuple(reasons))


def locate(
    document: Document,
    *,
    max_pages: int = 2,
    min_score: float = 5.0,
) -> LocateResult:
    """Find the consolidated P&L and balance sheet pages.

    Returns up to ``max_pages`` per statement. Statements routinely run across
    two pages ("contd."), so once the best page is chosen its immediate
    neighbours are preferred over an unrelated high scorer elsewhere.

    A neighbour must clear ``min_score`` in its own right. Measured on the
    corpus, genuine continuation pages score 5 to 16 while the page that merely
    happens to sit next to a statement scores 2 to 3, so the same threshold that
    admits a first page also separates these cleanly.
    """
    result = LocateResult()

    all_scores = {
        st: sorted(
            (score_page(p, st) for p in document.pages),
            key=lambda s: (-s.score, s.page),
        )
        for st in (Statement.PROFIT_AND_LOSS, Statement.BALANCE_SHEET)
    }
    # The best page for the *other* statement is not a continuation of this one.
    # Without this, a one-page P&L facing a one-page balance sheet returns both
    # pages for both statements, doubling stage 3's cost for nothing.
    claimed = {
        st: (s[0].page if s and s[0].score >= min_score else None)
        for st, s in all_scores.items()
    }

    for statement in (Statement.PROFIT_AND_LOSS, Statement.BALANCE_SHEET):
        scored = all_scores[statement]
        result.scores[statement] = scored
        other = claimed[
            Statement.BALANCE_SHEET
            if statement is Statement.PROFIT_AND_LOSS
            else Statement.PROFIT_AND_LOSS
        ]

        if not scored or scored[0].score < min_score:
            result.statement_pages[statement] = []
            continue

        best = scored[0]
        chosen = [best.page]
        by_page = {s.page: s for s in scored}

        # Prefer a contiguous continuation page over a distant competitor.
        while len(chosen) < max_pages:
            lo, hi = min(chosen) - 1, max(chosen) + 1
            neighbours = [
                by_page[p]
                for p in (hi, lo)
                if p in by_page
                and p not in chosen
                and p != other
                and by_page[p].score >= min_score
            ]
            if not neighbours:
                break
            chosen.append(max(neighbours, key=lambda s: s.score).page)

        result.statement_pages[statement] = sorted(chosen)

    return result


__all__ = ["LocateResult", "PageScore", "locate", "score_page", "Statement"]
