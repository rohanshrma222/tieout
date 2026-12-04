"""Draw a citation's bounding box on its page and render it to PNG.

Stage F's one job is to make the citation claim visceral rather than abstract.
A JSON field saying ``page 273`` asks a reader to take it on trust; a page
image with a box around the figure does not, and the difference is the whole
reason this stage exists.

Nothing here derives or adjusts a box. It takes the box the output already
carries and draws exactly that. If the box is wrong, the picture is wrong in
the same way and a reader sees it immediately — which is the point of showing
it, and the reason the viewer is not allowed to be clever about placement.

Kept separate from the FastAPI app so the drawing is testable without a
server, and so a screenshot for ``docs/`` can be produced from a script.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pymupdf as fitz

from ..schema import BBox

#: Readable on a laptop screen without being a 3 MB PNG per view.
VIEW_DPI = 150

#: A crop margin in multiples of the box's own height. Three lines of context
#: above and below is enough to see the row label and the neighbouring rows,
#: which is what tells a reader the box is on the right line.
CROP_MARGIN_LINES = 3.0


@dataclass(frozen=True, slots=True)
class Style:
    """How the box is drawn.

    ``rgb`` is pymupdf's 0-1 float triple, not 0-255. Red by default and not
    configurable per call from the app: one colour everywhere means a reader
    never has to ask what a colour signifies.
    """

    rgb: tuple[float, float, float] = (0.85, 0.1, 0.1)
    width: float = 1.2
    #: Points of slack around the glyphs, so the stroke sits beside the
    #: characters rather than through them.
    pad: float = 1.5


def absolute(bbox: BBox, page_width: float, page_height: float) -> fitz.Rect:
    """Fractional box -> points on the page.

    The inverse of ``BBox.from_absolute``. It lives here rather than on the
    schema because the schema is the frozen output contract and rendering is
    not part of it.
    """
    return fitz.Rect(
        bbox.x0 * page_width,
        bbox.y0 * page_height,
        bbox.x1 * page_width,
        bbox.y1 * page_height,
    )


def render(
    pdf_path: Path | str,
    page_number: int,
    bbox: BBox | None = None,
    *,
    dpi: int = VIEW_DPI,
    crop: bool = False,
    style: Style | None = None,
) -> bytes:
    """One page as PNG bytes, with ``bbox`` outlined if there is one.

    ``bbox`` is optional because a dropped fact has no box — that is what being
    dropped means — and the page is still worth showing. A viewer that could
    only display successes would be a demo of the happy path.

    ``crop`` narrows the image to the box's own band plus a few lines of
    context, which is what a screenshot wants: a full A4 page scaled to fit a
    figure makes the figure illegible, and the thing being demonstrated is
    that you can read it.
    """
    style = style or Style()
    page_number = int(page_number)

    with fitz.open(Path(pdf_path)) as doc:
        if not 1 <= page_number <= doc.page_count:
            raise IndexError(
                f"page {page_number} out of range for {Path(pdf_path).name} "
                f"(1..{doc.page_count})"
            )
        page = doc[page_number - 1]
        clip: fitz.Rect | None = None

        if bbox is not None:
            rect = absolute(bbox, page.rect.width, page.rect.height)
            page.draw_rect(
                fitz.Rect(
                    rect.x0 - style.pad,
                    rect.y0 - style.pad,
                    rect.x1 + style.pad,
                    rect.y1 + style.pad,
                ),
                color=style.rgb,
                width=style.width,
            )
            if crop:
                clip = _crop_rect(rect, page.rect)
        elif crop:
            # No box to crop around. Showing the whole page is the honest
            # fallback: cropping to a guess would invent a location for a
            # figure whose location is exactly what could not be established.
            clip = None

        pixmap = page.get_pixmap(dpi=dpi, clip=clip)
        return pixmap.tobytes("png")


def _crop_rect(rect: fitz.Rect, page_rect: fitz.Rect) -> fitz.Rect:
    """The box's band, plus context, clamped to the page.

    Full page width rather than a tight crop around the figure: a statement
    row is a label on the left and figures on the right, and a crop that keeps
    only the figure throws away the one thing that proves it is the right row.
    """
    margin = max(rect.height, 6.0) * CROP_MARGIN_LINES
    return fitz.Rect(
        page_rect.x0,
        max(page_rect.y0, rect.y0 - margin),
        page_rect.x1,
        min(page_rect.y1, rect.y1 + margin),
    )


def write(
    path: Path | str,
    pdf_path: Path | str,
    page_number: int,
    bbox: BBox | None = None,
    **kwargs,
) -> Path:
    """``render`` to a file. Used by the screenshot script and the tests."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render(pdf_path, page_number, bbox, **kwargs))
    return path


__all__ = ["CROP_MARGIN_LINES", "Style", "VIEW_DPI", "absolute", "render", "write"]
