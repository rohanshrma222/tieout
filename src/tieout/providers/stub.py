"""A provider that makes no network call.

This is a test double, not an extractor. It exists so that the stage-3
orchestration, the cost ledger, the anchoring step and the CLI can all be
exercised — in tests and offline — without credentials and without spending
money. It finds a row by matching the canonical field's label against the
page's text layer and takes the first figure on that line.

That is a far weaker method than the real provider, and it is deliberately
weak: nothing here should ever be mistaken for a measured result. Every fact
it returns carries a ``model_note`` saying so, the provider name recorded in
the output is ``stub``, and stage E will not score it.
"""

from __future__ import annotations

import re
import time

from ..anchor import despace, lines as _page_lines
from ..cost import CallCost
from ..schema import Column, Field13, RawFact
from .base import PageInput, Provider, ReadRequest, ReadResult

STUB_NOTE = "stub provider: matched by row label in the text layer, not a model reading"

#: A figure *within one whitespace-separated token*. Deliberately not allowed
#: to span a space.
#:
#: The first version of this regex did span spaces, to catch Indian grouping
#: printed with spaces instead of commas. On L&T it then read the row
#: "Cash and cash equivalents 14 11958.50 16926.69" as the figure "14 119" —
#: swallowing the note-reference column ("14") and half the real figure. All
#: ten of L&T's facts came out mis-transcribed, and ``anchor.py`` refused
#: every one of them, which is the whole design working. The lesson is the
#: stub's, not the anchor's: a note-reference column sits between the label
#: and the figures in several filings, and any rule that walks rightwards from
#: the label will hit it first.
_FIGURE = re.compile(r"^\(?-?\d{1,3}(?:,\d{2,3})*(?:\.\d{1,4})?\)?$")

#: Extra label spellings, so the stub can find a row in a banking-format
#: statement too. Not an attempt at coverage — just enough for the orchestration
#: tests to have real figures to carry.
_ALIASES: dict[Field13, tuple[str, ...]] = {
    Field13.REVENUE_FROM_OPERATIONS: ("revenuefromoperations", "totalincome"),
    Field13.PROFIT_FOR_THE_YEAR: ("profitfortheyear", "profitfortheperiod"),
    Field13.TOTAL_EQUITY: ("totalequity", "totalshareholdersfunds"),
    Field13.TOTAL_BORROWINGS: ("totalborrowings", "borrowings"),
    Field13.CASH_AND_CASH_EQUIVALENTS: ("cashandcashequivalents", "cashandbalances"),
}


class StubProvider(Provider):
    name = "stub"
    model = "stub"

    def __init__(self, *, text_lines_from_words: bool = True) -> None:
        self.text_lines_from_words = text_lines_from_words

    def read(self, request: ReadRequest) -> ReadResult:
        started = time.perf_counter()
        facts: list[RawFact] = []
        absent: list[str] = []

        for field in request.fields:
            fact = self._find(field, request)
            if fact is None:
                absent.append(field.value)
            else:
                facts.append(fact)

        latency = (time.perf_counter() - started) * 1000.0
        note = STUB_NOTE
        if absent:
            note += " | absent: " + ", ".join(absent)

        return ReadResult(
            request=request,
            facts=facts,
            cost=CallCost(
                model=self.model,
                label=request.label,
                latency_ms=latency,
                pages=len(request.pages),
            ),
            note=note,
        )

    def _find(self, field: Field13, request: ReadRequest) -> RawFact | None:
        needles = (despace(field.label).lower(), *_ALIASES.get(field, ()))

        for page in request.pages:
            for text in self._lines(page):
                flat = despace(text).lower()
                if not any(flat.startswith(n) or n in flat for n in needles):
                    continue
                figure = _first_figure(text)
                if figure is None:
                    continue
                return RawFact(
                    field=field,
                    value_as_printed=figure,
                    row_label_as_printed=_label_part(text) or field.label,
                    page=page.number,
                    column=Column.CURRENT_YEAR,
                    units_as_printed=None,
                    model_note=STUB_NOTE,
                )
        return None

    @staticmethod
    def _lines(page: PageInput) -> list[str]:
        # page.row_text, not page.text: measured on the corpus, the raw text
        # stream puts a row's label and its figures on separate lines, so a
        # label-matching stub finds a label with no figure beside it.
        return [line for line in page.row_text.splitlines() if line.strip()]


def _first_figure(text: str) -> str | None:
    """The row's current-year figure: the longest run of digits, leftmost on a
    tie.

    "Longest" rather than "first" is what steps over a note-reference column,
    which is always a short number. "Leftmost on a tie" picks the current year
    out of two same-width columns. Both are heuristics fit to this corpus and
    good enough for a test double — the real provider is given the page image
    and told to read the column headings, because some filings reverse them.
    """
    best: str | None = None
    best_digits = 0
    for token in text.split():
        if not _FIGURE.match(token):
            continue
        digits = sum(ch.isdigit() for ch in token)
        if digits > best_digits:
            best, best_digits = token, digits
    # A single digit is a note reference or a footnote marker, never a figure.
    return best if best_digits > 1 else None


def _label_part(text: str) -> str | None:
    """The row label: everything before the first figure-shaped token."""
    tokens = text.split()
    cut = len(tokens)
    for index, token in enumerate(tokens):
        if _FIGURE.match(token) and sum(ch.isdigit() for ch in token) > 1:
            cut = index
            break
    label = " ".join(tokens[:cut]).strip(" .\t|")
    return label or None


__all__ = ["StubProvider", "STUB_NOTE", "_page_lines"]
