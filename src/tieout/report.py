"""Render stage E's three files: report.md, FAILURES.md and COST.md.

Kept apart from ``evaluate`` so the scoring has no opinions about prose and
the prose has no arithmetic of its own. Everything printed here comes from a
``Metrics`` field; there is no number in these files that a reader cannot
trace back to a count.

Two conventions, both from plan.md:

* **The numbers come first.** Stage F's README gate is a stranger understanding
  the result in 90 seconds, and that only works if the first thing on the page
  is the score rather than the architecture.
* **Every rate carries its denominator and its interval.** "82%" at n=50 is
  82% plus or minus about ten points, and plan.md stage E asks that the
  interval be volunteered rather than extracted.
"""

from __future__ import annotations

import math
from datetime import date

from .evaluate import Category, EvalReport, Metrics, Scored

#: Normal-approximation z for a 95% two-sided interval.
_Z95 = 1.959964


def wilson(successes: int, trials: int, z: float = _Z95) -> tuple[float, float]:
    """95% confidence interval for a proportion, Wilson score method.

    Wilson rather than the textbook normal approximation because at n=50 and a
    rate near 1.0 the normal interval runs past 100%, which is the kind of
    detail that makes a reader stop trusting the rest of the page.
    """
    if trials == 0:
        return (0.0, 0.0)
    p = successes / trials
    denominator = 1.0 + z * z / trials
    centre = (p + z * z / (2 * trials)) / denominator
    spread = (
        z
        * math.sqrt(p * (1.0 - p) / trials + z * z / (4.0 * trials * trials))
        / denominator
    )
    return (max(0.0, centre - spread), min(1.0, centre + spread))


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate * 100:.1f}%"


def _interval(successes: int, trials: int) -> str:
    if trials == 0:
        return "n/a"
    low, high = wilson(successes, trials)
    return f"{_pct(successes / trials)} (95% CI {_pct(low)}-{_pct(high)})"


def _rupees(usd: float, inr_per_usd: float) -> str:
    return f"Rs {usd * inr_per_usd:,.2f}"


# --------------------------------------------------------------------------
# report.md
# --------------------------------------------------------------------------


def _metrics_table(m: Metrics) -> list[str]:
    return [
        "| Metric | Result | Count | What it means |",
        "|---|---|---|---|",
        f"| Exact match | {_interval(m.exact, m.labels)} | "
        f"{m.exact} of {m.labels} | normalised value identical to the label |",
        f"| Tolerance match (0.5%) | {_interval(m.hits, m.labels)} | "
        f"{m.hits} of {m.labels} | within rounding of the label |",
        f"| Citation accuracy | {_interval(m.citations_correct, m.citations_checked)} "
        f"| {m.citations_correct} of {m.citations_checked} | "
        f"the cited page is the page the figure is printed on |",
        f"| Hallucination rate | {_pct(m.hallucination_rate)} | "
        f"{m.facts_unverified} of {m.facts_emitted} emitted | "
        f"figures emitted that are not printed in the document |",
        f"| Coverage | {_pct(m.coverage)} | "
        f"{m.facts_emitted} of {m.fields_requested} requested | "
        f"fields answered; a refusal costs coverage, not accuracy |",
        f"| Unit-error rate | {_pct(m.unit_error_rate)} | "
        f"{m.wrong_scale} of {m.labels} | right digits, wrong scale |",
    ]


