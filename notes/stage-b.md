# Stage B — Locate

**Gate passed:** 2026-12-02 · **Clean.** 8 of 8 against a gate set at 7 of 8.

## What I built

Something that reads a 300-page annual report and says "the consolidated profit and
loss account is on page 438" without calling a model. It scores every page on cue
phrases — statement headings, line-item names, and how densely the page is packed with
figures — and takes the best, plus its neighbour if the statement runs across two pages.

It gets all eight documents exactly right: 22 statement pages found, 22 expected, no
misses and no spurious pages. Stage 3 will send 22 page images to a model instead of
3,523.

## Decisions

| Decision | Chose | Rejected | Why |
|---|---|---|---|
| Finding the pages | Lexical scoring | Ask a model | Free, deterministic across runs, ~40 ms a document, and testable against fixed page numbers. A model here would make the eval irreproducible at the very first stage. |
| Matching headings | Against a de-spaced copy of the page | Literal regex | HDFC Bank's heading extracts as `C O N S O L I D AT E D ...`. Stripping every non-alphanumeric character makes spacing irrelevant. |
| Using page position | Never | "The heading is near the top" | That same heading extracts *below the directors' signatures*, at character 2,625 of 2,760. |
| Consolidated vs standalone | Score the heading, penalise `standalone` | "Consolidated comes second" | Shriram Finance prints the standalone P&L on page 189 and the consolidated on page 343, but ordering is a convention, not a rule, and nothing enforces it. |
| Bank filings | A separate cue set (Form A/B) | One cue set for everything | A bank P&L contains none of `Revenue from operations`, `Total income`, `Total expenses`. Its cues are `Interest earned`, `Interest expended`, `Provisions and contingencies`. |
| Keeping notes out | Figure-density penalty | Heading match alone | An auditor's report quotes the heading several times and has no figures. Density separates a statement from prose about one. |
| Multi-page statements | Include a neighbour that clears the same threshold | Always return two pages | Real continuations score 5–16; a page that merely sits next to a statement scores 2–3. One threshold separates them, and it lifted precision from 81% to 100%. |

## What surprised me

**The hardest page to find was not in the bank filing.** I expected HDFC Bank to be the
acceptable miss the gate allows for. It was not — once the de-spaced matching and the
Form A/B cues existed, it scored +16, the cleanest margin in the corpus. The document
that actually broke the locator was Infosys, the control, the one picked because it was
supposed to be easy.

**Infosys note 2.27 is a better P&L than the P&L.** It is titled "Function-wise
classification of Consolidated Statement of Profit and Loss", it contains the heading
verbatim, it repeats most of the line items, and it carries the *identical* revenue
figure of 153,670. It outscored the real statement 13 to 12. Nothing about cue phrases
distinguishes a statement from a note that re-presents it — I had to find something
structural. What works is that the statutory P&L foots to `Total income` and
`Total expenses`, while a function-wise re-presentation totals something else entirely
(`Gross profit`, `Total operating expenses`). That is a real property of Schedule III,
not a patch aimed at one document, though I only know it generalises as far as eight
filings.

**One of my "hand-checked" page numbers was wrong, and the code was right.** I had Tata
Steel's P&L as page 408. The locator kept returning 408 *and* 409, and I spent a while
treating 409 as a false positive before reading it: it is headed `CONSOLIDATED STATEMENT
OF PROFIT AND LOSS (CONTD.)` and carries other comprehensive income. The label was
wrong, not the locator. I had also nearly mislabelled Shriram Finance's P&L, because its
page begins with the auditors' signature block and I checked only the first 190
characters of extracted text before concluding it was the wrong page. Both corrections
went into `corpus/sources.csv` and `tests/test_locate.py`.

