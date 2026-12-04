"""Providers for pipeline stage 3.

The registry is a plain dict so that "how would you swap in a different
provider tomorrow?" has a one-line answer: write a ``Provider`` subclass and
add it here. ``base`` imports nothing provider-specific, and ``claude`` is
imported lazily so the package — and the test suite — loads without the
``anthropic`` SDK or any credentials.
"""

from __future__ import annotations

from .base import PageInput, Provider, ReadRequest, ReadResult, fields_for
from .stub import StubProvider

PROVIDERS: dict[str, str] = {
    "claude": "tieout.providers.claude:ClaudeProvider",
    "ollama": "tieout.providers.ollama:OllamaProvider",
    "stub": "tieout.providers.stub:StubProvider",
}


def build(name: str, **kwargs) -> Provider:
    """Instantiate a provider by name, importing its module only if used."""
    try:
        target = PROVIDERS[name]
    except KeyError as exc:
        known = ", ".join(sorted(PROVIDERS))
        raise KeyError(f"unknown provider {name!r}; known: {known}") from exc

    module_name, class_name = target.split(":")
    import importlib

    module = importlib.import_module(module_name)
    cls = getattr(module, class_name)

    if name == "ollama":
        # Ollama has no effort knob. Dropping it here rather than at every
        # call site keeps the CLI able to pass the same flags to any provider.
        kwargs = {k: v for k, v in kwargs.items() if k != "effort"}

    if name == "stub":
        # The stub takes no model/effort; drop those rather than making every
        # call site branch on provider name.
        kwargs = {
            k: v for k, v in kwargs.items() if k not in {"model", "effort"}
        }
    return cls(**{k: v for k, v in kwargs.items() if v is not None})


__all__ = [
    "PROVIDERS",
    "PageInput",
    "Provider",
    "ReadRequest",
    "ReadResult",
    "StubProvider",
    "build",
    "fields_for",
]
