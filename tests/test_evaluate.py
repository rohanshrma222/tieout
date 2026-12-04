"""Stage E: the scoring engine, and the three files it writes.

The tests that matter most here are not the arithmetic ones. They are the ones
that assert the harness cannot flatter a result: a bad label is fatal rather
than skipped, an unexplained miss is outstanding work rather than a bucket,
and an unmeasured run says so rather than printing zeroes.
"""

from __future__ import annotations

import csv
from datetime import date

import pytest

from tieout.evaluate import (
    EXACT_EPSILON,
    MISS_COLUMNS,
    Category,
    Label,
    LabelError,
    Result,
    blank_rows,
    evaluate,
    load_labels,
    score_label,
    write_misses_csv,
)
from tieout.report import (
    CATEGORY_NOTES,
    render_cost,
    render_failures,
    render_report,
    wilson,
)
from tieout.schema import (
    BBox,
    Basis,
    Citation,
    Column,
    Confidence,
    DocumentMeta,
    DroppedFact,
    Extraction,
    Fact,
    Field13,
    Flag,
    Statement,
    Units,
)

SHA = "a" * 64
REVENUE = Field13.REVENUE_FROM_OPERATIONS
EPS = Field13.BASIC_EARNINGS_PER_SHARE


# --------------------------------------------------------------------------
# Builders
# --------------------------------------------------------------------------


def make_fact(
    field: Field13 = REVENUE,
    *,
    value: float = 1_536_700_000_000.0,
    printed: str = "1,53,670",
    units: Units = Units.INR_CRORE,
    page: int = 273,
    column: Column = Column.CURRENT_YEAR,
    verified: bool = True,
    confidence: Confidence = Confidence.HIGH,
    flags: list[Flag] | None = None,
    snippet: str = "Revenue from operations 1,53,670 1,46,767",
    bbox: BBox | None = None,
) -> Fact:
    return Fact(
        field=field,
        value_normalised=value,
        value_as_printed=printed,
        units_as_printed=units,
        citation=Citation(
            page=page,
            bbox=bbox or BBox(x0=0.5, y0=0.5, x1=0.6, y1=0.52),
            snippet=snippet,
            column=column,
        ),
        verified=verified,
        confidence=confidence,
        flags=flags or [],
    )


def make_extraction(
    *facts: Fact,
    doc_id: str = "infy_fy24",
    dropped: list[DroppedFact] | None = None,
    pages: dict[Statement, list[int]] | None = None,
) -> Extraction:
    return Extraction(
        document=DocumentMeta(
            doc_id=doc_id,
            company="Infosys Limited",
            fiscal_year="FY2024",
            period_end=date(2024, 3, 31),
            basis=Basis.CONSOLIDATED,
            source_units=Units.INR_CRORE,
            source_file=f"{doc_id}.pdf",
            sha256=SHA,
            page_count=400,
        ),
        facts=list(facts),
        dropped=dropped or [],
        statement_pages=pages or {Statement.PROFIT_AND_LOSS: [273, 274]},
    )


def make_label(
    *,
    field: Field13 = REVENUE,
    printed: str = "1,53,670",
    units: Units = Units.INR_CRORE,
    page: int = 273,
    stated: float | None = None,
    doc_id: str = "infy_fy24",
    notes: str = "",
) -> Label:
    return Label(
        doc_id=doc_id,
        field=field,
        value_as_printed=printed,
        units_as_printed=units,
        page=page,
        stated_normalised=stated,
        notes=notes,
    )


def write_sheet(path, rows: list[dict]) -> None:
    columns = (
        "doc_id",
        "field",
        "value_as_printed",
        "units_as_printed",
        "page",
        "value_normalised",
        "column",
        "basis",
        "notes",
    )
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(columns))
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in columns})


# --------------------------------------------------------------------------
# Labels
# --------------------------------------------------------------------------


def test_missing_ground_truth_is_an_error_not_an_empty_list(tmp_path):
    with pytest.raises(LabelError, match="typed by hand"):
        load_labels(tmp_path / "nope.csv")


