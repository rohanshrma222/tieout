"""Token, latency and money accounting for every model call.

plan.md stage C: "Record tokens and latency per call from day one — retrofitting
this is annoying." It is worse than annoying: without it, the cost-per-document
number in the README is a guess, and a guess is exactly what this project is
supposed not to ship.

Prices are a local table, not an API lookup, so a cost record is reproducible
offline and a run's numbers can be recomputed later. The table is therefore a
claim with a date on it, not a fact — see ``PRICES_AS_OF``.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

#: Date the price table below was taken from Anthropic's published pricing.
#: Prices change; a cost record carries this date so a stale number is
#: identifiable rather than silently wrong.
PRICES_AS_OF = "2026-11-03"


@dataclass(frozen=True, slots=True)
class Price:
    """USD per million tokens."""

    input: float
    output: float
    cache_read: float
    #: Cache writes bill at 1.25x the input rate across the current models.
    cache_write_multiplier: float = 1.25

    @property
    def cache_write(self) -> float:
        return self.input * self.cache_write_multiplier


#: Only the models this project might plausibly use. An unknown model is an
#: error rather than a zero, because a silent $0.00 in a cost report is worse
#: than a crash.
PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20),
    "claude-opus-5": Price(input=5.00, output=25.00, cache_read=0.50),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10),
    "claude-haiku-5-5": Price(input=0.10, output=0.50, cache_read=0.01),
    # The stub provider spends nothing, but still produces records so the
    # ledger's shape is exercised by tests that make no network call.
    "stub": Price(input=0.0, output=0.0, cache_read=0.0),
}

#: Models that run on this machine. Priced at zero in dollars, which is true,
#: and deliberately kept out of ``PRICES`` so the unknown-model guard still
#: fires for a mistyped hosted model. They are free in the sense that nobody
#: is billed, not in the sense that nothing was spent: a local run costs
#: electricity and wall-clock time, and the ledger's latency figures are the
#: honest measure of it.
LOCAL_PREFIXES = ("ollama:",)


def is_local(model: str) -> bool:
    return model.startswith(LOCAL_PREFIXES)

_PER_MILLION = 1_000_000


class UnknownModelError(KeyError):
    """Raised rather than pricing an unknown model at zero."""


@dataclass(frozen=True, slots=True)
class CallCost:
    """One model call: what it consumed, how long it took, what it cost.

    ``label`` identifies the unit of work (e.g. ``infy_fy24:profit_and_loss``)
    so the ledger can be grouped by document or by statement without parsing
    strings apart later.
    """

    model: str
    label: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    latency_ms: float = 0.0
    pages: int = 0
    #: Set when the call failed; the cost is still real and still recorded.
    error: str | None = None
    #: True when the answer came from a previous run's cached reading. The
    #: call is still recorded - it is a unit of work the run performed - but
    #: it is billed at zero, because this run did not pay for it. The run that
    #: did is the one whose COST.md should carry the tokens.
    cached: bool = False

    @property
    def usd(self) -> float:
        if self.cached or is_local(self.model):
            return 0.0
        try:
            price = PRICES[self.model]
        except KeyError as exc:  # pragma: no cover - guarded by tests
            raise UnknownModelError(
                f"no price for model {self.model!r}; add it to cost.PRICES "
                f"rather than letting a run report $0.00"
            ) from exc
        return (
            self.input_tokens * price.input
            + self.output_tokens * price.output
            + self.cache_read_tokens * price.cache_read
            + self.cache_write_tokens * price.cache_write
        ) / _PER_MILLION

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )

    def to_dict(self) -> dict:
        data = asdict(self)
        data["usd"] = round(self.usd, 6)
        return data


@dataclass(slots=True)
class CostLedger:
    """Every call made during a run, in order."""

    calls: list[CallCost] = field(default_factory=list)
    prices_as_of: str = PRICES_AS_OF

    def record(self, call: CallCost) -> CallCost:
        # Price it now so an unknown model fails at the call site, where there
        # is a traceback worth reading, not at report time.
        _ = call.usd
        self.calls.append(call)
        return call

    def __len__(self) -> int:
        return len(self.calls)

    @property
    def total_usd(self) -> float:
        return sum(call.usd for call in self.calls)

    @property
    def total_tokens(self) -> int:
        return sum(call.total_tokens for call in self.calls)

    @property
    def failures(self) -> list[CallCost]:
        return [call for call in self.calls if call.error is not None]

    @property
    def models(self) -> list[str]:
        """Every distinct model this run used, in sorted order."""
        return sorted({call.model for call in self.calls})

    @property
    def cached(self) -> list[CallCost]:
        return [call for call in self.calls if call.cached]

    @property
    def billed(self) -> list[CallCost]:
        """Calls this run actually paid for.

        The denominator for any per-document cost figure. A run served mostly
        from cache is cheap for reasons that say nothing about what the
        pipeline costs, and dividing by every call would report that as an
        improvement.
        """
        return [call for call in self.calls if not call.cached]

    def for_document(self, doc_id: str) -> list[CallCost]:
        prefix = f"{doc_id}:"
        return [
            call
            for call in self.calls
            if call.label == doc_id or call.label.startswith(prefix)
        ]

    def usd_for_document(self, doc_id: str) -> float:
        return sum(call.usd for call in self.for_document(doc_id))

    def summary(self) -> dict:
        """The run's cost record, as emitted alongside the extraction."""
        pages = sum(call.pages for call in self.calls)
        billed_pages = sum(call.pages for call in self.billed)
        return {
            "prices_as_of": self.prices_as_of,
            "calls": len(self.calls),
            "cached": len(self.cached),
            "billed": len(self.billed),
            "failures": len(self.failures),
            "pages": pages,
            "input_tokens": sum(c.input_tokens for c in self.calls),
            "output_tokens": sum(c.output_tokens for c in self.calls),
            "cache_read_tokens": sum(c.cache_read_tokens for c in self.calls),
            "cache_write_tokens": sum(c.cache_write_tokens for c in self.calls),
            "total_tokens": self.total_tokens,
            "total_usd": round(self.total_usd, 6),
            "billed_pages": billed_pages,
            # Over the pages this run paid for, not every page it handled. A
            # run served from cache handles the same pages for nothing, and
            # dividing by those would report free as cheap.
            "usd_per_page": (
                round(self.total_usd / billed_pages, 6) if billed_pages else None
            ),
            "median_latency_ms": _median([c.latency_ms for c in self.calls]),
            "p90_latency_ms": _percentile([c.latency_ms for c in self.calls], 0.90),
        }

    def to_dict(self) -> dict:
        return {
            "summary": self.summary(),
            "calls": [call.to_dict() for call in self.calls],
        }

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return path


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[mid], 1)
    return round((ordered[mid - 1] + ordered[mid]) / 2.0, 1)


def _percentile(values: list[float], fraction: float) -> float | None:
    """Nearest-rank percentile. With 8-16 calls per run, interpolating between
    two samples would imply a precision the sample size does not support."""
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * len(ordered)) - 1))
    return round(ordered[index], 1)
