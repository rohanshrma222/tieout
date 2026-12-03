"""Shared builders for stage-D tests.

Stage 4 and stage 5 are tested against ``Page`` objects built word by word
rather than against a generated PDF. That is deliberate: both stages reason
about *where* a word sits — which table column a figure is in, whether a line
is a header or a data row — and a PDF generator places words wherever its
font metrics decide, so a test built that way asserts on coordinates nobody
chose. Building the words directly means the fixture says what it means.

``tests/test_read.py`` still generates a real PDF, because stage 3's job
includes ingesting and rasterising one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tieout.ingest import Document, Page, Word

PAGE_WIDTH = 595.0
PAGE_HEIGHT = 842.0

#: x centres matching the corpus: a label column on the left, a note
#: reference in the middle, then the current year and the prior year.
CURRENT_X = 430.0
PRIOR_X = 520.0


def row(
    y: float,
    label: str,
    *,
    note: str | None = None,
    current: str | None = None,
    prior: str | None = None,
    height: float = 10.0,
) -> list[Word]:
    """One statement row: label, optional note reference, two figure columns."""
    words: list[Word] = []
    x = 60.0
    for token in label.split():
        width = 6.0 * len(token)
        words.append(Word(text=token, x0=x, y0=y, x1=x + width, y1=y + height))
        x += width + 4.0
    if note is not None:
        words.append(Word(text=note, x0=340.0, y0=y, x1=360.0, y1=y + height))
    for text, centre in ((current, CURRENT_X), (prior, PRIOR_X)):
        if text is None:
            continue
        half = 3.5 * len(text)
        words.append(
            Word(text=text, x0=centre - half, y0=y, x1=centre + half, y1=y + height)
        )
    return words


def heading(y: float, *texts_and_centres: tuple[str, float]) -> list[Word]:
    """A header line whose words are placed at given x centres."""
    out = []
    for text, centre in texts_and_centres:
        half = 3.5 * len(text)
        out.append(
            Word(text=text, x0=centre - half, y0=y, x1=centre + half, y1=y + 10.0)
        )
    return out


def make_page(number: int, *word_groups: list[Word]) -> Page:
    words = [w for group in word_groups for w in group]
    by_line: dict[float, list[Word]] = {}
    for word in words:
        by_line.setdefault(round(word.y0, 1), []).append(word)
    text = "\n".join(
        " ".join(w.text for w in sorted(line, key=lambda w: w.x0))
        for _y, line in sorted(by_line.items())
    )
    return Page(
        number=number,
        width=PAGE_WIDTH,
        height=PAGE_HEIGHT,
        text=text,
        words=tuple(words),
    )


def make_document(*pages: Page, name: str = "toy_fy24.pdf") -> Document:
    """A Document with the given pages at their own page numbers.

    Pages below the highest number that were not supplied are filled in blank,
    so a citation to page 273 can be tested without building 272 pages of
    content.
    """
    highest = max(p.number for p in pages)
    supplied = {p.number: p for p in pages}
    filled = [
        supplied.get(
            n,
            Page(number=n, width=PAGE_WIDTH, height=PAGE_HEIGHT, text="", words=()),
        )
        for n in range(1, highest + 1)
    ]
    return Document(
        path=Path(name),
        sha256="0" * 64,
        page_count=highest,
        pages=filled,
    )


PL_HEADER = [
    *heading(60.0, ("CONSOLIDATED STATEMENT OF PROFIT AND LOSS", 200.0)),
    *heading(80.0, ("(Rs. in crore)", 120.0)),
    *heading(
        100.0,
        ("Particulars", 90.0),
        ("Note", 350.0),
        ("2024", CURRENT_X),
        ("2023", PRIOR_X),
    ),
]

BS_HEADER = [
    *heading(60.0, ("CONSOLIDATED BALANCE SHEET", 160.0)),
    *heading(80.0, ("(Rs. in crore)", 120.0)),
    *heading(
        100.0,
        ("Particulars", 90.0),
        ("Note", 350.0),
        ("2024", CURRENT_X),
        ("2023", PRIOR_X),
    ),
]


@pytest.fixture
def pl_page() -> Page:
    return make_page(
        273,
        PL_HEADER,
        row(130.0, "Revenue from operations", note="2.18", current="153,670", prior="146,767"),
        row(150.0, "Other income", note="2.19", current="4,711", prior="2,701"),
        row(170.0, "Total income", current="1,58,381", prior="1,49,468"),
        row(190.0, "Finance costs", note="2.21", current="(456.78)", prior="(512.34)"),
        row(210.0, "Total tax expense", current="989.04", prior="1,450.11"),
        row(230.0, "Profit for the year", current="26,233", prior="24,095"),
        row(250.0, "Basic earnings per share", current="63.39", prior="57.63"),
    )


@pytest.fixture
def bs_page() -> Page:
    return make_page(
        271,
        BS_HEADER,
        row(130.0, "Total equity", current="88,116", prior="75,407"),
        row(150.0, "Total borrowings", current="209.76", prior="1,046.98"),
        row(170.0, "Cash and cash equivalents", note="14", current="14,786", prior="12,173"),
    )


@pytest.fixture
def bs_continuation() -> Page:
    """The second page of a two-page balance sheet: no units header, no year
    headings, which is how Infosys and L&T actually print one."""
    return make_page(
        272,
        row(130.0, "Other financial liabilities", current="5,110", prior="4,615"),
        row(150.0, "Total liabilities", current="37,585", prior="34,061"),
        row(170.0, "Total equity and liabilities", current="1,25,701", prior="1,09,468"),
    )
