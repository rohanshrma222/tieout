# Stage D — Trust

**Gate: met as a property of the pipeline, not yet exercised on a model's output.**
Across all eight documents the emitted JSON contains zero unverified figures and zero
figures without a bounding box, and the fabricated-figure test passes in both its
synthetic and its real-filing form. The facts that went through stage 4 came from the
stub provider, because stage C's own gate is still blocked on a credential, so what is
demonstrated here is that the pipeline cannot emit an unlocatable figure — not that a
model's figures survive it at any particular rate. Those are different claims and the
second one is stage E's.

## What I built

`verify.py` (pipeline stage 4), `normalise.py` (stage 5), `emit.py` (stage 6),
`ocr.py` (the fallback for a page with no text layer) and `extract.py`, which is forty
lines of wiring and no logic. `tieout extract` runs stages 3 to 6 and writes
`<doc_id>.json`, `facts.csv`, `run.json` and `cost.json`.

Stage 4 answers one question per figure — *are these characters printed on this page*
— and three things follow from the answer. If the string is on the cited page, the
fact is verified and the box comes from the page's word coordinates. If it is on
another page of the same statement, the citation is rewritten and flagged
`citation_corrected`, because a citation error and a reading error have different
causes and different fixes. If it is nowhere in the statement's pages, nothing is
emitted and a `DroppedFact` is recorded with a note of where the search looked.

Stage 4 also decides which year's column the figure sits in, which it does by geometry
rather than by asking: the box has an x position, the page's year headings have x
positions, and the nearest heading wins.

## Decisions

| Decision | Chose | Rejected | Why |
|---|---|---|---|
| Search scope | The statement's own located pages | The whole document | A figure that turns up on page 90 of a 600-page report is a coincidence, and a coincidence promoted to a citation is worse than a drop. |
| Year column | Derived from the page's headings | The model's `column` field | The same figure appears twice on every statement page. "Which one did it match" has to be answered by the page, or the answer is just the claim restated. |
| A prior-year figure | Emitted, labelled `prior_year`, capped at medium confidence | Dropped | It is genuinely printed, so dropping it converts a measurable accuracy error into an invisible coverage loss — and plan.md expects prior-year confusion to be a *reported failure category*, which needs the figure in the output to be scored against. |
| Units | From the page's own header text | From the model's `units_as_printed` | A wrong scale is a 100x or 10,000,000x error that no downstream check catches, because every cross-foot still balances. The model's claim is kept as a last resort and flagged. |
| Units on a continuation page | Inherited from the statement, flagged `units_assumed` | Dropped for want of a header | Infosys prints its header on page 271 and nothing on 272. Dropping half a balance sheet over a missing line of text is a false negative with no upside. |
| Sign | Resolved in stage 5 | Resolved in stage 4 | Parentheses are part of the printed string, so stage 4 has to match them literally. Strip them earlier and the matcher confirms `1,234` against a printed `(1,234)`. |
| Sign *notation* | Normalised in the matcher | Left alone | `-1,234` and `(1,234)` are the same figure written two ways. 118 of the corpus's 1,455 printed figures are parenthesised, and before this every one of them would have been dropped from a provider that wrote minus signs. The sign itself is still not normalised: `1,234` still fails against `(1,234)`. |
| Confidence | High only when every input was evidence | High by default, downgrade on problems | Four conditions have to hold at once, so the easy direction is "medium", and medium is the honest answer when any part of the chain was an inference. |
| A nil row (`-`) | Dropped as unparseable | Read as 0.0 | "The row exists and the amount is nothing" is a different claim from zero, and not one the thirteen fields can carry. A silent 0.0 in a spreadsheet is indistinguishable from a real zero. |
| A document with no units, or no year | Refused, with an error | Emitted with a default | `DocumentMeta` requires a fiscal year, a period end and a reporting scale. Inventing any of them to get a file written puts a plausible lie in the output. |

## What surprised me

