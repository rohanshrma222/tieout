"""tieout CLI.

    python -m tieout ingest <pdf>...     pipeline stage 1
    python -m tieout locate <pdf>...     pipeline stage 2
    python -m tieout schema              print the JSON Schema of the contract

Later stages (locate, read, run, eval) are added as they are built. Keeping the
subcommand list honest - rather than stubbing the whole surface at stage A -
means `--help` always describes what actually works.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .ingest import RASTER_DPI, ingest
from .locate import locate
from .schema import Extraction, Statement


def _cmd_ingest(args: argparse.Namespace) -> int:
    failures = 0
    for raw in args.pdf:
        path = Path(raw)
        try:
            doc = ingest(
                path,
                work=args.work,
                dpi=args.dpi,
                rasterise=not args.no_rasters,
                pages=args.page or None,
            )
        except Exception as exc:
            print(f"FAILED  {path.name}: {exc}", file=sys.stderr)
            failures += 1
            continue

        text_pages = doc.text_layer_pages
        share = text_pages / doc.page_count
        note = "" if share > 0.5 else "   <- little or no text layer (scanned?)"
        print(
            f"OK      {path.name}\n"
            f"        sha256 {doc.sha256}\n"
            f"        {doc.page_count} pages, {text_pages} with a text layer "
            f"({share:.0%}){note}"
        )
        if not args.no_rasters:
            rendered = len(list(doc.raster_dir.glob('page-*.png')))
            print(f"        rasters {rendered} page(s) at {args.dpi} DPI -> {doc.raster_dir}")

    return 1 if failures else 0


def _cmd_locate(args: argparse.Namespace) -> int:
    failures = 0
    for raw in args.pdf:
        path = Path(raw)
        doc = ingest(path, work=args.work, rasterise=False)
        found = locate(doc, max_pages=args.max_pages)
        print(f"{path.stem}")
        for statement in (Statement.PROFIT_AND_LOSS, Statement.BALANCE_SHEET):
            pages = found.pages(statement)
            label = "P&L" if statement is Statement.PROFIT_AND_LOSS else "BS "
            if not pages:
                print(f"    {label}  NOT FOUND")
                failures += 1
            else:
                print(f"    {label}  {pages}")
            if args.explain:
                for s in found.top(statement, args.explain):
                    print(f"           {s}")
    return 1 if failures else 0


def _cmd_schema(args: argparse.Namespace) -> int:
    print(json.dumps(Extraction.model_json_schema(), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tieout", description=__doc__)
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="log at INFO level"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser(
        "ingest", help="pipeline stage 1: text layer, rasters, sha256"
    )
    p_ingest.add_argument("pdf", nargs="+", help="path(s) to a PDF")
    p_ingest.add_argument(
        "--dpi", type=int, default=RASTER_DPI, help=f"raster DPI (default {RASTER_DPI})"
    )
    p_ingest.add_argument(
        "--page",
        type=int,
        action="append",
        help="rasterise only this 1-indexed page. Repeatable.",
    )
    p_ingest.add_argument(
        "--no-rasters",
        action="store_true",
        help="read the text layer only; skip rasterisation",
    )
    p_ingest.add_argument("--work", default=None, help="work/cache directory")
    p_ingest.set_defaults(func=_cmd_ingest)

    p_locate = sub.add_parser(
        "locate", help="pipeline stage 2: find the consolidated statement pages"
    )
    p_locate.add_argument("pdf", nargs="+", help="path(s) to a PDF")
    p_locate.add_argument(
        "--max-pages", type=int, default=2, help="pages per statement (default 2)"
    )
    p_locate.add_argument(
        "--explain",
        type=int,
        nargs="?",
        const=5,
        default=0,
        metavar="N",
        help="show the top N scored pages and why they scored",
    )
    p_locate.add_argument("--work", default=None, help="work/cache directory")
    p_locate.set_defaults(func=_cmd_locate)

    p_schema = sub.add_parser("schema", help="print the JSON Schema of Extraction")
    p_schema.set_defaults(func=_cmd_schema)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
