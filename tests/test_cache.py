"""The stage-3 reading cache.

Stage 3 is the only stage that costs money, so the properties that matter are
about what gets paid for twice and what gets served stale. A cache that
returns the wrong answer cheaply is worse than no cache at all.
"""

from __future__ import annotations

import json

import pytest

from tieout.cache import CACHE_VERSION, ReadCache, key_for
from tieout.cost import CallCost, CostLedger
from tieout.providers.base import PageInput, Provider, ReadRequest, ReadResult
from tieout.providers.claude import ClaudeProvider
from tieout.providers.stub import StubProvider
from tieout.schema import Field13, RawFact, Statement, Units

SHA = "c" * 64


class CountingProvider(Provider):
    name = "counting"
    # A real priced model: cost.PRICES raises on an unknown one rather than
    # letting a run report $0.00, and that guard is not something to work
    # around in a test.
    model = "claude-haiku-5-5"

    def __init__(self, facts=None):
        self.calls = 0
        self._facts = facts if facts is not None else [_fact()]

    def read(self, request: ReadRequest) -> ReadResult:
        self.calls += 1
        return ReadResult(
            request=request,
            facts=list(self._facts),
            cost=CallCost(
                model=self.model,
                label=request.label,
                input_tokens=1000,
                output_tokens=100,
                pages=len(request.pages),
            ),
            note="read it",
        )


class FailingProvider(CountingProvider):
    def read(self, request: ReadRequest) -> ReadResult:
        self.calls += 1
        return ReadResult(
            request=request,
            facts=[],
            cost=CallCost(model=self.model, label=request.label, error="overloaded"),
        )


def _fact(field: Field13 = Field13.REVENUE_FROM_OPERATIONS) -> RawFact:
    return RawFact(
        field=field,
        value_as_printed="1,53,670",
        row_label_as_printed="Revenue from operations",
        page=273,
        units_as_printed=Units.INR_CRORE,
    )


def _request(
    *, statement: Statement = Statement.PROFIT_AND_LOSS, pages=(273,), fields=None
) -> ReadRequest:
    from tieout.providers import fields_for

    return ReadRequest(
        doc_id="infy_fy24",
        statement=statement,
        pages=tuple(
            PageInput(
                number=n,
                image_path=None,
                text="x",
                width=595.0,
                height=842.0,
                has_text_layer=True,
            )
            for n in pages
        ),
        fields=fields or fields_for(statement),
    )


def _roundtrip(cache: ReadCache, provider, request):
    """Call through the cache the way read_document does."""
    hit = cache.get(request, provider, SHA)
    if hit is not None:
        return hit, True
    result = provider.read(request)
    cache.put(request, provider, SHA, result)
    return result, False


# --------------------------------------------------------------------------
# Hits and misses
# --------------------------------------------------------------------------


def test_a_second_run_does_not_call_the_provider(tmp_path):
    cache = ReadCache(root=tmp_path)
    provider = CountingProvider()
    request = _request()

    first, cached = _roundtrip(cache, provider, request)
    assert (provider.calls, cached) == (1, False)

    second, cached = _roundtrip(cache, provider, request)
    assert (provider.calls, cached) == (1, True)
    assert [f.value_as_printed for f in second.facts] == [
        f.value_as_printed for f in first.facts
    ]
    assert second.note == first.note


def test_a_cache_hit_is_billed_at_zero_but_still_recorded(tmp_path):
    """It is a unit of work the run performed. Dropping it from the ledger
    would make a cached run look like it did less, rather than like it paid
    less."""
    cache = ReadCache(root=tmp_path)
    provider = CountingProvider()
    ledger = CostLedger()

    for _ in range(2):
        result, _ = _roundtrip(cache, provider, _request())
        ledger.record(result.cost)

    summary = ledger.summary()
    assert summary["calls"] == 2
    assert summary["cached"] == 1
    assert summary["billed"] == 1
    assert len(ledger.billed) == 1
    assert ledger.cached[0].usd == 0.0
    assert ledger.total_usd == pytest.approx(ledger.billed[0].usd)


def test_usd_per_page_is_over_billed_pages_only(tmp_path):
    """Dividing by every page, cached ones included, reports free as cheap."""
    ledger = CostLedger()
    ledger.record(
        CallCost(model="claude-opus-5-5", label="a", input_tokens=1_000_000, pages=2)
    )
    ledger.record(CallCost(model="claude-opus-5-5", label="b", pages=2, cached=True))
    summary = ledger.summary()
    assert (summary["pages"], summary["billed_pages"]) == (4, 2)
    assert summary["usd_per_page"] == pytest.approx(summary["total_usd"] / 2)


# --------------------------------------------------------------------------
# What must invalidate a key
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"pages": (274,)}, id="different page"),
        pytest.param({"statement": Statement.BALANCE_SHEET}, id="other statement"),
        pytest.param(
            {"fields": (Field13.OTHER_INCOME,)}, id="different fields requested"
        ),
    ],
)
def test_changing_the_question_changes_the_key(tmp_path, change):
    provider = CountingProvider()
    base = key_for(_request(), provider, SHA)
    assert key_for(_request(**change), provider, SHA) != base


