"""The local provider, and the three bugs a weak model found.

A frontier model is forgiving of a sloppy contract: it does the sensible
thing where the schema permits a lazy one, and picks the right cell where the
geometry is ambiguous. An 8B does not. Running llama3.1:8b over the corpus
surfaced three defects that Claude would probably never have shown, and all
three were in shared code rather than in this provider.
"""

from __future__ import annotations

import pytest

from tieout.cost import CallCost, CostLedger, is_local
from tieout.providers import PROVIDERS, build, fields_for
from tieout.providers.base import PageInput, ReadRequest
from tieout.providers.ollama import (
    DEFAULT_MODEL,
    OllamaProvider,
    _required_schema,
    is_vision_model,
)
from tieout.providers.prompt import PageReading, keep_requested
from tieout.schema import Column, Field13, RawFact, Statement


class FakeResponse:
    def __init__(self, payload: dict, status: int = 200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeHttp:
    def __init__(self, content: str = "", *, status: int = 200, tags=None):
        self.content = content
        self.status = status
        self.tags = tags or {"models": [{"name": DEFAULT_MODEL}]}
        self.posts: list[dict] = []

    def post(self, url, json=None, **kw):
        self.posts.append(json)
        return FakeResponse(
            {
                "message": {"content": self.content},
                "prompt_eval_count": 1845,
                "eval_count": 412,
            },
            self.status,
        )

    def get(self, url, **kw):
        return FakeResponse(self.tags)


def _request(pages=(273,), fields=None) -> ReadRequest:
    return ReadRequest(
        doc_id="infy_fy24",
        statement=Statement.PROFIT_AND_LOSS,
        pages=tuple(
            PageInput(
                number=n,
                image_path=None,
                text="Revenue from operations 2.18 153,670 146,767",
                width=612.0,
                height=792.0,
                has_text_layer=True,
                rows=("Revenue from operations 2.18 153,670 146,767",),
            )
            for n in pages
        ),
        fields=fields or fields_for(Statement.PROFIT_AND_LOSS),
    )


def _fact(field, printed, column=Column.CURRENT_YEAR, page=273) -> RawFact:
    return RawFact(
        field=field,
        value_as_printed=printed,
        row_label_as_printed="Revenue from operations",
        page=page,
        column=column,
    )


# --------------------------------------------------------------------------
# Bug 1: an all-optional schema lets a weak model say nothing
# --------------------------------------------------------------------------


def test_the_wire_schema_requires_the_facts_key():
    """Every field on PageReading has a default, so pydantic emits a schema
    with no `required` at all - and `{}` is then a legal answer under
    grammar-constrained decoding. Measured: llama3.1:8b returned exactly that,
    in 16 output tokens, every time."""
    assert PageReading.model_json_schema().get("required") is None
    assert _required_schema()["required"] == ["facts", "fields_absent"]


def test_the_wire_schema_still_permits_an_empty_reading():
    """No minItems, on purpose. System-prompt rule 7 tells the model to return
    no facts when the page is a standalone statement, so a schema that forbade
    an empty list would be a schema that compels a fabrication."""
    assert "minItems" not in _required_schema()["properties"]["facts"]
    assert PageReading.model_validate_json('{"facts": [], "fields_absent": []}')


def test_only_the_wire_format_differs_from_the_other_provider():
    """The contract the pipeline validates against has to stay identical, or a
    model comparison measures the contracts."""
    relaxed = PageReading.model_json_schema()
    strict = _required_schema()
    assert strict["properties"] == relaxed["properties"]


# --------------------------------------------------------------------------
# Bug 2: duplicate fields were resolved by arrival order
# --------------------------------------------------------------------------


def test_the_current_year_wins_when_a_field_arrives_twice():
    """llama3.1:8b returns both columns of a comparative statement as separate
    facts for the same field. First-wins made the answer depend on the order
    the model happened to emit them in."""
    request = _request()
    prior_first = [
        _fact(Field13.TOTAL_INCOME, "1,49,468", Column.PRIOR_YEAR),
        _fact(Field13.TOTAL_INCOME, "1,58,381", Column.CURRENT_YEAR),
    ]
    kept = keep_requested(prior_first, request)
    assert [f.value_as_printed for f in kept] == ["1,58,381"]

    # And the reverse order must give the same answer.
    kept = keep_requested(list(reversed(prior_first)), request)
    assert [f.value_as_printed for f in kept] == ["1,58,381"]


def test_output_order_follows_the_request_not_the_model():
    """Two providers returning the same facts in a different sequence must
    produce identical output, or a diff between them is noise."""
    request = _request()
    facts = [
        _fact(Field13.PROFIT_BEFORE_TAX, "35,988"),
        _fact(Field13.REVENUE_FROM_OPERATIONS, "1,53,670"),
    ]
    forwards = [f.field for f in keep_requested(facts, request)]
    backwards = [f.field for f in keep_requested(list(reversed(facts)), request)]
    assert forwards == backwards
    assert forwards == [Field13.REVENUE_FROM_OPERATIONS, Field13.PROFIT_BEFORE_TAX]


def test_a_prior_year_only_field_is_still_kept():
    """Preferring current year must not mean discarding a field the model only
    ever saw in the comparative column - that is a measurable miss, not a gap."""
    kept = keep_requested(
        [_fact(Field13.TOTAL_INCOME, "1,49,468", Column.PRIOR_YEAR)], _request()
    )
    assert [f.value_as_printed for f in kept] == ["1,49,468"]


# --------------------------------------------------------------------------
# The provider itself
# --------------------------------------------------------------------------


def test_it_is_in_the_registry_and_ignores_the_effort_flag():
    """The CLI passes --effort to every provider; Ollama has no equivalent."""
    assert "ollama" in PROVIDERS
    provider = build("ollama", model=DEFAULT_MODEL, effort="high")
    assert provider.name == "ollama"
    assert provider.effort is None


def test_a_local_call_is_priced_at_zero_without_tripping_the_unknown_guard():
    """Free in the sense that nobody is billed, not that nothing was spent -
    which is why the latency is still recorded."""
    cost = CallCost(
        model="ollama:llama3.1:8b",
        label="infy_fy24:profit_and_loss",
        input_tokens=1845,
        output_tokens=412,
        latency_ms=94_000.0,
    )
    assert is_local(cost.model)
    assert cost.usd == 0.0
    assert cost.total_tokens == 2257
    ledger = CostLedger()
    ledger.record(cost)
    assert ledger.summary()["total_usd"] == 0.0
    assert ledger.summary()["median_latency_ms"] == 94_000.0


def test_an_unpriced_hosted_model_still_raises():
    """The local exemption must not become a hole the guard falls through."""
    from tieout.cost import UnknownModelError

    with pytest.raises(UnknownModelError):
        _ = CallCost(model="claude-opus-5-6-typo", label="x").usd


@pytest.mark.parametrize(
    "model, vision",
    [
        ("llama3.1:8b", False),
        ("nomic-embed-text", False),
        ("llama3.2-vision:11b", True),
        ("llava:7b-v1.6", True),
        ("moondream", True),
    ],
)
def test_vision_is_detected_from_the_model_family(model, vision):
    assert is_vision_model(model) is vision
    assert OllamaProvider(model=model).vision is vision


def test_vision_can_be_forced_for_a_model_this_file_does_not_know():
    assert OllamaProvider(model="brand-new-vlm:4b", vision=True).vision is True


def test_a_text_only_model_is_sent_no_images(tmp_path):
    image = tmp_path / "p.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    request = ReadRequest(
        doc_id="infy_fy24",
        statement=Statement.PROFIT_AND_LOSS,
        pages=(
            PageInput(
                number=273,
                image_path=image,
                text="Revenue from operations 2.18 153,670",
                width=612.0,
                height=792.0,
                has_text_layer=True,
                rows=("Revenue from operations 2.18 153,670",),
            ),
        ),
        fields=fields_for(Statement.PROFIT_AND_LOSS),
    )
    payload = OllamaProvider(model="llama3.1:8b")._payload(request)
    assert "images" not in payload["messages"][1]
    assert "153,670" in payload["messages"][1]["content"]

    payload = OllamaProvider(model="llava:7b")._payload(request)
    assert len(payload["messages"][1]["images"]) == 1


