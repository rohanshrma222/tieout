"""Score a run against hand-made labels; write the three files stage E is for.

    uv run python evals/run.py --run work/run

Reads every ``*.json`` extraction in the run directory, scores it against
``evals/ground_truth.csv``, and writes ``evals/report.md``, ``evals/misses.csv``,
``FAILURES.md`` and ``COST.md``.

Exits non-zero when stage E's gate does not pass — a figure emitted that is not
printed in its document, a figure without a box, a miss with no category, or a
label that contradicts itself. A low score exits zero: being wrong is a result,
being unexplained is not.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tieout.evaluate import (  # noqa: E402
    LabelError,
    blank_rows,
    evaluate,
    load_labels,
    write_misses_csv,
)
from tieout.report import render_cost, render_failures, render_report  # noqa: E402
from tieout.schema import Extraction  # noqa: E402

GROUND_TRUTH = ROOT / "evals" / "ground_truth.csv"

#: Hand-typed, with its date printed in COST.md. Not looked up: a cost record
#: that silently re-prices itself between readings is not a record.
INR_PER_USD = 88.0

#: Written by the ledger rather than by an extraction, so they are not
#: mistaken for documents when the run directory is scanned.
_NOT_EXTRACTIONS = frozenset({"cost.json", "run.json"})


def load_extractions(run_dir: Path) -> dict[str, Extraction]:
    """Every extraction in a run directory, keyed by doc_id."""
    out: dict[str, Extraction] = {}
    for path in sorted(run_dir.glob("*.json")):
        if path.name in _NOT_EXTRACTIONS:
            continue
        extraction = Extraction.model_validate_json(path.read_text(encoding="utf-8"))
        out[extraction.document.doc_id] = extraction
    return out


def load_cost(run_dir: Path) -> dict | None:
    path = run_dir / "cost.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        type=Path,
        default=ROOT / "work" / "run",
        help="directory of emitted extractions (default: work/run)",
    )
    parser.add_argument(
        "--labels", type=Path, default=GROUND_TRUTH, help="ground-truth CSV"
    )
    parser.add_argument(
        "--out", type=Path, default=ROOT / "evals", help="where report.md goes"
    )
    parser.add_argument(
        "--docs",
        type=Path,
        default=ROOT,
        help="where FAILURES.md and COST.md go (default: the repo root). "
        "Point it elsewhere to exercise the report machinery without "
        "overwriting the repo's own files with numbers from a scratch run",
    )
    parser.add_argument(
        "--inr-per-usd",
        type=float,
        default=INR_PER_USD,
        help=f"exchange rate for COST.md (default {INR_PER_USD:g})",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)

    if not args.run.is_dir():
        print(f"no run directory at {args.run}", file=sys.stderr)
        return 2

    extractions = load_extractions(args.run)
    if not extractions:
        print(f"no extractions in {args.run}", file=sys.stderr)
        return 2

    try:
        labels = load_labels(args.labels) if args.labels.exists() else []
    except LabelError as exc:
        # A bad label is fatal rather than skippable: silently dropping it
        # shrinks every denominator in the report by an amount nobody sees.
        print(f"ground truth is unreadable: {exc}", file=sys.stderr)
        return 2

    report = evaluate(labels, extractions, cost=load_cost(args.run))
    report.label_gaps = blank_rows(args.labels)

    args.out.mkdir(parents=True, exist_ok=True)
    written = [
        _write(args.out / "report.md", render_report(report)),
        _write(args.docs / "FAILURES.md", render_failures(report)),
        _write(
            args.docs / "COST.md",
            render_cost(
                report.cost,
                documents=len(extractions),
                inr_per_usd=args.inr_per_usd,
            ),
        ),
        write_misses_csv(report, args.out / "misses.csv"),
    ]

    _print_summary(report, extractions, written)
    if report.gate_passes:
        return 0
    _print_gate_failures(report)
    return 1


def _print_summary(report, extractions: dict, written: list[Path]) -> None:
    m = report.overall
    print(f"{len(extractions)} document(s), {m.labels if m else 0} label(s)")
    if m and m.labels:
        print(
            f"  exact {m.exact}/{m.labels}  within 0.5% {m.hits}/{m.labels}  "
            f"citation {m.citations_correct}/{m.citations_checked}"
        )
        print(
            f"  unverified {m.facts_unverified}/{m.facts_emitted}  "
            f"boxless {m.facts_boxless}  wrong scale {m.wrong_scale}"
        )
        for category, count in report.by_category:
            print(f"  {count:>3}  {category.value}")
    else:
        print("  nothing scored: evals/ground_truth.csv holds no labels yet")
    for path in written:
        print(f"  wrote {_short(path)}")


def _print_gate_failures(report) -> None:
    m = report.overall
    print("", file=sys.stderr)
    print("stage E gate not passed:", file=sys.stderr)
    if m is None or not m.labels:
        print(
            "  no labels. The sheet is at evals/ground_truth.template.csv and "
            "has to be filled in by hand - a model must not touch it.",
            file=sys.stderr,
        )
    if m and m.facts_unverified:
        print(
            f"  {m.facts_unverified} emitted figure(s) unverified. This must "
            f"be 0 after stage D; it is the whole claim.",
            file=sys.stderr,
        )
    if m and m.facts_boxless:
        print(f"  {m.facts_boxless} emitted figure(s) have no box.", file=sys.stderr)
    for scored in report.unclassified:
        print(
            f"  uncategorised: {scored.label.doc_id}/{scored.label.field.value} "
            f"- open page {scored.label.page} and write a verdict",
            file=sys.stderr,
        )
    for scored in report.label_problems:
        print(
            f"  bad label: {scored.label.doc_id}/{scored.label.field.value} "
            f"at sheet row {scored.label.row}",
            file=sys.stderr,
        )


def _short(path: Path) -> str:
    """Repo-relative where possible, absolute otherwise.

    ``--out`` may point outside the repo — which is how the report machinery
    gets exercised without a throwaway CSV ever landing in ``evals/``, where
    something resembling ground truth must never appear.
    """
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


if __name__ == "__main__":
    raise SystemExit(main())
