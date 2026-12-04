"""Remember what a model said, so a rerun does not pay to ask again.

Stage 3 is the only stage that costs money, and before this it was also the
only stage with no memory: a corpus run that failed on document six re-billed
documents one to five on the next attempt, and every change to stages 4, 5 or
6 meant re-reading eight documents to test a change the model's answer has
nothing to do with.

Keyed by everything that determines the answer — the document's sha256, which
pages, which fields, the provider, the model, and whatever else the provider
says identifies its configuration (for Claude: the effort level and a digest
of the system prompt). Change any of them and the key changes, so a stale
answer cannot be served for a question that is no longer the same question.

Deliberately *not* keyed by time. A cached reading does not expire, because
the inputs are a fixed PDF and a fixed prompt, and an expiry would reintroduce
the problem this exists to solve.

What it does not do is pretend the run was cheap. A cache hit is recorded in
the ledger as a call that happened and was billed at zero, and COST.md reports
billed and cached counts separately — see ``cost.CostLedger.billed``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .cost import CallCost
from .providers.base import Provider, ReadRequest, ReadResult
from .schema import RawFact

#: Bumped when the stored shape changes, so an old entry is a miss rather
#: than a parse error.
CACHE_VERSION = 1

#: Enough of the digest to be collision-free across a corpus while keeping
#: filenames readable when someone goes looking in work/.
KEY_CHARS = 16


def key_for(request: ReadRequest, provider: Provider, sha256: str) -> str:
    """A stable digest of everything the answer depends on."""
    material = {
        "version": CACHE_VERSION,
        "sha256": sha256,
        "statement": request.statement.value,
        "pages": list(request.page_numbers),
        "fields": [f.value for f in request.fields],
        "provider": provider.fingerprint(),
    }
    blob = json.dumps(material, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:KEY_CHARS]


@dataclass(frozen=True, slots=True)
class ReadCache:
    """Reads and writes stage-3 answers under ``<work>/<sha256>/readings``."""

    root: Path
    #: Set by ``--refresh``: look nothing up, but still write what comes back,
    #: so re-reading the corpus once does not mean re-reading it twice.
    refresh: bool = False

    def directory(self, sha256: str) -> Path:
        return self.root / sha256 / "readings"

    def path(self, request: ReadRequest, provider: Provider, sha256: str) -> Path:
        name = f"{provider.name}-{request.statement.value}-" + key_for(
            request, provider, sha256
        )
        return self.directory(sha256) / f"{name}.json"

    def get(
        self, request: ReadRequest, provider: Provider, sha256: str
    ) -> ReadResult | None:
        if self.refresh:
            return None
        path = self.path(request, provider, sha256)
        if not path.is_file():
            return None
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # A corrupt entry is a miss, not a crash. The cost of being wrong
            # here is one model call; the cost of raising is the whole run.
            return None
        if stored.get("version") != CACHE_VERSION:
            return None

        try:
            facts = [RawFact.model_validate(f) for f in stored.get("facts", [])]
        except Exception:
            return None

        return ReadResult(
            request=request,
            facts=facts,
            cost=CallCost(
                model=stored.get("model", provider.model),
                label=request.label,
                pages=len(request.pages),
                cached=True,
            ),
            note=stored.get("note"),
        )

    def put(
        self,
        request: ReadRequest,
        provider: Provider,
        sha256: str,
        result: ReadResult,
    ) -> Path | None:
        """Store a result, unless it failed.

        A failed call is never cached. Overload, a truncated response or a
        network error are properties of the moment rather than of the
        question, and caching one would make a transient failure permanent
        until somebody worked out which file to delete.
        """
        if result.failed:
            return None

        path = self.path(request, provider, sha256)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": CACHE_VERSION,
            "key": key_for(request, provider, sha256),
            "doc_id": request.doc_id,
            "sha256": sha256,
            "statement": request.statement.value,
            "pages": list(request.page_numbers),
            "provider": provider.name,
            "model": provider.model,
            "fingerprint": provider.fingerprint(),
            "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "facts": [f.model_dump(mode="json") for f in result.facts],
            "note": result.note,
            # What the call cost when it was actually made. Not replayed into
            # this run's ledger - a rerun did not spend this - but kept so the
            # question "what did reading this corpus cost" has an answer after
            # the fact.
            "original_cost": result.cost.to_dict() if result.cost else None,
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path


__all__ = ["CACHE_VERSION", "ReadCache", "key_for"]
