"""Claude provider for pipeline stage 3.

The only module in the project that imports ``anthropic``. Everything it
returns is a ``RawFact`` from the stage-A schema, so swapping this file for a
different model means writing one class with one method and changing one CLI
flag — see ``notes/stage-c.md``.

Structured output is used rather than prose parsing: the response is validated
against the stage-A contract by the SDK before this module sees it, so a
malformed reading is an exception at the call site instead of a plausible
string that fails three stages later.
"""

from __future__ import annotations

import base64
import hashlib
import os
import time
from dataclasses import replace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..cost import CallCost
from ..schema import RawFact, Statement, Units
from .base import Provider, ReadRequest, ReadResult

DEFAULT_MODEL = "claude-opus-5-5"

#: Opus 5.5 defaults to medium effort. Reading a table is not a reasoning
#: problem, so medium is the starting point rather than a measured optimum —
#: no effort sweep has been run (see notes/stage-c.md, "Still don't know").
DEFAULT_EFFORT = "medium"

#: Thinking is billed as output and counts against max_tokens on Opus 5.5, so
#: this is not sized for 13 short facts — it is sized for 13 short facts plus
#: adaptive thinking about a dense table.
MAX_TOKENS = 16_000


class PageReading(BaseModel):
    """The structured output shape. Deliberately just the stage-A contract."""

    model_config = ConfigDict(extra="forbid")

    facts: list[RawFact] = Field(
        default_factory=list,
        description="One entry per requested field that is actually printed "
        "on these pages. Omit any field you cannot see.",
    )
    basis_seen: str | None = Field(
        default=None,
        description="The basis word printed in the heading, verbatim: "
        "'Consolidated', 'Standalone', or null if no heading is visible.",
    )
    fields_absent: list[str] = Field(
        default_factory=list,
        description="Requested field names that are not printed on these "
        "pages, so a reader can tell a missing row from a missed one.",
    )
    note: str | None = Field(
        default=None,
        description="Anything about the pages a human should know. Never parsed.",
    )


SYSTEM_PROMPT = """\
You read figures out of Indian annual-report financial statements. You are one \
stage of a pipeline that will independently verify everything you return \
against the document's text layer, and will discard any figure it cannot \
find. Your job is accurate transcription, not estimation.

Rules, in order of importance:

1. Transcribe, never compute. `value_as_printed` must be the characters \
printed in the cell, exactly: keep comma grouping, decimals, currency-free \
digits, and any surrounding parentheses. Do not strip a minus sign, do not \
expand a scale, do not reformat, do not add or remove decimal places. If the \
cell reads `(1,234.56)` then that is the value, parentheses included.

2. If a figure is not printed on these pages, omit it. Do not infer a total \
from its components, do not carry a figure over from another statement, and \
do not derive one line from another. List the field name in `fields_absent` \
instead. An omitted field costs this pipeline nothing; an invented one is the \
single worst thing you can do.

3. `row_label_as_printed` must be the row's label as printed, verbatim. It is \
how a later stage tells two identical figures apart, so a paraphrase makes a \
correct figure unusable.

4. `page` must be the page number given in the heading above each page image, \
not an index you compute.

5. `column`: these statements print the current year beside the prior year. \
Read the column for the CURRENT reporting year — normally the leftmost figure \
column, but check the column headings, because some filings reverse them. Set \
`column` to `current_year`. Only use `prior_year` if the current year's cell \
is genuinely blank and you are reading the prior year deliberately.

6. `units_as_printed`: take this only from a units header actually visible on \
the page, such as "(Rs. in crore)", "(₹ in lakhs)" or "(in millions)". Note \
that the rupee symbol often does not survive text extraction and may appear as \
a stray letter. If no units header is visible on these pages, leave it null — \
a later stage resolves units from the document, and a guess here is a silent \
error of a factor of 100 or 10,000,000.

7. Basis check. These pages are supposed to be the CONSOLIDATED statements of \
the parent company. If the heading says "Standalone", or the pages are a \
subsidiary's statements, or a note re-presenting the statement rather than the \
statement itself, return NO facts and say so in `note`. A wrong-basis page \
read correctly is worse than a page not read, because every figure on it is \
plausible and wrong.

8. Earnings per share is printed in rupees per share, not in the statement's \
scale. Transcribe it as printed anyway — the scale is handled downstream.

Return nothing you did not read off the page.
"""


