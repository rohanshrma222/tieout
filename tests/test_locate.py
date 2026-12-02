"""Stage B tests: pipeline stage 2.

Two layers. The synthetic tests build small PDFs and always run, on a clean
clone with no corpus and no network - they pin the scoring behaviour. The
corpus tests assert the hand-checked page numbers for all eight real documents
and skip if the PDFs have not been fetched.

The expected page numbers were established by reading the documents: extracting
each candidate page's text and checking it is the statement it claims to be,
and rendering HDFC Bank's and Shriram Finance's pages to look at them directly.
Two were wrong on the first pass and were corrected (see notes/stage-b.md).
"""

from __future__ import annotations

import csv
from pathlib import Path

import pymupdf
import pytest

from tieout.ingest import ingest
from tieout.locate import locate, score_page
from tieout.schema import Statement

ROOT = Path(__file__).resolve().parent.parent
PDF_DIR = ROOT / "corpus" / "pdf"

PL = Statement.PROFIT_AND_LOSS
BS = Statement.BALANCE_SHEET

# Hand-checked. Not generated, and not taken from the locator's own output.
EXPECTED: dict[str, dict[Statement, list[int]]] = {
    "infy_fy24": {BS: [271, 272], PL: [273, 274]},
    "hdfcbank_fy24": {BS: [437], PL: [438]},
    "shriramfin_fy24": {BS: [342], PL: [343]},
    "tatasteel_fy25": {BS: [406, 407], PL: [408, 409]},
    "cesc_fy24": {BS: [209], PL: [210]},
    "veto_fy24": {BS: [161], PL: [162]},
    "nh_fy24": {BS: [222], PL: [223]},
    "lt_fy24": {BS: [526, 527], PL: [528, 529]},
}


# --------------------------------------------------------------------------
# Synthetic: the scoring rules, pinned
# --------------------------------------------------------------------------

FIGURES = " ".join(f"{n:,}.00" for n in range(1000, 1060))


def _page(tmp_path: Path, text: str, name: str = "t.pdf"):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    y = 60
    for line in text.strip().splitlines():
        page.insert_text((40, y), line.strip(), fontsize=7)
        y += 11
    path = tmp_path / name
    doc.save(path)
    doc.close()
    return ingest(path, work=tmp_path / "w", rasterise=False).page(1)


def test_letter_spaced_heading_still_matches(tmp_path):
    """HDFC Bank's heading extracts as 'C O N S O L I D AT E D ...'. If this
    regresses, the bank document is silently lost."""
    spaced = _page(
        tmp_path,
        f"C O N S O L I D AT E D  P R O F I T  A N D  L O S S  A C C O U N T\n"
        f"Interest earned\nInterest expended\nOperating expenses\n{FIGURES}",
    )
    assert "consolidated-heading" in score_page(spaced, PL).reasons


def test_heading_at_the_end_of_the_page_scores_the_same(tmp_path):
    """That same heading extracts below the signature block. Position is never
    used as evidence, so the score must not depend on it."""
    items = f"Revenue from operations\nTotal income\nTotal expenses\n{FIGURES}"
    top = _page(tmp_path, f"Consolidated Statement of Profit and Loss\n{items}", "a.pdf")
    bottom = _page(tmp_path, f"{items}\nConsolidated Statement of Profit and Loss", "b.pdf")
    assert score_page(top, PL).score == score_page(bottom, PL).score


def test_standalone_statement_is_penalised(tmp_path):
    """The trap: a near-identical table a hundred pages earlier."""
    items = f"Revenue from operations\nTotal income\nTotal expenses\n{FIGURES}"
    consolidated = _page(tmp_path, f"Consolidated Statement of Profit and Loss\n{items}", "c.pdf")
    standalone = _page(tmp_path, f"Standalone Statement of Profit and Loss\n{items}", "s.pdf")
    assert score_page(standalone, PL).score < score_page(consolidated, PL).score


def test_bank_format_scores_without_any_schedule_iii_cue(tmp_path):
    """A Banking Regulation Act P&L contains none of the Schedule III line
    items. Without the bank aliases it scores near zero and is missed."""
    bank = _page(
        tmp_path,
        f"Consolidated Profit and Loss Account\nI INCOME\nInterest earned\n"
        f"Interest expended\nOperating expenses\nProvisions and contingencies\n{FIGURES}",
    )
    assert score_page(bank, PL).score >= 5.0


