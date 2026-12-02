"""Pipeline stage 1 - ingest.

Turns a PDF on disk into the three things every later stage needs:

  1. a sha256, so an extraction can be pinned to exact bytes;
  2. a per-page text layer with word-level coordinates, which is what makes
     pipeline stage 4's verification possible at all;
  3. a 200 DPI raster per page, which is what the model in stage 3 looks at.

Everything is cached on disk under the work directory, keyed by sha256, because
rasterising a 300-page annual report takes long enough to be annoying to repeat
and the bytes never change.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf as fitz

log = logging.getLogger(__name__)

RASTER_DPI = 200
"""200 DPI is the stage-A default. plan.md section 9 keeps "does 150 DPI lose
accuracy?" as an open question - it is a cheap experiment, so the value is a
module constant and a CLI flag rather than a literal buried in a call."""

_CHUNK = 1 << 20


# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Word:
    """One word from the text layer, with its absolute rectangle in PDF points."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float

    def as_rect(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x1, self.y1)


@dataclass(frozen=True, slots=True)
class Page:
    """One page's text layer. ``number`` is 1-indexed, matching citations."""

    number: int
    width: float
    height: float
    text: str
    words: tuple[Word, ...] = ()

    @property
    def has_text_layer(self) -> bool:
        """False for an image-only page, which is the scanned document in the
        corpus. Stage 4 falls back to OCR for those."""
        return len(self.text.strip()) >= 20


@dataclass(slots=True)
class Document:
    path: Path
    sha256: str
    page_count: int
    pages: list[Page] = field(default_factory=list)
    raster_dir: Path | None = None

    def page(self, number: int) -> Page:
        """1-indexed page access, so call sites read like citations do."""
        if not 1 <= number <= self.page_count:
            raise IndexError(
                f"page {number} out of range for {self.path.name} "
                f"(1..{self.page_count})"
            )
        return self.pages[number - 1]

    @property
    def text_layer_pages(self) -> int:
        return sum(1 for p in self.pages if p.has_text_layer)

    def raster_path(self, number: int) -> Path:
        if self.raster_dir is None:
            raise RuntimeError("rasters have not been rendered for this document")
        return self.raster_dir / f"page-{number:04d}.png"


# --------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    """Streamed, because corpus PDFs run to tens of megabytes."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def work_dir(root: Path | str | None = None) -> Path:
    import os

    base = Path(
        root
        or os.environ.get("TIEOUT_WORK_DIR")
        or Path.cwd() / "work"
    )
    base.mkdir(parents=True, exist_ok=True)
    return base


def ingest(
    pdf_path: Path | str,
    *,
    work: Path | str | None = None,
    dpi: int = RASTER_DPI,
    rasterise: bool = True,
    pages: list[int] | None = None,
) -> Document:
    """Read a PDF's text layer and (optionally) rasterise its pages.

    ``pages`` restricts rasterisation to specific 1-indexed pages. The text
    layer is always read in full - it is cheap, and pipeline stage 2 needs
    every page to score them against each other.
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"no such PDF: {pdf_path}")

    digest = sha256_file(pdf_path)
    cache = work_dir(work) / digest
    cache.mkdir(parents=True, exist_ok=True)

    with fitz.open(pdf_path) as doc:
        page_count = doc.page_count
        parsed = [_read_page(doc[i], i + 1) for i in range(page_count)]

        document = Document(
            path=pdf_path,
            sha256=digest,
            page_count=page_count,
            pages=parsed,
        )

        if rasterise:
            raster_dir = cache / f"rasters-{dpi}dpi"
            raster_dir.mkdir(parents=True, exist_ok=True)
            document.raster_dir = raster_dir
            wanted = pages or list(range(1, page_count + 1))
            _rasterise(doc, document, wanted, dpi)

    _write_manifest(cache, document, dpi=dpi)
    return document


def _read_page(page: "fitz.Page", number: int) -> Page:
    words = tuple(
        Word(text=w[4], x0=w[0], y0=w[1], x1=w[2], y1=w[3])
        for w in page.get_text("words")
    )
    return Page(
        number=number,
        width=page.rect.width,
        height=page.rect.height,
        text=page.get_text("text"),
        words=words,
    )


def _rasterise(
    doc: "fitz.Document", document: Document, wanted: list[int], dpi: int
) -> None:
    rendered = skipped = 0
    for number in wanted:
        out = document.raster_path(number)
        if out.exists() and out.stat().st_size > 0:
            skipped += 1
            continue
        pix = doc[number - 1].get_pixmap(dpi=dpi)
        pix.save(out)
        rendered += 1
    log.info(
        "rastered %s: %d rendered, %d already cached at %d DPI",
        document.path.name,
        rendered,
        skipped,
        dpi,
    )


def _write_manifest(cache: Path, document: Document, *, dpi: int) -> None:
    """A small human-readable record of what stage 1 saw, next to the cache.

    Written mostly so that "ingest ran and found 2 of 284 pages with a text
    layer" is recoverable later without re-running anything.
    """
    manifest = {
        "source_file": document.path.name,
        "sha256": document.sha256,
        "page_count": document.page_count,
        "pages_with_text_layer": document.text_layer_pages,
        "raster_dpi": dpi,
        "page_dimensions_pts": [
            {"page": p.number, "width": round(p.width, 1), "height": round(p.height, 1)}
            for p in document.pages[:1]
        ],
    }
    (cache / "ingest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


__all__ = ["Document", "Page", "Word", "ingest", "sha256_file", "work_dir", "RASTER_DPI"]
