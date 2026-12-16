"""Claude via the Anthropic Messages API."""

from __future__ import annotations

from typing import Any

import anthropic

from harness.budget import Usage
from harness.providers.base import (
    STOP_END, STOP_ERROR, STOP_MAX_TOKENS, STOP_REFUSAL, STOP_TOOL_USE,
    Provider, ProviderError, ToolCall, ToolOutcome, Turn,
)
from harness.trace import jsonable

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_STOPS = {"tool_use": STOP_TOOL_USE, "end_turn": STOP_END, "max_tokens": STOP_MAX_TOKENS, "refusal": STOP_REFUSAL}


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(
        self,
        model: str = "claude-opus-5-5",
        effort: str = "high",
        max_tokens: int = 16000,
        refusal_fallback: bool = True,
        client: Any = None,
    ):
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        # A server-side fallback swaps the model mid-run, which breaks "same model
        # throughout": turns where it fires are flagged.
        self.refusal_fallback = refusal_fallback
        self.client = client or anthropic.Anthropic()
        self.system = ""
        self.tools: list[dict] = []
        self.messages: list[dict[str, Any]] = []

    def request_config(self) -> dict[str, Any]:
        return {"provider": self.name, "model": self.model, "effort": self.effort,
                "max_tokens": self.max_tokens, "refusal_fallback": self.refusal_fallback}

    def start(self, system: str, tools: list[dict], user_text: str) -> None:
        self.system = system
        self.tools = tools
        self.messages = [{"role": "user", "content": user_text}]

    def call(self) -> Turn:
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=self.system,
            tools=self.tools,
            messages=self.messages,
            output_config={"effort": self.effort},
            # Auto-caching: the growing history prefix is cached between steps.
            cache_control={"type": "ephemeral"},
        )
        try:
            if self.refusal_fallback:
                response = self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
            else:
                response = self.client.messages.create(**kwargs)
        except anthropic.APIError as e:
            raise ProviderError(f"{type(e).__name__}: {e}") from e

        # Append exactly what the API returned (thinking blocks included).
        self.messages.append({"role": "assistant", "content": response.content})

        u = response.usage
        usage = Usage(
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
            cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
        )
        iterations = getattr(u, "iterations", None) or []
        fallback = response.model != self.model or any(getattr(i, "type", None) == "fallback_message" for i in iterations)
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in response.content if b.type == "tool_use"]
        stop = _STOPS.get(response.stop_reason or "", STOP_ERROR)
        if calls and stop != STOP_MAX_TOKENS:
            stop = STOP_TOOL_USE
        detail = str(response.stop_reason)
        if response.stop_reason == "refusal":
            detail = f"refusal: {getattr(response, 'stop_details', None)}"
        return Turn(
            stop=stop,
            text="\n".join(b.text for b in response.content if b.type == "text"),
            tool_calls=calls,
            usage=usage,
            model=response.model,
            request_id=getattr(response, "_request_id", None),
            stop_detail=detail,
            fallback_used=fallback,
            raw=jsonable(response.content),
        )

    def add_tool_results(self, outcomes: list[ToolOutcome], note: str | None = None) -> None:
        content: list[dict[str, Any]] = [
            {"type": "tool_result", "tool_use_id": o.call.id, "content": o.content, "is_error": o.is_error}
            for o in outcomes
        ]
        if note:
            content.append({"type": "text", "text": note})
        self.messages.append({"role": "user", "content": content})

    def add_user_text(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def history(self) -> list[Any]:
        return jsonable(self.messages)
