"""One end-to-end repair run for an eval task:

sandbox -> simulated CI log -> agent loop -> final diff (host-side) -> verifier.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from pathlib import Path

from evals.task import Task
from harness.loop import AgentConfig, AgentResult, run_agent
from harness.providers import Provider, make_provider
from harness.tools import Toolbox, dispatch
from harness.trace import RUNS_DIR, Tracer, new_run_id
from sandbox.docker_sandbox import DEFAULT_IMAGE, DockerSandbox
from verify.diffing import sandbox_diff
from verify.verifier import Verification, verify

CI_LOG_LIMIT = 12_000


@dataclass
class RunSummary:
    run_id: str
    task_id: str
    harness_version: str
    provider: str
    model: str
    models_seen: list[str]
    agent_status: str
    agent_summary: str
    verified: bool
    tampering: bool
    failed_checks: list[str]
    steps: int
    tool_calls: int
    usage: dict
    wall_time_s: float
    violations: list[dict]
    fallback_used: bool
    trace_dir: str
    diff_lines: int

    @property
    def outcome(self) -> str:
        if self.verified:
            return "PASS"
        if self.agent_status == "gave_up":
            return "GAVE_UP"
        return "FAIL"


def task_prompt(task: Task, ci_log: str) -> str:
    return (
        f"CI failed for this repository. {task.ci_context}\n\n"
        f"The failing CI step ran:\n\n    {task.failing_command}\n\n"
        f"CI log (tail):\n```\n{ci_log}\n```\n\n"
        "The repository is checked out at /workspace (your tools' paths are relative to it). "
        "Find the root cause, fix it, verify, then call finish."
    ).strip()


def fix_task(
    task: Task,
    cfg: AgentConfig,
    provider: Provider | None = None,
    image: str = DEFAULT_IMAGE,
    keep: bool = False,
    runs_dir: Path = RUNS_DIR,
) -> tuple[RunSummary, Verification]:
    provider = provider or make_provider(cfg.provider, cfg.model, cfg.effort, cfg.max_tokens, cfg.refusal_fallback)
    run_id = new_run_id(task.id)
    tracer = Tracer(run_id, task.id, cfg.harness_version, runs_dir=runs_dir)
    started = time.monotonic()
    tracer.event("run_start", config=asdict(cfg), image=image, task=task.model_dump(mode="json"))

    sandbox = DockerSandbox(image=image, keep=keep, name=f"ci-medic-{run_id[-6:]}-{task.id}".lower())
    with sandbox:
        tracer.event("sandbox_created", container=sandbox.name, limits=asdict(sandbox.limits))
        sandbox.copy_in(task.repo_dir)

        # Simulated CI: run the failing command once to produce the log the agent receives.
        ci = sandbox.exec(task.failing_command)
        ci_log = ci.output[-CI_LOG_LIMIT:]
        tracer.event("ci_log", exit_code=ci.exit_code, output=ci.output)
        if ci.ok:
            tracer.event("warning", message="failing_command passed before any change; task may be broken")

        toolbox = Toolbox(sandbox)
        cfg.max_steps = min(cfg.max_steps, task.max_steps)
        result: AgentResult = run_agent(provider, dispatch(toolbox), task_prompt(task, ci_log), cfg, tracer)

        diff = sandbox_diff(sandbox, task.repo_dir)
        tracer.write_file("final.diff", diff)
        tracer.event("final_diff", diff=diff)
        if keep:
            tracer.event("sandbox_kept", container=sandbox.name)

    verification = verify(task, diff, image=image)
    tracer.write_file("verification.json", verification.as_dict())
    tracer.event("verification", passed=verification.passed, tampering=verification.tampering,
                 failed_checks=verification.failed_checks())

    summary = RunSummary(
        run_id=run_id, task_id=task.id, harness_version=cfg.harness_version, provider=provider.name, model=provider.model, models_seen=result.models_seen,
        agent_status=result.status, agent_summary=result.summary, verified=verification.passed,
        tampering=verification.tampering, failed_checks=verification.failed_checks(),
        steps=result.steps, tool_calls=result.tool_calls, usage=result.usage.as_dict(),
        wall_time_s=round(time.monotonic() - started, 2), violations=result.violations,
        fallback_used=result.fallback_used, trace_dir=str(tracer.dir),
        diff_lines=sum(1 for l in diff.splitlines() if l[:1] in "+-" and not l.startswith(("+++", "---"))),
    )
    tracer.write_file("summary.json", {**asdict(summary), "outcome": summary.outcome})
    tracer.event("run_end", outcome=summary.outcome, **asdict(summary))
    return summary, verification
