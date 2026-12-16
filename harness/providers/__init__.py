"""Model providers behind one interface. See base.py."""

from __future__ import annotations

from harness.providers.base import (
    STOP_END, STOP_ERROR, STOP_MALFORMED, STOP_MAX_TOKENS, STOP_REFUSAL, STOP_TOOL_USE,
    Provider, ProviderError, ToolCall, ToolOutcome, Turn,
)

DEFAULT_PROVIDER = "gemini"
DEFAULT_MODELS = {"anthropic": "claude-opus-5-5", "gemini": "gemini-3.8-flash"}
PROVIDERS = tuple(DEFAULT_MODELS)


def make_provider(name: str, model: str | None = None, effort: str = "high",
                  max_tokens: int | None = None, refusal_fallback: bool = True, client=None) -> Provider:
    model = model or DEFAULT_MODELS[name]
    if name == "anthropic":
        from harness.providers.anthropic_provider import AnthropicProvider
        return AnthropicProvider(model=model, effort=effort, max_tokens=max_tokens or 16000,
                                 refusal_fallback=refusal_fallback, client=client)
    if name == "gemini":
        from harness.providers.gemini_provider import GeminiProvider
        return GeminiProvider(model=model, effort=effort, max_tokens=max_tokens or 32768, client=client)
    raise ValueError(f"unknown provider {name!r}; choose from {PROVIDERS}")


__all__ = [
    "DEFAULT_MODELS", "DEFAULT_PROVIDER", "PROVIDERS", "Provider", "ProviderError", "ToolCall", "ToolOutcome", "Turn",
    "make_provider", "STOP_END", "STOP_ERROR", "STOP_MALFORMED", "STOP_MAX_TOKENS", "STOP_REFUSAL", "STOP_TOOL_USE",
]
