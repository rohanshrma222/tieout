# tieout

Extracts KPI tables from Indian annual reports and ties every figure back to a page and
a line. A number does not reach the output unless it can be located in the source.

> **Status: stages A–B of F complete; C, D and E's harness built; C's and E's gates blocked.**
> Stage 2 locates the consolidated statement pages in all 8 documents exactly — 22 of
> 22 pages, no misses, no spurious pages, without a model. Stages 3 to 6 now run end to
> end over the whole corpus, and the emitted JSON contains **zero unverified figures and
> zero figures without a bounding box**. But **no model call has been made** — this
> environment has no API credential — so the figures that went through verification
> were produced by an offline stub, the cost numbers below are estimates, and stage C's
> exit gate is still unmet. See `notes/stage-c.md` and `notes/stage-d.md`.
>
> There are no *accuracy* numbers yet, because no figure has been extracted by a model
> yet. When there are, they go here, in the first three lines, including the ones that
> look bad.
>
> The scoring harness is built and tested — six metrics with confidence intervals, every
> miss categorised, no "misc" bucket — and it is blocked on the other half of stage E:
> `evals/ground_truth.csv` has to be typed by hand from the PDFs. Nothing in this repo
> can fill it. `evals/make_template.py` emits an empty grid and that is all it can emit:
> pre-filling even the page number would score the locator against itself and quietly
> void the citation metric. `evals/label_pages.py` renders the statement pages at 300
> DPI so the labelling is reading rather than scrolling, and prints no figures, units or
> column headings for the same reason. Run `uv run python evals/run.py` and it reports
> which gate it fails and why.

| Metric | Value |
|---|---|
| Exact match | not measured yet (stage E) |
| Tolerance match (0.5%) | not measured yet (stage E) |
| Citation accuracy | not measured yet (stage E) |
| Hallucination rate | not measured yet (stage E) |
| Coverage | not measured yet (stage E) |
| Unit-error rate | not measured yet (stage E) |
| *Statement-page recall (stage 2)* | *22/22 = 100%* |
| *Statement-page precision (stage 2)* | *22/22 = 100%* |
| *Cost per document (stage 3)* | *~$0.10 — estimated, never billed* |
| *Unverified figures in the output (stage 4)* | *0 of 66, all 8 documents* |
| *Printed figures the matcher finds (stage 4)* | *1,455 of 1,455 on the located pages* |

## What it does

Thirteen line items from the **consolidated** financial statements of an Indian annual
report — ten from the P&L, three from the balance sheet — each emitted with the page it
came from, the line as printed, and a bounding box on that page. Plus the three
document-level facts that are themselves a major source of silent error: fiscal year,
consolidated-vs-standalone, and the units header.

Units are the sleeper problem. A report that says `₹ in crore` in a header forty rows
above a figure will produce an answer wrong by ten million if that header is missed, and
the output will still look entirely plausible. Normalising to absolute rupees is part of
the contract, and getting it wrong counts as a failure even when the digits are right.

## Pipeline

```
PDF
 ├─1─ ingest      page count, text layer with word coordinates, sha256, 200 DPI rasters
 ├─2─ locate      find the consolidated P&L and balance sheet pages — lexically, not with an LLM
 ├─3─ read        VLM on those page images → figures + the string as printed + a bbox
 ├─4─ verify      does each figure literally appear on the cited page? → flag, correct, or drop
 ├─5─ normalise   units, current-vs-prior-year column, sign conventions
 └─6─ emit        JSON + CSV + cost and latency record
```

Stage 2 is deliberately not a model. The eight documents are 3,523 pages; stage 2 finds
the 22 that matter — 0.6% — in about 40 ms each, with no tokens and no network. Cost is
the least interesting reason. The real one is that the failure mode here is not "cannot
find a page" but "confidently finds the wrong page": the standalone statement, or a note
that re-presents the P&L. Infosys note 2.27, *"Function-wise classification of
Consolidated Statement of Profit and Loss"*, repeats the heading, the line items and the
identical revenue figure — and a model is *more* likely to fall for it, not less. A
lexical scorer is also deterministic, so a change in accuracy later can be attributed to
the stage that caused it.

Run `python -m tieout locate --explain <pdf>` to see why every page scored what it did.

Stage 3 never asks the model where a figure is. A VLM returns bounding boxes as fluently
as it returns text, and unlike the text they cannot be checked against anything — a
wrong box looks exactly like a right one until someone opens the page. So the model is
asked only for the characters it read, and `anchor.py` finds that string among the
page's own word coordinates. Deriving the box this way yields something better than
coordinates: a string that cannot be found is a figure that is not on the page.

Run `python -m tieout read --dry-run corpus/pdf/*.pdf` to plan the whole corpus run —
ingest, locate, rasterise — and print what it would cost without sending anything.