def test_missing_columns_are_named(tmp_path):
    path = tmp_path / "gt.csv"
    path.write_text("doc_id,field\ninfy_fy24,total_income\n", encoding="utf-8")
    with pytest.raises(LabelError, match="missing columns"):
        load_labels(path)


@pytest.mark.parametrize(
    "bad, message",
    [
        ({"field": "revenue"}, "unknown field"),
        ({"units_as_printed": "INR_crores"}, "unknown units"),
        ({"page": "two hundred"}, "not a number"),
        ({"page": "0"}, "1-indexed"),
        ({"value_as_printed": "about a lakh"}, "cannot read"),
        ({"value_normalised": "lots"}, "not a number"),
        ({"doc_id": ""}, "doc_id is empty"),
    ],
)
def test_a_bad_label_is_fatal(tmp_path, bad, message):
    """Never skipped. A dropped label shrinks every denominator invisibly."""
    row = {
        "doc_id": "infy_fy24",
        "field": "total_income",
        "value_as_printed": "1,58,381",
        "units_as_printed": "INR_crore",
        "page": "273",
    }
    row.update(bad)
    path = tmp_path / "gt.csv"
    write_sheet(path, [row])
    with pytest.raises(LabelError, match=message):
        load_labels(path)


def test_duplicate_labels_are_fatal(tmp_path):
    row = {
        "doc_id": "infy_fy24",
        "field": "total_income",
        "value_as_printed": "1,58,381",
        "units_as_printed": "INR_crore",
        "page": "273",
    }
    path = tmp_path / "gt.csv"
    write_sheet(path, [row, dict(row, page="274")])
    with pytest.raises(LabelError, match="duplicate labels"):
        load_labels(path)


def test_a_half_filled_sheet_loads_and_the_gaps_are_counted(tmp_path):
    """The template ships as a blank grid, so a partial sheet must load."""
    path = tmp_path / "gt.csv"
    write_sheet(
        path,
        [
            {
                "doc_id": "infy_fy24",
                "field": "total_income",
                "value_as_printed": "1,58,381",
                "units_as_printed": "INR_crore",
                "page": "273",
            },
            {"doc_id": "infy_fy24", "field": "other_income"},
            {"doc_id": "veto_fy24", "field": "total_income"},
        ],
    )
    labels = load_labels(path)
    assert [label.field for label in labels] == [Field13.TOTAL_INCOME]
    assert blank_rows(path) == 2


def test_blank_rows_of_a_missing_sheet_is_unknown_not_zero(tmp_path):
    """"No rows are blank" is a claim about a file that does not exist."""
    assert blank_rows(tmp_path / "nope.csv") is None


@pytest.mark.parametrize(
    "printed, units, field, expected",
    [
        ("1,53,670", Units.INR_CRORE, REVENUE, 1_536_700_000_000.0),
        ("4,221.76", Units.INR_LAKH, REVENUE, 422_176_000.0),
        ("50,062.18", Units.INR_MILLION, REVENUE, 50_062_180_000.0),
        ("(1,234)", Units.INR_CRORE, REVENUE, -12_340_000_000.0),
        # Per-share figures stay as printed rupees per share: multiplying EPS
        # by the statement's crore header is the classic way to produce an
        # earnings-per-share of sixty-three billion rupees.
        ("63.39", Units.INR_CRORE, EPS, 63.39),
    ],
)
def test_label_expected_value(printed, units, field, expected):
    label = make_label(field=field, printed=printed, units=units)
    assert label.expected == pytest.approx(expected)


def test_a_label_that_contradicts_itself_is_flagged():
    """A mistyped label looks exactly like a pipeline bug from the outside."""
    good = make_label(printed="1,53,670", stated=1_536_700_000_000.0)
    bad = make_label(printed="1,53,670", stated=15_367_000_000.0)
    assert not good.arithmetic_disagrees
    assert bad.arithmetic_disagrees


def test_a_label_with_no_absolute_value_typed_does_not_disagree():
    assert not make_label(stated=None).arithmetic_disagrees


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------


def test_exact_match():
    scored = score_label(make_label(), make_extraction(make_fact()))
    assert scored.result is Result.EXACT
    assert scored.hit
    assert scored.category is None
    assert scored.citation_correct is True


