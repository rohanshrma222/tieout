"""A small FastAPI app that shows each emitted figure in its place on the page.

    uv run python -m tieout view --run work/stage-d

Three routes and no database. It reads the JSON a run emitted and renders the
pages that JSON points at; it has no access to the extraction path and cannot
change a figure, a box or a confidence. That is deliberate — a viewer that
could adjust what it displays would be a second opinion rather than evidence.

The one piece of judgement it does exercise is refusing to flatter the run it
is showing. If the facts came from the offline stub, every page says so in a
banner, because a screenshot of this viewer is going into a README and a
reader has no way to tell a stub's figure from a model's by looking at it.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response

from .. import corpus
from ..report import _FREE_MODELS
from ..schema import Confidence, Extraction, Field13
from .highlight import VIEW_DPI, render

_NOT_EXTRACTIONS = frozenset({"cost.json", "run.json"})

_CSS = """
:root { color-scheme: light dark; }
body { font: 15px/1.55 ui-sans-serif, system-ui, -apple-system, sans-serif;
       margin: 0 auto; max-width: 62rem; padding: 2rem 1.25rem 4rem; }
h1, h2 { line-height: 1.2; }
h1 { font-size: 1.5rem; margin-bottom: .25rem; }
a { color: inherit; }
table { border-collapse: collapse; width: 100%; margin: 1rem 0; }
th, td { text-align: left; padding: .4rem .6rem; border-bottom: 1px solid #8884; }
th { font-weight: 600; font-size: .82rem; text-transform: uppercase;
     letter-spacing: .04em; opacity: .7; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
.banner { border-left: 3px solid #d4761a; background: #d4761a1a;
          padding: .8rem 1rem; margin: 1rem 0 1.5rem; border-radius: 0 4px 4px 0; }
.tag { display: inline-block; font-size: .72rem; padding: .1rem .45rem;
       border-radius: 3px; border: 1px solid #8886; margin-right: .3rem; }
.high { border-color: #2e7d32; color: #2e7d32; }
.medium { border-color: #b26a00; color: #b26a00; }
.low, .dropped { border-color: #c62828; color: #c62828; }
img { max-width: 100%; border: 1px solid #8884; border-radius: 4px;
      display: block; margin: 1rem 0; background: #fff; }
.muted { opacity: .7; font-size: .9rem; }
.snippet { font-family: ui-monospace, monospace; font-size: .85rem; }
"""


@dataclass(frozen=True, slots=True)
class Run:
    """One directory of emitted extractions, plus where its PDFs live."""

    extractions: dict[str, Extraction]
    models: tuple[str, ...]
    directory: Path

    @property
    def is_stub(self) -> bool:
        """Whether no real model call produced any of these figures."""
        return bool(self.models) and all(m in _FREE_MODELS for m in self.models)

    def pdf_path(self, doc_id: str) -> Path | None:
        source = corpus.find(doc_id)
        if source is None or not source.pdf_path.is_file():
            return None
        return source.pdf_path


def load_run(run_dir: Path | str) -> Run:
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise FileNotFoundError(f"no run directory at {run_dir}")

    extractions: dict[str, Extraction] = {}
    for path in sorted(run_dir.glob("*.json")):
        if path.name in _NOT_EXTRACTIONS:
            continue
        extraction = Extraction.model_validate_json(path.read_text(encoding="utf-8"))
        extractions[extraction.document.doc_id] = extraction

    models: tuple[str, ...] = ()
    cost_path = run_dir / "cost.json"
    if cost_path.exists():
        ledger = json.loads(cost_path.read_text(encoding="utf-8"))
        models = tuple(
            sorted({c.get("model", "") for c in ledger.get("calls", [])})
        )
    return Run(extractions=extractions, models=models, directory=run_dir)


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def _page(title: str, body: str, run: Run) -> HTMLResponse:
    banner = ""
    if run.is_stub:
        banner = (
            '<p class="banner"><strong>These figures came from the offline '
            "stub, not from a model.</strong> The boxes are real — they are "
            "derived from the page's own text layer, which is the entire "
            "point of the pipeline — but the figures inside them were not "
            "read by a model, because no API credential was available. Do not "
            "read any of this as an accuracy result.</p>"
        )
    return HTMLResponse(
        f"<!doctype html><html lang=en><head><meta charset=utf-8>"
        f"<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)} · tieout</title><style>{_CSS}</style>"
        f"</head><body>{banner}{body}</body></html>"
    )


def _confidence_tag(confidence: Confidence) -> str:
    return f'<span class="tag {confidence.value}">{confidence.value}</span>'


def _flags(flags: list) -> str:
    return "".join(f'<span class="tag">{html.escape(f.value)}</span>' for f in flags)


def create_app(run_dir: Path | str = Path("work") / "run") -> FastAPI:
    run = load_run(run_dir)
    app = FastAPI(title="tieout viewer", docs_url=None, redoc_url=None)

    def _extraction(doc_id: str) -> Extraction:
        try:
            return run.extractions[doc_id]
        except KeyError:
            raise HTTPException(404, f"no extraction for {doc_id!r}") from None

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        rows = []
        for doc_id, extraction in sorted(run.extractions.items()):
            meta = extraction.document
            high = sum(1 for f in extraction.facts if f.confidence is Confidence.HIGH)
            rows.append(
                f"<tr><td><a href='/doc/{doc_id}'>{html.escape(meta.company)}</a>"
                f"<div class=muted>{doc_id} · {meta.fiscal_year} · "
                f"{meta.basis.value} · {meta.source_units.value}</div></td>"
                f"<td class=num>{len(extraction.facts)}</td>"
                f"<td class=num>{high}</td>"
                f"<td class=num>{len(extraction.dropped)}</td></tr>"
            )
        return _page(
            "tieout",
            "<h1>tieout</h1><p class=muted>Every figure below is shown where it "
            "is printed. Click one to see the box drawn on the page.</p>"
            "<table><tr><th>Document</th><th>Figures</th><th>High</th>"
            f"<th>Dropped</th></tr>{''.join(rows)}</table>"
            f"<p class=muted>Run: <code>{html.escape(str(run.directory))}</code></p>",
            run,
        )

    @app.get("/doc/{doc_id}", response_class=HTMLResponse)
    def document(doc_id: str) -> HTMLResponse:
        extraction = _extraction(doc_id)
        rows = []
        for fact in extraction.facts:
            rows.append(
                f"<tr><td><a href='/fact/{doc_id}/{fact.field.value}'>"
                f"{html.escape(fact.field.label)}</a></td>"
                f"<td class=num>{html.escape(fact.value_as_printed)}</td>"
                f"<td class=num>{fact.citation.page}</td>"
                f"<td>{fact.citation.column.value.replace('_', ' ')}</td>"
                f"<td>{_confidence_tag(fact.confidence)}{_flags(fact.flags)}</td></tr>"
            )
        dropped = "".join(
            f"<tr><td>{html.escape(d.field.label)}</td>"
            f"<td class=num>{html.escape(d.value_as_printed)}</td>"
            f"<td class=num>{d.page}</td>"
            f"<td colspan=2><span class='tag dropped'>{d.reason}</span> "
            f"{html.escape(d.detail or '')}</td></tr>"
            for d in extraction.dropped
        )
        dropped_section = (
            "<h2>Dropped</h2><p class=muted>Figures the model returned that "
            "could not be found on the page. They are recorded rather than "
            "discarded: a dropped figure that was actually correct is a false "
            "negative, and the cost of this design is measured there.</p>"
            f"<table>{dropped}</table>"
            if dropped
            else ""
        )
        meta = extraction.document
        return _page(
            meta.company,
            f"<p class=muted><a href='/'>&larr; all documents</a></p>"
            f"<h1>{html.escape(meta.company)}</h1>"
            f"<p class=muted>{meta.fiscal_year} · {meta.basis.value} · "
            f"reported in {meta.source_units.value} · {meta.page_count} pages</p>"
            "<table><tr><th>Field</th><th>As printed</th><th>Page</th>"
            f"<th>Column</th><th></th></tr>{''.join(rows)}</table>"
            f"{dropped_section}",
            run,
        )

    @app.get("/fact/{doc_id}/{field}", response_class=HTMLResponse)
    def fact_view(doc_id: str, field: str) -> HTMLResponse:
        extraction = _extraction(doc_id)
        try:
            field13 = Field13(field)
        except ValueError:
            raise HTTPException(404, f"no such field {field!r}") from None
        found = next((f for f in extraction.facts if f.field is field13), None)
        if found is None:
            raise HTTPException(404, f"{doc_id} has no {field}")

        missing = run.pdf_path(doc_id) is None
        image = (
            "<p class=banner>The PDF is not on disk, so the page cannot be "
            "rendered. Corpus PDFs are not committed — run "
            "<code>scripts/fetch.py</code>.</p>"
            if missing
            else f"<img alt='page {found.citation.page} with the figure boxed' "
            f"src='/page/{doc_id}/{found.citation.page}.png"
            f"?field={field13.value}&crop=1'>"
            f"<p class=muted><a href='/page/{doc_id}/{found.citation.page}.png"
            f"?field={field13.value}'>the whole page</a></p>"
        )
        return _page(
            found.field.label,
            f"<p class=muted><a href='/doc/{doc_id}'>&larr; "
            f"{html.escape(extraction.document.company)}</a></p>"
            f"<h1>{html.escape(found.field.label)}</h1>"
            f"<p><strong>{html.escape(found.value_as_printed)}</strong> "
            f"{found.units_as_printed.value} · page {found.citation.page} · "
            f"{found.citation.column.value.replace('_', ' ')} column "
            f"{_confidence_tag(found.confidence)}{_flags(found.flags)}</p>"
            f"{image}"
            f"<p class=snippet>{html.escape(found.citation.snippet)}</p>"
            f"<p class=muted>Normalised to "
            f"{found.value_normalised:,.2f} absolute rupees"
            f"{' per share' if found.field.value.endswith('per_share') else ''}.</p>",
            run,
        )

    @app.get("/page/{doc_id}/{page}.png")
    def page_image(
        doc_id: str, page: int, field: str | None = None, crop: int = 0
    ) -> Response:
        extraction = _extraction(doc_id)
        pdf = run.pdf_path(doc_id)
        if pdf is None:
            raise HTTPException(404, f"no PDF on disk for {doc_id}")

        bbox = None
        if field:
            found = next(
                (f for f in extraction.facts if f.field.value == field), None
            )
            if found is not None and found.citation.page == page:
                bbox = found.citation.bbox

        png = render(pdf, page, bbox, dpi=VIEW_DPI, crop=bool(crop))
        return Response(
            png,
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    return app


__all__ = ["Run", "create_app", "load_run"]
