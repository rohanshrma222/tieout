"""Stage A tests: the corpus manifest.

corpus/sources.csv is the only record of what the eval was run against, since
the PDFs are not committed. These tests run on a clean clone with no PDFs and
no network - they check the manifest is well-formed, not that it downloads.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from tieout.schema import DocumentMeta

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "corpus" / "sources.csv"

EXPECTED_COLUMNS = [
    "doc_id",
    "company",
    "symbol",
    "fiscal_year",
    "url",
    "sha256",
    "pages",
    "role",
]


@pytest.fixture(scope="module")
def rows() -> list[dict[str, str]]:
    with SOURCES.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_corpus_has_eight_documents(rows):
    assert len(rows) == 8


def test_columns_are_exactly_as_expected(rows):
    assert list(rows[0].keys()) == EXPECTED_COLUMNS


def test_doc_ids_are_unique(rows):
    ids = [r["doc_id"] for r in rows]
    assert len(set(ids)) == len(ids)


def test_doc_ids_match_the_schema_pattern(rows):
    """doc_id is the join key to evals/ground_truth.csv, so it has to satisfy
    the same constraint DocumentMeta enforces."""
    pattern = re.compile(r"^[a-z0-9_]+$")
    for r in rows:
        assert pattern.match(r["doc_id"]), r["doc_id"]


def test_every_document_has_a_recorded_checksum(rows):
    """Without this, fetch.py cannot tell a replaced PDF from the right one."""
    for r in rows:
        assert re.fullmatch(r"[0-9a-f]{64}", r["sha256"]), r["doc_id"]


def test_checksums_are_distinct(rows):
    digests = [r["sha256"] for r in rows]
    assert len(set(digests)) == len(digests), "the same PDF is listed twice"


def test_urls_are_https(rows):
    for r in rows:
        assert r["url"].startswith("https://"), r["doc_id"]


def test_fiscal_years_are_well_formed(rows):
    for r in rows:
        assert re.fullmatch(r"FY\d{4}", r["fiscal_year"]), r["doc_id"]


def test_every_document_states_which_failure_it_targets(rows):
    """The corpus is chosen for diversity of failure, not convenience. If a
    document cannot say what it is here to break, it does not belong."""
    for r in rows:
        assert len(r["role"]) > 40, f"{r['doc_id']}: role is too thin to be a reason"


def test_candidate_statement_pages_are_parseable(rows):
    """The `pages` column holds heading-derived candidate pages, used as the
    starting point for stage B's hand-checked expectations."""
    for r in rows:
        parts = dict(p.split("=") for p in r["pages"].split(";"))
        assert set(parts) == {"bs", "pl"}, r["doc_id"]
        for spec in parts.values():
            pages = [int(x) for x in spec.split("-")]
            assert all(p >= 1 for p in pages), r["doc_id"]
            assert pages == sorted(pages), r["doc_id"]


def test_corpus_covers_the_intended_range_of_failures(rows):
    """Not a style check: if the corpus drifts back to eight clean large-caps,
    the eval stops being informative and this test is the thing that notices."""
    blob = " ".join(r["role"] for r in rows).lower()
    for trait in ["bank", "nbfc", "lakh", "million", "segment", "restated", "subsidiar"]:
        assert trait in blob, f"no document in the corpus targets: {trait}"


def test_units_are_not_all_the_same_scale(rows):
    blob = " ".join(r["role"] for r in rows).lower()
    assert sum(u in blob for u in ("crore", "lakh", "million")) == 3


def test_pdfs_are_not_committed():
    """Public documents, but committing 90 MB of them helps nobody."""
    assert not list((ROOT / "corpus").glob("*.pdf"))
    gitignore = (ROOT / "corpus" / ".gitignore").read_text(encoding="utf-8")
    assert "*.pdf" in gitignore


@pytest.mark.parametrize("doc_id", ["infy_fy24", "hdfcbank_fy24", "veto_fy24"])
def test_manifest_rows_satisfy_document_meta(rows, doc_id):
    """A manifest row must be able to become a DocumentMeta, or stage 6 cannot
    emit it."""
    import datetime as dt

    row = next(r for r in rows if r["doc_id"] == doc_id)
    year = int(row["fiscal_year"][2:])
    meta = DocumentMeta(
        doc_id=row["doc_id"],
        company=row["company"],
        fiscal_year=row["fiscal_year"],
        period_end=dt.date(year, 3, 31),
        basis="consolidated",
        source_units="INR_crore",
        source_file=f"{row['doc_id']}.pdf",
        sha256=row["sha256"],
        page_count=100,
    )
    assert meta.doc_id == doc_id
