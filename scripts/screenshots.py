"""Regenerate the citation images in docs/.

    uv run python scripts/screenshots.py --run work/stage-d

These are the page renders the viewer serves at
``/page/<doc>/<page>.png?field=...&crop=1`` — the same function, the same
boxes — written to files so the README can show them without a reader
starting a server. They are not browser screenshots: there is no browser
automation in this environment, and faking the chrome around an image would
be decoration pretending to be evidence.

Three images, chosen the way plan.md stage F asks: one clean success and two
failures. Two, rather than the one the plan asks for, because the second was
found by looking at the first draft of these images — which is the argument
for rendering them at all. A page of only successes is the least believable
thing a project like this can publish.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tieout import corpus  # noqa: E402
from tieout.schema import Extraction, Field13  # noqa: E402
from tieout.viewer.highlight import write  # noqa: E402

DOCS = ROOT / "docs"


@dataclass(frozen=True, slots=True)
class Shot:
    name: str
    doc_id: str
    field: Field13
    why: str


SHOTS = (
    Shot(
        "citation-clean",
        "infy_fy24",
        Field13.REVENUE_FROM_OPERATIONS,
        "the control document: a clean Schedule III statement in crore, with "
        "the figure boxed on the row that names it",
    ),
    Shot(
        "failure-adjacent-row",
        "hdfcbank_fy24",
        Field13.PROFIT_FOR_THE_YEAR,
        "the second failure, and the more uncomfortable one: a Banking "
        "Regulation Act statement where the figure read is 'Net Profit before "
        "minorities' interest' and the Schedule III analogue is the row below "
        "it, 'attributable to the group'. Both verify, because both are "
        "printed; the box is drawn exactly where the output claims. Only a "
        "label distinguishes them",
    ),
    Shot(
        "failure-prior-year-column",
        "veto_fy24",
        Field13.TOTAL_BORROWINGS,
        "the failure: the figure is on the page, in the right row, in the "
        "wrong year's column. Anchoring cannot catch this because the "
        "characters really are there; the geometry can, and does",
    ),
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, default=ROOT / "work" / "stage-d")
    parser.add_argument("--out", type=Path, default=DOCS)
    parser.add_argument("--dpi", type=int, default=200)
    args = parser.parse_args(argv)

    written = 0
    for shot in SHOTS:
        path = args.run / f"{shot.doc_id}.json"
        if not path.exists():
            print(f"no extraction at {path}", file=sys.stderr)
            return 2
        extraction = Extraction.model_validate_json(path.read_text(encoding="utf-8"))
        fact = next((f for f in extraction.facts if f.field is shot.field), None)
        if fact is None:
            print(f"{shot.doc_id} has no {shot.field.value}", file=sys.stderr)
            return 2

        source = corpus.find(shot.doc_id)
        if source is None or not source.pdf_path.is_file():
            print(
                f"no PDF for {shot.doc_id}; run scripts/fetch.py",
                file=sys.stderr,
            )
            return 2

        out = write(
            args.out / f"{shot.name}.png",
            source.pdf_path,
            fact.citation.page,
            fact.citation.bbox,
            dpi=args.dpi,
            crop=True,
        )
        written += 1
        print(
            f"{out.relative_to(ROOT)}  {shot.doc_id} "
            f"{shot.field.value} p{fact.citation.page} "
            f"{fact.value_as_printed} ({fact.citation.column.value})"
        )
        print(f"    {shot.why}")

    print(f"\n{written} image(s) in {args.out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