def render_report(report: EvalReport, *, as_of: date | None = None) -> str:
    """``evals/report.md``: the six metrics, per document and overall."""
    m = report.overall
    if m is None or m.labels == 0:
        return _no_labels_report(report)

    lines: list[str] = [
        "# Eval report",
        "",
        f"**{m.exact} of {m.labels} exact** · "
        f"**{m.hits} of {m.labels} within 0.5%** · "
        f"**{m.facts_unverified} of {m.facts_emitted} emitted figures "
        f"unverifiable** · "
        f"**{len(report.misses)} misses, {len(report.unclassified)} "
        f"uncategorised**",
        "",
        f"Generated {(as_of or date.today()).isoformat()} from "
        f"{len(report.documents)} document(s) against "
        f"{m.labels} hand-made labels.",
        "",
        "Every number above is scored against `evals/ground_truth.csv`, which "
        "is typed by hand from the PDFs. Nothing in this repo writes to that "
        "file: `evals/make_template.py` can only emit an empty grid, and "
        "`evaluate.load_labels` reads. So the provenance of the labels rests "
        "on that file's git history rather than on this sentence — which is "
        "the right place for it, because a report asserting its own honesty "
        "is worth nothing.",
        "",
        "## The six metrics",
        "",
        *_metrics_table(m),
        "",
    ]

    lines += [
        "Read the interval, not the point estimate. At this sample size the "
        f"exact-match rate is {_interval(m.exact, m.labels)} — a change of a "
        "few points between runs is noise, and anyone quoting the midpoint "
        "alone is overstating what has been measured.",
        "",
        "## Gate",
        "",
        (
            "**Passed.** No figure was emitted that is not printed in its "
            "document, every figure carries a box, and every miss has a "
            "category."
            if report.gate_passes
            else "**Not passed.** " + "; ".join(_gate_failures(report)) + "."
        ),
        "",
    ]

    if report.per_document:
        lines += [
            "## Per document",
            "",
            "| Document | Labels | Exact | Within 0.5% | Wrong scale | "
            "Dropped | Not attempted | Citation |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for doc_id, dm in report.per_document.items():
            lines.append(
                f"| `{doc_id}` | {dm.labels} | {dm.exact} | {dm.hits} | "
                f"{dm.wrong_scale} | {dm.dropped} | {dm.missing} | "
                f"{dm.citations_correct}/{dm.citations_checked} |"
            )
        lines.append("")

    if report.unlabelled_documents:
        lines += [
            "Extracted but unlabelled, and therefore unscored: "
            + ", ".join(f"`{d}`" for d in report.unlabelled_documents)
            + ". These contribute to coverage and to the hallucination count "
            "— both of which are measured against the document rather than "
            "against a label — and to nothing else.",
            "",
        ]

    lines += _failure_summary(report)
    lines += _label_integrity(report)
    return "\n".join(lines).rstrip() + "\n"


def _gate_failures(report: EvalReport) -> list[str]:
    m = report.overall
    out: list[str] = []
    if m is None or m.labels == 0:
        return ["there are no labels to score against"]
    if m.facts_unverified:
        out.append(f"{m.facts_unverified} emitted figure(s) are unverified")
    if m.facts_boxless:
        out.append(f"{m.facts_boxless} emitted figure(s) carry no bounding box")
    if report.unclassified:
        out.append(f"{len(report.unclassified)} miss(es) have no category yet")
    if report.label_problems:
        out.append(
            f"{len(report.label_problems)} label(s) disagree with their own "
            f"printed value"
        )
    return out or ["unknown"]


def _failure_summary(report: EvalReport) -> list[str]:
    if not report.misses and not report.citation_failures:
        return ["## Failures", "", "None.", ""]

    lines = ["## Failures by category", ""]
    if report.misses:
        lines += ["| Category | Misses |", "|---|---|"]
        for category, count in report.by_category:
            lines.append(f"| {category.value} | {count} |")
        lines.append("")
    else:
        lines += ["No value misses.", ""]

    if report.citation_failures:
        lines += [
            f"Separately, **{len(report.citation_failures)} figure(s) are "
            f"correct but cited to the wrong page**. These are not misses — "
            f"the number is right — and they are not in the table above for "
            f"that reason. They are the failures that matter most to the one "
            f"claim this project makes, so they have their own section in "
            f"`FAILURES.md` and their own metric above.",
            "",
        ]
    if report.unclassified:
        lines += [
            f"**{len(report.unclassified)} miss(es) are not yet categorised.** "
            "There is no 'misc' bucket in this project, so these are "
            "outstanding work rather than a residual: each one needs the page "
            "opened and a verdict written. They are listed in `FAILURES.md`.",
            "",
        ]
    return lines


def _label_integrity(report: EvalReport) -> list[str]:
    lines = ["## Label integrity", ""]
    if report.label_gaps is None:
        lines.append(
            "The labelling sheet was not checked for blank rows, so this "
            "report cannot say whether the labels above are all of them. "
            "Scoring a half-filled sheet and scoring a finished one produce "
            "the same percentages over different denominators."
        )
    elif report.label_gaps:
        lines.append(
            f"{report.label_gaps} row(s) of the labelling sheet are still "
            f"blank. Unlabelled fields are not scored, so the denominators "
            f"above are over the labels that exist."
        )
    else:
        lines.append("Every row of the labelling sheet is filled.")
    lines.append("")
    if report.label_problems:
        lines += [
            "These labels contradict themselves — the printed value times the "
            "stated units does not reach the stated absolute figure. A "
            "mistyped label is indistinguishable from an extraction bug, so "
            "they are reported here before any conclusion is drawn from them:",
            "",
        ]
        for scored in report.label_problems:
            lines.append(
                f"- `{scored.label.doc_id}` / `{scored.label.field.value}` "
                f"(sheet row {scored.label.row}): {scored.evidence}"
            )
        lines.append("")
    else:
        lines += [
            "Every label's printed value, units and absolute figure agree with "
            "each other. That is an arithmetic check on the labels, not a "
            "check that the right cell was read — only re-reading the PDF can "
            "do that.",
            "",
        ]
    return lines


def _no_labels_report(report: EvalReport) -> str:
    """What the file says before the labels exist.

    Deliberately not a zero-filled report. Writing 0.0% everywhere would make
    an unmeasured pipeline look like a failed one, and both are less honest
    than saying the measurement has not happened.
    """
    return "\n".join(
        [
            "# Eval report",
            "",
            "**Not measured yet: `evals/ground_truth.csv` holds no labels.**",
            "",
            f"{len(report.documents)} document(s) have been extracted "
            f"({', '.join('`' + d + '`' for d in report.documents) or 'none'}), "
            "but nothing here has been scored, because scoring requires labels "
            "and the labels have to be typed by hand from the PDFs.",
            "",
            "This file is not zero-filled on purpose. A report full of 0.0% "
            "would read as a pipeline that failed, when what is true is that "
            "the measurement has not been taken.",
            "",
            "To take it: fill `evals/ground_truth.template.csv` by eye, save it "
            "as `evals/ground_truth.csv`, and run `uv run python evals/run.py`.",
            "",
        ]
    )


# --------------------------------------------------------------------------
# FAILURES.md
# --------------------------------------------------------------------------

#: One sentence per category: what the class of failure actually is, written
#: once here rather than repeated per miss. plan.md stage E3 lists the
#: categories it expects to see; these are those, plus the two that stage D's
#: own machinery produces.
CATEGORY_NOTES: dict[Category, str] = {
    Category.UNIT_HEADER_MISSED: (
        "The digits were read correctly and the scale was not. This is the "
        "silent killer: a crore figure read as lakh is wrong by 100x and still "
        "looks like a plausible number for a company of that size, so no "
        "cross-foot and no sanity check catches it."
    ),
    Category.PRIOR_YEAR_COLUMN: (
        "The figure is printed on the page, in the right row, in the wrong "
        "year's column. Anchoring cannot catch this — the characters really are "
        "there — which is why the column is resolved by geometry in stage 4."
    ),
    Category.WRONG_PAGE_LOCATED: (
        "Stage 2 never offered the page the figure is printed on, so the read "
        "could not have been right. A location failure wearing an extraction "
        "failure's clothes, and the reason statement_pages is kept in the "
        "output."
    ),
    Category.CITATION_WRONG_PAGE: (
        "The figure is right and the page given is not. Usually the same row "
        "read from the standalone statement instead of the consolidated one — "
        "the two are typeset identically and sit a few pages apart in most "
        "filings. Harmless to the number, fatal to the claim, because a reader "
        "who turns to the cited page does not find what they were promised."
    ),
    Category.BANK_FORMAT: (
        "The statement is in Banking Regulation Act Form A/B rather than "
        "Schedule III, where several of the thirteen row names simply do not "
        "exist. Not a bug in the reader so much as a question that has no "
        "answer in that document's own vocabulary."
    ),
    Category.OCR_DRIFT: (
        "The page has no text layer, so the characters the verifier compared "
        "against were themselves inferred. Verification is only as good as the "
        "text it verifies against, and on a scan that is a second model."
    ),
    Category.FOOTNOTE_QUALIFIED: (
        "The row carries a footnote that changes what the figure means — a "
        "restatement, a discontinued operation, a change of accounting policy. "
        "The number is right and the comparison is not."
    ),
    Category.MERGED_CELLS: (
        "Two table cells extract as one run of text, so the figure that comes "
        "out is a concatenation of two real figures."
    ),
    Category.LABEL_DISAGREEMENT: (
        "Not an extraction failure at all: the label contradicts itself. Listed "
        "because a mistyped label looks exactly like a pipeline bug from the "
        "outside, and fixing the wrong one wastes a day."
    ),
    Category.REFUSED: (
        "Stage 4 refused the figure rather than emitting it. If the label says "
        "the figure was right, this is a false negative and it costs coverage "
        "— the sharpest trade-off in the project, and the one the strict "
        "matcher is deliberately paying for."
    ),
    Category.NOT_ATTEMPTED: (
        "No figure was returned for the field. A confident refusal is better "
        "than a wrong answer, but it is still a gap, and it belongs in the "
        "coverage number rather than hidden in the accuracy one."
    ),
    Category.UNCLASSIFIED: (
        "Nothing in the record explains the difference. These are not a "
        "residual bucket — they are a to-do list. Each one needs the page "
        "opened and a verdict written, and this section is not finished until "
        "the list is empty."
    ),
}


def render_failures(report: EvalReport, *, as_of: date | None = None) -> str:
    """``FAILURES.md``: every miss, with a category and the evidence for it."""
    m = report.overall
    if m is None or m.labels == 0:
        return (
            "# Failures\n\n"
            "**Not measured yet.** Failure analysis is a reading of the misses "
            "against hand-made labels, and `evals/ground_truth.csv` is empty. "
            "See `evals/report.md`.\n"
        )

    lines = [
        "# Failures",
        "",
        f"{len(report.misses)} miss(es) out of {m.labels} labelled figures, "
        f"as of {(as_of or date.today()).isoformat()}. Every one is listed, "
        f"with a category and the evidence the category rests on.",
        "",
        "There is no 'misc' category. A miss nobody can explain is listed as "
        "`unclassified`, which is a piece of outstanding work rather than a "
        "place to put things.",
        "",
    ]

    if not report.misses and not report.citation_failures:
        lines += ["No misses.", ""]
        return "\n".join(lines)

    lines += _citation_section(report)

    if not report.misses:
        lines += ["No value misses.", ""]
        return "\n".join(lines).rstrip() + "\n"

    grouped: dict[Category, list[Scored]] = {}
    for scored in report.misses:
        grouped.setdefault(scored.category or Category.UNCLASSIFIED, []).append(
            scored
        )

    ordered = sorted(
        grouped.items(),
        key=lambda kv: (kv[0] is Category.UNCLASSIFIED, -len(kv[1]), kv[0].value),
    )

    for category, rows in ordered:
        lines += [
            f"## {category.value} — {len(rows)}",
            "",
            CATEGORY_NOTES.get(category, ""),
            "",
        ]
        for scored in rows:
            lines += _miss_lines(scored)
    return "\n".join(lines).rstrip() + "\n"


def _citation_section(report: EvalReport) -> list[str]:
    """Right figure, wrong page.

    These never appear in the accuracy number, so without their own section
    they would not appear anywhere — which is exactly how a project claiming
    every figure is traceable ends up shipping untraceable figures.
    """
    rows = report.citation_failures
    if not rows:
        return []
    lines = [
        f"## {Category.CITATION_WRONG_PAGE.value} — {len(rows)}",
        "",
        CATEGORY_NOTES[Category.CITATION_WRONG_PAGE],
        "",
        "These are not counted as misses above: the value is correct, and "
        "folding them into the accuracy figure would make the headline number "
        "mean two different things at once. They are listed first because they "
        "are the failures that matter most to the claim.",
        "",
    ]
    for scored in rows:
        lines.append(
            f"- **`{scored.label.doc_id}` / `{scored.label.field.value}`** — "
            f"{scored.label.value_as_printed} is correct, but it was cited to "
            f"page {scored.cited_page} and is printed on page "
            f"{scored.label.page}."
        )
    lines.append("")
    return lines


def _miss_lines(scored: Scored) -> list[str]:
    label = scored.label
    got = (
        f"{scored.fact.value_as_printed} ({scored.fact.units_as_printed.value})"
        if scored.fact is not None
        else "nothing"
    )
    cited = (
        f"page {scored.cited_page}" if scored.cited_page is not None else "no citation"
    )
    return [
        f"- **`{label.doc_id}` / `{label.field.value}`** — "
        f"expected {label.value_as_printed} "
        f"({label.units_as_printed.value}) on page {label.page}; "
        f"got {got} at {cited}. "
        f"Result: `{scored.result.value}`.",
        f"  {scored.evidence}"
        + (f" Label note: {label.notes}" if label.notes else ""),
        "",
    ]


# --------------------------------------------------------------------------
# COST.md
# --------------------------------------------------------------------------


#: Providers that spend nothing. A run made entirely of these has a real
#: ledger and no cost, and printing "Rs 0.00 per document" from it would be
#: the single most misleading number this project could ship.
FREE_MODELS = frozenset({"stub", ""})


def _cached_cost(summary: dict, *, documents: int, pages: int) -> str:
    """What COST.md says when every call was served from a previous run.

    The same trap as the stub, reached a different way: real work happened,
    this run paid nothing for it, and dividing by the document count would
    report a cache hit as an improvement in what extraction costs.
    """
    return "\n".join(
        [
            "# Cost",
            "",
            f"**Every one of this run's {summary.get('calls', 0)} call(s) was "
            "served from a previous run's cached reading, so this run was "
            "billed nothing.** There is no cost-per-document figure here: the "
            "work was real and was paid for earlier, and dividing zero by "
            f"{documents} document(s) would report a cache hit as though "
            "extraction had got cheaper.",
            "",
            "Re-run with `--refresh` to re-read the corpus and measure it, or "
            "look in `work/<sha256>/readings/` where each entry keeps the cost "
            "of the call that produced it under `original_cost`.",
            "",
            "| | |",
            "|---|---|",
            f"| Calls | {summary.get('calls', 0)} |",
            f"| Served from cache | {summary.get('cached', 0)} |",
            f"| Billed | {summary.get('billed', 0)} |",
            f"| Documents | {documents} |",
            f"| Pages | {pages} |",
            "",
        ]
    )


def _stub_cost(
    summary: dict,
    *,
    models: list[str],
    documents: int,
    pages: int,
) -> str:
    """What COST.md says when the run never called a model.

    The ledger is real — the calls happened, the latencies are real, the shape
    is exercised — but the price is zero because the offline stub is free.
    Reporting that as a cost per document would be a fabricated result wearing
    a measurement's clothes.
    """
    return "\n".join(
        [
            "# Cost",
            "",
            "**No money was spent: this run used "
            f"{', '.join('`' + m + '`' for m in models if m)} and nothing "
            "else.** There is no cost-per-document figure here, because the "
            "offline stub is free and `Rs 0.00 per document` would be the most "
            "misleading number in the repo.",
            "",
            "What the run does establish is that the accounting works end to "
            f"end: {summary.get('calls', 0)} call(s) over {pages} page(s) were "
            "recorded, priced and rolled up, so the figure will be there the "
            "first time a real provider is used rather than needing to be "
            "retrofitted.",
            "",
            "| | |",
            "|---|---|",
            f"| Model calls recorded | {summary.get('calls', 0)} |",
            f"| Failed calls | {summary.get('failures', 0)} |",
            f"| Documents | {documents} |",
            f"| Pages sent | {pages} |",
            f"| Median latency | {summary.get('median_latency_ms', 'n/a')} ms |",
            f"| p90 latency | {summary.get('p90_latency_ms', 'n/a')} ms |",
            "",
            "The latencies are local stub calls, so they measure this "
            "machine's file handling and not a model's response time. They are "
            "listed because they are what was measured, not because they mean "
            "anything about production.",
            "",
            "Prices for real models are tabled in `src/tieout/cost.py` as of "
            f"{summary.get('prices_as_of', 'unknown')}, and an unknown model "
            "raises rather than pricing at zero — which is the same decision "
            "as this file.",
            "",
        ]
    )


def render_cost(
    cost: dict | None,
    *,
    documents: int,
    inr_per_usd: float,
    as_of: date | None = None,
) -> str:
    """``COST.md``: tokens, rupees and latency, per document.

    The rupee figure is USD times a rate typed in by hand, with the rate and
    its date printed beside it. No exchange-rate lookup: a cost report that
    silently re-prices itself between readings is not a record.
    """
    if not cost or not cost.get("summary"):
        return (
            "# Cost\n\n"
            "**Not measured yet.** No model call has been made, so there is no "
            "cost ledger to report. The accounting exists (`src/tieout/"
            "cost.py`, written in stage C so it would not have to be "
            "retrofitted) and records tokens, latency and rupees per call; it "
            "has only ever run against the offline stub, which spends "
            "nothing.\n"
        )

    s = cost["summary"]
    usd = float(s.get("total_usd") or 0.0)
    calls = int(s.get("calls") or 0)
    pages = int(s.get("pages") or 0)
    per_doc = usd / documents if documents else 0.0
    models = sorted({c.get("model", "") for c in cost.get("calls", [])})

    if models and all(m in FREE_MODELS for m in models):
        return _stub_cost(s, models=models, documents=documents, pages=pages)

    cached = int(s.get("cached") or 0)
    # Not `s.get("billed") or calls`: a fully-cached run has billed == 0,
    # which is falsy, and the fallback would quietly restore the per-document
    # division this branch exists to prevent.
    stated_billed = s.get("billed")
    billed = calls if stated_billed is None else int(stated_billed)
    if calls and not billed:
        return _cached_cost(s, documents=documents, pages=pages)

    lines = [
        "# Cost",
        "",
        f"**{_rupees(per_doc, inr_per_usd)} per document** "
        f"(${per_doc:.4f}) across {documents} document(s), "
        f"{pages} page(s) and {calls} model call(s).",
        "",
        *(
            [
                f"{cached} of those {calls} call(s) were served from a "
                f"previous run's cache and cost this run nothing, so the "
                f"figure above is lower than a cold run on the same corpus. "
                f"Re-run with `--refresh` for a number you can quote.",
                "",
            ]
            if cached
            else []
        ),
        f"Priced from the table in `src/tieout/cost.py`, taken from published "
        f"pricing on {cost.get('summary', {}).get('prices_as_of', 'unknown')}. "
        f"Converted at Rs {inr_per_usd:g} to the dollar, a rate typed in by "
        f"hand on {(as_of or date.today()).isoformat()} rather than looked up, "
        f"so this file stays a record of what a run cost instead of silently "
        f"re-pricing itself between readings.",
        "",
        "| | |",
        "|---|---|",
        f"| Model calls | {calls} |",
        f"| Served from cache | {cached} |",
        f"| Billed | {billed} |",
        f"| Failed calls | {s.get('failures', 0)} |",
        f"| Pages sent | {pages} |",
        f"| Input tokens | {s.get('input_tokens', 0):,} |",
        f"| Output tokens | {s.get('output_tokens', 0):,} |",
        f"| Cache read tokens | {s.get('cache_read_tokens', 0):,} |",
        f"| Cache write tokens | {s.get('cache_write_tokens', 0):,} |",
        f"| Total tokens | {s.get('total_tokens', 0):,} |",
        f"| Total | ${usd:.4f} / {_rupees(usd, inr_per_usd)} |",
        f"| Per document | ${per_doc:.4f} / {_rupees(per_doc, inr_per_usd)} |",
        f"| Per page | ${float(s.get('usd_per_page') or 0.0):.4f} |",
        f"| Median latency | {s.get('median_latency_ms', 'n/a')} ms |",
        f"| p90 latency | {s.get('p90_latency_ms', 'n/a')} ms |",
        "",
        "## What this does and does not include",
        "",
        "It includes every model call the run made, successful or not — a "
        "failed call still costs money, so `cost.py` records it with its error "
        "rather than dropping it. It excludes the page rasterisation and the "
        "text-layer work, which run locally and cost nothing but time.",
        "",
        "The per-document figure is the one worth arguing with. It is an "
        "average over a corpus chosen for difficulty rather than for typical "
        "size, and the number scales with pages sent rather than with pages in "
        "the filing: stage 2 locates the statement pages first, so a 668-page "
        "annual report and a 180-page one cost about the same.",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "CATEGORY_NOTES",
    "FREE_MODELS",
    "render_cost",
    "render_failures",
    "render_report",
    "wilson",
]
