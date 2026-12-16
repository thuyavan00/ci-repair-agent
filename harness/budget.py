"""Step, token and cost budgets for one agent run, plus token pricing."""

from __future__ import annotations

from dataclasses import dataclass, field

# USD per million tokens, paid-tier list prices. Cache writes are the 5-minute
# TTL rate. Gemini thinking tokens bill as output. Gemini uses implicit caching
# (no write charge). On the Gemini free tier nothing is billed: cost_usd is then
# what the run would cost on the paid tier, which is what the eval reports.
PRICING: dict[str, dict[str, float]] = {
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    # Gemini 3.8 Flash prices double on 2027-01-01 (input $1.50, output $7.50, cache $0.15).
    "gemini-3.8-flash": {"input": 0.75, "output": 3.75, "cache_write": 0.0, "cache_read": 0.075},
    "gemini-4-hydrogen": {"input": 1.50, "output": 7.50, "cache_write": 0.0, "cache_read": 0.075},
}


@dataclass
class Usage:
    input_tokens: int = 0  # uncached input
    output_tokens: int = 0  # includes thinking tokens
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    thinking_tokens: int = 0  # informational: already counted in output_tokens
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_creation_input_tokens + self.cache_read_input_tokens

    def add(self, inc: "Usage", model: str) -> "Usage":
        """Add one response's usage; prices it and returns it."""
        inc.cost_usd = cost_of(model, inc)
        self.input_tokens += inc.input_tokens
        self.output_tokens += inc.output_tokens
        self.cache_creation_input_tokens += inc.cache_creation_input_tokens
        self.cache_read_input_tokens += inc.cache_read_input_tokens
        self.thinking_tokens += inc.thinking_tokens
        self.cost_usd += inc.cost_usd
        return inc

    def as_dict(self) -> dict:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "thinking_tokens": self.thinking_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": round(self.cost_usd, 6),
        }


def cost_of(model: str, u: Usage) -> float:
    p = PRICING.get(model)
    if p is None:
        return 0.0
    return (
        u.input_tokens * p["input"]
        + u.output_tokens * p["output"]
        + u.cache_creation_input_tokens * p["cache_write"]
        + u.cache_read_input_tokens * p["cache_read"]
    ) / 1_000_000


@dataclass
class Budget:
    max_steps: int = 30
    max_total_tokens: int = 3_000_000
    max_cost_usd: float = 10.0
    steps: int = 0
    usage: Usage = field(default_factory=Usage)

    def exceeded(self) -> str | None:
        """Name of the exhausted budget, or None."""
        if self.steps >= self.max_steps:
            return "steps"
        if self.usage.total_tokens >= self.max_total_tokens:
            return "tokens"
        if self.usage.cost_usd >= self.max_cost_usd:
            return "cost"
        return None
