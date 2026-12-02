# Stage A — Foundations

**Gate passed:** 2026-12-02 · **Passed with caveat:** no scanned document exists in the corpus. See "What surprised me".

## What I built

A repo that runs, eight real annual reports on disk that anyone can reproduce from a
CSV of URLs and checksums, and the data contract written down before any extraction
code exists. Pipeline stage 1 opens a PDF, takes its sha256, reads the text layer with
word-level coordinates, and renders pages to PNG at 200 DPI, caching everything under a
directory named after the document's hash.

The only part that does real work is the text layer. Rasters are for the model to look
at in stage 3; the word coordinates are what stage 4 will use to verify a figure and
derive its bounding box. Both come out of the same `ingest()` call so they can never
describe different bytes.

## Decisions

| Decision | Chose | Rejected | Why |
|---|---|---|---|
| Corpus storage | URL + sha256 in `corpus/sources.csv`, PDFs gitignored | Committing 92 MB of PDFs | They are public documents; the repo should carry the recipe, not the groceries. Checksums make the recipe verifiable. |
| Checksum mismatch | Hard failure, exit 1 | Warn and continue | If a company silently replaces a PDF at the same URL, the eval numbers no longer describe the file on disk. Continuing is worse than stopping. |
| HTTP method in `fetch.py` | GET only | HEAD then GET | `nsearchives.nseindia.com` answers HEAD with 503 and GET with 200. Discovered by probing, not by reading docs. |
| Rasterisation scope | Opt-in per page (`--page`) | Rasterise every page on ingest | The corpus is 3,523 pages and stage 3 needs about 21 of them. Rendering the rest is roughly a gigabyte of PNGs nobody opens. |
| Cache key | sha256 of the PDF | File path or filename | A renamed or re-downloaded file reuses its cache; an edited one cannot collide with the old one. |
| Model boundary in schema | Separate `RawFact` from `Fact` | One model with optional fields | The model is only allowed to return what it actually saw: the printed string, the row label, the page. Normalised values, bboxes and verification status are computed, not asserted. Making that a type rather than a convention is the whole point. |
| Bbox units | Fractional, origin top-left | Absolute PDF points or pixels | A fractional box stays correct whatever DPI the page is rendered at, so the viewer and the verifier cannot disagree. |

## What surprised me

**There is no scanned annual report to be found.** Corpus slot 7 in the plan was a
scanned, image-only filing, to force stage 4's OCR fallback. I checked 23 filings — 14
main-board and 9 SME, the latter being the likeliest candidates — and every single one
has a text layer on 95–100% of its pages. Indian filings have been born-digital for
long enough that an image-only one is genuinely rare now. I did not want to fake one
into the corpus, so the corpus is eight real documents with no scanned case, and the
OCR path will be exercised in stage D against a derived image-only copy of a page I
already have ground truth for, clearly labelled as derived and excluded from the
headline accuracy numbers. The honest version of this is "I could not find one", not
"I decided it wasn't important".

**Balkrishna Industries nearly poisoned the corpus.** I picked it as the manufacturing
document on the strength of a search snippet. Checking it properly, it contains no
consolidated financial statements at all — only standalone ones. Every "consolidated"
extraction against it would have been wrong, and the eval would have blamed stage 3 for
a corpus mistake made on day one. It was replaced with Tata Steel. The check that
caught it — does this document contain a heading beginning "Consolidated" — took about
four lines and I should have run it before downloading anything.

**The rupee sign does not survive text extraction in the HDFC Bank filing.** `₹ in
crore` comes out of the text layer as `C in crore`. Stage 5's unit detection cannot rely
on the currency symbol being there.

**HDFC Bank's statement heading misses in three independent ways at once.** On the
consolidated P&L page it is letter-spaced into `C O N S O L I D AT E D P R O F I T A N D
L O S S A C C O U N T`, so a literal regex fails; it is called a *Profit and Loss
Account* in Banking Regulation Act language rather than a *Statement of Profit and
Loss*; and it extracts at character offset 2,625 of 2,760, below the directors'
signature block, so position-in-page heuristics fail too. I had written down "banks are
the hard case" as an assumption. It is now a measured fact with a reason attached, which
is a much better thing to own going into stage B.

## Numbers

- 8 documents, 3,523 pages, 92.4 MB, all checksummed and reproducible from a clean clone.
- Text layer present on 99.4% of pages (3,503 of 3,523). Lowest is Veto at 98.8%.
- 23 filings downloaded and characterised to choose those 8.
- Unit scales in the corpus: crore (4 documents), lakh (1), million (1), mixed crore/million (1), BR Act crore (1).
- 50 tests, green, running in 0.8 s with no PDFs and no network.
- Statement pages located by heading for all 8 documents: 21 pages total, rasterised at 200 DPI for 7.0 MB.
- Accuracy measured so far: none. That is stage E's job and nothing here should be read as a quality claim.

## Cross-questions