**The rupee sign survives in exactly one document.** `₹ in crore` extracts as `C in
crore` in HDFC Bank, `I crore` in Tata Steel, `v crore` in L&T, `` ` in crore`` in CESC
and `H in million` in Narayana Hrudayalaya. Only Infosys yields a real `₹`. Stage 5's
unit detection cannot look for the symbol; it has to key off the scale word.

## Numbers

- **8 of 8** documents with both statements located exactly. Gate was 7 of 8.
- **Recall 22/22 (100%)**, **precision 22/22 (100%)** on statement pages.
- 22 pages go to stage 3, against 3,523 in the document set — **0.6%**.
- Runtime about 40 ms a document after ingest; no network, no tokens, no cost.
- 20 stage-B tests; 75 in the suite. The seven synthetic ones run with no corpus.
- Accuracy of the *figures* on those pages: still unmeasured. That is stage E.

## Cross-questions

**Q: Why not just let the model find the statement pages?**
**A:** Three separate reasons, and cost is the least interesting. The token argument:
these eight documents are 3,523 pages, call it 1.5 million tokens of mostly noise, to
identify 22 pages — and you would pay it again on every run. The latency argument: this
takes about 40 ms a document with no network call, against tens of seconds for a
document-length model call, which matters because I re-run the pipeline constantly while
building. The accuracy argument is the one I actually care about: the failure mode here
is not "cannot find a page", it is "confidently finds the wrong page" — the standalone
statement, the segment note, the ten-year summary. Infosys note 2.27 is exactly that
failure, and a model is *more* likely to fall for it than a cue scorer, because it reads
as a profit and loss statement in every respect. On top of that, a model makes stage 2
non-deterministic, so a change in stage 3's accuracy could never be cleanly attributed.
I want the eval to move only when I change the thing I am measuring.

**Q: How do you know your expected page numbers are correct?**
**A:** I extracted the text of every candidate page and read it, checking that the page
is the statement it claims to be and that it carries the figures, and I rendered HDFC
Bank's and Shriram Finance's pages to PNG and looked at them. That process caught two of
my own mistakes — Tata Steel's P&L runs to a second page I had not listed, and I almost
rejected Shriram Finance's correct page because its signature block extracts first. So
the honest answer is that they are correct *now* and were not at first, and the thing
that caught both was reading the document rather than trusting a heading match. The
numbers live in two places, `corpus/sources.csv` and `tests/test_locate.py`, and a test
asserts they agree, because two records that can drift apart will.

**Q: Recall or precision — which matters more here, and what are yours?**
**A:** Recall, clearly, and it is not close. A missed page loses every fact on it
permanently: stage 3 never sees it, so stages 4, 5 and 6 cannot recover it, and it shows
up at the end as a coverage hole I cannot explain. A spurious page costs one extra model
call and is then dropped by stage 4, which is checking every figure against the page it
was cited from anyway. So the design is deliberately recall-biased — return the
neighbour when in doubt. Both are currently 100%, which I would not have predicted;
precision was 68% before I stopped the locator handing the balance sheet page back as a
P&L candidate, and 81% before the neighbour threshold was raised. I would trade
precision back down without hesitation if it bought recall, and if a ninth document
arrived tomorrow I would expect precision to fall first.

**Q: What happens on a report where the consolidated statements come before the standalone ones?**
**A:** Nothing, because order is never consulted. The score depends only on what is
printed on the page: a consolidated heading adds, a standalone heading subtracts, and
the running header that several filings put on every page of a section
(`CONSOLIDATED ACCOUNTS` against `STANDALONE ACCOUNTS`) adds or subtracts again. I did
not verify this against a filing that actually reverses the order, because I do not have
one — so it is correct by construction rather than by observation. `[unverified]`

**Q: How does this break on a 500-page conglomerate filing with subsidiary statements?**
**A:** L&T is the test of that and it passes: 668 pages, both statements across two
pages each, all four found. The case I think would break it is a filing that includes a
subsidiary's *own* full financial statements, which would carry a legitimate
`Consolidated Balance Sheet` heading with real figures and could outscore the parent's.
Nothing in the current scoring would prefer the parent. I have not seen that document,
so I cannot say how close it comes. The fix I would reach for first is that the parent's
statements are the ones adjacent to the parent's auditors' report, but I would rather
find the failure before writing the heuristic.

**Q: Your cue phrases are hand-written. Isn't that brittle?**
**A:** Yes, in a specific and limited way, and I would rather be precise about where.
The line-item cues are not really hand-written — they are Schedule III, which is law,
and the bank cues are Forms A and B of the Banking Regulation Act. Those change when the
Companies Act changes, which is to say rarely and with notice. What *is* brittle is the
derived-presentation rule, which exists because of one page in one document, and the
figure-density threshold of fifteen, which is a number I chose by looking at the corpus.
If I had a ninth filing that re-presented its P&L by function with slightly different
wording, I would probably miss it. The honest mitigation is not that the cues are robust
— it is that the whole stage is observable: `--explain` prints why every page scored
what it did, so a failure here is diagnosable in seconds rather than being a silent
wrong answer. And a stage 2 error has a distinctive signature downstream — the figures
will be internally consistent but from the wrong table — which is why the statement
pages are recorded in the output.

## Still don't know

- Whether the derived-presentation rule generalises. It is three phrases, written after
  seeing one failure. `[unverified]`
- Whether `MIN_FIGURES = 15` is right or merely sufficient. No filing in the corpus sits
  near the boundary, so the threshold is untested in the only region where it matters.
- What happens when a subsidiary's own consolidated statements appear in the parent's
  filing. Promoted to plan.md section 10.
- Whether cue scoring survives a filing in a language other than English, or a bilingual
  one. Not in scope, not tested, would certainly fail.