def test_float_noise_still_counts_as_exact():
    """Stage D measured 5 of 66 values failing to round-trip through binary
    floating point. A strict == would score a correct figure as wrong."""
    scored = score_label(
        make_label(printed="36,379.52", doc_id="shriramfin_fy24"),
        make_extraction(
            make_fact(value=363_795_199_999.99994, printed="36,379.52"),
            doc_id="shriramfin_fy24",
        ),
    )
    assert scored.result is Result.EXACT
    assert EXACT_EPSILON < 1e-6


def test_rounding_lands_in_tolerance_not_exact():
    scored = score_label(
        make_label(printed="1,53,670"),
        make_extraction(make_fact(value=1_536_700_000_000.0 * 1.001)),
    )
    assert scored.result is Result.WITHIN_TOLERANCE
    assert scored.hit
    assert scored.category is None


def test_a_scale_error_is_its_own_category():
    """Veto reports in lakhs; read as crore every figure is out by 100x and
    still looks plausible for a company that size."""
    scored = score_label(
        make_label(printed="4,221.76", units=Units.INR_LAKH, doc_id="veto_fy24"),
        make_extraction(
            make_fact(value=42_217_600_000.0, printed="4,221.76"),
            doc_id="veto_fy24",
        ),
    )
    assert scored.result is Result.WRONG_SCALE
    assert scored.category is Category.UNIT_HEADER_MISSED
    assert "100x" in scored.evidence


def test_prior_year_column_is_classified_from_the_geometry():
    scored = score_label(
        make_label(printed="209.76", units=Units.INR_LAKH, doc_id="veto_fy24", page=161),
        make_extraction(
            make_fact(
                value=104_698_000.0,
                printed="1,046.98",
                units=Units.INR_LAKH,
                page=161,
                column=Column.PRIOR_YEAR,
            ),
            doc_id="veto_fy24",
            pages={Statement.BALANCE_SHEET: [161]},
        ),
    )
    assert scored.result is Result.WRONG_VALUE
    assert scored.category is Category.PRIOR_YEAR_COLUMN
    assert "geometry" in scored.evidence


def test_a_figure_on_a_page_stage_2_never_offered_is_a_location_failure():
    scored = score_label(
        make_label(page=999),
        make_extraction(make_fact(value=1.0), pages={Statement.PROFIT_AND_LOSS: [273]}),
    )
    assert scored.category is Category.WRONG_PAGE_LOCATED
    assert "never offered page 999" in scored.evidence


@pytest.mark.parametrize(
    "flag, category",
    [
        (Flag.OCR_VERIFIED, Category.OCR_DRIFT),
        (Flag.FOOTNOTE_QUALIFIED, Category.FOOTNOTE_QUALIFIED),
        (Flag.BANK_FORMAT, Category.BANK_FORMAT),
    ],
)
def test_flags_classify_a_miss(flag, category):
    scored = score_label(
        make_label(),
        make_extraction(make_fact(value=1.0, confidence=Confidence.MEDIUM, flags=[flag])),
    )
    assert scored.category is category


def test_an_unexplained_miss_is_unclassified_and_says_what_to_do():
    """There is no misc bucket. An unexplained miss is a to-do, not a residual."""
    scored = score_label(make_label(), make_extraction(make_fact(value=42.0)))
    assert scored.category is Category.UNCLASSIFIED
    assert "human verdict" in scored.evidence


def test_a_bad_label_outranks_every_other_cause():
    """Fixing the pipeline because the label was mistyped wastes a day."""
    scored = score_label(
        make_label(printed="1,53,670", stated=1.0),
        make_extraction(make_fact(value=1.0)),
    )
    assert scored.category is Category.LABEL_DISAGREEMENT
    assert "Fix the label first" in scored.evidence


