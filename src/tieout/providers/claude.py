"""Claude provider for pipeline stage 3.

The only module in the project that imports ``anthropic``. Everything it
returns is a ``RawFact`` from the stage-A schema, so swapping this file for a
different model means writing one class with one method and changing one CLI
flag — see ``notes/stage-c.md``.

Structured output is used rather than prose parsing: the response is validated
against the stage-A contract by the SDK before this module sees it, so a
malformed reading is an exception at the call site instead of a plausible
string that fails three stages later.
"""

from __future__ import annotations

import base64
import hashlib
import os
import time
from dataclasses import replace
from typing import Any

from ..cost import CallCost
from ..schema import RawFact
from .base import Provider, ReadRequest, ReadResult
from .prompt import (
    SYSTEM_PROMPT,
    PageReading,
    compose_note,
    keep_requested,
    task_text,
)

DEFAULT_MODEL = "claude-opus-5-5"

#: Opus 5.5 defaults to medium effort. Reading a table is not a reasoning
#: problem, so medium is the starting point rather than a measured optimum —
#: no effort sweep has been run (see notes/stage-c.md, "Still don't know").
DEFAULT_EFFORT = "medium"

#: Thinking is billed as output and counts against max_tokens on Opus 5.5, so
#: this is not sized for 13 short facts — it is sized for 13 short facts plus
#: adaptive thinking about a dense table.
MAX_TOKENS = 16_000



class ClaudeProvider(Provider):
    name = "claude"

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        effort: str = DEFAULT_EFFORT,
        client: Any | None = None,
        cache_system_prompt: bool = True,
    ) -> None:
        self.model = model
        self.effort = effort
        self.cache_system_prompt = cache_system_prompt
        self._client = client

    # -- client -----------------------------------------------------------

    @property
    def client(self) -> Any:
        """Constructed lazily so importing this module needs no credentials —
        `tieout read --provider stub` and the whole test suite must work with
        no key present."""
        if self._client is None:
            import anthropic

            # Zero-arg construction on purpose: the SDK resolves
            # ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or a logged-in profile,
            # so an unset env var does not mean there are no credentials.
            self._client = anthropic.Anthropic()
        return self._client

    @staticmethod
    def credentials_present() -> bool:
        """Best-effort check used by the CLI to fail early with a useful
        message rather than deep inside a call. Not authoritative: a profile
        on disk is also valid and is not visible here."""
        return bool(
            os.environ.get("ANTHROPIC_API_KEY")
            or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        )

    def fingerprint(self) -> dict:
        """Adds the effort level and a digest of the system prompt.

        The prompt is in this file, so editing it is the easiest way to change
        every answer in a run without changing anything the cache would
        otherwise notice. Hashing it means an edit invalidates the cache
        automatically rather than needing someone to remember.
        """
        return {
            "provider": self.name,
            "model": self.model,
            "effort": self.effort,
            "system_prompt": hashlib.sha256(
                SYSTEM_PROMPT.encode("utf-8")
            ).hexdigest()[:16],
            "cache_system_prompt": self.cache_system_prompt,
        }

    # -- reading ----------------------------------------------------------

    def read(self, request: ReadRequest) -> ReadResult:
        content = self._build_content(request)
        started = time.perf_counter()

        try:
            response = self.client.messages.parse(
                model=self.model,
                max_tokens=MAX_TOKENS,
                output_config={"effort": self.effort},
                system=self._system_blocks(),
                messages=[{"role": "user", "content": content}],
                output_format=PageReading,
            )
        except Exception as exc:  # deliberately broad: see Provider.read
            latency = (time.perf_counter() - started) * 1000.0
            return ReadResult(
                request=request,
                facts=[],
                cost=CallCost(
                    model=self.model,
                    label=request.label,
                    latency_ms=latency,
                    pages=len(request.pages),
                    error=f"{type(exc).__name__}: {exc}",
                ),
            )

        latency = (time.perf_counter() - started) * 1000.0
        usage = response.usage
        cost = CallCost(
            model=self.model,
            label=request.label,
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            latency_ms=latency,
            pages=len(request.pages),
        )

        reading: PageReading | None = response.parsed_output
        if reading is None:
            # `parsed_output` is Optional: it is None when no text block
            # carries a parsed object, which happens when the response stops
            # at max_tokens, is a refusal, or contains only thinking. Reading
            # `.facts` off it would raise outside the try above and take the
            # whole run down on one bad page.
            #
            # The cost is kept. Those tokens were spent whatever came back,
            # and a run that under-reports what it was billed for is the same
            # class of error as one that invents a figure.
            stop = getattr(response, "stop_reason", None)
            return ReadResult(
                request=request,
                facts=[],
                cost=_with_error(
                    cost, f"no parsed output (stop_reason={stop or 'unknown'})"
                ),
                note=(
                    "the model returned no structured reading for these pages"
                    + (
                        ". It stopped at max_tokens, so the answer was cut off "
                        "rather than withheld - raise MAX_TOKENS or send fewer "
                        "pages per call"
                        if stop == "max_tokens"
                        else ""
                    )
                ),
            )

        facts = keep_requested(reading.facts, request)
        note = compose_note(reading, dropped=len(reading.facts) - len(facts))

        return ReadResult(request=request, facts=facts, cost=cost, note=note)

    # -- request construction ---------------------------------------------

    def _system_blocks(self) -> list[dict]:
        block: dict[str, Any] = {"type": "text", "text": SYSTEM_PROMPT}
        if self.cache_system_prompt:
            # The system prompt is byte-identical across every call in a run,
            # so it is the one thing worth caching. Whether the prefix clears
            # the model's minimum cacheable length is unmeasured.
            block["cache_control"] = {"type": "ephemeral"}
        return [block]

    def _build_content(self, request: ReadRequest) -> list[dict]:
        content: list[dict] = []

        for page in request.pages:
            content.append(
                {
                    "type": "text",
                    "text": f"--- PDF page {page.number} ---",
                }
            )
            if page.image_path is not None and page.image_path.exists():
                content.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": base64.standard_b64encode(
                                page.image_path.read_bytes()
                            ).decode("ascii"),
                        },
                    }
                )
            if page.has_text_layer:
                # Supplied so a figure can be transcribed character-exactly.
                # The image is what the table is read from; this is what the
                # characters are copied from.
                content.append(
                    {
                        "type": "text",
                        "text": (
                            f"Text layer extracted from page {page.number}, "
                            "with table rows reassembled from the PDF's own "
                            "word coordinates. Column boundaries are not "
                            "marked, so use the image to decide which column "
                            "a figure is in, and use this to copy the "
                            "characters exactly:\n\n"
                            f"{page.row_text}"
                        ),
                    }
                )

        content.append({"type": "text", "text": task_text(request)})
        return content


def _with_error(cost: CallCost, message: str) -> CallCost:
    """The same billed call, marked as having failed.

    ``CallCost`` is frozen, so this replaces rather than mutates. The token
    counts are carried over deliberately: a call that returned nothing useful
    still cost what it cost, and ``CostLedger.failures`` is how that shows up
    in COST.md rather than vanishing.
    """
    return replace(cost, error=message)



__all__ = [
    "ClaudeProvider",
    "PageReading",
    "SYSTEM_PROMPT",
    "DEFAULT_MODEL",
    "Units",
]