def test_a_text_only_model_is_told_when_a_page_has_no_text_layer():
    """Otherwise an empty page reads as the model's fault."""
    request = ReadRequest(
        doc_id="scan_fy24",
        statement=Statement.PROFIT_AND_LOSS,
        pages=(
            PageInput(
                number=4,
                image_path=None,
                text="",
                width=612.0,
                height=792.0,
                has_text_layer=False,
            ),
        ),
        fields=fields_for(Statement.PROFIT_AND_LOSS),
    )
    content = OllamaProvider()._payload(request)["messages"][1]["content"]
    assert "cannot see images" in content


def test_the_request_is_deterministic_by_default():
    """A portfolio project whose numbers move between runs cannot say what its
    numbers are."""
    options = OllamaProvider()._payload(_request())["options"]
    assert options["temperature"] == 0.0
    assert "seed" in options


def test_a_clean_reply_becomes_facts_and_a_costed_call():
    http = FakeHttp(
        PageReading(
            facts=[_fact(Field13.TOTAL_INCOME, "1,58,381")], fields_absent=[]
        ).model_dump_json()
    )
    result = OllamaProvider(client=http).read(_request())
    assert [f.value_as_printed for f in result.facts] == ["1,58,381"]
    assert result.cost.error is None
    assert result.cost.input_tokens == 1845
    assert result.cost.model == "ollama:llama3.1:8b"
    assert result.cost.usd == 0.0


def test_an_unparseable_reply_is_this_call_failing_not_the_run():
    """Grammar-constrained decoding still lets a small model stop early."""
    result = OllamaProvider(client=FakeHttp('{"facts": [{"field": "rev')).read(
        _request()
    )
    assert result.facts == []
    assert "unparseable response" in result.cost.error
    assert result.raw_response


def test_a_daemon_that_is_not_running_is_recorded_not_raised():
    class Dead:
        def post(self, *a, **k):
            raise OSError("connection refused")

        def get(self, *a, **k):
            raise OSError("connection refused")

    provider = OllamaProvider(client=Dead())
    assert provider.available() is False
    result = provider.read(_request())
    assert result.facts == []
    assert "connection refused" in result.cost.error


def test_availability_matches_on_the_family_when_the_tag_differs():
    http = FakeHttp(tags={"models": [{"name": "llama3.1:8b-instruct-q4_0"}]})
    assert OllamaProvider(client=http, model="llama3.1:latest").available() is True
    assert OllamaProvider(client=http, model="mistral:7b").available() is False