def test_a_refused_figure_is_a_dropped_result_with_its_reason():
    scored = score_label(
        make_label(),
        make_extraction(
            dropped=[
                DroppedFact(
                    field=REVENUE,
                    value_as_printed="1,53,670",
                    page=273,
                    reason="not_found_in_document",
                    detail="no text-layer match",
                )
            ]
        ),
    )
    assert scored.result is Result.DROPPED
    assert scored.category is Category.REFUSED
    assert scored.dropped_reason == "not_found_in_document"
    assert "no text-layer match" in scored.evidence
    assert scored.citation_correct is None


def test_a_field_the_model_never_answered_is_not_attempted():
    scored = score_label(make_label(field=EPS), make_extraction(make_fact(REVENUE)))
    assert scored.result is Result.MISSING
    assert scored.category is Category.NOT_ATTEMPTED


def test_a_document_that_was_never_extracted_is_not_attempted():
    scored = score_label(make_label(doc_id="lt_fy24"), None)
    assert scored.category is Category.NOT_ATTEMPTED
    assert "no extraction exists" in scored.evidence


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------


def test_metrics_carry_their_denominators():
    labels = [make_label(), make_label(field=Field13.TOTAL_INCOME, printed="1,58,381")]
    extraction = make_extraction(
        make_fact(),
        make_fact(
            Field13.TOTAL_INCOME,
            value=1.0,
            printed="1,58,381",
            page=274,
        ),
    )
    report = evaluate(labels, {"infy_fy24": extraction})
    m = report.overall
    assert m.labels == 2
    assert m.exact == 1
    assert m.exact_match == 0.5
    # Citation accuracy is its own denominator: only facts that exist can have
    # their page checked, and one of the two was cited on the wrong page.
    assert (m.citations_correct, m.citations_checked) == (1, 2)
    # Coverage is against the thirteen fields requested, not the two labelled.
    assert m.fields_requested == 13
    assert m.coverage == pytest.approx(2 / 13)


def test_hallucination_rate_counts_unlabelled_fields_too():
    """A fabricated figure for an unlabelled field is still fabricated."""
    extraction = make_extraction(
        make_fact(),
        make_fact(
            Field13.OTHER_INCOME,
            value=1.0,
            printed="999",
            verified=False,
            confidence=Confidence.LOW,
        ),
    )
    report = evaluate([make_label()], {"infy_fy24": extraction})
    assert report.overall.facts_unverified == 1
    assert report.overall.hallucination_rate == pytest.approx(0.5)


def test_unit_error_rate_is_tracked_apart_from_wrong_values():
    labels = [
        make_label(printed="4,221.76", units=Units.INR_LAKH, doc_id="veto_fy24"),
        make_label(
            field=Field13.TOTAL_INCOME,
            printed="4,300.00",
            units=Units.INR_LAKH,
            doc_id="veto_fy24",
        ),
    ]
    extraction = make_extraction(
        make_fact(value=42_217_600_000.0, printed="4,221.76"),
        make_fact(Field13.TOTAL_INCOME, value=7.0, printed="4,300.00"),
        doc_id="veto_fy24",
    )
    m = evaluate(labels, {"veto_fy24": extraction}).overall
    assert (m.wrong_scale, m.wrong_value) == (1, 1)
    assert m.unit_error_rate == 0.5


def test_label_coverage_separates_a_refusal_from_a_wrong_answer():
    labels = [make_label(), make_label(field=EPS, printed="63.39")]
    extraction = make_extraction(
        make_fact(),
        dropped=[
            DroppedFact(
                field=EPS, value_as_printed="63.39", page=273, reason="no_units_resolved"
            )
        ],
    )
    m = evaluate(labels, {"infy_fy24": extraction}).overall
    assert m.dropped == 1
    assert m.label_coverage == 0.5


def test_a_rate_with_no_denominator_is_none_not_zero():
    m = evaluate([], {}).overall
    assert m.exact_match is None
    assert m.citation_accuracy is None
    assert m.coverage is None


def test_extracted_but_unlabelled_documents_are_named():
    report = evaluate(
        [make_label()],
        {
            "infy_fy24": make_extraction(make_fact()),
            "lt_fy24": make_extraction(make_fact(), doc_id="lt_fy24"),
        },
    )
    assert report.unlabelled_documents == ["lt_fy24"]


