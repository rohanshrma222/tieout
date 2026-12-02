#!/usr/bin/env python
"""Download and verify the corpus described by corpus/sources.csv.

The PDFs are public documents but are deliberately not committed (see plan.md
section 4): the repo carries the URL and the sha256 instead, and this script
reproduces the corpus on a clean clone. That keeps the repo small and means a
reader can confirm they are looking at exactly the bytes the eval was run
against.

A checksum mismatch is a hard failure, not a warning. If a company silently
replaces a PDF at the same URL - which happens - the eval numbers no longer
describe the document on disk, and continuing would be worse than stopping.

    uv run python scripts/fetch.py                  # fetch everything missing
    uv run python scripts/fetch.py --verify-only    # check what is on disk
    uv run python scripts/fetch.py --record         # fill in blank sha256s

``--record`` exists only for the first run, when a source has been added and
its checksum is not yet known. It writes the observed digest back into the CSV
so that every later run is a real verification.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "corpus" / "sources.csv"
PDF_DIR = ROOT / "corpus" / "pdf"

# nsearchives.nseindia.com answers HEAD with 503 but serves GET normally, and
# rejects requests without a browser-ish User-Agent. So: GET only, never HEAD.
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TIMEOUT = httpx.Timeout(30.0, read=180.0)
_CHUNK = 1 << 20


@dataclass
class Source:
    doc_id: str
    company: str
    symbol: str
    fiscal_year: str
    url: str
    sha256: str
    pages: str
    role: str

    @property
    def path(self) -> Path:
        return PDF_DIR / f"{self.doc_id}.pdf"


def read_sources() -> list[Source]:
    with SOURCES.open(newline="", encoding="utf-8") as fh:
        return [Source(**row) for row in csv.DictReader(fh)]


def write_sources(sources: list[Source]) -> None:
    fields = [
        "doc_id",
        "company",
        "symbol",
        "fiscal_year",
        "url",
        "sha256",
        "pages",
        "role",
    ]
    with SOURCES.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for s in sources:
            writer.writerow({f: getattr(s, f) for f in fields})


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def download(source: Source, client: httpx.Client) -> None:
    """Stream to a temp file and only move it into place once complete, so an
    interrupted download never leaves a truncated PDF that looks fetched."""
    tmp = source.path.with_suffix(".pdf.part")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    with client.stream("GET", source.url) as response:
        response.raise_for_status()
        ctype = response.headers.get("content-type", "")
        if "pdf" not in ctype.lower():
            raise RuntimeError(
                f"{source.doc_id}: expected a PDF, server sent {ctype!r}"
            )
        with tmp.open("wb") as fh:
            for chunk in response.iter_bytes(_CHUNK):
                fh.write(chunk)
    tmp.replace(source.path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Check checksums of what is already on disk; download nothing.",
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="Write observed digests into sources.csv where sha256 is blank.",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=None,
        metavar="DOC_ID",
        help="Restrict to one or more doc_ids. Repeatable.",
    )
    args = parser.parse_args()

    sources = read_sources()
    selected = (
        [s for s in sources if s.doc_id in set(args.only)] if args.only else sources
    )
    if not selected:
        print("nothing selected", file=sys.stderr)
        return 1

    failures: list[str] = []
    recorded = 0

    with httpx.Client(
        headers={"User-Agent": UA, "Accept": "*/*"},
        timeout=TIMEOUT,
        follow_redirects=True,
    ) as client:
        for s in selected:
            if not s.path.exists():
                if args.verify_only:
                    failures.append(f"{s.doc_id}: missing from disk")
                    print(f"MISSING  {s.doc_id}")
                    continue
                print(f"fetching {s.doc_id} <- {s.url}")
                try:
                    download(s, client)
                except Exception as exc:  # network, HTTP, content-type
                    failures.append(f"{s.doc_id}: download failed: {exc}")
                    print(f"FAILED   {s.doc_id}: {exc}")
                    continue

            digest = sha256_file(s.path)
            size_mb = s.path.stat().st_size / 1_048_576

            if not s.sha256:
                if args.record:
                    s.sha256 = digest
                    recorded += 1
                    print(f"RECORDED {s.doc_id}  {digest}  {size_mb:.1f} MB")
                else:
                    failures.append(
                        f"{s.doc_id}: no sha256 in sources.csv "
                        f"(observed {digest}; re-run with --record to accept it)"
                    )
                    print(f"NO HASH  {s.doc_id}  observed {digest}")
            elif digest != s.sha256:
                failures.append(
                    f"{s.doc_id}: checksum mismatch\n"
                    f"    expected {s.sha256}\n"
                    f"    observed {digest}\n"
                    f"    The document at this URL is not the one the eval was "
                    f"run against. Do not use it."
                )
                print(f"MISMATCH {s.doc_id}")
            else:
                print(f"OK       {s.doc_id}  {size_mb:.1f} MB")

    if recorded:
        write_sources(sources)
        print(f"\nwrote {recorded} digest(s) into {SOURCES.relative_to(ROOT)}")

    if failures:
        print(f"\n{len(failures)} problem(s):", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        return 1

    print(f"\nall {len(selected)} document(s) present and verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
