"""The Claude call path, exercised offline.

No model call has ever been made from this repo - stage C is blocked on a
credential - which means the first one will be the first time this code runs
for real, and it will cost money. So everything about the call that can be
checked without making it is checked here: that the request is shaped the way
the installed SDK accepts, and that the response handling survives the answers
a model actually gives, including the ones that are not a clean reading.

The fakes mirror the SDK's own shapes rather than inventing convenient ones.
``ParsedMessage.parsed_output`` in particular is a *property returning
Optional*, not a field, and the None case is the one that would otherwise take
a whole run down on one bad page.
"""

from __future__ import annotations

import base64
import inspect
from pathlib import Path

import pytest

from tieout.providers.base import PageInput, ReadRequest
from tieout.providers.claude import (
    DEFAULT_EFFORT,
    DEFAULT_MODEL,
    MAX_TOKENS,
    ClaudeProvider,
    PageReading,
)
from tieout.schema import Field13, RawFact, Statement


class FakeUsage:
    def __init__(self, **kw):
        self.input_tokens = kw.get("input_tokens", 1200)
        self.output_tokens = kw.get("output_tokens", 340)
        self.cache_read_input_tokens = kw.get("cache_read_input_tokens", 0)
        self.cache_creation_input_tokens = kw.get("cache_creation_input_tokens", 0)


class FakeResponse:
    """Shaped like ``ParsedMessage``: parsed_output may be None."""

    def __init__(self, parsed, *, stop_reason="end_turn", usage=None):
        self.parsed_output = parsed
        self.stop_reason = stop_reason
        self.usage = usage or FakeUsage()


class FakeClient:
    """Records the kwargs it was called with, returns a scripted response."""

    def __init__(self, response):
        self._response = response
        self.calls: list[dict] = []

        outer = self

        class _Messages:
            def parse(self, **kwargs):
                outer.calls.append(kwargs)
                if isinstance(outer._response, Exception):
                    raise outer._response
                return outer._response

        self.messages = _Messages()


def page(number: int = 273, image: Path | None = None, text: str = "") -> PageInput:
    return PageInput(
        number=number,
        image_path=image,
        text=text,
        width=595.0,
        height=842.0,
        has_text_layer=bool(text.strip()),
    )


def request(*pages: PageInput) -> ReadRequest:
    from tieout.providers import fields_for

    return ReadRequest(
        doc_id="infy_fy24",
        statement=Statement.PROFIT_AND_LOSS,
        pages=pages or (page(),),
        fields=fields_for(Statement.PROFIT_AND_LOSS),
    )


def a_fact(
    field: Field13 = Field13.REVENUE_FROM_OPERATIONS,
    printed: str = "1,53,670",
    page_number: int = 273,
) -> RawFact:
    return RawFact(
        field=field,
        value_as_printed=printed,
        row_label_as_printed="Revenue from operations",
        page=page_number,
    )


# --------------------------------------------------------------------------
# The request is shaped the way the installed SDK accepts
# --------------------------------------------------------------------------


def test_every_kwarg_we_send_exists_on_the_installed_sdk():
    """The call has never run. If a parameter name has drifted, this is where
    it should be found - not on the first billed request."""
    anthropic = pytest.importorskip("anthropic")
    from anthropic.resources.messages import Messages

    accepted = set(inspect.signature(Messages.parse).parameters)
    client = FakeClient(FakeResponse(PageReading(facts=[a_fact()])))
    ClaudeProvider(client=client).read(request())

    sent = set(client.calls[0])
    assert sent <= accepted, f"not accepted by anthropic {anthropic.__version__}: {sent - accepted}"


def test_the_effort_we_send_is_one_the_sdk_allows():
    pytest.importorskip("anthropic")
    from anthropic.types import OutputConfigParam

    annotation = str(OutputConfigParam.__annotations__["effort"])
    assert f"'{DEFAULT_EFFORT}'" in annotation, annotation


def test_the_call_carries_the_model_effort_and_token_budget():
    client = FakeClient(FakeResponse(PageReading(facts=[a_fact()])))
    ClaudeProvider(client=client).read(request())
    sent = client.calls[0]
    assert sent["model"] == DEFAULT_MODEL
    assert sent["max_tokens"] == MAX_TOKENS
    assert sent["output_config"] == {"effort": DEFAULT_EFFORT}
    assert sent["output_format"] is PageReading


def test_the_page_image_is_sent_as_base64_png(tmp_path):
    image = tmp_path / "page-0273.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nnot-really-a-png")
    client = FakeClient(FakeResponse(PageReading(facts=[])))
    ClaudeProvider(client=client).read(request(page(273, image=image)))

    blocks = client.calls[0]["messages"][0]["content"]
    images = [b for b in blocks if b["type"] == "image"]
    assert len(images) == 1
    assert images[0]["source"]["media_type"] == "image/png"
    assert base64.standard_b64decode(images[0]["source"]["data"]) == image.read_bytes()