def test_per_document_metrics_are_kept_separate():
    report = evaluate(
        [make_label(), make_label(doc_id="veto_fy24", printed="4,221.76", units=Units.INR_LAKH)],
        {
            "infy_fy24": make_extraction(make_fact()),
            "veto_fy24": make_extraction(
                make_fact(value=42_217_600_000.0, printed="4,221.76"),
                doc_id="veto_fy24",
            ),
        },
    )
    assert report.per_document["infy_fy24"].exact == 1
    assert report.per_document["veto_fy24"].wrong_scale == 1


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------


def test_the_gate_passes_on_a_low_score_with_every_miss_explained():
    """Being wrong is a result; being unexplained is not."""
    labels = [
        make_label(),
        make_label(
            field=Field13.TOTAL_INCOME,
            printed="4,221.76",
            units=Units.INR_LAKH,
        ),
    ]
    extraction = make_extraction(
        make_fact(),
        make_fact(
            Field13.TOTAL_INCOME,
            value=42_217_600_000.0,
            printed="4,221.76",
            units=Units.INR_CRORE,
        ),
    )
    report = evaluate(labels, {"infy_fy24": extraction})
    assert report.overall.exact_match == 0.5
    assert report.gate_passes


def test_the_gate_fails_on_an_unexplained_miss():
    report = evaluate([make_label()], {"infy_fy24": make_extraction(make_fact(value=7.0))})
    assert not report.gate_passes
    assert len(report.unclassified) == 1


def test_the_gate_fails_on_an_unverified_figure():
    report = evaluate(
        [make_label()],
        {
            "infy_fy24": make_extraction(
                make_fact(verified=False, confidence=Confidence.LOW)
            )
        },
    )
    assert not report.gate_passes


def test_the_gate_fails_on_a_figure_without_a_box():
    extraction = make_extraction(make_fact())
    boxless = extraction.facts[0].model_copy(
        update={
            "citation": extraction.facts[0].citation.model_copy(
                update={"bbox": None}
            )
        }
    )
    report = evaluate(
        [make_label()], {"infy_fy24": make_extraction(boxless)}
    )
    assert report.overall.facts_boxless == 1
    assert not report.gate_passes


def test_the_gate_fails_on_a_self_contradicting_label():
    report = evaluate(
        [make_label(stated=1.0)], {"infy_fy24": make_extraction(make_fact())}
    )
    assert report.label_problems
    assert not report.gate_passes


def test_the_gate_fails_when_there_is_nothing_to_score():
    assert not evaluate([], {}).gate_passes


# --------------------------------------------------------------------------
# misses.csv
# --------------------------------------------------------------------------


def test_misses_csv_holds_only_misses_and_carries_the_evidence(tmp_path):
    labels = [make_label(), make_label(field=Field13.TOTAL_INCOME, printed="1,58,381")]
    extraction = make_extraction(
        make_fact(),
        make_fact(Field13.TOTAL_INCOME, value=1.0, printed="1,58,381"),
    )
    report = evaluate(labels, {"infy_fy24": extraction})
    path = write_misses_csv(report, tmp_path / "misses.csv")
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert len(rows) == 1
    assert rows[0]["field"] == "total_income"
    assert rows[0]["category"] == Category.UNCLASSIFIED.value
    assert rows[0]["evidence"]
    assert list(rows[0]) == list(MISS_COLUMNS)


def test_misses_csv_with_no_misses_still_has_its_header(tmp_path):
    report = evaluate([make_label()], {"infy_fy24": make_extraction(make_fact())})
    path = write_misses_csv(report, tmp_path / "misses.csv")
    assert path.read_text(encoding="utf-8").splitlines()[0].startswith("doc_id,")


# --------------------------------------------------------------------------
# Confidence intervals
# --------------------------------------------------------------------------


def test_wilson_matches_the_interval_the_plan_predicts():
    """plan.md stage E: at n=50 and ~82%, the 95% interval is roughly +/-10
    points. Knowing that and volunteering it is worth more than a higher score."""
    low, high = wilson(41, 50)
    assert low == pytest.approx(0.692, abs=0.002)
    assert high == pytest.approx(0.902, abs=0.002)