class ClaudeProvider(Provider):
    name = "claude"

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        effort: str = DEFAULT_EFFORT,
        client: Any | None = None,
        cache_system_prompt: bool = True,
    ) -> None:
        self.model = model
        self.effort = effort
        self.cache_system_prompt = cache_system_prompt
        self._client = client

    # -- client -----------------------------------------------------------

    @property
    def client(self) -> Any:
        """Constructed lazily so importing this module needs no credentials —
        `tieout read --provider stub` and the whole test suite must work with
        no key present."""
        if self._client is None:
            import anthropic

            # Zero-arg construction on purpose: the SDK resolves
            # ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or a logged-in profile,
            # so an unset env var does not mean there are no credentials.
            self._client = anthropic.Anthropic()
        return self._client

    @staticmethod
    def credentials_present() -> bool:
        """Best-effort check used by the CLI to fail early with a useful
        message rather than deep inside a call. Not authoritative: a profile
        on disk is also valid and is not visible here."""
        return bool(
            os.environ.get("ANTHROPIC_API_KEY")
            or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        )

    def fingerprint(self) -> dict:
        """Adds the effort level and a digest of the system prompt.

        The prompt is in this file, so editing it is the easiest way to change
        every answer in a run without changing anything the cache would
        otherwise notice. Hashing it means an edit invalidates the cache
        automatically rather than needing someone to remember.
        """
        return {
            "provider": self.name,
            "model": self.model,
            "effort": self.effort,
            "system_prompt": hashlib.sha256(
                SYSTEM_PROMPT.encode("utf-8")
            ).hexdigest()[:16],
            "cache_system_prompt": self.cache_system_prompt,
        }

    # -- reading ----------------------------------------------------------

    def read(self, request: ReadRequest) -> ReadResult:
        content = self._build_content(request)
        started = time.perf_counter()

        try:
            response = self.client.messages.parse(
                model=self.model,
                max_tokens=MAX_TOKENS,
                output_config={"effort": self.effort},
                system=self._system_blocks(),
                messages=[{"role": "user", "content": content}],
                output_format=PageReading,
            )
        except Exception as exc:  # deliberately broad: see Provider.read
            latency = (time.perf_counter() - started) * 1000.0
            return ReadResult(
                request=request,
                facts=[],
                cost=CallCost(
                    model=self.model,
                    label=request.label,
                    latency_ms=latency,
                    pages=len(request.pages),
                    error=f"{type(exc).__name__}: {exc}",
                ),
            )

        latency = (time.perf_counter() - started) * 1000.0
        usage = response.usage
        cost = CallCost(
            model=self.model,
            label=request.label,
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            latency_ms=latency,
            pages=len(request.pages),
        )

        reading: PageReading | None = response.parsed_output
        if reading is None:
            # `parsed_output` is Optional: it is None when no text block
            # carries a parsed object, which happens when the response stops
            # at max_tokens, is a refusal, or contains only thinking. Reading
            # `.facts` off it would raise outside the try above and take the
            # whole run down on one bad page.
            #
            # The cost is kept. Those tokens were spent whatever came back,
            # and a run that under-reports what it was billed for is the same
            # class of error as one that invents a figure.
            stop = getattr(response, "stop_reason", None)
            return ReadResult(
                request=request,
                facts=[],
                cost=_with_error(
                    cost, f"no parsed output (stop_reason={stop or 'unknown'})"
                ),
                note=(
                    "the model returned no structured reading for these pages"
                    + (
                        ". It stopped at max_tokens, so the answer was cut off "
                        "rather than withheld - raise MAX_TOKENS or send fewer "
                        "pages per call"
                        if stop == "max_tokens"
                        else ""
                    )
                ),
            )

        facts = self._keep_requested(reading.facts, request)
        note = _compose_note(reading, dropped=len(reading.facts) - len(facts))

        return ReadResult(request=request, facts=facts, cost=cost, note=note)

    # -- request construction ---------------------------------------------

    def _system_blocks(self) -> list[dict]:
        block: dict[str, Any] = {"type": "text", "text": SYSTEM_PROMPT}
        if self.cache_system_prompt:
            # The system prompt is byte-identical across every call in a run,
            # so it is the one thing worth caching. Whether the prefix clears
            # the model's minimum cacheable length is unmeasured.
            block["cache_control"] = {"type": "ephemeral"}
        return [block]

    def _build_content(self, request: ReadRequest) -> list[dict]:
        content: list[dict] = []

        for page in request.pages:
            content.append(
                {
                    "type": "text",
                    "text": f"--- PDF page {page.number} ---",
                }
            )
            if page.image_path is not None and page.image_path.exists():
                content.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": base64.standard_b64encode(
                                page.image_path.read_bytes()
                            ).decode("ascii"),
                        },
                    }
                )
            if page.has_text_layer:
                # Supplied so a figure can be transcribed character-exactly.
                # The image is what the table is read from; this is what the
                # characters are copied from.
                content.append(
                    {
                        "type": "text",
                        "text": (
                            f"Text layer extracted from page {page.number}, "
                            "with table rows reassembled from the PDF's own "
                            "word coordinates. Column boundaries are not "
                            "marked, so use the image to decide which column "
                            "a figure is in, and use this to copy the "
                            "characters exactly:\n\n"
                            f"{page.row_text}"
                        ),
                    }
                )

        content.append({"type": "text", "text": _task_text(request)})
        return content

    def _keep_requested(
        self, facts: list[RawFact], request: ReadRequest
    ) -> list[RawFact]:
        """Drop anything outside the request.

        Structured output guarantees the shape, not the scope: a model may
        return a balance-sheet field while reading the P&L, or the same field
        twice. Both are dropped here rather than left for stage 4, because
        stage 4's job is verifying figures, not policing the request.
        """
        wanted = set(request.fields)
        seen: set = set()
        kept: list[RawFact] = []
        for fact in facts:
            if fact.field not in wanted or fact.field in seen:
                continue
            if fact.page not in request.page_numbers:
                continue
            seen.add(fact.field)
            kept.append(fact)
        return kept