**Q: Why these eight filings specifically?**
**A:** Each one is there to break something different, and I can name what. Infosys is
the control — cleanly typeset, Schedule III, reported in crore; if Infosys misses, the
bug is mine and not the document's. HDFC Bank reports under the Banking Regulation Act,
so the statements have different names, a different structure, and as it turns out a
heading that defeats three different ways of looking for it. Shriram Finance is an NBFC,
where finance costs dominate the P&L rather than sitting as one line near the bottom,
and it is also the heaviest user of the word "restated" in the corpus. Tata Steel is
dense Schedule III manufacturing with a balance sheet split across two pages and crore
and million used in the same document. CESC consolidates several subsidiaries and prints
its standalone and consolidated statements a few pages apart, which is the basis
confusion trap. Veto reports in lakhs, where reading it as crore makes every figure
wrong by a factor of a hundred and still plausible. Narayana Hrudayalaya reports in
millions, a third scale that code tuned for the first two will not expect. L&T is 668
pages of conglomerate with heavy segment reporting, where the risk is reading a segment
total as a group total. What is deliberately absent is a scanned filing, because I
looked for one and there is not one to find.

**Q: Why don't you commit the PDFs? What's the sha256 for?**
**A:** Two different reasons that are easy to conflate. Not committing them is about
size and hygiene: they are 92 MB of public documents that belong to the companies that
published them, and a repo that carries the URLs plus a fetch script is smaller and
shows where its inputs came from. The checksums are about something else entirely —
they pin the eval to exact bytes. Companies do quietly replace a PDF at the same URL,
and if that happened, every number in `evals/report.md` would silently stop describing
the file on disk. So a mismatch is a hard failure that exits non-zero, not a warning. I
tested that by corrupting a digest and confirming it refuses rather than carrying on.

**Q: Why write the schema before writing any extraction code?**
**A:** Because otherwise the schema becomes a description of whatever the extractor
happened to produce, and at that point it is documentation rather than a contract. There
is a specific thing I wanted to make structurally impossible: a number reaching the
output without a citation. Writing `Fact` first, with a required `Citation` and a
validator that refuses `verified=False` combined with `confidence=high`, means there is
no code path that produces a bare number — not because I remembered to check, but
because the model will not construct. The second reason is that splitting `RawFact` from
`Fact` forced me to decide, before writing a prompt, exactly what the model is allowed
to assert. It turned out to be less than I'd assumed: the printed string, the row label,
the page, and nothing computed.

**Q: What's already wrong with your schema that you'd change if starting over?**
**A:** Three things I can name now. First, `value_normalised` is a float, and for
rupee-absolute figures in crore that pushes past the range where float arithmetic is
exact — Tata Steel's total income in absolute rupees is a sixteen-digit integer, and
0.5% tolerance matching will hide the problem rather than expose it. It should be a
`Decimal` or an integer count of paise. I left it because changing it touches the
normalisation logic I have not written yet, and I would rather make that change once,
deliberately, in stage D than guess now. Second, `basis` is a document-level field, but
a single annual report contains both standalone and consolidated statements, so it is
really a property of the extraction run, not of the document. That naming will mislead
someone. Third, `Field13.BASIC_EARNINGS_PER_SHARE` lives in the same list as twelve
absolute-rupee figures but is rupees per share, so it is the one field where
`value_normalised` means something different. It is handled by a comment rather than by
the type, which is exactly the kind of thing that produces a silent error later.

**Q: Where does the API key live, and how do you know it isn't in the repo?**
**A:** It comes from the `ANTHROPIC_API_KEY` environment variable and nowhere else.
`.env` is in `.gitignore`, `.env.example` is committed with a placeholder, and the
Dockerfile takes the key at run time via `-e` rather than baking it into a layer. How do
I know — as opposed to believe — is the better half of the question. My first answer was
that I had checked by hand, which is not enforcement, so I wrote `tests/test_no_secrets.py`
instead: it walks the files `git ls-files` would actually commit, honouring `.gitignore`,
and fails on anything matching a credential pattern. I confirmed it bites by planting a
fake `sk-ant-` key and watching the suite go red. It is still only pattern matching and
would miss a novel key format, but "the test suite refuses" is a different kind of claim
from "I was careful".

## Still don't know

- Whether 200 DPI is the right number. It is the plan's default and I have not tested
  150 against it. Cheap experiment, deferred to stage C where there is an accuracy
  number to compare against. `[unverified]`
- Whether the `pages` column in `sources.csv` is correct. Those page numbers came from
  matching statement headings, not from reading the documents, so they are candidates
  for stage B's expectations rather than ground truth. I spot-checked HDFC Bank's by
  rendering page 438 and looking at it; the other seven are unconfirmed. `[unverified]`
- Note for stage E labelling: PDF page numbers and printed page numbers differ. HDFC
  Bank's consolidated P&L is PDF page 438 and printed page 417, a 21-page offset. The
  citation contract says PDF page, and ground-truth labels must use the same, or
  citation accuracy will read as broken when it is fine.
- Whether `float` for `value_normalised` will actually bite before stage E. Promoted to
  plan.md section 9.
- **The Dockerfile has never been built.** Docker Desktop's daemon is not running on
  this machine, and the `docker` CLI exits 0 even when it cannot reach the daemon, which
  briefly convinced me the build had succeeded. It had not. So the Dockerfile is written
  but unexercised: the base image, the `uv sync --frozen` against the committed lockfile,
  and the tesseract install are all plausible and all unproven. `[unverified]` — build it
  before claiming "single `docker run` repro" anywhere a reader will see it.