def test_wilson_never_runs_past_certainty():
    """The textbook normal interval goes above 100% here, which is the kind of
    detail that makes a reader stop trusting the page."""
    low, high = wilson(50, 50)
    assert high <= 1.0
    assert high == pytest.approx(1.0)
    assert low < 1.0


def test_wilson_of_nothing_is_not_a_division_by_zero():
    assert wilson(0, 0) == (0.0, 0.0)


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def test_an_unmeasured_run_says_so_rather_than_printing_zeroes():
    text = render_report(evaluate([], {"infy_fy24": make_extraction(make_fact())}))
    assert "Not measured yet" in text
    # No metrics table at all, rather than a metrics table full of zeroes: an
    # unmeasured pipeline and a failed one are different things.
    assert "| Exact match" not in text
    assert "| Coverage" not in text
    assert "`infy_fy24`" in text


def test_the_report_leads_with_the_numbers_and_shows_all_six_metrics():
    labels = [make_label(), make_label(field=Field13.TOTAL_INCOME, printed="1,58,381")]
    extraction = make_extraction(
        make_fact(),
        make_fact(
            Field13.TOTAL_INCOME,
            value=1_583_810_000_000.0,
            printed="1,58,381",
            page=273,
        ),
    )
    report = evaluate(labels, {"infy_fy24": extraction})
    text = render_report(report, as_of=date(2026, 12, 4))
    headline = text.splitlines()[2]
    assert "2 of 2 exact" in headline
    for metric in (
        "Exact match",
        "Tolerance match",
        "Citation accuracy",
        "Hallucination rate",
        "Coverage",
        "Unit-error rate",
    ):
        assert metric in text
    assert "95% CI" in text
    # The provenance claim has to point at something checkable, not assert
    # its own honesty.
    assert "typed by hand from the PDFs" in text
    assert "git history rather than on this sentence" in text
    assert "**Passed.**" in text


def test_the_report_names_what_blocks_the_gate():
    report = evaluate([make_label()], {"infy_fy24": make_extraction(make_fact(value=7.0))})
    text = render_report(report)
    assert "**Not passed.**" in text
    assert "no category yet" in text


def test_failures_md_groups_by_category_and_puts_the_unexplained_last():
    labels = [
        make_label(printed="4,221.76", units=Units.INR_LAKH),
        make_label(field=Field13.TOTAL_INCOME, printed="1,58,381"),
    ]
    extraction = make_extraction(
        make_fact(value=42_217_600_000.0, printed="4,221.76"),
        make_fact(Field13.TOTAL_INCOME, value=1.0, printed="1,58,381"),
    )
    text = render_failures(evaluate(labels, {"infy_fy24": extraction}))
    assert "no 'misc' category" in text
    assert text.index("unit_header_missed") < text.index("## unclassified")


def test_failures_md_before_any_labels_exist_does_not_claim_a_result():
    text = render_failures(evaluate([], {"infy_fy24": make_extraction(make_fact())}))
    assert "Not measured yet" in text


def test_every_category_has_a_note_written_for_it():
    """A category with no explanation is a label, not an analysis."""
    missing = [c.value for c in Category if not CATEGORY_NOTES.get(c, "").strip()]
    assert missing == []


def test_cost_without_a_ledger_does_not_invent_a_number():
    text = render_cost(None, documents=8, inr_per_usd=88.0)
    assert "Not measured yet" in text
    assert "Rs" not in text


def test_cost_reports_rupees_per_document_and_the_rate_it_used():
    cost = {
        "summary": {
            "prices_as_of": "2026-11-03",
            "calls": 16,
            "failures": 0,
            "pages": 22,
            "input_tokens": 120_000,
            "output_tokens": 8_000,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "total_tokens": 128_000,
            "total_usd": 0.64,
            "usd_per_page": 0.029,
            "median_latency_ms": 4200.0,
            "p90_latency_ms": 7100.0,
        }
    }
    text = render_cost(cost, documents=8, inr_per_usd=88.0, as_of=date(2026, 12, 4))
    assert "Rs 7.04 per document" in text
    assert "$0.0800" in text
    assert "Rs 88 to the dollar" in text
    assert "2026-11-03" in text
    assert "typed in by hand on 2026-12-04" in text