def _with_error(cost: CallCost, message: str) -> CallCost:
    """The same billed call, marked as having failed.

    ``CallCost`` is frozen, so this replaces rather than mutates. The token
    counts are carried over deliberately: a call that returned nothing useful
    still cost what it cost, and ``CostLedger.failures`` is how that shows up
    in COST.md rather than vanishing.
    """
    return replace(cost, error=message)


def _task_text(request: ReadRequest) -> str:
    statement = (
        "statement of profit and loss"
        if request.statement is Statement.PROFIT_AND_LOSS
        else "balance sheet"
    )
    who = request.company or request.doc_id
    year = f" for fiscal year {request.fiscal_year}" if request.fiscal_year else ""
    pages = ", ".join(str(n) for n in request.page_numbers)

    lines = [
        f"The pages above are the consolidated {statement} of {who}{year} "
        f"(PDF page{'s' if len(request.page_numbers) > 1 else ''} {pages}).",
        "",
        "Transcribe these fields, using exactly these field names:",
    ]
    for field in request.fields:
        lines.append(f"  {field.value}  —  printed as something like \"{field.label}\"")

    if request.units_hint is not None:
        lines += [
            "",
            "A units header elsewhere in this document reads as "
            f"{request.units_hint.value}. Do NOT use that as your answer: "
            "report only a units header you can actually see on these pages, "
            "and leave the field null otherwise.",
        ]

    lines += [
        "",
        "Row labels vary between filings and between Schedule III and banking "
        "formats; match on meaning, and record the label as printed. If a "
        "field is genuinely not a row on these pages, omit it and list it in "
        "fields_absent.",
    ]
    return "\n".join(lines)


def _compose_note(reading: PageReading, *, dropped: int) -> str | None:
    parts: list[str] = []
    if reading.note:
        parts.append(reading.note)
    if reading.basis_seen:
        parts.append(f"basis seen: {reading.basis_seen}")
    if reading.fields_absent:
        parts.append("absent: " + ", ".join(sorted(reading.fields_absent)))
    if dropped:
        parts.append(f"{dropped} returned fact(s) dropped as out of scope")
    return " | ".join(parts) if parts else None


__all__ = [
    "ClaudeProvider",
    "PageReading",
    "SYSTEM_PROMPT",
    "DEFAULT_MODEL",
    "Units",
]
