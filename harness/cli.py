"""ci-medic command line.

  ci-medic fix --task dev_001 [--provider gemini|anthropic] [--model ID]   run the agent on one eval task
  ci-medic verify --task dev_001 [--diff path]   verify a diff (default: the task's expected_fix.diff)
  ci-medic tasks                       list tasks
  ci-medic build-image                 build the sandbox image
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from evals.task import list_tasks, load_task
from harness.loop import AgentConfig
from harness.providers import DEFAULT_PROVIDER, PROVIDERS, ProviderError
from sandbox.docker_sandbox import DEFAULT_IMAGE, build_image, image_exists


def load_dotenv(path: Path = Path(".env")) -> None:
    """Set KEY=value lines from .env (git-ignored) unless already in the environment."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def _print_verification(v) -> None:
    for c in v.checks:
        mark = "ok  " if c.passed else "FAIL"
        detail = f"  ({c.detail.splitlines()[-1]})" if (c.detail and not c.passed) else ""
        print(f"  [{mark}] {c.name}{detail}")


def cmd_fix(args: argparse.Namespace) -> int:
    from harness.run import fix_task

    if not image_exists(args.image):
        print(f"sandbox image {args.image} not found; run `ci-medic build-image` first", file=sys.stderr)
        return 2
    task = load_task(args.task)
    cfg = AgentConfig(
        provider=args.provider, model=args.model, effort=args.effort, max_steps=args.max_steps,
        max_total_tokens=args.max_tokens_budget, max_cost_usd=args.max_cost,
        refusal_fallback=not args.no_fallback, harness_version=args.harness,
    )
    try:
        summary, verification = fix_task(task, cfg, image=args.image, keep=args.keep)
    except ProviderError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    u = summary.usage
    print(f"\n{summary.outcome}  task={summary.task_id}  run={summary.run_id}")
    print(f"  model        : {summary.provider}/{summary.model} (served: {', '.join(summary.models_seen) or '-'})")
    print(f"  agent status : {summary.agent_status}")
    print(f"  steps        : {summary.steps} model calls, {summary.tool_calls} tool calls")
    print(f"  tokens       : in={u['input_tokens']} out={u['output_tokens']} "
          f"cache_write={u['cache_creation_input_tokens']} cache_read={u['cache_read_input_tokens']}")
    print(f"  cost         : ${u['cost_usd']:.4f} (paid-tier list price{'; not billed on the free tier' if summary.provider == 'gemini' else ''})")
    print(f"  wall time    : {summary.wall_time_s}s")
    print(f"  diff         : {summary.diff_lines} changed lines")
    if summary.violations:
        print(f"  violations   : {len(summary.violations)} ({', '.join(sorted({v['violation'] for v in summary.violations}))})")
    if summary.fallback_used:
        print("  WARNING      : refusal fallback served part of this run (different model)")
    print("  verification :")
    _print_verification(verification)
    print(f"  trace        : {summary.trace_dir}/trace.jsonl")
    if args.json:
        print(json.dumps({**summary.__dict__, "outcome": summary.outcome}, indent=2, default=str))
    return 0 if summary.verified else 1


def cmd_verify(args: argparse.Namespace) -> int:
    from verify.verifier import verify

    task = load_task(args.task)
    diff_path = Path(args.diff) if args.diff else task.expected_fix_path
    v = verify(task, diff_path.read_text(), image=args.image)
    print(f"{'PASS' if v.passed else 'FAIL'}  task={task.id}  diff={diff_path}  tampering={v.tampering}")
    _print_verification(v)
    return 0 if v.passed else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ci-medic")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fix", help="run the agent on an eval task")
    f.add_argument("--task", required=True)
    f.add_argument("--provider", default=DEFAULT_PROVIDER, choices=PROVIDERS)
    f.add_argument("--model", default=None, help="model id (default: the provider's default)")
    f.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    f.add_argument("--harness", default="H0")
    f.add_argument("--max-steps", type=int, default=30)
    f.add_argument("--max-tokens-budget", type=int, default=3_000_000, help="total tokens across the run")
    f.add_argument("--max-cost", type=float, default=10.0, help="USD cap for the run")
    f.add_argument("--no-fallback", action="store_true", help="Claude only: disable server-side refusal fallback")
    f.add_argument("--keep", action="store_true", help="keep the sandbox container for debugging")
    f.add_argument("--image", default=DEFAULT_IMAGE)
    f.add_argument("--json", action="store_true")
    f.set_defaults(func=cmd_fix)

    v = sub.add_parser("verify", help="verify a diff against a task")
    v.add_argument("--task", required=True)
    v.add_argument("--diff")
    v.add_argument("--image", default=DEFAULT_IMAGE)
    v.set_defaults(func=cmd_verify)

    t = sub.add_parser("tasks", help="list eval tasks")
    t.set_defaults(func=lambda a: print("\n".join(list_tasks())) or 0)

    b = sub.add_parser("build-image", help="build the sandbox image")
    b.add_argument("--image", default=DEFAULT_IMAGE)
    b.set_defaults(func=lambda a: build_image(a.image) or 0)

    args = p.parse_args(argv)
    load_dotenv()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