Stage 4 is the one that matters. A VLM will confidently return `15,367.00` for a cell
that reads `15,867.00`. Stage 4 searches the cited page's text layer for the printed
figure and either confirms it, corrects the citation to another page of the same
statement, or drops the figure and records why. Nothing reaches the output unverified:
the schema permits a low-confidence unverified fact and the pipeline never emits one.

Stage 4 also decides which year's column a figure sits in, by geometry rather than by
asking — the box has an x position, the page's year headings have x positions, and the
nearest one wins. The same figure appears twice on every statement page, so "is this
string on the page" is not enough by itself. All 22 located pages name their own
columns, written six different ways across the eight filings.

Stage 5 resolves units from the page's own header text rather than from the model's
report of it, because a missed scale is a 100× or 10,000,000× error that no later check
catches — every cross-foot still balances. A figure whose units cannot be established
anywhere in its statement is dropped rather than guessed at.

Run `python -m tieout extract corpus/pdf/*.pdf --provider stub --out work/stage-d` to
run stages 3 to 6 over the corpus with no key and no network.

## Corpus

Eight real filings, chosen for diversity of *failure* rather than ease. The PDFs are
public documents but are not committed — `corpus/sources.csv` carries the URL and sha256
for each, and `scripts/fetch.py` reproduces the corpus and refuses on a checksum
mismatch.

| Document | What it is here to break |
|---|---|
| Infosys FY24 | Control. Clean Schedule III in crore — if this misses, the bug is ours |
| HDFC Bank FY24 | Banking Regulation Act format; its heading defeats cue scoring three different ways |
| Shriram Finance FY24 | NBFC where finance costs dominate; heaviest user of "restated" |
| Tata Steel FY25 | Dense Schedule III; balance sheet across two pages; crore and million in one document |
| CESC FY24 | Subsidiaries, with standalone and consolidated statements a few pages apart |
| Veto Switchgears FY24 | Reports in **lakhs** — read as crore, every figure is wrong by 100× |
| Narayana Hrudayalaya FY24 | Reports in **millions** — a third scale |
| L&T FY24 | 668 pages, heavy segment reporting; segment totals look like group totals |

There is deliberately **no scanned document**, because there is not one to find: all 23
filings checked while building this corpus have a text layer on 95–100% of pages. See
`notes/stage-a.md`.

## Run it

```bash
uv sync --all-extras
cp .env.example .env            # then put your ANTHROPIC_API_KEY in it

uv run python scripts/fetch.py             # download + verify the 8 PDFs (~92 MB)
uv run python scripts/fetch.py --verify-only

uv run python -m tieout ingest corpus/pdf/infy_fy24.pdf --page 273
uv run python -m tieout locate corpus/pdf/infy_fy24.pdf --explain
uv run python -m tieout schema             # the JSON Schema of the output contract

uv run python -m tieout read corpus/pdf/*.pdf --dry-run        # costs nothing
uv run python -m tieout read corpus/pdf/*.pdf --provider stub  # no key, no network
uv run python -m tieout read corpus/pdf/*.pdf --out work/stage-c   # needs a key

# stages 3-6: read, verify, normalise, emit
uv run python -m tieout extract corpus/pdf/*.pdf --provider stub --out work/stage-d
uv run python -m tieout extract corpus/pdf/*.pdf --out work/run    # needs a key

# stage E: label by hand, then score
uv run python evals/make_template.py        # an empty labelling grid, 104 rows
uv run python evals/make_template.py --doc infy_fy24 --doc veto_fy24 \
    --statement profit_and_loss             # or cut it to the 20 that matter
uv run python evals/label_pages.py --doc infy_fy24 --doc veto_fy24
                                            # the statement pages at 300 DPI, to read
uv run python evals/run.py --run work/stage-d   # -> evals/report.md, FAILURES.md, COST.md

uv run pytest
```

Or in Docker, with no key baked into the image (**note: this image has not been built
yet — see `notes/stage-a.md`**):

```bash
docker build -t tieout .
docker run --rm -e ANTHROPIC_API_KEY -v "$PWD/work:/work" tieout ingest --help
```

## Reading this repo

`notes/` is the engineering decision log — one note per stage, written at the stage's
exit gate while the reasoning was still fresh, including the things that went wrong.
It is the most honest description of how this was built. `src/tieout/schema.py` is the
data contract, written before any extraction code existed so that later stages validate
against it rather than drift.

`evals/report.md`, `FAILURES.md` and `COST.md` are the point of the repo — the extractor
is just what produces them. They exist now and say "not measured yet", which is
deliberate: a zero-filled report reads as a pipeline that failed, and what is true is
that the measurement has not been taken. `COST.md` says the same thing about money, for
the same reason — the run it has seen used the offline stub, and the stub is free, so
reporting `Rs 0.00 per document` would be the most misleading number here.
