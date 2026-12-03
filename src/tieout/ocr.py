"""OCR fallback for a page with no text layer.

Pipeline stage 4 verifies a figure by finding its printed characters in the
page's text layer. A scanned filing has no text layer, so there is nothing to
search and every figure on it would be dropped — correct behaviour, but it
reduces coverage to zero on exactly the documents a human finds hardest.

So the fallback: rasterise the page, run OCR, and treat the OCR words as the
text layer. The engine is injected rather than imported at module scope for
two reasons. Tesseract is a system binary, not a Python package, so a clean
clone must still be able to import and test this. And a fake engine in a test
can return words with known boxes, which is the only way to exercise the
fallback's logic deterministically.

**Unexercised against a real scan.** plan.md's corpus has no scanned filing
(stage A looked and did not find one that was also consolidated and recent),
so this path has been tested with a synthetic engine and never with
Tesseract on a real page. That is recorded here rather than in a commit
message because it is the kind of claim a reader will want to check.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol, runtime_checkable

from .ingest import Page, Word

log = logging.getLogger(__name__)

#: OCR word boxes come back in pixels at the raster's DPI; the text layer is in
#: PDF points. Scaling is done here so everything downstream — anchoring,
#: bboxes, column resolution — works in one coordinate system.
DEFAULT_DPI = 200


@runtime_checkable
class OcrEngine(Protocol):
    """Anything that can turn a page image into words with pixel boxes."""

    name: str

    def words(self, image_path: Path) -> tuple[tuple[str, float, float, float, float], ...]:
        """Return ``(text, x0, y0, x1, y1)`` per word, in image pixels."""
        ...


class TesseractEngine:
    """pytesseract adapter. Imported lazily, so its absence is not an error."""

    name = "tesseract"

    def __init__(self, *, lang: str = "eng", config: str = "--psm 6") -> None:
        # psm 6 — "assume a single uniform block of text" — because a financial
        # statement is a table and the default page-segmentation mode reorders
        # columns, which destroys the row structure anchoring depends on.
        self.lang = lang
        self.config = config

    def words(
        self, image_path: Path
    ) -> tuple[tuple[str, float, float, float, float], ...]:
        import pytesseract  # noqa: PLC0415 - optional dependency
        from PIL import Image  # noqa: PLC0415

        with Image.open(image_path) as image:
            data = pytesseract.image_to_data(
                image,
                lang=self.lang,
                config=self.config,
                output_type=pytesseract.Output.DICT,
            )

        out: list[tuple[str, float, float, float, float]] = []
        for text, left, top, width, height in zip(
            data["text"], data["left"], data["top"], data["width"], data["height"]
        ):
            if not str(text).strip():
                continue
            out.append(
                (
                    str(text),
                    float(left),
                    float(top),
                    float(left) + float(width),
                    float(top) + float(height),
                )
            )
        return tuple(out)


def available_engine() -> OcrEngine | None:
    """A Tesseract engine if the binary and the bindings are both present.

    Returns None rather than raising: a missing OCR engine must degrade to
    "this scanned page's figures get dropped", never to a crashed run.
    """
    try:
        import pytesseract  # noqa: PLC0415

        pytesseract.get_tesseract_version()
    except Exception as exc:  # pragma: no cover - depends on the host
        log.info("no OCR engine available: %s", exc)
        return None
    return TesseractEngine()


def ocr_page(
    page: Page,
    image_path: Path,
    engine: OcrEngine,
    *,
    dpi: int = DEFAULT_DPI,
) -> Page:
    """A copy of ``page`` whose words come from OCR, in PDF points.

    The page number, width and height are kept from the PDF so a bbox derived
    from OCR words is in the same fractional space as one derived from the text
    layer. A reader clicking a citation cannot tell which path produced it, and
    should not have to.
    """
    scale = 72.0 / float(dpi)
    words = tuple(
        Word(text=text, x0=x0 * scale, y0=y0 * scale, x1=x1 * scale, y1=y1 * scale)
        for text, x0, y0, x1, y1 in engine.words(Path(image_path))
    )
    text = " ".join(w.text for w in words)
    return Page(
        number=page.number,
        width=page.width,
        height=page.height,
        text=text,
        words=words,
    )


__all__ = ["DEFAULT_DPI", "OcrEngine", "TesseractEngine", "available_engine", "ocr_page"]
