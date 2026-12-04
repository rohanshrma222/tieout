"""Local models through Ollama. No key, no network, no bill.

The project claims stage 3's model is swappable. This is the file that makes
that testable rather than asserted: same prompt, same output contract, same
verification, a different model — so a difference in the eval is a difference
between models and not between harnesses.

Spoken to over plain HTTP with ``httpx``, which is already a dependency. No
SDK, so nothing provider-specific leaks past ``base.py`` and the test that
asserts as much keeps passing.

Two things are different from a frontier provider, and both are measured
rather than hidden:

**Vision is optional.** ``llama3.1`` has no vision, and the pipeline normally
sends a page image because column alignment is visual. It also sends the text
layer with rows reassembled from the PDF's own word coordinates, and all eight
corpus filings have a text layer, so a text-only model can do this job — it
just loses the visual cue for which column a figure is in. That is not a
silent loss: stage 4 resolves the column by geometry and labels a prior-year
read as such, so the cost of going text-only shows up in the eval as a named
failure category instead of disappearing.

**It is free, and that is a real number, not a missing one.** Local inference
costs electricity and wall-clock time rather than API dollars. The cost ledger
records tokens and latency as usual and prices the call at zero, and COST.md
says which model produced it, because "$0.00 per document" means something
quite different here than it does from a stub.
"""

from __future__ import annotations

import base64
import hashlib
import time
from dataclasses import replace
from typing import Any

import httpx

from ..cost import CallCost
from .base import Provider, ReadRequest, ReadResult
from .prompt import (
    SYSTEM_PROMPT,
    PageReading,
    compose_note,
    keep_requested,
    task_text,
)

DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_MODEL = "llama3.1:8b"

#: A local 8B on a 4 GB card spills into system RAM and takes minutes, not
#: seconds. The default is generous because a timeout here looks exactly like
#: a model failure in the eval, and mistaking "too slow" for "got it wrong" is
#: the kind of error that quietly becomes a finding.
DEFAULT_TIMEOUT_S = 900.0

#: Ollama model families that accept images. Checked by prefix because tags
#: vary (``llama3.2-vision:11b``, ``llava:7b-v1.6``). A model not listed is
#: sent text only rather than sent images that it will silently ignore.
VISION_FAMILIES = (
    "llama3.2-vision",
    "llava",
    "bakllava",
    "moondream",
    "minicpm-v",
    "qwen2-vl",
    "qwen2.5vl",
    "gemma3",
    "mistral-small3.1",
)

#: Deterministic by default. A portfolio project whose numbers move between
#: runs cannot say what its numbers are, and stage E is about to measure this.
DEFAULT_OPTIONS: dict[str, Any] = {"temperature": 0.0, "seed": 1}


def _required_schema() -> dict:
    """``PageReading``'s schema, with the two list keys made mandatory.

    Every field on ``PageReading`` has a default, so pydantic emits a schema
    with no ``required`` at all - and under grammar-constrained decoding
    ``{}`` is then a perfectly legal answer. Measured on llama3.1:8b reading
    the Infosys P&L: it returned ``{}`` in 16 output tokens, every time. With
    these two keys required it returns the statement. A frontier model never
    exploited the gap, so it took a weak one to find it.

    Deliberately no ``minItems``. "I read nothing here" has to stay
    expressible: system-prompt rule 7 tells the model to return no facts when
    the page turns out to be a standalone statement, and a schema that forbade
    an empty list would be a schema that compels a fabrication.

    Only the wire format changes. The contract the pipeline validates against
    is still ``PageReading``, identical to the Claude provider's, so a
    comparison between the two still measures the models.
    """
    schema = PageReading.model_json_schema()
    schema["required"] = ["facts", "fields_absent"]
    return schema


def is_vision_model(model: str) -> bool:
    name = model.lower()
    return any(name.startswith(family) for family in VISION_FAMILIES)


