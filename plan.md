# tieout — implementation plan

> Extracts KPI tables from Indian annual reports and ties every figure back to a page and line.

**Status:** not started · **Target:** working repo + eval results in 14 days

---

## 1. Why this project exists

This is not a portfolio filler. It is a deliberate miniature of the hardest part of
[Bynd](https://bynd.ai)'s product — turning unstructured financial documents into
structured, *verifiable* data — built so that a founder in that space can tell in
90 seconds that I understand the real problem.

The thing being demonstrated is **not** "I can call an LLM on a PDF." Everyone can.
The thing being demonstrated is:

1. A number never reaches the output unless it can be located in the source.
2. I measured how often that fails, with a hand-labelled eval set.
3. I can name *why* it fails, by category, and what it costs per document.

Most people who build this ship a demo with no eval and no error analysis. The eval
set and the failure list are the deliverable. The extractor is just what produces them.

### Success criteria

The project is done when all of these are true:

- [ ] Runs end to end on 8 real annual reports with one command
- [ ] A 50-value hand-labelled eval set exists, built by me, not generated
- [ ] `evals/report.md` shows exact-match, tolerance-match and citation-accuracy scores
- [ ] `FAILURES.md` categorises every single miss with a page reference
- [ ] `COST.md` reports tokens, ₹/document and p50/p95 latency
- [ ] The viewer can show any extracted figure highlighted on its source page
- [ ] README's first three lines are the numbers, not the architecture

### Explicit non-goals

Scope discipline is most of the signal here. **Do not build:**

- A chat interface or Q&A bot over the report
- RAG over the full document (we target specific statement pages deliberately)
- An agent framework / multi-step planner
- Fine-tuning or a custom model
- Auth, multi-tenancy, a dashboard, a landing page
- Support for non-Indian filings (10-K etc.) — breadth is the enemy here

If a feature does not improve a number in `evals/report.md`, it does not go in.

---

## 2. What it extracts

Narrow and defensible. Thirteen line items from the **consolidated** financial
statements, using Schedule III (Companies Act 2013) naming:

| # | Field | Statement |
|---|---|---|
| 1 | Revenue from operations | P&L |
| 2 | Other income | P&L |
| 3 | Total income | P&L |
| 4 | Total expenses | P&L |
| 5 | Finance costs | P&L |
| 6 | Depreciation and amortisation expense | P&L |
| 7 | Profit before tax | P&L |
| 8 | Total tax expense | P&L |
| 9 | Profit for the year | P&L |
| 10 | Basic earnings per share | P&L |
| 11 | Total equity | Balance sheet |
| 12 | Total borrowings (current + non-current) | Balance sheet |
| 13 | Cash and cash equivalents | Balance sheet |

Plus three pieces of **document-level metadata** that are themselves a major source of
silent error:

- `fiscal_year` — e.g. FY2024, and the exact period end date
- `basis` — consolidated vs standalone (extracting the wrong one is a whole-document failure)
- `units` — `₹ in lakhs` / `₹ in crores` / `₹ in millions`, normalised to a single scale

> The units header is the sleeper problem. A report that says "₹ in crores" in a
> header 40 rows above the figure will produce answers wrong by 10,000,000× if
> missed, and the output will still *look* plausible. Normalisation to a canonical
> unit is part of the contract, and getting it wrong counts as a failure even when
> the digits are right.

### Output schema

```jsonc
{
  "document": {
    "company": "...",
    "cin": "...",            // optional, Indian corporate identity number
    "fiscal_year": "FY2024",
    "period_end": "2024-03-31",
    "basis": "consolidated",
    "source_units": "INR_crore",
    "source_file": "...pdf",
    "sha256": "..."
  },
  "facts": [
    {
      "field": "revenue_from_operations",
      "value_normalised": 153670000000,   // always INR, absolute
      "value_as_printed": "15367.00",
      "units_as_printed": "INR_crore",
      "citation": {
        "page": 214,                      // 1-indexed PDF page
        "bbox": [0.62, 0.31, 0.74, 0.33], // fractional, origin top-left
        "snippet": "Revenue from operations  15,367.00  13,891.00",
        "column": "current_year"
      },
      "verified": true,                   // value located in page text/OCR
      "confidence": "high",
      "flags": []                         // e.g. ["restated", "footnote_qualified"]
    }
  ]
}
```

Every fact carries a citation or it is not emitted. There is no path through the
code that produces a bare number.

---

## 3. Architecture

Six **pipeline stages**, numbered 1–6, each independently testable. Deliberately a
pipeline, not an agent — agents are unpredictable and I need the eval to be
reproducible.

> **Terminology, used consistently below.** *Pipeline* stages are **numbered 1–6** —
> what the code does at runtime. *Implementation* stages are **lettered A–F** (§5) —
> the order I build in. So: pipeline stage 4 is the verifier; implementation stage D
> is when I build it.

```
PDF
 │
 ├─1─ ingest        → page count, text layer per page, sha256, page rasters (200 DPI)
 │
 ├─2─ locate        → find the consolidated P&L and balance sheet pages
 │                     (lexical scoring over the text layer, not an LLM)
 │
 ├─3─ read          → VLM on those page images → table structure + figures
 │                     (structured output, Pydantic-validated)
 │
 ├─4─ verify        → does each extracted figure literally appear on the cited page?
 │                     string + numeric match against text layer / OCR
 │                     ↳ fail → flag or drop, never silently pass
 │
 ├─5─ normalise     → apply units, resolve current-vs-prior-year column,
 │                     canonical field names, sign conventions
 │
 └─6─ emit          → JSON + CSV + cost/latency record
```

### Why pipeline stage 2 is lexical, not an LLM

A 300-page annual report is ~150k tokens of noise. Sending all of it to a model is
slow, expensive, and *worse* — statements get confused with the ten-year summary and
the standalone section. Scoring pages on cue phrases
(`"Consolidated Statement of Profit and Loss"`, `"Revenue from operations"`,
`"Total equity and liabilities"`) and taking the top candidates is faster, free,
deterministic, and more accurate. It also means a cheap page-level unit test.
Document this choice in the README — it is the kind of decision the role asks about.

### Why pipeline stage 4 exists

This is the trust mechanism and the most important 60 lines in the repo. A VLM will
confidently return `15,367.00` for a cell that reads `15,867.00`. Stage 4 catches it
by searching the cited page's text layer for the printed figure. Three outcomes:

- **Found on cited page** → `verified: true`
- **Found elsewhere in document** → `verified: false`, `confidence: low`, citation corrected
- **Not found anywhere** → dropped from output, logged as a hallucination

The hallucination count after stage 4 should be **zero**. That is the claim worth
making, and it is only credible because the eval measures it.

### Stack

Chosen to overlap with the target role's stated stack (Python, VLM OCR/layout,
Docker, Azure/GCP) without inventing complexity.

