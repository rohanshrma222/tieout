# Stage C — Read

**Gate: NOT passed.** `ANTHROPIC_API_KEY` is not set in this environment and no `ant`
credential profile exists, so stage C's exit gate — raw facts emitted for all 8
documents by a model — has not been met. Everything that does not require a model is
built, tested and run against the real corpus. See "What is actually blocked", below.
This note is written at the point of the blocker rather than after it clears, so the
record is not reconstructed from memory later.

## What I built

The stage that puts figures in front of a model, and the stage that decides whether to
believe the answer is on the page.

- `providers/base.py` — the model-agnostic interface. No provider SDK is importable
  from it, and a test parses its AST to keep that true.
- `providers/claude.py` — the only module in the project that imports `anthropic`, and
  it does so inside a method, so the package and the whole test suite load with no SDK
  and no credentials.
- `providers/stub.py` — an offline test double, loudly labelled as one.
- `anchor.py` — finds a printed string in a page's text layer and returns its exact
  box, from pymupdf's word coordinates. This is the module everything else rests on.
- `cost.py` — tokens, latency and money per call, with a dated price table.
- `read.py` — pipeline stage 3: plan, call, anchor.
- `corpus.py` — one loader for `corpus/sources.csv`, which until now three files parsed
  separately.

`tieout read --dry-run` plans the whole corpus run — ingest, locate, rasterise — and
then sends nothing, printing 16 calls over 22 pages. The cost of a run is knowable
before it is spent rather than discovered on a bill.

## Decisions

| Decision | Chose | Rejected | Why |
|---|---|---|---|
| Bounding boxes | Derived from the text layer in `anchor.py` | Ask the model | plan.md's instruction, and the reason it gives is right: a VLM returns plausible coordinates that are simply wrong. Deriving them costs nothing and the result is exact. |
| Where anchoring lives | Stage 3, shared with stage 4 | Stage 4 only, as plan.md says | Stage C's own gate asks for facts carrying a bbox. One matcher, two callers, so the citation a reader clicks and the check that let the figure through cannot disagree. |
| Call granularity | One call per statement | One call per page | The units header lives above the figures. A two-page statement prints "(Rs. in crore)" only on the first page, so a per-page call on page 2 sees no units at all. `--batch page` still exists; it is not the default. |
| Text given to the model | Rows reassembled from word coordinates | The raw text stream | Measured: pymupdf emits a statement row as several lines — label, note reference, then each figure separately. A provider handed that stream sees figures with no labels attached. |
| Structured output | `messages.parse` against `RawFact` | Prose plus a parser | A malformed reading becomes an exception at the call site instead of a plausible string that fails three stages later. |
| Unknown model pricing | Raise | Default to 0.0 | A silent `$0.00` in a cost report is worse than a crash. |
| Failed calls | Recorded in the ledger with their tokens | Dropped | A failed call consumed input tokens and cost money. A run that retried a lot must not look cheap. |
| Facts that do not anchor | Kept, marked, no bbox | Dropped at stage 3 | Dropping them here would hide the pipeline's own miss rate, which is the number stage E exists to report. Stage 4 removes them from the output. |

## What surprised me

**A test double found a bug in the thing it was standing in for.** The stub's first
figure regex was allowed to span spaces, to cope with Indian grouping printed with
spaces. On L&T it then read the balance-sheet row

```
Cash and cash equivalents   14   11958.50   16926.69
```

as the figure `14 119` — swallowing the note-reference column and half the real figure.
All ten of L&T's facts came out mis-transcribed, and `anchor.py` refused every one,
because `14 119` is not a string on that page. Eight documents, 66 facts, and the only
document where anchoring failed was the one where the transcription was wrong. That was
an accident, but it is the clearest demonstration of the design I have.

**Then the same row found a real hole in `anchor.py`.** Writing that up as a regression
test, I asserted that `14 11958.50` must not anchor — and it did. Those characters
*are* consecutive on the page, so the matcher was right by its own definition and wrong
by any useful one: it had joined two table columns and produced a figure a hundred times
too large, with a bounding box attached. That is exactly the failure this project
exists to prevent, and I had shipped it. `_find_run` now refuses to join words separated
by more than half a line height. My own test caught this, not the corpus run, which is
the argument for writing the test as an assertion about behaviour rather than a
recording of what the code currently does.

