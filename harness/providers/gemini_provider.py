"""Gemini via the google-genai SDK (generate_content, client-held history).

Model turns are appended exactly as returned: they carry thought signatures,
and the API rejects a conversation that drops them (MISSING_THOUGHT_SIGNATURE).
Function results go back in one user Content, one function_response part per
call, matched by call id when the API gives one, and by name otherwise.
"""

from __future__ import annotations

import os
import secrets
from typing import Any

from google import genai
from google.genai import errors, types

from harness.budget import Usage
from harness.providers.base import (
    STOP_END, STOP_ERROR, STOP_MALFORMED, STOP_MAX_TOKENS, STOP_REFUSAL, STOP_TOOL_USE,
    Provider, ProviderError, ToolCall, ToolOutcome, Turn,
)
from harness.trace import jsonable

# Thinking levels each model accepts (Gemini docs, Dec 2026). Our effort scale is
# mapped to the closest supported level at or below it.
THINKING_LEVELS: dict[str, list[str]] = {
    "gemini-3.8-flash": ["low", "medium", "high"],
    "gemini-4-hydrogen": ["low", "medium", "high", "xhigh"],
    "gemini-4-neon": ["low", "medium", "high", "xhigh"],
    "gemini-4-carbon": ["low", "medium", "high"],
}
_EFFORT_ORDER = ["minimal", "low", "medium", "high", "xhigh", "max"]

_REFUSAL_REASONS = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "MODEL_ARMOR", "LANGUAGE"}
_MALFORMED_REASONS = {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL", "MALFORMED_RESPONSE", "TOO_MANY_TOOL_CALLS"}

# Free-tier rate limits return 429; back off and retry instead of failing the run.
RETRY = types.HttpRetryOptions(attempts=8, initial_delay=5.0, max_delay=90.0, exp_base=2.0, jitter=1.0,
                               http_status_codes=[429, 500, 502, 503, 504])


def thinking_level(model: str, effort: str) -> str:
    supported = THINKING_LEVELS.get(model, ["low", "medium", "high"])
    want = _EFFORT_ORDER.index(effort) if effort in _EFFORT_ORDER else _EFFORT_ORDER.index("high")
    candidates = [lvl for lvl in supported if _EFFORT_ORDER.index(lvl) <= want]
    return candidates[-1] if candidates else supported[0]


def _strip_unsupported(schema: Any) -> Any:
    """Drop JSON-Schema keys Gemini's function schemas may reject."""
    if isinstance(schema, dict):
        return {k: _strip_unsupported(v) for k, v in schema.items() if k != "additionalProperties"}
    if isinstance(schema, list):
        return [_strip_unsupported(v) for v in schema]
    return schema


class GeminiProvider(Provider):
    name = "gemini"

    def __init__(
        self,
        model: str = "gemini-3.8-flash",
        effort: str = "high",
        max_tokens: int = 32768,  # includes thinking tokens on Gemini
        client: Any = None,
    ):
        self.model = model
        self.effort = effort
        self.level = thinking_level(model, effort)
        self.max_tokens = max_tokens
        if client is None:
            api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
            if not api_key:
                raise ProviderError("set GEMINI_API_KEY (environment or .env) to use the gemini provider")
            client = genai.Client(api_key=api_key, http_options=types.HttpOptions(retry_options=RETRY))
        self.client = client
        self.config: types.GenerateContentConfig | None = None
        self.contents: list[types.Content] = []

    def request_config(self) -> dict[str, Any]:
        return {"provider": self.name, "model": self.model, "effort": self.effort,
                "thinking_level": self.level, "max_output_tokens": self.max_tokens}

    def start(self, system: str, tools: list[dict], user_text: str) -> None:
        declarations = [
            types.FunctionDeclaration(
                name=t["name"], description=t["description"],
                parameters_json_schema=_strip_unsupported(t["input_schema"]),
            )
            for t in tools
        ]
        self.config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[types.Tool(function_declarations=declarations)],
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode=types.FunctionCallingConfigMode.AUTO)),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel(self.level.upper())),
            max_output_tokens=self.max_tokens,
        )
        self.contents = [types.Content(role="user", parts=[types.Part.from_text(text=user_text)])]

    def call(self) -> Turn:
        try:
            response = self.client.models.generate_content(model=self.model, contents=self.contents, config=self.config)
        except errors.APIError as e:
            raise ProviderError(f"Gemini API error {e.code} {e.status}: {e.message}") from e

        usage = _usage(response.usage_metadata)
        version = response.model_version or self.model
        candidate = response.candidates[0] if response.candidates else None
        if candidate is None:
            block = getattr(response.prompt_feedback, "block_reason", None) if response.prompt_feedback else None
            return Turn(stop=STOP_REFUSAL if block else STOP_ERROR, usage=usage, model=version,
                        request_id=response.response_id, stop_detail=f"no candidates; block_reason={block}")

        content = candidate.content
        if content is not None and content.parts:
            # Append exactly as returned: parts carry thought signatures.
            self.contents.append(content)
        parts = list(content.parts or []) if content is not None else []

        calls: list[ToolCall] = []
        for p in parts:
            fc = p.function_call
            if fc is not None and fc.name:
                calls.append(ToolCall(id=fc.id or f"gemini_{secrets.token_hex(4)}_{fc.name}", name=fc.name, input=dict(fc.args or {})))
        text = "\n".join(p.text for p in parts if p.text and not p.thought)

        reason = candidate.finish_reason.value if candidate.finish_reason is not None else "UNSPECIFIED"
        if reason == "MAX_TOKENS":
            stop = STOP_MAX_TOKENS
        elif reason in _REFUSAL_REASONS:
            stop = STOP_REFUSAL
        elif reason in _MALFORMED_REASONS:
            stop = STOP_MALFORMED
        elif calls:
            stop = STOP_TOOL_USE
        elif reason in ("STOP", "UNSPECIFIED", "FINISH_REASON_UNSPECIFIED"):
            stop = STOP_END
        else:
            stop = STOP_ERROR
        detail = reason if not candidate.finish_message else f"{reason}: {candidate.finish_message}"
        return Turn(
            stop=stop, text=text, tool_calls=calls, usage=usage, model=version,
            request_id=response.response_id, stop_detail=detail,
            raw=jsonable(content) if content is not None else None,
        )

    def add_tool_results(self, outcomes: list[ToolOutcome], note: str | None = None) -> None:
        parts = []
        for o in outcomes:
            payload = {"error": o.content} if o.is_error else {"output": o.content}
            call_id = None if o.call.id.startswith("gemini_") else o.call.id
            parts.append(types.Part.from_function_response(name=o.call.name, response=payload, id=call_id))
        if note:
            parts.append(types.Part.from_text(text=note))
        self.contents.append(types.Content(role="user", parts=parts))

    def add_user_text(self, text: str) -> None:
        self.contents.append(types.Content(role="user", parts=[types.Part.from_text(text=text)]))

    def history(self) -> list[Any]:
        return jsonable(self.contents)


def _usage(meta: Any) -> Usage:
    if meta is None:
        return Usage()
    prompt = meta.prompt_token_count or 0
    cached = meta.cached_content_token_count or 0
    thoughts = meta.thoughts_token_count or 0
    tool_prompt = meta.tool_use_prompt_token_count or 0
    return Usage(
        input_tokens=max(prompt - cached, 0) + tool_prompt,
        output_tokens=(meta.candidates_token_count or 0) + thoughts,
        cache_read_input_tokens=cached,
        thinking_tokens=thoughts,
    )
