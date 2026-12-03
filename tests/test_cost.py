"""Tests for cost accounting.

The point of these is that the cost number in the README cannot quietly become
a lie. An unpriced model must raise rather than report $0.00, and the arithmetic
must be checkable by hand.
"""

from __future__ import annotations

import json

import pytest

from tieout.cost import PRICES, CallCost, CostLedger, UnknownModelError


def test_cost_arithmetic_is_hand_checkable():
    call = CallCost(
        model="claude-opus-5-5",
        label="infy_fy24:profit_and_loss",
        input_tokens=10_000,
        output_tokens=1_000,
        latency_ms=4_200.0,
        pages=2,
    )
    # 10,000 input at $4/MTok = $0.04; 1,000 output at $20/MTok = $0.02.
    assert call.usd == pytest.approx(0.06)
    assert call.total_tokens == 11_000


def test_cache_reads_are_cheaper_and_writes_dearer_than_input():
    price = PRICES["claude-opus-5-5"]
    assert price.cache_read < price.input < price.cache_write
    assert price.cache_write == pytest.approx(price.input * 1.25)


def test_unknown_model_raises_rather_than_pricing_at_zero():
    call = CallCost(model="some-other-model", label="x")
    with pytest.raises(UnknownModelError):
        _ = call.usd


def test_ledger_rejects_an_unpriced_call_at_the_call_site():
    ledger = CostLedger()
    with pytest.raises(UnknownModelError):
        ledger.record(CallCost(model="not-a-model", label="x"))
    assert len(ledger) == 0


def test_failed_calls_are_still_counted():
    ledger = CostLedger()
    ledger.record(
        CallCost(
            model="claude-opus-5-5",
            label="a:balance_sheet",
            input_tokens=5_000,
            latency_ms=900.0,
            pages=1,
            error="APIConnectionError: boom",
        )
    )
    assert len(ledger.failures) == 1
    # A failed call consumed input tokens, so it cost money. Reporting it as
    # free would understate the cost of a run that retried a lot.
    assert ledger.total_usd == pytest.approx(0.02)


def test_grouping_by_document_uses_the_label_prefix():
    ledger = CostLedger()
    for label in ("infy_fy24:profit_and_loss", "infy_fy24:balance_sheet", "lt_fy24:x"):
        ledger.record(
            CallCost(model="claude-opus-5-5", label=label, input_tokens=1_000, pages=1)
        )
    assert len(ledger.for_document("infy_fy24")) == 2
    assert ledger.usd_for_document("infy_fy24") == pytest.approx(0.008)
    # 'infy' must not match 'infy_fy24' - prefix grouping is on doc_id + ':'.
    assert ledger.for_document("infy") == []


def test_summary_is_json_serialisable_and_carries_the_price_date():
    ledger = CostLedger()
    for ms in (100.0, 200.0, 300.0, 400.0):
        ledger.record(
            CallCost(
                model="claude-opus-5-5",
                label="d:profit_and_loss",
                input_tokens=1_000,
                output_tokens=100,
                latency_ms=ms,
                pages=1,
            )
        )
    summary = ledger.summary()
    assert summary["calls"] == 4
    assert summary["pages"] == 4
    assert summary["median_latency_ms"] == pytest.approx(250.0)
    assert summary["p90_latency_ms"] == pytest.approx(400.0)
    assert summary["usd_per_page"] == pytest.approx(summary["total_usd"] / 4)
    assert summary["prices_as_of"]
    json.dumps(ledger.to_dict())


def test_empty_ledger_reports_none_rather_than_zero_for_latency():
    # Zero would read as "instant", which is a different claim from "no data".
    summary = CostLedger().summary()
    assert summary["median_latency_ms"] is None
    assert summary["usd_per_page"] is None
    assert summary["total_usd"] == 0.0


def test_ledger_writes_a_cost_record(tmp_path):
    ledger = CostLedger()
    ledger.record(CallCost(model="stub", label="d:x", pages=1))
    path = ledger.write(tmp_path / "nested" / "cost.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["summary"]["calls"] == 1
    assert data["calls"][0]["usd"] == 0.0