# --------------------------------------------------------------------------
# Right figure, wrong page
# --------------------------------------------------------------------------


def test_a_right_figure_cited_to_the_wrong_page_is_not_a_miss_but_is_reported():
    """The number is right, so it does not belong in the accuracy figure. It is
    still a failure of the only claim the project makes, so it has to appear
    somewhere - and before this it appeared nowhere."""
    report = evaluate(
        [make_label(page=273)],
        {"infy_fy24": make_extraction(make_fact(page=274))},
    )
    assert report.overall.exact == 1
    assert report.misses == []
    assert len(report.citation_failures) == 1
    assert report.overall.citation_accuracy == 0.0
    text = render_failures(report)
    assert "## citation_wrong_page" in text
    assert "cited to page 274 and is printed on page 273" in text


def test_a_wrong_figure_on_a_located_page_blames_the_standalone_statement():
    """CESC prints its standalone and consolidated statements a page apart and
    typeset identically, which is the basis-confusion trap."""
    scored = score_label(
        make_label(doc_id="cesc_fy24", page=210),
        make_extraction(
            make_fact(value=7.0, page=209),
            doc_id="cesc_fy24",
            pages={Statement.PROFIT_AND_LOSS: [209, 210]},
        ),
    )
    assert scored.category is Category.CITATION_WRONG_PAGE
    assert "standalone statement" in scored.evidence


def test_the_report_mentions_citation_failures_even_with_no_value_misses():
    report = evaluate(
        [make_label(page=273)],
        {"infy_fy24": make_extraction(make_fact(page=274))},
    )
    text = render_report(report)
    assert "correct but cited to the wrong page" in text
    assert "No value misses." in text


def test_a_stub_run_does_not_report_a_cost_per_document():
    """The stub is free, so the ledger is real and the price is zero. Printing
    'Rs 0.00 per document' from that would be the most misleading number in
    the repo - a fabricated result wearing a measurement's clothes."""
    cost = {
        "summary": {
            "prices_as_of": "2026-11-03",
            "calls": 16,
            "failures": 0,
            "pages": 22,
            "total_usd": 0.0,
            "median_latency_ms": 1.1,
            "p90_latency_ms": 2.5,
        },
        "calls": [{"model": "stub"} for _ in range(16)],
    }
    text = render_cost(cost, documents=8, inr_per_usd=88.0)
    assert "No money was spent" in text
    # No cost row anywhere. "Rs 0.00" appears once, named only to say why it
    # is not being reported as a result.
    assert "| Per document |" not in text
    assert "| Total |" not in text
    assert "16 call(s) over 22 page(s)" in text


def test_a_real_model_in_the_ledger_is_priced_normally():
    cost = {
        "summary": {
            "prices_as_of": "2026-11-03",
            "calls": 2,
            "failures": 0,
            "pages": 2,
            "input_tokens": 100_000,
            "output_tokens": 4_000,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "total_tokens": 104_000,
            "total_usd": 0.48,
            "usd_per_page": 0.24,
            "median_latency_ms": 5000.0,
            "p90_latency_ms": 9000.0,
        },
        "calls": [{"model": "claude-opus-5-5"}, {"model": "stub"}],
    }
    text = render_cost(cost, documents=1, inr_per_usd=88.0)
    assert "| Per document |" in text
    assert "Rs 42.24 per document" in text


def test_a_report_that_never_saw_the_sheet_does_not_claim_it_is_full():
    """Not checked and none found are different statements. Defaulting to
    'every row filled' would have the report assert something nobody looked
    at - the same class of mistake as a zero-filled COST.md."""
    report = evaluate([make_label()], {"infy_fy24": make_extraction(make_fact())})
    assert report.label_gaps is None
    assert "was not checked for blank rows" in render_report(report)

    report.label_gaps = 0
    assert "Every row of the labelling sheet is filled" in render_report(report)

    report.label_gaps = 7
    assert "7 row(s) of the labelling sheet are still blank" in render_report(report)