def test_function_wise_note_loses_to_the_real_statement(tmp_path):
    """Infosys note 2.27 quotes the heading verbatim and repeats the figures.
    It outscored the real P&L until the derived-presentation cue existed."""
    real = _page(
        tmp_path,
        f"Consolidated Statement of Profit and Loss\nRevenue from operations\n"
        f"Other income\nTotal income\nTotal expenses\nProfit before tax\n{FIGURES}",
        "real.pdf",
    )
    note = _page(
        tmp_path,
        f"2.27 Function-wise classification of Consolidated Statement of Profit and Loss\n"
        f"Revenue from operations\nCost of sales\nGross profit\nOperating expenses\n{FIGURES}",
        "note.pdf",
    )
    assert score_page(note, PL).score < score_page(real, PL).score


def test_prose_about_a_statement_is_not_a_statement(tmp_path):
    """An auditor's report quotes the heading repeatedly but has no figures."""
    prose = _page(
        tmp_path,
        "We have audited the Consolidated Balance Sheet of the Company\n"
        "and the Consolidated Statement of Profit and Loss for the year.",
    )
    assert score_page(prose, PL).score < 5.0
    assert any("figures" in r for r in score_page(prose, PL).reasons)


def test_locate_returns_nothing_rather_than_guessing(tmp_path):
    """A confident refusal beats a wrong answer: coverage is a metric."""
    doc = pymupdf.open()
    doc.new_page(width=595, height=842).insert_text((40, 60), "Notice of Annual General Meeting")
    path = tmp_path / "agm.pdf"
    doc.save(path)
    doc.close()
    result = locate(ingest(path, work=tmp_path / "w", rasterise=False))
    assert result.pages(PL) == []
    assert result.pages(BS) == []


# --------------------------------------------------------------------------
# Corpus: the stage B exit gate
# --------------------------------------------------------------------------

corpus = pytest.mark.skipif(
    not (PDF_DIR / "infy_fy24.pdf").exists(),
    reason="corpus not fetched; run scripts/fetch.py",
)


@pytest.fixture(scope="module")
def located() -> dict[str, dict[Statement, list[int]]]:
    out = {}
    for doc_id in EXPECTED:
        path = PDF_DIR / f"{doc_id}.pdf"
        if not path.exists():
            continue
        result = locate(ingest(path, rasterise=False))
        out[doc_id] = {PL: result.pages(PL), BS: result.pages(BS)}
    return out


@corpus
@pytest.mark.parametrize("doc_id", sorted(EXPECTED))
def test_statement_pages_match_hand_checked_expectations(located, doc_id):
    assert located[doc_id] == EXPECTED[doc_id]


@corpus
def test_exit_gate_at_least_seven_of_eight_documents(located):
    """The stage B gate. Stated as 7 of 8 because the bank filing was expected
    to be the acceptable miss; it is not, but the gate stays where it was set
    rather than being tightened after the fact to flatter the result."""
    correct = sum(1 for d, exp in EXPECTED.items() if located.get(d) == exp)
    assert correct >= 7, f"only {correct}/8 documents correct"


@corpus
def test_recall_is_total(located):
    """Recall matters more than precision here: a missed page loses every fact
    on it, while a spurious page costs one model call and is then dropped by
    stage 4."""
    missed = [
        (d, s, sorted(set(exp[s]) - set(located[d][s])))
        for d, exp in EXPECTED.items()
        for s in (PL, BS)
        if set(exp[s]) - set(located[d][s])
    ]
    assert not missed, f"pages missed: {missed}"


@corpus
def test_no_standalone_page_is_ever_returned(located):
    """Picking the standalone statement is a whole-document failure that still
    looks plausible, so it is checked separately from page equality."""
    for doc_id, pages in located.items():
        doc = ingest(PDF_DIR / f"{doc_id}.pdf", rasterise=False)
        for statement, numbers in pages.items():
            for number in numbers:
                squashed = "".join(
                    c for c in doc.page(number).text.lower() if c.isalnum()
                )
                assert "standaloneaccounts" not in squashed, f"{doc_id} p{number}"


@corpus
def test_cost_of_stage_three_stays_small(located):
    """The argument for not using a model here is partly token cost. If this
    number creeps up, that argument quietly stops being true."""
    total = sum(
        len(set(p[PL]) | set(p[BS])) for p in located.values()
    )
    assert total <= 30, f"{total} pages would be sent to stage 3"


@corpus
def test_expected_pages_agree_with_the_corpus_manifest():
    """sources.csv and the test must not drift apart - they are two records of
    the same hand-checking."""
    with (ROOT / "corpus" / "sources.csv").open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            spec = dict(p.split("=") for p in row["pages"].split(";"))
            for key, statement in (("pl", PL), ("bs", BS)):
                pages = [int(x) for x in spec[key].split("-")]
                recorded = list(range(pages[0], pages[-1] + 1))
                assert recorded == EXPECTED[row["doc_id"]][statement], row["doc_id"]