| Concern | Choice | Note |
|---|---|---|
| Language | Python 3.11+ | pipeline, eval harness |
| Deps | `uv` | fast, lockfile committed |
| PDF | `pymupdf` | text layer, bboxes, rasterisation |
| VLM | Claude (vision) via `anthropic` | structured outputs; keep provider behind one interface |
| Schemas | `pydantic` v2 | validation at every stage boundary |
| Store | `sqlite` (stdlib) | extractions + eval runs; no server to explain |
| Tests | `pytest` | unit tests per stage |
| Viewer | FastAPI + one static HTML page | renders page raster, draws the bbox |
| Container | `Dockerfile` | single `docker run` repro |
| Logs | JSONL per run | tokens, cost, latency, stage timings |

Keep the model call behind `providers/base.py` so a second provider can be dropped
in. One of Nikhil's recurring public arguments is that enterprises should treat
models as swappable — building that in, and saying so in the README, is a cheap and
pointed signal.

---

## 4. The eval set

**This is the part that must not be faked.** If the labels are generated by a model,
the whole project is worthless and he will ask the one question that exposes it.
Label them by hand, in a spreadsheet, reading the PDFs.

### Corpus: 8 filings, chosen for diversity of failure

| # | Pick | Why this one |
|---|---|---|
| 1 | Large-cap IT services | Clean, well-typeset baseline. Should be ~100% |
| 2 | Large-cap manufacturing | Dense Schedule III tables, many line items |
| 3 | **A bank** | Banks report under the Banking Regulation Act, not Schedule III — different statement names and structure. Deliberate hard case |
| 4 | **An NBFC** | Finance costs dominate; different presentation again |
| 5 | Mid-cap with **restated** prior-year figures | Tests the `restated` flag |
| 6 | Report using **"₹ in lakhs"** | Unit normalisation |
| 7 | A **scanned / image-only** report | No text layer → stage 4 must fall back to OCR |
| 8 | Conglomerate with heavy segment reporting | Tests consolidated-vs-segment confusion |

Source PDFs from company investor-relations pages or BSE/NSE. These are public
documents, so use is fine — but **do not commit the PDFs**. Commit
`corpus/sources.csv` with company, year, URL and sha256, plus `scripts/fetch.py`
that downloads and verifies them. Smaller repo, and it shows supply-chain hygiene.

### Ground truth

`evals/ground_truth.csv`, ~50 rows:

```
doc_id,field,value_normalised,units_as_printed,page,basis,notes
infy_fy24,revenue_from_operations,1536700000000,INR_crore,214,consolidated,
hdfc_fy24,total_income,...,INR_crore,186,consolidated,"BR Act format, not Sch III"
```

Aim for ~6–7 fields × 8 documents. Prefer breadth of documents over breadth of
fields — document variety is where the interesting failures live.

### Metrics

