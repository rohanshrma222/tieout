"""Stage F: show a figure in its place on the page.

``highlight`` draws a citation's box and renders the page; ``app`` serves it.
They are separate so the drawing can be tested, and screenshotted, without
starting a server.

The viewer imports nothing from the extraction path except the frozen schema.
It reads the JSON that was emitted and renders it; it cannot change a figure,
a box or a confidence, which is what makes it usable as evidence rather than
as a second opinion.
"""

from .highlight import Style, render, write

__all__ = ["Style", "render", "write"]
