# tieout

Extracts KPI tables from Indian annual reports and ties every figure back to a page and
a line. A number does not reach the output unless it can be located in the source.

> **Status: stage A of F complete.** Foundations, corpus and schema are done. There are
> no accuracy numbers yet, because nothing has been extracted yet. When there are, they
> go here, in the first three lines, including the ones that look bad.

| Metric | Value |
|---|---|
| Exact match | not measured yet (stage E) |
| Tolerance match (0.5%) | not measured yet (stage E) |
| Citation accuracy | not measured yet (stage E) |
| Hallucination rate | not measured yet (stage E) |
| Coverage | not measured yet (stage E) |
| Unit-error rate | not measured yet (stage E) |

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
 ├─3─ read        VLM on those page images → figures + the string as printed
 ├─4─ verify      does each figure literally appear on the cited page? → flag, correct, or drop
 ├─5─ normalise   units, current-vs-prior-year column, sign conventions
 └─6─ emit        JSON + CSV + cost and latency record
```

Stage 2 is deliberately not a model. A 300-page annual report is roughly 150k tokens of
noise, and sending all of it is slow, expensive, and *less* accurate — the real
statements get confused with the ten-year summary and the standalone section. Scoring
pages on cue phrases is free, deterministic, and unit-testable.

Stage 4 is the one that matters. A VLM will confidently return `15,367.00` for a cell
that reads `15,867.00`. Stage 4 searches the cited page's text layer for the printed
figure and either confirms it, corrects the citation, or drops the figure and logs it.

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
uv run python -m tieout schema             # the JSON Schema of the output contract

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

When they exist, `evals/report.md`, `FAILURES.md` and `COST.md` are the point of the
repo. The extractor is just what produces them.