| Metric | Definition | Why it's here |
|---|---|---|
| **Exact match** | normalised value identical to label | headline number |
| **Tolerance match** | within 0.5% (rounding, lakh/crore conversion) | honest about float noise |
| **Citation accuracy** | cited page actually contains the figure | the trust claim |
| **Hallucination rate** | value not present anywhere in document | must be 0 after stage 4 |
| **Coverage** | fields attempted ÷ fields requested | a confident refusal beats a wrong answer |
| **Unit-error rate** | right digits, wrong scale | the silent killer, tracked separately |

Report all six. Do **not** report a single accuracy number — the breakdown is the
part that shows judgement. A result of 82% exact match with zero hallucinations and
a documented unit-error class is far more impressive than a bare "94% accurate"
with no error analysis, and he will know that.

---

## 5. Implementation stages

Six implementation stages, A–F. Each one has a **hard exit gate**: a check that either
passes or doesn't. Do not start the next stage until the current gate passes — the
whole value of this project is that the numbers at the end are trustworthy, and that
collapses the moment an unverified stage gets built on top of.

Roughly 2–3 focused hours a day, 14 days total.

### Overview

| Stage | Name | Builds | Days | Gate |
|---|---|---|---|---|
| **A** | Foundations | pipeline 1 | 1–2 | Ingest runs on all 8 PDFs |
| **B** | Locate | pipeline 2 | 3–4 | Right statement pages on ≥7 of 8 |
| **C** | Read | pipeline 3 | 5–7 | Raw facts with page + bbox + snippet |
| **D** | Trust | pipeline 4, 5, 6 | 8–9 | Zero unverified figures emitted |
| **E** | Measure | eval harness | 10–12 | All six metrics populated with real numbers |
| **F** | Show | viewer + writeup | 13–14 | A stranger understands it in 90 seconds |

### Dependencies

```
A ──> B ──> C ──> D ──> E ──> F
│                        ^
│                        │
└──> E1 (hand-labelling) ┘      E1 needs only the PDFs from A.
                                 Start it early; it is the long pole.
```

Everything is strictly sequential **except the ground-truth labelling** (E1), which
needs nothing but the downloaded PDFs. It is three hours of unglamorous manual work
and the one task that cannot be compressed or automated, so start chipping at it
during stage B or C rather than letting it block stage E.

---

### Stage A — Foundations

**Goal:** a repo that runs, and eight real PDFs on disk, reproducibly.

- [ ] `uv init`, repo layout per §6, `Dockerfile`, `pytest` green on one trivial test
- [ ] `.gitignore` covering `*.pdf`, `.env`, raster cache; ship `.env.example`
- [ ] Pick the 8 filings per §4 and write `corpus/sources.csv` (company, year, URL, sha256)
- [ ] `scripts/fetch.py` — downloads and verifies checksums, refuses on mismatch
- [ ] `schema.py` — the full Pydantic model from §2, written once, up front
- [ ] Pipeline stage 1 (`ingest.py`): page count, per-page text layer, 200 DPI rasters, disk cache

**Why this is a boundary:** the schema is written before any extraction code, so every
later stage validates against the same contract instead of drifting.

**Exit gate:** `python -m tieout ingest <pdf>` succeeds on all 8 documents, printing
page counts and writing rasters. `scripts/fetch.py` reproduces the corpus from scratch
on a clean clone.

**Deliverable:** runnable skeleton, verified corpus, frozen schema — plus `notes/stage-a.md`.

**Cross-questions to answer in `notes/stage-a.md`:**
- Why these 8 filings specifically? (Right answer: chosen for diversity of *failure*, not ease — name which failure each one targets.)
- Why don't you commit the PDFs? What's the sha256 for?
- Why write the schema before writing any extraction code?
- What's already wrong with your schema that you'd change if starting over?
- Where does the API key live, and how do you know it isn't in the repo?

---

### Stage B — Locate

**Goal:** find the consolidated P&L and balance sheet pages without an LLM.

- [ ] Cue-phrase scoring over the text layer (`"Consolidated Statement of Profit and Loss"`,
      `"Revenue from operations"`, `"Total equity and liabilities"`)
- [ ] Handle the standalone-vs-consolidated trap — score on heading text; never assume
      consolidated comes second
- [ ] Bank-format aliases (Banking Regulation Act statement names differ entirely)
- [ ] `tests/test_locate.py` with hand-checked expected page numbers for all 8 docs

**Why this is a boundary:** if page location is wrong, every number downstream is wrong
in a way the eval will blame on extraction. Lock accuracy here first.

**Exit gate:** correct statement pages on **at least 7 of 8** documents, asserted in a
passing test. If the bank filing is the failure, that is acceptable and goes in
`FAILURES.md` — but write down that it was a known miss from stage B, not a stage C bug.

**Deliverable:** deterministic, free, tested page location — plus `notes/stage-b.md`.

**Cross-questions to answer in `notes/stage-b.md`:**
- Why not just let the model find the statement pages? (Have the token count, the
  latency and the accuracy argument ready — all three, not just "it's cheaper".)
- How do you know your expected page numbers are correct?
- Recall or precision — which matters more here, and what are yours? (Recall: a missed
  page loses every fact on it. A spurious extra page is cheap, stage D filters it.)
