"""Locate a printed string in a page's text layer and return its exact box.

This is the hinge of the whole project. The model is asked for the string it
saw; this module decides whether that string is actually on the page and, if
so, where. Coordinates come from pymupdf's word boxes, which are exact, never
from the model, which per plan.md stage C "will hand back plausible-looking
boxes that are simply wrong".

Used twice: pipeline stage 3 attaches a citation to each raw fact, and pipeline
stage 4 (stage D) uses the same matcher as its verification test. One function,
one definition of "found in the document", so the citation a reader clicks and
the check that let the figure through cannot disagree.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from .ingest import Page, Word
from .schema import BBox

# Words whose boxes are within this many points vertically are one printed
# line. Statement rows are typically 10-14pt apart; 3pt absorbs the baseline
# jitter inside a row without merging two rows.
LINE_TOLERANCE_PT = 3.0

#: A figure may be split across words ('16' '601.56'), but only if the words
#: are touching. Beyond this gap — measured as a multiple of the line's height,
#: so it is independent of font size — the words are in different table
#: columns, and joining them fabricates a figure that is not printed.
#:
#: Measured over the corpus's 22 statement pages: of 949 adjacent numeric word
#: pairs, 60 have a gap below 1.0x the line height and 889 above 2.7x, with
#: nothing in between. Every threshold from 0.3 to 1.0 produces the identical
#: partition, so this is the middle of a flat region rather than a value tuned
#: to a result.
MAX_INTRA_FIGURE_GAP_RATIO = 0.5

AnchorMethod = Literal["exact", "despaced", "none"]

# Separator variants that must not defeat a match. Indian filings mix comma
# grouping, thin/non-breaking spaces and the odd stray full stop; L&T prints a
# narrow no-break space inside figures.
_SEPARATORS = re.compile(r"[,₹\s    ]+")


@dataclass(frozen=True, slots=True)
class Anchored:
    """Where a printed string was found."""

    bbox: BBox
    snippet: str
    method: AnchorMethod

    #: The y-ordering of the matched line on the page, for debugging only.
    line_index: int = -1


def despace(text: str) -> str:
    """Drop every separator, so '15, 367.00' == '15367.00'.

    Deliberately keeps digits, signs, parentheses and decimal points: the sign
    convention in a Schedule III statement is carried by the parentheses, and
    losing them would let a matcher confirm 1,234 against (1,234).

    The rupee sign goes, because it is never part of a figure's value and a
    transcription that includes it ('₹153,670') is the same number as one that
    does not.
    """
    return _SEPARATORS.sub("", text)


def canonical(text: str) -> str:
    """De-spaced, with the sign written one way.

    A Schedule III statement prints a negative as '(1,234)'. A reader
    transcribing it may reasonably write '-1,234', which is the same figure
    said differently, so both reduce to '-1234' here and match each other.

    What does *not* happen is the dangerous version: '1,234' reduces to
    '1234' and still fails against '(1,234)'. Losing a minus sign turns a
    cost into income, so sign notation is normalised and sign itself is not.

    Measured on the corpus: 118 of the 1,455 figures printed on the located
    pages are parenthesised. Before this, a provider that wrote them with a
    minus sign would have had every one of them dropped as unfindable.
    """
    flat = despace(text)
    if flat.startswith("(") and flat.endswith(")"):
        return "-" + flat[1:-1]
    return flat


def lines(page: Page) -> list[tuple[float, tuple[Word, ...]]]:
    """Group a page's words into printed lines, top to bottom.

    pymupdf returns words in roughly reading order but not reliably so when a
    page has several table columns, which every financial statement does. So
    group by vertical position rather than trusting the order.
    """
    if not page.words:
        return []

    by_y: list[tuple[float, list[Word]]] = []
    for word in sorted(page.words, key=lambda w: (w.y0, w.x0)):
        centre = (word.y0 + word.y1) / 2.0
        for y, bucket in by_y:
            if abs(centre - y) <= LINE_TOLERANCE_PT:
                bucket.append(word)
                break
        else:
            by_y.append((centre, [word]))

    return [
        (y, tuple(sorted(bucket, key=lambda w: w.x0)))
        for y, bucket in sorted(by_y, key=lambda item: item[0])
    ]


def _line_text(words: tuple[Word, ...]) -> str:
    return " ".join(w.text for w in words)


def _union(words: tuple[Word, ...], page: Page) -> BBox:
    return BBox.from_absolute(
        (
            min(w.x0 for w in words),
            min(w.y0 for w in words),
            max(w.x1 for w in words),
            max(w.y1 for w in words),
        ),
        page.width,
        page.height,
    )


def _find_run(words: tuple[Word, ...], target: str) -> tuple[Word, ...] | None:
    """The shortest consecutive run of words that de-spaces to ``target``.

    A figure can arrive as one word ('15,367.00'), as several ('15', '367.00'),
    or with its minus sign or parenthesis detached. Scanning runs handles all
    of them without a special case per filing.

    A run may not cross a column boundary. Several filings print a note
    reference between the label and the figures — L&T's balance sheet row
    reads "Cash and cash equivalents  14  11958.50  16926.69" — and without
    this rule the string "14 11958.50" anchors happily, because those
    characters really are consecutive on the page. The figure it yields is out
    by a factor of a hundred and carries a bounding box, which is precisely
    the shape of error this project exists to prevent.
    """
    needle = canonical(target)
    if not needle:
        return None

    best: tuple[Word, ...] | None = None
    for start in range(len(words)):
        joined = ""
        for end in range(start, len(words)):
            if end > start and not _touching(words[end - 1], words[end]):
                break
            joined += despace(words[end].text)
            # One character of slack, because '(1234)' canonicalises to
            # '-1234' and is a character shorter than it looks here.
            if len(joined) > len(needle) + 1:
                break
            if canonical(joined) == needle:
                run = words[start : end + 1]
                if best is None or len(run) < len(best):
                    best = run
                break
    return best


def _touching(left: Word, right: Word) -> bool:
    """Whether two words are close enough to be parts of one printed figure."""
    height = max(left.y1 - left.y0, right.y1 - right.y0)
    if height <= 0:
        return False
    return (right.x0 - left.x1) <= MAX_INTRA_FIGURE_GAP_RATIO * height


def anchor(
    page: Page,
    printed: str,
    *,
    row_label: str | None = None,
) -> Anchored | None:
    """Find ``printed`` on ``page``; return None if it is not there.

    ``row_label`` disambiguates rather than gates: the same figure often
    appears twice on a statement page (a subtotal repeated in a total row, or
    the same value in both year columns). Lines whose text contains the row
    label are preferred, but a match on a line without it is still a match —
    the row label is the model's reading of the label, and penalising a figure
    that is demonstrably on the page because the label was transcribed loosely
    would reject true positives.

    Returns the box of the figure itself, with the full printed line as the
    snippet, so a reader sees the row and not a bare number.
    """
    if not printed.strip():
        return None

    page_lines = lines(page)
    label_needle = despace(row_label).lower() if row_label else None

    preferred: list[tuple[int, tuple[Word, ...], tuple[Word, ...]]] = []
    fallback: list[tuple[int, tuple[Word, ...], tuple[Word, ...]]] = []

    for index, (_y, words) in enumerate(page_lines):
        run = _find_run(words, printed)
        if run is None:
            continue
        if label_needle and label_needle in despace(_line_text(words)).lower():
            preferred.append((index, words, run))
        else:
            fallback.append((index, words, run))

    chosen = preferred or fallback
    if not chosen:
        return None

    index, words, run = chosen[0]
    # "exact" means the figure was found as printed, separators and all;
    # "despaced" means it was only found after normalising separators. Stage E
    # reports these separately, because the second is where a verifier can be
    # fooled by a coincidence.
    method: AnchorMethod = (
        "exact" if _line_text(run).strip() == printed.strip() else "despaced"
    )

    return Anchored(
        bbox=_union(run, page),
        snippet=_line_text(words).strip(),
        method=method,
        line_index=index,
    )