**Infosys prints two different digit-grouping conventions in one column.** Page 273 has
`153,670` (western grouping) three rows above `1,58,381` (Indian lakh grouping), same
table, same column. Any parser that detects a convention per document is wrong on the
control document. Promoted to plan.md §10 for stage 5.

**The rupee sign problem from stage B has a second half.** Infosys's units header
survives as `(In ₹ crore, ...)` — it is one of the few that keeps the symbol. The
prompt therefore cannot be written to expect the symbol *or* to expect its absence; it
says the symbol may appear as a stray letter and tells the model to read the scale word.

## Numbers

| | |
|---|---|
| Tests | 114, all green (75 at the end of stage B) |
| Planned corpus run | 16 calls, 22 pages — exactly the stage B page set |
| Offline corpus run (stub provider) | 66 facts, **66 anchored to a bbox (100%)** |
| Facts the stub found | 4–11 of 13 per document; it is a label matcher, not an extractor |
| Column-gap threshold | 949 adjacent numeric word pairs across the 22 pages: 60 below 1.0× line height, 889 above 2.7×, nothing between. Every threshold in 0.3–1.0 gives the same partition. |
| Estimated input tokens per page | ~2,520 image (A4 at 200 DPI, after the API's 1,568 px resize) + ~670 text + ~700 prompt ≈ **3,900** `[unverified — estimated, not counted]` |
| Estimated cost of a full corpus run | ~$0.8–1.0 on `claude-opus-5-5` at the 2026-11-03 price table `[unverified]` |
| Model calls actually made | **0** |

The anchoring result is the one number here that is measured rather than estimated, and
it is worth being precise about what it means: 66 of 66 figures that a crude text-layer
reader claimed to see were located, to the character, in the page's word coordinates. It
says nothing about whether those were the *right* figures. That is stage E's question.

I checked one box by eye rather than trusting the count: Infosys page 273 rendered with
the rectangle drawn on it puts the box on `153,670` in the 2024 column, not on `146,767`
in the 2023 column beside it. That assertion is now pinned in `tests/test_anchor.py`.

## What is actually blocked

Only the model call. Concretely, the gate needs:

```
ANTHROPIC_API_KEY=...  tieout read corpus/pdf/*.pdf --out work/stage-c
```

and either an exported key, an `ANTHROPIC_AUTH_TOKEN`, or an `ant auth login` profile
would do — the provider constructs a zero-argument client, so the SDK's own credential
chain applies and an unset environment variable does not mean there are no credentials.
The CLI warns rather than refuses, because a profile on disk is not visible to it.

What that run will produce, and this note cannot: real token counts, real latency, the
per-page and per-document cost, the model's behaviour on an absent line item, and the
anchor rate for figures a model transcribed rather than a regex. The last of those is
the number that matters, and the stub's 100% should not be read as a prediction of it —
the stub only ever claims figures it copied out of the same text layer the anchor
searches, so it is structurally easier to satisfy than a model reading an image.

## Cross-questions

**Why a VLM and not Azure Document Intelligence, AWS Textract, or a table-structure
model?** I did not benchmark them, and that is the first thing I would do next. The
honest reasoning is that the hard part of this corpus is not table geometry, which is
what those tools are good at — it is deciding that "Finance cost" is `finance_costs`
while a bank's "Interest expended" is also `finance_costs`, and that Infosys note 2.27
is not the statement. That is semantic mapping across two statutory formats, and a
table extractor hands back a grid that still needs it done. The counter-argument I
cannot dismiss is that a table extractor plus a cheap text model might do both halves
more reliably and far more cheaply than one VLM call, and might come with exact cell
coordinates for free, which would make `anchor.py` redundant. I have no measurement
either way, so this is a position, not a finding.

**Where do your bounding boxes actually come from, and why not from the model?** From
pymupdf's word rectangles, converted to fractions of the page so they survive a change
of DPI. The model is asked for the characters it read; `anchor.py` finds that string
among the page's words and returns the union of the words forming it. Not from the
model because a VLM's reported coordinates are confabulated with the same fluency as
its text, and unlike the text they cannot be checked against anything — a wrong bbox
looks exactly like a right one until someone opens the page. Deriving them also gets
something better than coordinates: a string that cannot be found is a figure that is
not on the page, which is the verification stage D needs, for free.

**One page per call, or both statement pages in one call?** Per statement, which for
this corpus means one call covering one or two pages. The units header is the reason:
it is printed once, above the figures, and three of the eight documents have statements
running onto a second page. A per-page call on that second page cannot see the header,
so it correctly reports no units, and stage 5 then has to resolve units for a figure
whose own page never carried them. What each costs I cannot say — `--batch page` is
implemented and would produce 22 calls instead of 16, but comparing their accuracy and
their token cost requires the key. The structural cost is visible without it: per-page
calls re-send the system prompt 22 times instead of 16, which prompt caching should
largely absorb, and lose the cross-page context that a continuation page needs.

**What DPI, and did you test whether lower works?** 200 DPI, inherited from stage A, and
no, I have not tested lower — the cost of being wrong is a misread digit, which is
invisible until stage E scores it. There is a specific reason to test it: at 200 DPI an
A4 page is 1,654 × 2,339 px, above the API's 1,568 px long edge, so every image is
resized down before the model sees it and the extra pixels are paid for in rasterisation
time and nothing else. Rendering at roughly 135 DPI would hit 1,568 px directly. That is
a cheap experiment and it belongs in stage E, scored, not asserted here.

**What's your token cost per page, and per document?** Estimated at ~3,900 input tokens
a page and roughly $0.10 a document, and I want to be clear that both are arithmetic on
image dimensions and character counts, not measurements — no call has been made. The
ledger that will answer this properly is built and tested; it records input, output,
cache-read and cache-write tokens, latency, and page count per call, and writes a
`cost.json` beside the extraction.

**What does the model do when a line item simply isn't present?** By instruction, it
omits the fact and names the field in `fields_absent`, so a missing row is
distinguishable from a missed one. Whether it actually obeys that under pressure is
unknown and is one of the things the first real run will show. The structural backstop
does not depend on obedience: an invented figure fails to anchor, gets no bbox, and is
dropped by stage 4. The instruction reduces how often that backstop is needed; it is
not what makes the guarantee true.

**How would you swap in a different provider tomorrow?** Write a class with one method,
`read(ReadRequest) -> ReadResult`, add a line to the `PROVIDERS` dict in
`providers/__init__.py`, and pass `--provider <name>`. The interface traffics only in
`RawFact` and a cost record, and a test asserts that neither the interface, the
registry, the stub, nor the stage-3 orchestration imports `anthropic` — so the claim is
checked rather than asserted. The thing that would genuinely need rework is the prompt,
which is tuned to one model's instruction-following and would need re-measuring against
another, and that is not something the interface can abstract away.

## Still don't know

- Whether the prompt works. It has never been sent. Every rule in it is reasoning about
  failure modes seen in stage B, not a response to a model getting something wrong.
- Whether `messages.parse` accepts `RawFact`'s schema as written. Pydantic unions with
  `None` defaults and `StrEnum` members usually translate cleanly to a strict JSON
  schema, but I have not seen the API accept this one, and the code path that would
  tell me is behind the credential blocker.
- Whether the anchor's column-gap rule is right at the boundary. The corpus shows a
  clean separation with nothing between 1.0× and 2.7× line height, so the threshold is
  untested exactly where it would matter — the same shape of gap as `MIN_FIGURES` in
  stage B.
- Whether `despaced` matches are ever coincidences. The method is recorded per fact so
  stage E can report exact and despaced separately, but on this run every match was
  exact, so there is no evidence either way yet.
- What a scanned page does to any of this. There is still no scanned filing in the
  corpus (stage A), so the OCR path has no subject.