- What happens on a report where the consolidated statements come *before* the standalone ones?
- How does this break on a 500-page conglomerate filing with subsidiary statements?
- Your cue phrases are hand-written. Isn't that brittle?

---

### Stage C — Read

**Goal:** get figures off those pages, each with a citation.

- [ ] `providers/base.py` — the model-agnostic interface, then `providers/claude.py`
- [ ] Structured output against the stage-A schema; one page per call to start
- [ ] Prompt must return the **printed string** next to the parsed number — stage D
      cannot verify without it
- [ ] Record tokens and latency per call from day one (`cost.py`) — retrofitting this is annoying
- [ ] **Do not trust model-reported bboxes.** VLMs are unreliable at returning accurate
      pixel coordinates — they will hand back plausible-looking boxes that are simply
      wrong. Ask the model for the printed string and the row label; derive the bbox in
      stage D by locating that string in the text layer, where coordinates are exact.
      For the scanned document, take the bbox from the OCR engine's word boxes.

**Why this is a boundary:** this is the only stage where a model is in the loop. Keeping
it behind one interface and one schema is what makes the swappable-model claim in the
README true rather than aspirational.

**Exit gate:** raw facts emitted for all 8 documents, every one carrying page + bbox +
printed snippet. Accuracy is explicitly **not** measured yet — that is stage E's job.

**Deliverable:** extraction that produces citable facts, with cost already instrumented
— plus `notes/stage-c.md`.

**Cross-questions to answer in `notes/stage-c.md`:**
- Why a VLM and not Azure Document Intelligence / AWS Textract / a table-structure
  model? (Be honest if you didn't benchmark it — "I didn't, and that's the first thing
  I'd do next" is a far better answer than a bluff.)
- Where do your bounding boxes actually come from, and why not from the model?
- One page per call, or both statement pages in one call? What does each cost you?
  (The units header lives above the figures — splitting pages can lose it.)
- What DPI, and did you test whether lower works?
- What's your token cost per page, and per document?
- What does the model do when a line item simply isn't present?
- How would you swap in a different provider tomorrow?

---

### Stage D — Trust

**Goal:** the part that makes this project different from everyone else's. No number
leaves the pipeline unless it can be found in the source.

- [ ] Pipeline stage 4 (`verify.py`): search the cited page's text layer for the printed figure
- [ ] OCR fallback for the scanned document (no text layer to search)
- [ ] Three-outcome handling: verified / found-elsewhere-and-corrected / dropped-and-logged
- [ ] Fuzzy matching for separator variants: `15,367.00`, `15 367.00`, `(15,367.00)`
- [ ] Pipeline stage 5 (`normalise.py`): units detection from headers, scale normalisation,
      current-vs-prior-year column resolution, `restated` / `footnote_qualified` flags
- [ ] Pipeline stage 6 (`emit.py`): JSON + CSV + the run's cost record
- [ ] `tests/test_verify.py` and `tests/test_normalise.py`, including a deliberately
      fabricated figure that must be dropped

**Why this is a boundary:** after this gate, "zero hallucinations" becomes a structural
property of the code rather than a hope. Everything measured in stage E inherits that.

**Exit gate:** **zero** unverified figures in the emitted JSON across all 8 documents,
and the fabricated-figure test passes. Verify this by inspection, not just by test —
open the JSON and read it.

**Deliverable:** output where every fact is located in its source, or absent — plus
`notes/stage-d.md`.

**Cross-questions to answer in `notes/stage-d.md`:**
- The same figure often appears twice on a page (current year and prior year). How does
  verification know which one it matched?
- **What's your false-negative rate — how often do you drop a figure that was correct?**
  (This is the sharpest question in the whole project. Over-strict matching silently
  destroys good data and *improves* your accuracy score while reducing coverage. This
  is exactly why coverage is one of the six metrics.)
- Why drop an unverifiable figure instead of returning it with low confidence?
- What if the OCR misreads the source the same way the model did, so verification
  "succeeds" against a wrong string?
- How do you know the units header you found applies to the figure you extracted?
- Schedule III prints negatives in parentheses. Where do you normalise the sign, and why there?
- Show me the test that proves a fabricated number gets dropped.

---

### Stage E — Measure

**Goal:** real numbers, honestly produced. This stage is the actual product.

**E1 — Ground truth** *(start early; see dependencies)*
- [ ] Hand-label ~50 values by reading the PDFs. **No model involvement whatsoever.**
- [ ] Record ambiguity in the `notes` column — ambiguity is a finding, not a defect

**E2 — Harness**
- [ ] `evals/run.py` → `evals/report.md`: all six metrics from §4, per-document and overall
- [ ] `COST.md`: tokens in/out, ₹ per document, p50/p95 latency

**E3 — Failure analysis**
- [ ] `FAILURES.md`: every miss with document, field, expected, got, page, and a **category**
- [ ] Expected categories: merged table cells, footnote-qualified figures, bank-format
      statements, scanned-page OCR drift, unit header missed, prior-year column confusion

**Why this is a boundary:** this is what gets read. A, B, C and D exist to make E credible.

**Exit gate:** `evals/report.md`, `FAILURES.md` and `COST.md` all populated with real
numbers, and every single miss categorised — no "misc" bucket.

**Deliverable:** the three files that are the point of the repo — plus `notes/stage-e.md`.

**Cross-questions to answer in `notes/stage-e.md`:**
- **How did you build your ground truth?** (The first question anyone serious asks. The
  only acceptable answer is "by hand, reading the PDFs, about three hours." If a model
  touched the labels, the project is worthless and this question exposes it instantly.)
- Why 50 values and not 500? What's your confidence interval? (Work it out: at n=50 and
  ~82% accuracy, the 95% interval is roughly ±10 percentage points. Knowing that — and
  volunteering it — is worth more than a higher score.)
