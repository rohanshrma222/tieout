"""The model-agnostic read interface.

plan.md stage C: "this is the only stage where a model is in the loop. Keeping
it behind one interface and one schema is what makes the swappable-model claim
in the README true rather than aspirational."

So the contract here is narrow on purpose. A provider is handed a page group
and returns ``RawFact`` objects plus a cost record. It does not decide which
pages to read (stage 2 did), it does not verify anything (stage 4 does), it
does not normalise units (stage 5 does), and it never returns a bounding box —
boxes are derived from the text layer in ``anchor.py``.

Nothing in this module imports ``anthropic``. If a provider's SDK types leak
past this boundary the swappable claim is false, and a test asserts they do
not.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from pathlib import Path

from ..cost import CallCost
from ..schema import Field13, RawFact, Statement, Units


@dataclass(frozen=True, slots=True)
class PageInput:
    """One page as a provider sees it: an image, and the text layer beside it.

    Both are supplied because they fail differently. The image is what a VLM
    reads a table from — column alignment is visual and is destroyed by
    linearising a table into text. The text layer is what a provider may use
    to transcribe a figure exactly, and it is what stage 4 will check against,
    so handing it over costs nothing and removes a class of transcription
    error that would otherwise be blamed on reading.
    """

    number: int
    image_path: Path | None
    text: str
    width: float
    height: float
    has_text_layer: bool
    #: The text layer with table rows reassembled from word coordinates.
    #:
    #: Measured on the corpus: pymupdf's raw text stream emits a statement row
    #: as several separate lines - the label, the note reference, then each
    #: year's figure - so a provider handed ``text`` sees a figure with no
    #: label attached to it. ``rows`` groups words by vertical position, which
    #: puts "Revenue from operations 2.18 153,670 146,767" back on one line.
    #: Built from exact coordinates, so this is reconstruction, not guessing.
    rows: tuple[str, ...] = ()

    @property
    def row_text(self) -> str:
        """What a provider should actually read characters from."""
        return "\n".join(self.rows) if self.rows else self.text


@dataclass(frozen=True, slots=True)
class ReadRequest:
    """A unit of work: one statement's pages from one document."""

    doc_id: str
    statement: Statement
    pages: tuple[PageInput, ...]
    #: The fields this request is asking for. Passing them explicitly rather
    #: than letting the provider infer them from the statement keeps the
    #: prompt and the schema in step.
    fields: tuple[Field13, ...]
    #: A units hint from the document's own header text, when stage 2 saw one.
    #: Advisory only: the provider is asked what it can see, and stage 5
    #: resolves units for real.
    units_hint: Units | None = None
    company: str | None = None
    fiscal_year: str | None = None

    @property
    def label(self) -> str:
        return f"{self.doc_id}:{self.statement.value}"

    @property
    def page_numbers(self) -> tuple[int, ...]:
        return tuple(page.number for page in self.pages)


@dataclass(slots=True)
class ReadResult:
    """What a provider returns. Facts are unverified and boxless by design."""

    request: ReadRequest
    facts: list[RawFact] = field(default_factory=list)
    cost: CallCost | None = None
    #: Free text from the provider about the call as a whole — e.g. that the
    #: page turned out to be a standalone statement. Never parsed.
    note: str | None = None
    #: The provider's raw response, kept for audit when a run is written to
    #: disk with --keep-raw. Not used by any later stage.
    raw_response: str | None = None

    @property
    def failed(self) -> bool:
        return self.cost is not None and self.cost.error is not None


class Provider(abc.ABC):
    """A thing that can read figures off statement pages."""

    #: Short, stable identifier recorded in the output, e.g. "claude" or
    #: "stub". Stage E reports accuracy per provider, so this is a join key.
    name: str = "provider"

    #: The specific model, recorded with every cost entry.
    model: str = "unknown"

    @abc.abstractmethod
    def read(self, request: ReadRequest) -> ReadResult:
        """Read one statement. Must not raise for a model-side failure:
        return a ``ReadResult`` whose cost carries ``error`` instead, so one
        bad page does not abort a corpus run and the cost is still counted."""

    def describe(self) -> dict:
        return {"provider": self.name, "model": self.model}

    def fingerprint(self) -> dict:
        """Everything about this provider that changes the answer.

        The reading cache keys on it, so anything omitted here is something a
        rerun will silently serve a stale answer for. Subclasses override to
        add their own knobs - the base pair is the floor, not the whole of it.
        """
        return {"provider": self.name, "model": self.model}


def fields_for(statement: Statement) -> tuple[Field13, ...]:
    """The canonical fields belonging to a statement, in declaration order."""
    return tuple(f for f in Field13 if f.statement is statement)