def test_a_different_document_changes_the_key(tmp_path):
    provider = CountingProvider()
    assert key_for(_request(), provider, SHA) != key_for(
        _request(), provider, "d" * 64
    )


def test_a_different_model_or_effort_changes_the_key():
    """The fingerprint is what the cache trusts, so anything a provider leaves
    out of it is something a rerun will serve a stale answer for."""
    request = _request()
    base = key_for(request, ClaudeProvider(client=object()), SHA)
    other_model = ClaudeProvider(client=object(), model="claude-haiku-5-5")
    other_effort = ClaudeProvider(client=object(), effort="high")
    assert key_for(request, other_model, SHA) != base
    assert key_for(request, other_effort, SHA) != base


def test_editing_the_system_prompt_invalidates_the_cache(monkeypatch):
    """The prompt lives in the provider module, so editing it is the easiest
    way to change every answer without changing anything else the cache would
    notice."""
    import tieout.providers.claude as claude

    provider = ClaudeProvider(client=object())
    before = key_for(_request(), provider, SHA)
    monkeypatch.setattr(claude, "SYSTEM_PROMPT", claude.SYSTEM_PROMPT + "\nRule 9.")
    assert key_for(_request(), provider, SHA) != before


def test_two_providers_do_not_share_an_entry(tmp_path):
    cache = ReadCache(root=tmp_path)
    counting = CountingProvider()
    _roundtrip(cache, counting, _request())

    stub = StubProvider()
    assert cache.get(_request(), stub, SHA) is None


# --------------------------------------------------------------------------
# Refusing to serve the wrong thing
# --------------------------------------------------------------------------


def test_a_failed_call_is_never_cached(tmp_path):
    """Overload, truncation and network errors are properties of the moment,
    not of the question. Caching one makes a transient failure permanent."""
    cache = ReadCache(root=tmp_path)
    provider = FailingProvider()

    _roundtrip(cache, provider, _request())
    assert provider.calls == 1
    assert cache.get(_request(), provider, SHA) is None

    _roundtrip(cache, provider, _request())
    assert provider.calls == 2


def test_a_corrupt_entry_is_a_miss_not_a_crash(tmp_path):
    cache = ReadCache(root=tmp_path)
    provider = CountingProvider()
    _roundtrip(cache, provider, _request())

    path = cache.path(_request(), provider, SHA)
    path.write_text("{not json at all", encoding="utf-8")
    assert cache.get(_request(), provider, SHA) is None

    _, cached = _roundtrip(cache, provider, _request())
    assert cached is False and provider.calls == 2


def test_an_entry_from_an_older_cache_version_is_ignored(tmp_path):
    cache = ReadCache(root=tmp_path)
    provider = CountingProvider()
    _roundtrip(cache, provider, _request())

    path = cache.path(_request(), provider, SHA)
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["version"] = CACHE_VERSION - 1
    path.write_text(json.dumps(stored), encoding="utf-8")
    assert cache.get(_request(), provider, SHA) is None


def test_an_entry_whose_facts_no_longer_validate_is_a_miss(tmp_path):
    """The schema is frozen, but if it ever changes, an old entry must not
    arrive as a half-built object three stages downstream."""
    cache = ReadCache(root=tmp_path)
    provider = CountingProvider()
    _roundtrip(cache, provider, _request())

    path = cache.path(_request(), provider, SHA)
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["facts"][0]["field"] = "a_field_that_does_not_exist"
    path.write_text(json.dumps(stored), encoding="utf-8")
    assert cache.get(_request(), provider, SHA) is None


def test_refresh_ignores_entries_but_still_writes_them(tmp_path):
    """So re-reading the corpus once does not mean re-reading it twice."""
    provider = CountingProvider()
    warm = ReadCache(root=tmp_path)
    _roundtrip(warm, provider, _request())
    assert provider.calls == 1

    refreshing = ReadCache(root=tmp_path, refresh=True)
    _, cached = _roundtrip(refreshing, provider, _request())
    assert cached is False and provider.calls == 2

    _, cached = _roundtrip(warm, provider, _request())
    assert cached is True and provider.calls == 2


def test_an_entry_keeps_what_the_original_call_cost(tmp_path):
    """Not replayed into a later run's ledger, but kept so 'what did reading
    this corpus cost' has an answer after the fact."""
    cache = ReadCache(root=tmp_path)
    provider = CountingProvider()
    _roundtrip(cache, provider, _request())

    stored = json.loads(
        cache.path(_request(), provider, SHA).read_text(encoding="utf-8")
    )
    assert stored["original_cost"]["input_tokens"] == 1000
    assert stored["fingerprint"]["model"] == "claude-haiku-5-5"
    assert stored["written_at"]
