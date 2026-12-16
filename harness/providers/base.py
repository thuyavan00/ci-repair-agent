"""Provider-neutral interface between the agent loop and a model API.

A provider owns the conversation in its API's native format, because each API
has state that must go back unchanged (Claude thinking blocks, Gemini thought
signatures). History is append-only: providers never edit earlier turns.

The loop only sees Turns: text, tool calls, a normalized stop reason and usage.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from harness.budget import Usage

# Normalized stop reasons.
STOP_TOOL_USE = "tool_use"            # the turn has tool calls to run
STOP_END = "end_turn"                 # the model finished without calling a tool
STOP_MAX_TOKENS = "max_tokens"        # output cut off by the per-response limit
STOP_REFUSAL = "refusal"              # declined / blocked by safety filters
STOP_MALFORMED = "malformed_tool_call"  # the model produced an unparseable tool call
STOP_ERROR = "error"                  # the API returned a turn the loop cannot use


class ProviderError(RuntimeError):
    """An API call failed (after the SDK's own retries)."""


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class Turn:
    stop: str
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model: str = ""            # model id or version the API reports for this response
    request_id: str | None = None
    stop_detail: str = ""      # the API's raw stop reason / safety category
    fallback_used: bool = False
    raw: Any = None            # JSON-able response content, for the trace


@dataclass
class ToolOutcome:
    call: ToolCall
    content: str
    is_error: bool = False


class Provider(ABC):
    name: str
    model: str

    @abstractmethod
    def start(self, system: str, tools: list[dict], user_text: str) -> None:
        """Begin a conversation. `tools` use {name, description, input_schema}."""

    @abstractmethod
    def call(self) -> Turn:
        """Send the conversation, append the model's turn to it, return the turn."""

    @abstractmethod
    def add_tool_results(self, outcomes: list[ToolOutcome], note: str | None = None) -> None:
        """Answer every tool call of the last turn, in one message; `note` is extra text for the model."""

    @abstractmethod
    def add_user_text(self, text: str) -> None:
        """Append a plain user message (e.g. 'your output was cut off, continue')."""

    @abstractmethod
    def history(self) -> list[Any]:
        """The conversation in JSON-able form, for the trace."""

    def request_config(self) -> dict[str, Any]:
        """Settings sent with every request, recorded in the trace."""
        return {}
