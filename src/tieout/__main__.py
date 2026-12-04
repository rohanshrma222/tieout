"""tieout CLI.

    python -m tieout ingest <pdf>...     pipeline stage 1
    python -m tieout locate <pdf>...     pipeline stage 2
    python -m tieout read <pdf>...       pipeline stage 3
    python -m tieout extract <pdf>...    pipeline stages 3-6 (read, verify,
                                         normalise, emit)
    python -m tieout view                stage F: the figures on their pages
    python -m tieout schema              print the JSON Schema of the contract

Scoring lives in `evals/run.py` rather than here, because it reads a run's
output and hand-made labels and never touches a PDF.
Keeping the subcommand list honest - rather than stubbing the whole surface at
stage A - means `--help` always describes what actually works.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .ingest import RASTER_DPI, ingest
from .locate import locate
from .providers import PROVIDERS as _PROVIDER_NAMES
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


def _cmd_read(args: argparse.Namespace) -> int:
    from .cost import CostLedger
    from .providers import build
    from .read import plan_document, read_document

    out_dir = Path(args.out) if args.out else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)

    # --dry-run deliberately builds the whole plan - ingest, locate, raster -
    # and then sends nothing, so the number of calls and pages a run would
    # cost is knowable before any of it is spent.
    if args.dry_run:
        total_calls = total_pages = 0
        for raw in args.pdf:
            plan = plan_document(
                raw,
                batch=args.batch,
                work=args.work,
                max_pages=args.max_pages,
                pages_from=args.pages,
            )
            total_calls += plan.calls
            total_pages += plan.pages
            missing = (
                "  MISSING " + ",".join(s.value for s in plan.missing)
                if plan.missing
                else ""
            )
            print(
                f"{plan.doc_id:<14} {plan.calls} call(s), "
                f"{plan.pages} page(s){missing}"
            )
            for request in plan.requests:
                print(f"               {request.label} pages {list(request.page_numbers)}")
        print(f"\ntotal {total_calls} call(s) over {total_pages} page(s), nothing sent")
        return 0

    if args.provider == "claude":
        from .providers.claude import ClaudeProvider

        if not ClaudeProvider.credentials_present():
            print(
                "No ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN in the environment.\n"
                "A logged-in profile also works, so this is a warning, not a stop: "
                "if the call fails with an authentication error, that is why.",
                file=sys.stderr,
            )

    provider = build(
        args.provider,
        model=args.model,
        effort=args.effort,
    )
    cache = _read_cache(args)
    ledger = CostLedger()
    failures = 0

    for raw in args.pdf:
        path = Path(raw)
        try:
            reading = read_document(
                path,
                provider=provider,
                ledger=ledger,
                batch=args.batch,
                work=args.work,
                max_pages=args.max_pages,
                pages_from=args.pages,
                cache=cache,
            )
        except Exception as exc:
            print(f"FAILED  {path.name}: {exc}", file=sys.stderr)
            failures += 1
            continue

        anchored = reading.anchored_count
        total = len(reading.facts)
        print(
            f"{reading.doc_id:<14} {total:>2}/{13} field(s) read, "
            f"{anchored:>2} anchored to a bbox"
        )
        for statement in reading.statements:
            mark = "ERR " if statement.error else "    "
            print(
                f"  {mark}{statement.statement.value:<17} pages "
                f"{statement.pages} -> {len(statement.facts)} fact(s)"
            )
            if statement.error:
                print(f"       error: {statement.error}")
            if args.verbose and statement.note:
                print(f"       note: {statement.note}")
        if total and anchored < total:
            failures += 1
            print(
                f"       {total - anchored} fact(s) could not be found in the "
                f"text layer; stage 4 will drop them"
            )

        if out_dir is not None:
            target = out_dir / f"{reading.doc_id}.read.json"
            target.write_text(
                reading.model_dump_json(indent=2), encoding="utf-8"
            )
            print(f"       -> {target}")

    summary = ledger.summary()
    print(
        f"\n{summary['calls']} call(s), {summary['pages']} page(s), "
        f"{summary['total_tokens']} token(s), ${summary['total_usd']:.4f} "
        f"(prices as of {summary['prices_as_of']})"
    )
    if summary["median_latency_ms"] is not None:
        print(
            f"latency median {summary['median_latency_ms']:.0f} ms, "
            f"p90 {summary['p90_latency_ms']:.0f} ms"
        )
    if out_dir is not None:
        print(f"cost record -> {ledger.write(out_dir / 'cost.json')}")

    return 1 if failures else 0


def _read_cache(args: argparse.Namespace):
    """Build the stage-3 cache, or None when the user turned it off.

    On by default. Stage 3 is the only stage that costs money, and the common
    failure - a corpus run dying on document six - should not re-bill the five
    that worked.
    """
    if getattr(args, "no_cache", False):
        return None
    from .cache import ReadCache
    from .ingest import work_dir

    return ReadCache(
        root=work_dir(getattr(args, "work", None)),
        refresh=getattr(args, "refresh", False),
    )


def _cmd_extract(args: argparse.Namespace) -> int:
    """Pipeline stages 3-6. One document at a time, failures reported and
    skipped, so a corpus run says something about every document."""
    from .cost import CostLedger
    from .emit import write_csv, write_extraction, write_run_summary
    from .extract import extract_document
    from .ocr import available_engine
    from .providers import build
    from .schema import Confidence

    out_dir = Path(args.out) if args.out else None

    ocr = None
    if args.ocr:
        ocr = available_engine()
        if ocr is None:
            print(
                "--ocr asked for, but no Tesseract was found. A page with no "
                "text layer will have its figures dropped, not OCR'd.",
                file=sys.stderr,
            )

    provider = build(args.provider, model=args.model, effort=args.effort)
    cache = _read_cache(args)
    ledger = CostLedger()
    extractions = []
    rows = []
    failures = 0
    unverified = 0

    for raw in args.pdf:
        path = Path(raw)
        try:
            outcome = extract_document(
                path,
                provider=provider,
                cache=cache,
                ledger=ledger,
                batch=args.batch,
                work=args.work,
                max_pages=args.max_pages,
                pages_from=args.pages,
                ocr=ocr,
            )
        except Exception as exc:
            print(f"FAILED  {path.name}: {exc}", file=sys.stderr)
            failures += 1
            continue

        summary = outcome.summary()
        rows.append(summary)
        extractions.append(outcome.extraction)

        facts = outcome.extraction.facts
        bad = [f for f in facts if not f.verified or f.citation.bbox is None]
        unverified += len(bad)
        high = sum(1 for f in facts if f.confidence is Confidence.HIGH)

        print(
            f"{summary['doc_id']:<16} {len(facts):>2}/13 emitted, "
            f"{high:>2} high confidence, {summary['dropped']:>2} dropped  "
            f"[{summary['units']}, {summary['basis']}]"
        )
        if summary["corrected"]:
            print(f"                 {summary['corrected']} citation(s) corrected to another page")
        if summary["column_disagreements"]:
            print(
                f"                 {summary['column_disagreements']} figure(s) "
                "the page puts in a different year column than the model claimed"
            )
        for dropped in outcome.extraction.dropped:
            print(
                f"                 dropped {dropped.field.value} "
                f"= {dropped.value_as_printed!r} p{dropped.page} "
                f"({dropped.reason})"
            )
        if bad:
            print(
                f"                 {len(bad)} EMITTED BUT UNVERIFIED - "
                "this must never happen; stage D's gate is this number being 0",
                file=sys.stderr,
            )

        if out_dir is not None:
            print(f"                 -> {write_extraction(outcome.extraction, out_dir)}")

    if out_dir is not None and extractions:
        print(f"\ncsv     -> {write_csv(extractions, out_dir / 'facts.csv')}")
        print(f"summary -> {write_run_summary(rows, out_dir / 'run.json')}")
        print(f"cost    -> {ledger.write(out_dir / 'cost.json')}")

    total = sum(len(e.facts) for e in extractions)
    print(
        f"\n{len(extractions)} document(s), {total} fact(s) emitted, "
        f"{unverified} unverified, ${ledger.total_usd:.4f}"
    )
    return 1 if (failures or unverified) else 0


def _cmd_schema(args: argparse.Namespace) -> int:
    print(json.dumps(Extraction.model_json_schema(), indent=2))
    return 0


def _cmd_view(args: argparse.Namespace) -> int:
    """Stage F: serve the emitted figures with their boxes drawn.

    The imports are inside the function because fastapi and uvicorn are an
    optional extra. Someone running the pipeline should not need a web server
    installed, and an ImportError at the top of this module would make that
    the case for every command.
    """
    try:
        import uvicorn

        from .viewer.app import create_app, load_run
    except ImportError:
        print(
            "the viewer needs its extra: uv sync --extra viewer",
            file=sys.stderr,
        )
        return 2

    run_dir = Path(args.run)
    try:
        run = load_run(run_dir)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 2
    if not run.extractions:
        print(f"no extractions in {run_dir}", file=sys.stderr)
        return 2

    facts = sum(len(e.facts) for e in run.extractions.values())
    print(f"{len(run.extractions)} document(s), {facts} figure(s)")
    if run.is_stub:
        # Said here as well as in the browser, because whoever takes the
        # screenshot is the person most likely to forget which run it was.
        print(
            "  these figures came from the offline stub; the boxes are real, "
            "the figures were not read by a model"
        )
    print(f"  http://{args.host}:{args.port}")

    uvicorn.run(
        create_app(run_dir), host=args.host, port=args.port, log_level="warning"
    )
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

    p_read = sub.add_parser(
        "read", help="pipeline stage 3: read figures off the located pages"
    )
    p_read.add_argument("pdf", nargs="+", help="path(s) to a PDF")
    p_read.add_argument(
        "--provider",
        default="claude",
        choices=sorted(_PROVIDER_NAMES),
        help="which provider reads the pages (default claude)",
    )
    p_read.add_argument(
        "--model",
        default=None,
        help="model id; defaults to the provider's own default",
    )
    p_read.add_argument(
        "--effort",
        default=None,
        choices=["low", "medium", "high", "xhigh", "max"],
        help="reasoning effort, where the provider supports it",
    )
    p_read.add_argument(
        "--batch",
        default="statement",
        choices=["statement", "page"],
        help="one call per statement (default) or per page. Per page cannot "
        "see a units header printed on the first page of a two-page statement.",
    )
    p_read.add_argument(
        "--pages",
        default="locate",
        choices=["locate", "labelled"],
        help="take pages from stage 2 (default) or from corpus/sources.csv",
    )
    p_read.add_argument(
        "--max-pages", type=int, default=2, help="pages per statement (default 2)"
    )
    p_read.add_argument(
        "--dry-run",
        action="store_true",
        help="plan the run and print what it would cost; send nothing",
    )
    p_read.add_argument(
        "--out", default=None, help="directory for <doc_id>.read.json and cost.json"
    )
    p_read.add_argument("--work", default=None, help="work/cache directory")
    p_read.set_defaults(func=_cmd_read)

    p_extract = sub.add_parser(
        "extract",
        help="pipeline stages 3-6: read, verify, normalise and emit",
    )
    p_extract.add_argument("pdf", nargs="+", help="path(s) to a PDF")
    p_extract.add_argument(
        "--provider",
        default="claude",
        choices=sorted(_PROVIDER_NAMES),
        help="which provider reads the pages (default claude)",
    )
    p_extract.add_argument("--model", default=None, help="model id")
    p_extract.add_argument(
        "--effort", default=None, choices=["low", "medium", "high", "xhigh", "max"]
    )
    p_extract.add_argument(
        "--batch", default="statement", choices=["statement", "page"]
    )
    p_extract.add_argument(
        "--pages", default="locate", choices=["locate", "labelled"]
    )
    p_extract.add_argument("--max-pages", type=int, default=2)
    p_extract.add_argument(
        "--ocr",
        action="store_true",
        help="OCR a page with no text layer before verifying against it",
    )
    p_extract.add_argument(
        "--out", default=None, help="directory for <doc_id>.json, facts.csv, cost.json"
    )
    p_extract.add_argument("--work", default=None, help="work/cache directory")
    p_extract.set_defaults(func=_cmd_extract)

    p_view = sub.add_parser(
        "view", help="stage F: browse the emitted figures on their pages"
    )
    p_view.add_argument(
        "--run",
        default=str(Path("work") / "run"),
        help="directory of emitted extractions (default: work/run)",
    )
    p_view.add_argument("--host", default="127.0.0.1")
    p_view.add_argument("--port", type=int, default=8000)
    p_view.set_defaults(func=_cmd_view)

    for _p in (p_read, p_extract):
        _p.add_argument(
            "--no-cache",
            action="store_true",
            help="call the model for every page, even one already read. Stage "
            "3 is the only stage that costs money, so the cache is on by "
            "default and a rerun after a failure does not re-bill what "
            "already worked",
        )
        _p.add_argument(
            "--refresh",
            action="store_true",
            help="ignore cached readings but store the new ones, so re-reading "
            "the corpus once does not mean re-reading it twice",
        )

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
