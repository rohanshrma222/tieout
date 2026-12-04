"""Render the statement pages to read while labelling, nothing more.

    uv run python evals/label_pages.py --doc infy_fy24 --doc veto_fy24

Hand-labelling fifty figures is the long pole of stage E, and most of that
time goes on navigation: a 668-page annual report opens at page 1 and the
consolidated P&L is on page 528. This writes the pages that matter to
``work/labelling/`` at a DPI you can actually read, so the job is "look at
eight images and type what they say" rather than "scroll".

What it deliberately does not do
--------------------------------

It prints no figures, no units and no year columns. Every one of those is a
*label*, and anything this repo derived cannot be allowed near one:
pre-filling the units would score stage 5 against itself, and naming the
current-year column would do the same to stage 4's geometry. The labeller
reads the page.

The pages come from the ``pages`` column of ``corpus/sources.csv``, which was
confirmed by eye in stage B, and not from running stage 2 now. Those are
labels; stage 2's live output is a prediction, and a prediction must not
choose which page a labeller reads — they would inherit its mistakes and then
the locator would be scored against them.

So the page numbers in the filenames are a convenience, not an authority. The
heading on the page is the authority: if an image is not the *consolidated*
statement it claims to be, that is a finding and belongs in the sheet's
``notes`` column rather than being worked around.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tieout import corpus  # noqa: E402
from tieout.ingest import ingest  # noqa: E402
from tieout.schema import Statement  # noqa: E402

#: Higher than the pipeline's own raster DPI. The model reads a resized image;
#: a person reads this one, and a five-figure number in a statement footnote
#: at 200 DPI is a guess.
LABEL_DPI = 300

OUT = ROOT / "work" / "labelling"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--doc",
        action="append",
        default=None,
        metavar="DOC_ID",
        help="restrict to one document; repeatable (default: all of them)",
    )
    parser.add_argument(
        "--statement",
        choices=[s.value for s in Statement],
        default=None,
        help="only one statement's pages (default: both)",
    )
    parser.add_argument("--dpi", type=int, default=LABEL_DPI)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)

    sources = corpus.load()
    if args.doc:
        wanted = set(args.doc)
        sources = [s for s in sources if s.doc_id in wanted]
        unknown = wanted - {s.doc_id for s in sources}
        if unknown:
            print(f"unknown doc_id(s): {sorted(unknown)}", file=sys.stderr)
            return 2
    if not sources:
        print("no documents selected", file=sys.stderr)
        return 2

    args.out.mkdir(parents=True, exist_ok=True)
    written = 0
    missing: list[str] = []

    for source in sources:
        if not source.pdf_path.is_file():
            missing.append(source.doc_id)
            continue
        wanted_pages = source.labelled_pages
        if args.statement:
            statement = Statement(args.statement)
            wanted_pages = {statement: wanted_pages.get(statement, [])}
        numbers = sorted({p for pages in wanted_pages.values() for p in pages})
        if not numbers:
            continue

        document = ingest(source.pdf_path, pages=numbers, dpi=args.dpi)
        print(f"{source.doc_id} - {source.company} {source.fiscal_year}")
        for statement, pages in sorted(wanted_pages.items()):
            for number in pages:
                rendered = document.raster_path(number)
                target = args.out / f"{source.doc_id}-p{number}-{statement.value}.png"
                target.write_bytes(rendered.read_bytes())
                print(f"  {statement.value:<17} page {number:>4}  {target.name}")
                written += 1

    print(f"\n{written} page image(s) in {args.out}")
    if missing:
        print(
            f"no PDF on disk for {sorted(missing)} - run scripts/fetch.py",
            file=sys.stderr,
        )
    print(
        "Read the heading on each image before you trust its filename, then "
        "type the figure, the units as the header prints them, and the page "
        "number into evals/ground_truth.csv. Nothing in this repo may fill "
        "those three columns for you."
    )
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
