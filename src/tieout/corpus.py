"""Read corpus/sources.csv.

Stage 3 needs the company name and fiscal year to put in the prompt, and the
doc_id to key the output and the cost ledger by. Until now sources.csv was
only read by scripts/fetch.py and the tests; this is the shared loader, so
there is one definition of what a corpus row means.

The ``pages`` column (``bs=271-272;pl=273-274``) is the hand-made label set
from stage B. It is ground truth about page location, not about figures, and
``--pages labelled`` uses it to read the right pages even when stage 2 is
being changed underneath. ``evals/ground_truth.csv`` — the hand-labelled
figures — is a separate artefact built in stage E.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

from .schema import Statement

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ROOT / "corpus" / "sources.csv"
PDF_DIR = ROOT / "corpus" / "pdf"


@dataclass(frozen=True, slots=True)
class Source:
    doc_id: str
    company: str
    symbol: str
    fiscal_year: str
    url: str
    sha256: str
    pages: str
    role: str

    @property
    def pdf_path(self) -> Path:
        return PDF_DIR / f"{self.doc_id}.pdf"

    @property
    def labelled_pages(self) -> dict[Statement, list[int]]:
        """Parse the ``pages`` column into statement -> page numbers."""
        return parse_pages(self.pages)


_PREFIXES = {
    "bs": Statement.BALANCE_SHEET,
    "pl": Statement.PROFIT_AND_LOSS,
}


def parse_pages(spec: str) -> dict[Statement, list[int]]:
    """``'bs=271-272;pl=273'`` -> {BALANCE_SHEET: [271, 272], P&L: [273]}."""
    out: dict[Statement, list[int]] = {}
    for part in spec.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        prefix, _, value = part.partition("=")
        statement = _PREFIXES.get(prefix.strip().lower())
        if statement is None:
            raise ValueError(f"unknown statement prefix {prefix!r} in {spec!r}")
        pages: list[int] = []
        for piece in value.split(","):
            piece = piece.strip()
            if "-" in piece:
                lo, _, hi = piece.partition("-")
                pages.extend(range(int(lo), int(hi) + 1))
            elif piece:
                pages.append(int(piece))
        out[statement] = pages
    return out


def load(path: Path | None = None) -> list[Source]:
    path = path or SOURCES
    with path.open(newline="", encoding="utf-8") as fh:
        return [Source(**row) for row in csv.DictReader(fh)]


def by_id(path: Path | None = None) -> dict[str, Source]:
    return {source.doc_id: source for source in load(path)}


def find(doc_id_or_path: str, path: Path | None = None) -> Source | None:
    """Look a source up by doc_id, or by the stem of a PDF path.

    So the CLI can take either ``read infy_fy24`` or
    ``read corpus/pdfs/infy_fy24.pdf`` and still find the metadata.
    """
    stem = Path(doc_id_or_path).stem
    sources = by_id(path)
    return sources.get(doc_id_or_path) or sources.get(stem)