**"Place" contains "lac".** Narayana Hrudayalaya's balance sheet declares `(H in
million)` at the top and `Place: Bengaluru` in the signature block, and my first units
detector read the second one as a lakh header — so the page appeared to declare two
different scales. The word-boundary fix is one character per pattern. What is worth
keeping is *how* it surfaced: `units_on_page` records a conflict when a page declares
more than one scale rather than silently taking the first match, and that record is the
only reason I looked. A detector that just returned the first hit would have been wrong
on that page and silent about it, and the figures would have been correct anyway —
because the million header happens to come first. It would have failed the next
document instead, for reasons invisible in this one.

**Four-digit figures in the header band are not years.** L&T's balance sheet prints
`1952.33` and `1965.44` in the top third of the page, and a loose search for four
digits read them as column headings thirteen years apart. The fix is two rules that are
both true of real statements: a year token must be the whole token, not four digits
inside one; and the two columns of a comparative statement are consecutive years. Both
are cheap, and the second is the one that generalises.

**An Indian fiscal span names the year it ends in.** CESC heads its columns `2023-24`
and `2022-23`, L&T the same. Reading `2023-24` as 2023 swaps every figure in the
document for its comparative — a whole-document error from a two-character misreading,
and the kind that produces a self-consistent, entirely wrong answer. It is one function
with its own parametrised test.

**The stub read the wrong column three times, and stage 4 caught it.** The stub picks
the longest run of digits on a row, which on Veto's `Borrowings 22 209.76 1,046.98`
picks the prior year, because last year's borrowings were larger. Anchoring alone
cannot catch this: the string *is* on the page. Geometry catches it. I rendered Veto
page 161 with the derived box drawn on it — `docs/stage-d-prior-year-column.png` —
and it sits on `1,046.98` in the right-hand column, exactly where the output says. The
figure is emitted, labelled `prior_year`, at medium confidence, and stage E will score
it as a miss in the prior-year-confusion category. That is the behaviour I want: wrong,
and visibly wrong, rather than wrong and silent.

## Numbers

| | |
|---|---|
| Tests | 243, all green (114 at the end of stage C) |
| Corpus run (stub provider) | 8 documents, 66 facts emitted, **0 unverified, 0 without a box, 0 dropped** |
| Confidence | 62 high, 4 medium (3 prior-year column, 1 inherited units) |
| Units resolved | 20 of the 22 located pages print a header; the other 2 are Infosys continuation pages and inherit |
| Scales found | crore (6 documents), lakh (Veto), million (Narayana Hrudayalaya) |
| Year columns | **22 of 22** located pages name their own columns, so the leftmost-column fallback never fires on this corpus |
| Figures printed on those pages | 1,455, of which 118 are parenthesised negatives |
| Matcher recall, verbatim query | **1,455 / 1,455** found (1,453 exact, 2 needing separator normalisation) |
| Model calls made | still **0** |

## The false-negative rate

plan.md calls this the sharpest question in the project, and it is: a stricter matcher
drops good figures, *raises* the accuracy score and lowers coverage, and looks like an
improvement in every number except the one that matters. I cannot answer it properly
until stage E, because the real question is how often a *model's* transcription fails
to match a figure that is genuinely there, and no model has transcribed anything yet.

What I can do without a model is measure the matcher's tolerance directly. Taking all
1,455 figures printed on the located pages and asking for each one in the ways a reader
might plausibly write it differently:

| Transcription | Found |
|---|---|
| Exactly as printed | 1,455 / 1,455 (100%) |
| Separators dropped — `153670` for `153,670` | 617 / 617 (100%) |
| Spaces for commas — `153 670` | 617 / 617 (100%) |
| A rupee sign added — `₹153,670` | 1,455 / 1,455 (100%) |
| Minus for parentheses — `-1,234` for `(1,234)` | 118 / 118 (100%) |
| Trailing `.00` dropped — `1,234` for `1,234.00` | 3 / 14 (21%) |
| **Sign dropped — `1,234` for `(1,234)`** | **1 / 118 (0.8%)** |
| **An unrelated figure — `99,999.99`** | **0 / 1,337 (0%)** |

The first five rows are the false-negative surface and four of them are now closed; the
rupee-sign and minus-sign rows were both 0% before this stage and are the reason the
matcher changed. The last two rows are the guarantee: a dropped sign is not quietly
accepted, and a figure that is not on the page is not found. The single exception in the
sign row is honest and worth stating — on one page the bare number also appears
somewhere else, so a sign-dropping transcription would verify against a different cell.
That is a real hole, it is one in 118, and the fix is not in the matcher: it is the
column and row the citation points at, which is why a reader can see it.

The trailing-decimal row is a live false negative I have not fixed, because `1,234` and
`1,234.00` are different strings and accepting a truncated one opens a door I would
rather keep shut until stage E tells me how often it actually costs anything.

## Cross-questions

**The same figure often appears twice on a page. How does verification know which one
it matched?** By where the box is. Stage 4 reads the page's own column headings —
their text and their x positions — and assigns the match to the nearest one, then calls
it the current year only if that heading names the document's fiscal year. This is the
part I would not have got right by reasoning: the headings are written six different
ways across eight filings (`2024`, `March 31, 2024`, `31-3-2024`, `2023-24`,
letter-spaced, and twice in the page title as well as over the columns), and a fiscal
span names the year it ends in. Where a page gives no heading at all — a continuation
page — the leftmost figure column is taken as the current year, which is true of all
eight filings but is a convention rather than evidence, so the fact records
`leftmost_column` as its basis and cannot be high confidence. On this corpus that path
never runs: all 22 located pages name their own columns.

**What's your false-negative rate — how often do you drop a figure that was correct?**
On transcription that matches the page, zero: 1,455 of 1,455 printed figures are found.
On plausible mis-transcriptions the table above is the answer, and the honest summary is
that I closed the four cases I could measure and left one open at 79%. But none of that
is the rate the question is really asking about, which is how often a *model's* reading
of a real page fails to anchor. That number needs stage C's credential and stage E's
labels, and quoting a stub-derived figure in its place would be exactly the kind of
borrowed credibility this project is meant to avoid. The structure that will answer it
is in place: every dropped fact is written into the output with its reason, so the rate
is countable from the artefacts rather than reconstructed.

**Why drop an unverifiable figure instead of returning it with low confidence?** Because
a low-confidence number in a spreadsheet is a number someone will use. The schema allows
`verified=False` with `confidence=low` and the pipeline never produces one — that gap
between what the contract permits and what the code emits is deliberate, so the contract
can describe a weaker downstream consumer without this one becoming it. The practical
argument is that "low confidence" has no agreed meaning to a reader, while "this figure
is on page 273 at this box" and "this figure was dropped because it is not in the
document" both do. A number and an absence are each actionable. A number with a shrug
attached is not.

**What if the OCR misreads the source the same way the model did, so verification
"succeeds" against a wrong string?** Then verification passes and the figure is wrong,
and I have no defence against it — this is the one failure mode in stage 4 that the
design does not address. Two things narrow it rather than close it. The model reads a
raster and OCR reads the same raster, so correlated failure is likely rather than
unlikely where they share a cause (a broken glyph, a scan artefact), which means the
`ocr_verified` flag is a warning and the fact is capped at medium confidence. And the
flag is per-fact, so stage E can report accuracy with and without the OCR path and say
how much of the headline number rests on it. I would not ship the OCR path to a customer
without a second engine disagreeing as a check. The corpus has no scanned filing
(stage A looked), so none of this has run against a real scan: the logic is tested with
an injected fake engine, and Tesseract itself is not installed in this environment.
`[unverified — the OCR path has never read a real page]`

**How do you know the units header you found applies to the figure you extracted?**
Strictly, I do not prove it; I resolve it in a stated order and record which rung I
reached. A header on the figure's own page is the strong case and the only one that
earns high confidence. A header elsewhere in the same statement is inheritance, which is
right for a continuation page and is flagged `units_assumed`. Below that, any header on
a located page, then the model's own claim, then a drop. What makes this safer than it
sounds is the shape of the evidence: a statement page prints exactly one scale line,
above the figures, and across 22 pages no page declared two. The detector only reads
short lines that carry no figures, so a mention of "crore" inside a row cannot become
a header. The real residual risk is a document that changes scale partway — Tata Steel
mixes crore and million across its filing — and that would show up as a conflict on the
page rather than as a silent wrong answer.

**Schedule III prints negatives in parentheses. Where do you normalise the sign, and
why there?** In stage 5, when the printed string becomes a number, and never in stage 4.
Stage 4's whole question is whether these exact characters are on the page, and the
parentheses are part of those characters; a matcher that stripped them would confirm
`1,234` against a printed `(1,234)`, which is the same magnitude with the opposite
meaning and precisely the error that would survive every later check. So parse_printed
reads the parentheses, returns a negative, and sets `sign_from_parentheses` so the
output says where the sign came from. The one thing that *is* normalised in stage 4 is
sign notation — a minus sign matching a printed parenthesis, because that is the same
figure written differently rather than a different figure.

**Show me the test that proves a fabricated number gets dropped.**
`tests/test_verify.py::test_a_fabricated_figure_is_dropped_and_recorded` is the
synthetic one: a well-formed figure, under a real row label, attributed to the right
page, that is simply not printed there. It must come back as a `DroppedFact` with
reason `not_found_in_document`, and the record has to say where the search looked, so a
drop can be argued with rather than just trusted.
`tests/test_verify.py::test_a_fabricated_infosys_figure_is_dropped` is the one I would
actually show someone: on the real filing, `1,53,671` — one crore away from Infosys's
printed revenue, written in the Indian grouping that the same page uses three rows
lower — is dropped, while `153,670` verifies in the current-year column. And
`tests/test_emit.py::test_every_emitted_fact_is_verified_and_citable` asserts the gate
itself over every document present: everything in the JSON is verified, boxed, paged and
snippeted, or the test fails.

## Still don't know

- Whether any of this survives contact with a model. Every figure that has been through
  stage 4 was copied out of the text layer by a stub, which is structurally the easiest
  possible input for a text-layer matcher. The miss rate on model output is unmeasured
  and I expect it to be the interesting number of the project.
- What the trailing-decimal false negative costs. 21% of truncated transcriptions still
  match; the other 79% are drops that may or may not ever happen.
- Whether `value_normalised` as a float is good enough. Stage A flagged it and left the
  decision to stage D, so here is the measurement: of the 66 facts in this run, **5 do
  not round-trip exactly** against `Decimal` — Shriram Finance's `36,379.52` crore comes out as
  `363795199999.99994` rather than `363795200000`. The error is about one part in
  10^16, nowhere near the 0.5% tolerance stage E scores against, so I left it a float
  rather than churn a frozen schema over an invisible difference. It stops being
  invisible the moment someone sums a column or diffs two runs for equality, and the
  fix — an integer count of paise — only gets harder the more output exists.
- Whether the consecutive-years rule for column headings holds outside this corpus. A
  statement presenting three periods, or a transition-period filing, would break it, and
  I have not looked for one.
- What a scanned page does to any of this. Still no subject.
