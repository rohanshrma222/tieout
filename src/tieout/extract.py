"""Pipeline stages 3-6 in one call: read, verify, normalise, emit.

Thin on purpose. Each stage is its own module with its own tests; this is the
wiring, and the only logic it owns is the order of the stages and what happens
to a document that fails one of them (it is reported and the run continues —
a corpus run that aborts on document three tells you nothing about documents
four to eight).

Stage 1 and 2 are inside ``read.plan_document``, which ingests and locates
before any provider is called.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from . import corpus
from .cache import ReadCache
from .cost import CostLedger
from .emit import build_extraction
from .ingest import RASTER_DPI
from .normalise import NormaliseResult, normalise_report
from .ocr import OcrEngine
from .providers import Provider
from .read import DocumentReading, read_document
from .schema import Extraction
from .verify import VerifyReport, verify_reading

log = logging.getLogger(__name__)


@dataclass(slots=True)
class ExtractOutcome:
    """Everything one document produced, stage by stage.

    Kept whole rather than reduced to the extraction because a stage-by-stage
    record is what makes a miss diagnosable: a figure absent from the output
    was either never read (stage 3), not found on the page (stage 4) or had no
    units (stage 5), and those have different fixes.
    """

    doc_id: str
    reading: DocumentReading
    verify: VerifyReport
    normalise: NormaliseResult
    extraction: Extraction

    def summary(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "read": len(self.reading.facts),
            "anchored_at_read": self.reading.anchored_count,
            **{
                k: v
                for k, v in self.verify.summary().items()
                if k != "doc_id"
            },
            "emitted": len(self.extraction.facts),
            "high_confidence": self.normalise.summary()["high_confidence"],
            "units": self.extraction.document.source_units.value,
            "basis": self.extraction.document.basis.value,
            "coverage": round(self.extraction.coverage, 3),
        }


def extract_document(
    pdf_path: Path | str,
    *,
    provider: Provider,
    ledger: CostLedger | None = None,
    batch: str = "statement",
    work: Path | None = None,
    dpi: int = RASTER_DPI,
    max_pages: int = 2,
    pages_from: str = "locate",
    ocr: OcrEngine | None = None,
    cache: ReadCache | None = None,
) -> ExtractOutcome:
    pdf_path = Path(pdf_path)
    source = corpus.find(str(pdf_path))

    reading = read_document(
        pdf_path,
        provider=provider,
        ledger=ledger,
        batch=batch,
        work=work,
        dpi=dpi,
        max_pages=max_pages,
        cache=cache,
        pages_from=pages_from,
    )

    # read_document ingests internally; re-ingesting here is cheap (the text
    # layer is parsed, the rasters are cached by sha256) and avoids plumbing
    # the Document back out of stage 3 purely so stage 4 can hold it.
    from .ingest import ingest

    document = ingest(pdf_path, work=work, dpi=dpi, rasterise=False)

    report = verify_reading(
        reading,
        document,
        fiscal_year=source.fiscal_year if source else None,
        ocr=ocr,
        dpi=dpi,
    )
    normalised = normalise_report(report, document)

    extraction = build_extraction(
        doc_id=reading.doc_id,
        document=document,
        facts=normalised.facts,
        dropped=normalised.dropped,
        statement_pages=report.statement_pages,
        source_units=(
            normalised.units_index.document_units
            if normalised.units_index
            else None
        ),
        source=source,
    )

    return ExtractOutcome(
        doc_id=reading.doc_id,
        reading=reading,
        verify=report,
        normalise=normalised,
        extraction=extraction,
    )


__all__ = ["ExtractOutcome", "extract_document"]