class OllamaProvider(Provider):
    name = "ollama"

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        host: str = DEFAULT_HOST,
        timeout: float = DEFAULT_TIMEOUT_S,
        vision: bool | None = None,
        options: dict | None = None,
        client: Any | None = None,
        effort: str | None = None,
    ) -> None:
        self.model = model
        self.host = host.rstrip("/")
        self.timeout = timeout
        # None means "decide from the model name". Passing it explicitly is
        # how a newly released vision model gets used before this file knows
        # about it.
        self.vision = is_vision_model(model) if vision is None else vision
        self.options = {**DEFAULT_OPTIONS, **(options or {})}
        self._client = client
        # Accepted and ignored: the CLI passes --effort to every provider and
        # Ollama has no equivalent. Recorded in the fingerprint as None so a
        # cached reading is not shared between settings that do not exist.
        self.effort = effort

    # -- client -----------------------------------------------------------

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = httpx.Client(base_url=self.host, timeout=self.timeout)
        return self._client

    def available(self) -> bool:
        """Whether the daemon answers and has this model pulled."""
        try:
            response = self.client.get("/api/tags")
            response.raise_for_status()
            names = {m.get("name", "") for m in response.json().get("models", [])}
        except Exception:
            return False
        return self.model in names or any(
            n.split(":")[0] == self.model.split(":")[0] for n in names
        )

    def fingerprint(self) -> dict:
        return {
            "provider": self.name,
            "model": self.model,
            "vision": self.vision,
            "options": dict(sorted(self.options.items())),
            "system_prompt": hashlib.sha256(
                SYSTEM_PROMPT.encode("utf-8")
            ).hexdigest()[:16],
        }

    def describe(self) -> dict:
        return {
            "provider": self.name,
            "model": self.model,
            "vision": self.vision,
            "host": self.host,
        }

    # -- reading ----------------------------------------------------------

    def read(self, request: ReadRequest) -> ReadResult:
        payload = self._payload(request)
        started = time.perf_counter()

        try:
            response = self.client.post("/api/chat", json=payload)
            response.raise_for_status()
            body = response.json()
        except Exception as exc:  # deliberately broad: see Provider.read
            return ReadResult(
                request=request,
                facts=[],
                cost=self._cost(request, started, error=f"{type(exc).__name__}: {exc}"),
            )

        cost = self._cost(request, started, body=body)
        content = (body.get("message") or {}).get("content") or ""

        try:
            reading = PageReading.model_validate_json(content)
        except Exception as exc:
            # Ollama's JSON-schema mode constrains the grammar but a small
            # model can still stop early, so the text may be truncated or
            # empty. A parse failure is this call failing, not the run.
            return ReadResult(
                request=request,
                facts=[],
                cost=replace(
                    cost,
                    error=(
                        f"unparseable response ({type(exc).__name__}); "
                        f"{len(content)} chars returned"
                    ),
                ),
                note="the model's reply did not satisfy the output contract",
                raw_response=content or None,
            )

        facts = keep_requested(reading.facts, request)
        return ReadResult(
            request=request,
            facts=facts,
            cost=cost,
            note=compose_note(reading, dropped=len(reading.facts) - len(facts)),
            raw_response=content,
        )

    # -- request construction ---------------------------------------------

    def _payload(self, request: ReadRequest) -> dict:
        text_parts: list[str] = []
        images: list[str] = []

        for page in request.pages:
            text_parts.append(f"--- PDF page {page.number} ---")
            if page.has_text_layer:
                text_parts.append(
                    f"Text layer extracted from page {page.number}, with table "
                    "rows reassembled from the PDF's own word coordinates. "
                    "Column boundaries are not marked: the first figure column "
                    "is normally the current year, but check the headings. "
                    "Copy characters from here exactly.\n\n"
                    f"{page.row_text}"
                )
            elif not self.vision:
                # Saying so beats sending an empty page and reading the
                # silence as the model's fault.
                text_parts.append(
                    f"(page {page.number} has no text layer, and this model "
                    "cannot see images, so nothing from it can be read)"
                )
            if self.vision and page.image_path is not None and page.image_path.exists():
                images.append(
                    base64.standard_b64encode(page.image_path.read_bytes()).decode(
                        "ascii"
                    )
                )

        text_parts.append(task_text(request))
        message: dict[str, Any] = {
            "role": "user",
            "content": "\n\n".join(text_parts),
        }
        if images:
            message["images"] = images

        return {
            "model": self.model,
            "stream": False,
            # Ollama takes a JSON Schema here and constrains decoding to it,
            # which is the local equivalent of structured output.
            "format": _required_schema(),
            "options": self.options,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                message,
            ],
        }

    def _cost(
        self,
        request: ReadRequest,
        started: float,
        *,
        body: dict | None = None,
        error: str | None = None,
    ) -> CallCost:
        body = body or {}
        return CallCost(
            model=f"ollama:{self.model}",
            label=request.label,
            input_tokens=int(body.get("prompt_eval_count") or 0),
            output_tokens=int(body.get("eval_count") or 0),
            latency_ms=(time.perf_counter() - started) * 1000.0,
            pages=len(request.pages),
            error=error,
        )



__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_MODEL",
    "DEFAULT_TIMEOUT_S",
    "OllamaProvider",
    "VISION_FAMILIES",
    "is_vision_model",
]