def test_a_page_with_no_raster_still_sends_its_text(tmp_path):
    """Rasterisation can be skipped; the call must not silently send nothing."""
    client = FakeClient(FakeResponse(PageReading(facts=[])))
    ClaudeProvider(client=client).read(
        request(page(273, image=None, text="Revenue from operations 1,53,670"))
    )
    blocks = client.calls[0]["messages"][0]["content"]
    assert not [b for b in blocks if b["type"] == "image"]
    assert any("1,53,670" in b.get("text", "") for b in blocks)


def test_the_page_number_is_stated_in_the_prompt():
    """Rule 4 of the system prompt tells the model to use the page number from
    the heading rather than compute one, so the heading has to be there."""
    client = FakeClient(FakeResponse(PageReading(facts=[])))
    ClaudeProvider(client=client).read(request(page(528)))
    blocks = client.calls[0]["messages"][0]["content"]
    assert any("PDF page 528" in b.get("text", "") for b in blocks)


def test_the_system_prompt_is_cached_by_default_and_can_be_turned_off():
    client = FakeClient(FakeResponse(PageReading(facts=[])))
    ClaudeProvider(client=client).read(request())
    assert client.calls[0]["system"][0]["cache_control"] == {"type": "ephemeral"}

    plain = FakeClient(FakeResponse(PageReading(facts=[])))
    ClaudeProvider(client=plain, cache_system_prompt=False).read(request())
    assert "cache_control" not in plain.calls[0]["system"][0]


# --------------------------------------------------------------------------
# The response handling survives what a model actually returns
# --------------------------------------------------------------------------


def test_a_clean_reading_becomes_facts_and_a_costed_call():
    client = FakeClient(
        FakeResponse(
            PageReading(facts=[a_fact()]),
            usage=FakeUsage(
                input_tokens=5000,
                output_tokens=400,
                cache_read_input_tokens=1800,
                cache_creation_input_tokens=120,
            ),
        )
    )
    result = ClaudeProvider(client=client).read(request())

    assert [f.field for f in result.facts] == [Field13.REVENUE_FROM_OPERATIONS]
    assert result.cost.error is None
    assert result.cost.input_tokens == 5000
    assert result.cost.cache_read_tokens == 1800
    assert result.cost.cache_write_tokens == 120
    assert result.cost.pages == 1
    assert result.cost.latency_ms > 0
    assert result.cost.usd > 0


def test_no_parsed_output_is_an_error_not_an_attribute_error():
    """`parsed_output` is a property returning Optional. It is None when the
    response stops at max_tokens, refuses, or holds only thinking - and
    reading `.facts` off None would raise outside the provider's try block and
    take the whole run down on one bad page."""
    client = FakeClient(FakeResponse(None, stop_reason="max_tokens"))
    result = ClaudeProvider(client=client).read(request())

    assert result.facts == []
    assert "no parsed output" in result.cost.error
    assert "max_tokens" in result.cost.error
    assert "raise MAX_TOKENS" in result.note


def test_a_truncated_call_still_reports_what_it_was_billed():
    """Those tokens were spent whatever came back. A run that under-reports
    what it was billed for is the same class of error as one that invents a
    figure."""
    client = FakeClient(
        FakeResponse(
            None,
            stop_reason="max_tokens",
            usage=FakeUsage(input_tokens=9000, output_tokens=16000),
        )
    )
    cost = ClaudeProvider(client=client).read(request()).cost
    assert (cost.input_tokens, cost.output_tokens) == (9000, 16000)
    assert cost.usd > 0
    assert cost.error


def test_an_unknown_stop_reason_is_still_reported():
    client = FakeClient(FakeResponse(None, stop_reason=None))
    result = ClaudeProvider(client=client).read(request())
    assert "stop_reason=unknown" in result.cost.error


def test_an_sdk_exception_is_recorded_rather_than_raised():
    client = FakeClient(RuntimeError("overloaded_error"))
    result = ClaudeProvider(client=client).read(request())
    assert result.facts == []
    assert "RuntimeError: overloaded_error" in result.cost.error
    assert result.cost.pages == 1


def test_out_of_scope_fields_are_dropped_and_the_note_says_so():
    """Structured output guarantees the shape, not the scope."""
    client = FakeClient(
        FakeResponse(
            PageReading(
                facts=[
                    a_fact(),
                    a_fact(Field13.TOTAL_EQUITY, "75,000.00"),
                ]
            )
        )
    )
    result = ClaudeProvider(client=client).read(request())
    assert [f.field for f in result.facts] == [Field13.REVENUE_FROM_OPERATIONS]
    assert result.note and "1" in result.note


def test_a_wrong_basis_page_returning_nothing_is_a_clean_empty_result():
    """System prompt rule 7: a standalone page read correctly is worse than a
    page not read, so the model is told to return nothing and say why."""
    client = FakeClient(
        FakeResponse(
            PageReading(facts=[], note="heading says Standalone, not Consolidated")
        )
    )
    result = ClaudeProvider(client=client).read(request())
    assert result.facts == []
    assert result.cost.error is None
    assert "Standalone" in result.note