- Is 82% good? Compared to what? (There's no public baseline for Indian filings. A human
  analyst is near-perfect but takes ~20 minutes a document. That's the real comparison.)
- Which of the six metrics would you optimise in production, and which would you accept regressing?
- What's your single largest failure category, and what would actually fix it?
- What would it take to get to 99%? Is that even the right target?
- Did any ground-truth label turn out to be ambiguous? What did you do?

---

### Stage F — Show

**Goal:** make a stranger understand the whole thing in 90 seconds.

- [ ] Viewer: FastAPI route serving a page raster with the bbox drawn, one figure per view
- [ ] Screenshot 3 examples into `docs/` — **including one failure**
- [ ] README: the numbers in the first three lines, then the pipeline-stage-4 design
      decision, then the failure categories, then how to run it
- [ ] `WRITEUP.md`: ~400 words — what I built, what the eval says, the two things I
      could not solve, the open question on cost at production volumes
- [ ] 30-second screen capture of the viewer

**Why this is a boundary:** the viewer makes the citation claim visceral instead of
abstract. Including a failure screenshot is a deliberate credibility move.

**Exit gate:** hand the repo to someone who knows nothing about it. If they cannot say
what it does and how well it works inside 90 seconds, fix the README, not the code.

**Deliverable:** the thing that actually gets sent — plus `notes/stage-f.md` and the
consolidated `DEFENCE.md` (§6).

**Cross-questions to answer in `notes/stage-f.md`:**
- What breaks at 10,000 documents a day? Where's the first bottleneck?
- What does this cost per document at production volume, and what's the cheapest model
  that still clears your accuracy bar? (A live argument he makes publicly — have a view.)
- If you had two more weeks, what exactly would you do, in order?
- What's the hardest thing here you did *not* solve?
- How much of this did an AI write? (Answer honestly and specifically — the role wants
  people who work this way daily. "Claude Code wrote most of the plumbing; the eval
  design, the labels and the failure analysis are mine" is the strong answer.)
- Why did you build this? (Not "to get hired." The honest version: you wanted to find out
  how hard verifiable extraction actually is, and the answer turned out to be interesting.)

---

### If time runs short, cut in this order

1. **Stage F's viewer** — static screenshots of highlighted pages beat nothing
2. **The scanned document** (corpus #7) — drop to 7 filings and say so in the README
3. **Balance-sheet fields** — P&L only, 10 fields, still a perfectly valid eval

**Never cut:** stage D, stage E, or `FAILURES.md`. Those *are* the project. A narrow
thing with a real eval beats a broad thing with none, and shipping inside 14 days is
itself part of what is being demonstrated.

---

## 6. Stage notes — the discipline

At each stage's exit gate, before starting the next stage, write
`notes/stage-<letter>.md`. **The gate is not passed until the note exists.**

This is not journalling for its own sake. Three concrete payoffs:

1. **It is the only time the context is fresh.** Why you rejected an approach on day 4
   is irretrievable by day 12. Reconstructed reasoning reads as reconstructed.
2. **It writes `WRITEUP.md` and `FAILURES.md` for you.** By stage F those files are an
   edit of six existing notes, not a blank page at the end of a tiring fortnight.
3. **It is your cross-question rehearsal.** Every stage above lists the questions that
   stage invites. Answering them in writing, once, in full sentences, is the difference
   between having a view and improvising one under pressure.

### Template

```markdown
# Stage <letter> — <name>

**Gate passed:** <date> · **Clean / passed with caveat:** <which, and what>

## What I built
Two or three sentences. Plain language. No jargon — if you can't say it plainly
you don't understand it yet.

## Decisions

| Decision | Chose | Rejected | Why |
|---|---|---|---|

## What surprised me
What didn't go as expected. Same day, while it still stings.

## Numbers
Whatever this stage produced. "None yet" is a valid entry.

## Cross-questions

**Q:** <question from the plan, or one that occurred to me while building>
**A:** <the actual answer, written out as prose, the way I'd say it aloud>

## Still don't know
Open items. Promote anything real to §9 of plan.md.
```

### Rules

- **Write the answers as prose, not bullets.** The point is rehearsal — you need to have
  formed the sentence at least once. Bullets let you skip that and feel prepared anyway.
- **One page maximum.** Past that you're padding, and you won't reread it.
- **"I don't know" is a legitimate answer** — record it as such, then decide whether it's
  worth resolving. An unresolved known gap is fine. An unexamined one is not.
- **Never write an answer you haven't verified.** A confident wrong answer in a real
  conversation is far worse than "I'd have to check." If you're guessing, mark it
  `[unverified]` so you don't later mistake it for something you established.
- **Log the surprises the day they happen**, not at the gate. Append as you go.

### `DEFENCE.md` — stage F only

At stage F, pull the fifteen sharpest Q&As out of the six stage notes into a single
`DEFENCE.md`, ordered by how likely you are to actually be asked. That is your prep
document for any conversation about this project.

**Commit `notes/`, but keep `DEFENCE.md` out of the repo.** The stage notes are an
engineering decision log — they read as genuine rigour and are a real positive signal
to anyone browsing the repo. `DEFENCE.md` is interview prep, and visibly preparing
answers for the person you're about to send the repo to reads as gaming rather than
diligence. Add it to `.gitignore` and keep it local.

---

## 7. Repo layout

```
tieout/
├── README.md               # numbers first, architecture second
├── WRITEUP.md              # the one-pager for outreach
├── FAILURES.md             # categorised error analysis
├── COST.md                 # tokens, ₹/doc, latency
├── plan.md                 # this file
├── DEFENCE.md              # gitignored — top 15 cross-questions, local only
├── notes/                  # committed: the engineering decision log
│   ├── stage-a.md
│   ├── stage-b.md
│   ├── stage-c.md
│   ├── stage-d.md
│   ├── stage-e.md
│   └── stage-f.md
├── Dockerfile
├── pyproject.toml / uv.lock
├── corpus/
│   ├── sources.csv         # company, year, url, sha256  (no PDFs committed)
│   └── .gitignore          # *.pdf
├── scripts/
│   └── fetch.py            # download + verify corpus
├── src/tieout/
│   ├── __main__.py         # CLI: ingest | locate | read | run | eval
│   ├── schema.py           # Pydantic models, canonical field names
│   ├── ingest.py           # stage 1
│   ├── locate.py           # stage 2
│   ├── read.py             # stage 3
│   ├── verify.py           # stage 4  ← the important one
│   ├── normalise.py        # stage 5
│   ├── emit.py             # stage 6
│   ├── cost.py             # token + latency accounting
│   ├── providers/
│   │   ├── base.py         # model-agnostic interface
│   │   └── claude.py
│   └── viewer/
│       ├── app.py
│       └── static/index.html
├── evals/
│   ├── ground_truth.csv    # 50 hand-labelled values
│   ├── run.py
│   └── report.md           # generated
├── tests/
│   ├── test_locate.py
│   ├── test_verify.py
│   └── test_normalise.py
└── docs/
    └── *.png               # viewer screenshots
```

---

## 8. Rules for building this

1. **Use Claude Code / Cursor freely.** The target role explicitly wants people who
   work that way daily. But the eval labels, the failure categories and the writeup
   must be genuinely mine — those are the only parts anyone is actually evaluating,
   and generated prose about them is detectable and fatal.
2. **Commit daily, with honest messages.** The commit history is evidence of how I
   work, and it will be read.
3. **No stage is finished until its note is written.** Not "mostly working and I'll
   write it up later" — later never arrives, and the reasoning is gone by then. The
   note is part of the gate (§6).
4. **Never improve a number by weakening the test.** If exact-match is low, the
   finding is "exact-match is low because of X," not a looser tolerance.
5. **Write down every surprise the moment it happens.** `FAILURES.md` is much harder
   to reconstruct on day 12 than to accumulate from day 3.
6. **No secrets in the repo.** API key from env only; `.env` in `.gitignore`; ship a
   `.env.example`.
7. **Stop on day 14.** A finished narrow thing with an eval beats an unfinished broad
   thing. Shipping on time is itself part of what is being demonstrated.

---

## 9. Open questions to resolve while building

Keep these; the honest unresolved ones are what make a conversation about the project
interesting rather than a presentation.

- Is per-page VLM calling the right granularity, or should the P&L and balance sheet
  pages go in one call so the model sees the units header alongside the figures?
- Bank filings may need a separate field mapping entirely. Is that a second schema,
  or a `format` discriminator on the existing one?
- What is the actual cost per document at 200 DPI, and does 150 DPI lose accuracy?
  (Cheap experiment, genuinely interesting answer.)
- Does the text-layer verification in stage 4 need fuzzy matching for figures printed
  with unusual separators (`15,367.00` vs `15 367.00` vs `(15,367.00)` for negatives)?
- Sign conventions: Schedule III prints some items in parentheses. Where should the
  normalisation to a signed number happen — stage 3 or stage 5?

---

## 10. Promoted from stage notes

Items raised at a stage gate that outlived the stage. Added as they come up; see
`notes/stage-<letter>.md` for the context each one came from.

- **[stage A] `value_normalised` is a `float`.** Absolute rupees for a large-cap in
  crore is a sixteen-digit integer, past the range where float arithmetic is exact. The
  0.5% tolerance metric would hide this rather than expose it, which is the wrong way
  round. Decide in stage D, when normalisation is actually written, whether to move to
  `Decimal` or to an integer count of paise.
- **[stage A] There is no scanned filing in the corpus, because there is not one to
  find.** 23 filings checked, all with a text layer on 95–100% of pages. Stage 4's OCR
  fallback will instead be exercised against a derived image-only copy of a page with
  existing ground truth, labelled as derived and excluded from the headline numbers.
- **[stage A] `basis` is modelled as a document-level field, but it is a property of the
  extraction run** — one annual report contains both standalone and consolidated
  statements. The current name will mislead someone. Rename or move it before stage E
  freezes the output format.
- **[stage A] PDF page numbers and printed page numbers differ**, by 21 pages in the
  HDFC Bank filing. Citations use PDF pages; `evals/ground_truth.csv` must use the same,
  or citation accuracy will read as broken when it is correct.
- **[stage A] ~~No secret-scanning hook in the repo.~~** *Closed in stage A:*
  `tests/test_no_secrets.py` scans the files `git ls-files` would commit and fails on
  credential patterns; verified by planting a fake key. Still pattern matching, so it
  would miss a novel key format.
- **[stage B] A subsidiary's own consolidated statements inside the parent's filing
  would carry a legitimate heading and real figures, and nothing in stage 2's scoring
  prefers the parent.** No document in the corpus does this, so the failure is predicted
  rather than observed. Find such a filing before writing a heuristic for it.
- **[stage B] The rupee sign does not survive text extraction in 7 of 8 filings** — it
  comes out as `C`, `I`, `v`, `` ` `` or `H` depending on the font. Stage 5 must detect
  units from the scale word (`crore`, `lakh`, `million`), never from the symbol.
- **[stage C] Digit grouping is not consistent within a single document — nor within a
  single column.** Infosys page 273 prints `153,670` (western grouping) three rows above
  `1,58,381` (Indian lakh grouping) in the same column of the same table. Stage 5 must
  parse both conventions per figure; detecting one convention per document would be
  wrong on the control document.
- **[stage C] A note-reference column sits between the row label and the figures in
  several filings.** L&T prints `Cash and cash equivalents  14  11958.50  16926.69`.
  Any rule that walks rightwards from the label hits the note number first, and joining
  it to the figure yields a value a hundred times too large that still anchors, because
  those characters are genuinely consecutive on the page. `anchor.py` now refuses to
  join words separated by more than half a line height; the same trap applies to
  anything in stage 5 that re-parses a row.
- **[stage C] Rasters are rendered at 200 DPI, above the API's 1,568 px long-edge
  resize**, so every page image is scaled down before the model sees it and the extra
  pixels buy nothing. ~135 DPI would hit the limit exactly. Test it in stage E, scored
  against ground truth, rather than assuming either way.
- **[stage D] A scale word can hide inside an ordinary word.** `Place: Bengaluru`
  matches `lac`, so Narayana Hrudayalaya's balance sheet appeared to declare both
  million and lakh. Units patterns are anchored on word boundaries, and
  `units_on_page` reports a page that declares two scales instead of silently taking
  the first — which is the only reason the bug was visible at all.
- **[stage D] A column heading written `2023-24` names the year it *ends* in.** CESC and
  L&T head their columns that way, so `2023-24` is the FY2024 column. Reading it as 2023
  swaps every figure in the document for its comparative and produces a self-consistent,
  entirely wrong answer. Anything in stage E or F that re-reads a heading must use
  `verify.year_of`.
- **[stage D] Four-digit figures appear inside the header band.** L&T's balance sheet
  prints `1952.33` and `1965.44` above the first data row; a loose four-digit search
  reads them as column years. Year tokens must match a whole token, and the two columns
  of a comparative statement must be consecutive years.
- **[stage D] `value_normalised` as a float is already inexact.** 5 of the 66 facts in
  the stage-D run do not round-trip against `Decimal` — `36,379.52` crore becomes
  `363795199999.99994`. The error is ~1e-16 relative, far inside stage E's 0.5%
  tolerance, so the schema was left alone; it matters the first time someone sums a
  column or compares two runs for equality.
- **[stage D] A sign-dropping transcription can still verify, once in 118.** `1,234` is
  refused against a printed `(1,234)` on 117 of the corpus's 118 parenthesised figures —
  on the one exception the bare number also appears elsewhere on the page, so the match
  lands on a different cell. The defence is not in the matcher: it is that the citation
  names a row and a box a reader can check.
- **[stage E] A right figure cited to the wrong page is invisible in an accuracy
  metric.** The value matches the label, so it scores as a hit and appears in no
  failure list — while being precisely the failure this project claims not to have,
  because a reader who turns to the cited page does not find what they were promised.
  Citation failures are now their own section of `FAILURES.md` and are deliberately
  *not* folded into the miss count: the number is right, and a headline that means two
  different kinds of wrong at once means neither.
- **[stage E] A free provider makes a cost report lie by arithmetic.** The stub spends
  nothing, so the ledger is real and the total is zero, and the first draft of
  `COST.md` printed `Rs 0.00 per document` as a measured result. `render_cost` now
  checks which models the ledger actually names and refuses to divide. The general
  rule: a denominator of real work and a numerator of zero is not a measurement, and
  the report has to know the difference.
- **[stage E] The labelling sheet cannot carry a page number.** The obvious kindness —
  pre-fill `page` from stage 2 so the labeller only types figures — scores the locator
  against itself and makes citation accuracy a tautology that still prints a number.
  `evals/make_template.py` therefore fills `doc_id` and `field` and nothing else; both
  are a cartesian product, neither is a judgement.
- **[stage F] Both stage-4 checks pass a figure read from the wrong *row*.** HDFC Bank
  prints "Consolidated Net Profit for the year before minorities' interest" directly
  above "…attributable to the group". The first was read as `profit_for_the_year`; it
  anchors, because it is printed there, and its column resolves to current year,
  because it is in that column. The box is drawn exactly where the output claims and
  the figure is still the wrong one. Nothing upstream of a hand-made label can tell
  these apart, which is the sharpest argument for stage E existing at all — and it was
  found by *looking at* a rendered citation rather than by reading JSON, which is the
  argument for stage F existing.
- **[stage C] `parsed_output` is a property that returns `None`, not a field.** The
  Claude provider did `reading = response.parsed_output` and then `reading.facts`, which
  raises `AttributeError` *outside* the provider's try block whenever the response
  carries no parsed text block — a `max_tokens` stop, a refusal, a thinking-only reply.
  One bad page would have taken down a whole corpus run, on the first billed request,
  with 16k max tokens and adaptive thinking making a truncation entirely plausible. Now
  it returns an errored `ReadResult` that keeps the token counts, because those tokens
  were spent whatever came back and a run that under-reports its bill is the same class
  of error as one that invents a figure.
- **[stage C] The SDK's accepted parameters are checkable without calling it.**
  `inspect.signature(Messages.parse)` and `OutputConfigParam.__annotations__` say
  whether `output_config`, `output_format` and `effort="medium"` are real, against the
  installed `anthropic`. That check is now a test, so a parameter rename is found on a
  `pytest` run rather than on a billed request — which matters here because the first
  real call will also be the first time that code path has ever executed.
- **[stage C] The only stage that costs money was the only one with no memory.** Rasters
  were cached by sha256 from stage A; model readings were not, so a corpus run that died
  on document six re-billed documents one to five, and testing a change to stage 4, 5 or
  6 meant paying to re-ask a question whose answer could not have changed. The cache
  keys on the document digest, the pages, the fields and the provider's own fingerprint
  — for Claude that includes the effort level and a hash of the system prompt, because
  editing the prompt is the easiest way to change every answer in a run without changing
  anything else the cache would notice. Failed calls are never cached: overload and
  truncation are properties of the moment, not of the question.
- **[stage C] A cached run must not look cheaper than the work cost.** The second trap of
  the same shape as the stub's `Rs 0.00`: real work, paid for earlier, and dividing this
  run's zero by eight documents reports a cache hit as an efficiency gain. The ledger
  counts `billed` and `cached` separately, `usd_per_page` divides by billed pages only,
  and `COST.md` refuses the per-document figure outright when every call was a hit.
- **[stage C] A weak model finds contract bugs a strong one hides.** Running
  `llama3.1:8b` locally through the same prompt and the same schema surfaced three
  defects in *shared* code within an hour, none of them in the new provider. (1) Every
  field of `PageReading` has a default, so pydantic emits a schema with no `required`
  at all, and under grammar-constrained decoding `{}` is a legal answer — the model
  returned exactly that, in 16 output tokens, every time. (2) The same field arrived
  twice, once per year column, and `keep_requested` took whichever came first, so the
  answer depended on the order the model happened to emit them in. (3) It returned the
  note reference `2.18` as revenue from operations. A frontier model exploits none of
  these, which is precisely why none of them had been found.
- **[stage C] Verification proves a figure is printed, not that it is the right
  figure.** `2.18` is on the page, in the right row, anchors exactly, and resolved to
  the current-year column because 2024's heading was the nearest one — a **verifiable
  wrong answer at high confidence**, the same shape as HDFC's adjacent-row failure.
  Stage 4 now rejects a box further from every year heading than the headings are from
  each other: on Infosys p273 the note sits 84pt out while the columns are 59.5pt
  apart. The page's own spacing is the scale, so there is no constant to go stale.
  Confidence for that case is `low`, and whether it should be a drop is for stage E to
  measure rather than for me to guess.
