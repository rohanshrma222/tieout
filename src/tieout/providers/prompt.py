"""The prompt and the output contract, shared by every provider.

Stage 3 is the one stage where a model is in the loop, and the project claims
the model is swappable. That claim is only testable if swapping it is the
*only* thing that changes: a comparison between two models that were given
different prompts or asked for different shapes measures the prompts, not the
models.

So the system prompt, the structured-output schema and the per-request task
text live here, and every provider imports them. A provider decides how to
talk to its model. It does not decide what to ask.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from ..schema import Column, Field13, RawFact, Statement
from .base import ReadRequest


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



def task_text(request: ReadRequest) -> str:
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


def compose_note(reading: PageReading, *, dropped: int) -> str | None:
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



def keep_requested(facts: list[RawFact], request: ReadRequest) -> list[RawFact]:
    """Drop anything outside the request.

    Structured output guarantees the shape, not the scope: a model may return
    a balance-sheet field while reading the P&L, or the same field twice. Both
    are dropped here rather than left for stage 4, because stage 4's job is
    verifying figures, not policing the request.

    Shared rather than per-provider because a weaker model goes out of scope
    more often, and letting each provider police it differently would make a
    model comparison partly a comparison of their filters.

    When a field arrives twice, the current-year reading wins rather than
    whichever came first. Measured: llama3.1:8b returns both columns of a
    comparative statement as separate facts for the same field, and
    first-wins made the answer depend on the order the model happened to
    emit them in - last year's revenue, silently, whenever it led with the
    right-hand column. Stage 4 would have resolved the column correctly and
    labelled it `prior_year`, so this was never going to produce an
    unverifiable figure; it would have produced a verifiable wrong one, which
    is worse.
    """
    wanted = set(request.fields)
    chosen: dict[Field13, RawFact] = {}
    for fact in facts:
        if fact.field not in wanted:
            continue
        if fact.page not in request.page_numbers:
            continue
        existing = chosen.get(fact.field)
        if existing is None:
            chosen[fact.field] = fact
        elif (
            existing.column is not Column.CURRENT_YEAR
            and fact.column is Column.CURRENT_YEAR
        ):
            chosen[fact.field] = fact
    # Request order, not arrival order, so two providers that return the same
    # facts in a different sequence produce identical output.
    return [chosen[f] for f in request.fields if f in chosen]


__all__ = [
    "PageReading",
    "SYSTEM_PROMPT",
    "compose_note",
    "keep_requested",
    "task_text",
]
