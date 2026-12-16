"""The agent loop: model call -> tool calls -> observations -> repeat.

Hand-written (no tool runner, no frameworks) so every harness decision is
visible and measurable. One "step" is one model call. The model API sits
behind a Provider (harness/providers), so the same harness runs on Claude or
Gemini; the loop never touches API-specific message formats.

History is append-only. Both APIs tie hidden reasoning state to earlier turns
(Claude thinking blocks, Gemini thought signatures), so any later history
pruning (H1) must not rewrite earlier turns in place.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from harness.budget import Budget, Usage
from harness.providers import (
    DEFAULT_MODELS, DEFAULT_PROVIDER, STOP_ERROR, STOP_MALFORMED, STOP_MAX_TOKENS, STOP_REFUSAL,
    Provider, ProviderError, ToolOutcome,
)
from harness.tools import FINISH_TOOL, TOOL_SPECS, ToolResult
from harness.trace import Tracer

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "agents"
MAX_NUDGES = 3  # consecutive "continue" nudges (cut-off or malformed output) before giving up


@dataclass
class AgentConfig:
    provider: str = DEFAULT_PROVIDER
    model: str | None = None  # None -> the provider's default
    effort: str = "high"
    max_tokens: int | None = None  # per response; None -> provider default
    max_steps: int = 30
    max_total_tokens: int = 3_000_000
    max_cost_usd: float = 10.0
    refusal_fallback: bool = True  # Claude only
    harness_version: str = "H0"
    system_prompt_file: str = "single_agent.md"
    agent_name: str = "single_agent"

    def __post_init__(self) -> None:
        self.model = self.model or DEFAULT_MODELS[self.provider]

    def system_prompt(self) -> str:
        return (PROMPTS_DIR / self.system_prompt_file).read_text()


@dataclass
class AgentResult:
    status: str  # fixed | gave_up | ended_without_finish | budget_exhausted:<kind> | refused | api_error
    summary: str
    steps: int
    tool_calls: int
    usage: Usage
    wall_time_s: float
    violations: list[dict] = field(default_factory=list)
    models_seen: list[str] = field(default_factory=list)
    fallback_used: bool = False


ToolFn = Callable[..., ToolResult]


def run_agent(
    provider: Provider,
    tools: dict[str, ToolFn],
    task_prompt: str,
    cfg: AgentConfig,
    tracer: Tracer,
) -> AgentResult:
    system = cfg.system_prompt()
    budget = Budget(max_steps=cfg.max_steps, max_total_tokens=cfg.max_total_tokens, max_cost_usd=cfg.max_cost_usd)
    violations: list[dict] = []
    models_seen: list[str] = []
    fallback_used = False
    tool_calls = 0
    nudges = 0
    started = time.monotonic()
    agent = cfg.agent_name

    provider.start(system, TOOL_SPECS, task_prompt)
    tracer.event("agent_start", agent=agent, request_config=provider.request_config(), max_steps=cfg.max_steps,
                 system_prompt=system, task_prompt=task_prompt)

    def finish(status: str, summary: str) -> AgentResult:
        result = AgentResult(
            status=status, summary=summary, steps=budget.steps, tool_calls=tool_calls, usage=budget.usage,
            wall_time_s=round(time.monotonic() - started, 2), violations=violations,
            models_seen=models_seen, fallback_used=fallback_used,
        )
        tracer.event("agent_end", agent=agent, status=status, summary=summary, steps=budget.steps,
                     tool_calls=tool_calls, usage=budget.usage.as_dict(), models_seen=models_seen,
                     fallback_used=fallback_used)
        tracer.write_file("messages.json", provider.history())
        return result

    while True:
        exhausted = budget.exceeded()
        if exhausted:
            return finish(f"budget_exhausted:{exhausted}", f"{exhausted} budget exhausted after {budget.steps} steps")

        budget.steps += 1
        t0 = time.monotonic()
        try:
            turn = provider.call()
        except ProviderError as e:
            tracer.event("model_error", agent=agent, step=budget.steps, error=str(e))
            return finish("api_error", str(e))
        latency = round(time.monotonic() - t0, 3)

        inc = budget.usage.add(turn.usage, provider.model)
        if turn.model and turn.model not in models_seen:
            models_seen.append(turn.model)
        fallback_used |= turn.fallback_used
        tracer.event(
            "model_call", agent=agent, step=budget.steps, latency_s=latency, request_id=turn.request_id,
            model=turn.model, stop=turn.stop, stop_detail=turn.stop_detail, usage=inc.as_dict(), content=turn.raw,
        )

        if turn.stop == STOP_REFUSAL:
            return finish("refused", f"model refused: {turn.stop_detail}")
        if turn.stop == STOP_ERROR and not turn.tool_calls:
            return finish("api_error", f"unusable model turn: {turn.stop_detail}")

        if not turn.tool_calls:
            if turn.stop in (STOP_MAX_TOKENS, STOP_MALFORMED) and nudges < MAX_NUDGES:
                nudges += 1
                provider.add_user_text(
                    "[harness] Your last response was cut off by the output limit. Continue, and keep tool inputs small."
                    if turn.stop == STOP_MAX_TOKENS else
                    "[harness] Your last tool call was malformed and was not run. Call the tool again with valid arguments."
                )
                continue
            return finish("ended_without_finish", turn.text[:2000])
        nudges = 0

        outcomes: list[ToolOutcome] = []
        finish_call = None
        for call in turn.tool_calls:
            if call.name == FINISH_TOOL:
                finish_call = call
                continue
            tool_calls += 1
            if turn.stop == STOP_MAX_TOKENS and call is turn.tool_calls[-1]:
                res = ToolResult("Your output was cut off by the token limit, so this call's input may be incomplete. Resend it, smaller.", is_error=True)
            else:
                res = _run_tool(tools, call.name, call.input)
            for v in res.violations:
                record = {"step": budget.steps, "tool": call.name, "input": call.input, "violation": v}
                violations.append(record)
                tracer.event("violation", agent=agent, **record)
            tracer.event(
                "tool_call", agent=agent, step=budget.steps, tool=call.name, tool_use_id=call.id,
                input=call.input, output=res.content, is_error=res.is_error, violations=res.violations, meta=res.meta,
            )
            outcomes.append(ToolOutcome(call, res.content, res.is_error))

        if finish_call is not None:
            status = finish_call.input.get("status", "fixed")
            if status not in ("fixed", "gave_up"):
                status = "fixed"
            return finish(status, str(finish_call.input.get("summary", "")))

        left = budget.max_steps - budget.steps
        note = f"[harness] {left} model call(s) left in your step budget. Wrap up: call finish soon." if left <= 3 else None
        provider.add_tool_results(outcomes, note)


def _run_tool(tools: dict[str, ToolFn], name: str, args: dict) -> ToolResult:
    fn = tools.get(name)
    if fn is None:
        return ToolResult(f"unknown tool {name!r}", is_error=True)
    try:
        return fn(**args)
    except TypeError as e:
        return ToolResult(f"bad arguments for {name}: {e}", is_error=True)
    except Exception as e:  # tool bugs must not kill the run; surface them to the model and the trace
        return ToolResult(f"tool {name} failed: {type(e).__name__}: {e}", is_error=True, meta={"exception": repr(e)})
