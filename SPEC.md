# Project Spec — CI-Repair Agent (working name: `ci-medic`)

*An agent that runs in the background, fixes failing CI in a sandbox, and opens a PR for human approval. Built to showcase harness engineering, durable execution, sandboxing, MCP, subagents, and agent evals.*

**Owner:** Thuyavan · **Budget:** ~10 hrs/week, 6 weeks · **Language:** Python 3.12 · **Replaces:** Phase 2 of `ai-engineer-roadmap.md`

You can hand this document to Claude Code as a working brief. Start each session with: *"Read SPEC.md. We are in Milestone N. Do only that milestone's scope."*

---

## 1. Goal and headline result

When a CI run fails on a repo it watches, the agent:
1. Starts a fresh, isolated sandbox.
2. Reproduces the failure.
3. Diagnoses the cause and writes a minimal patch.
4. Verifies the fix, deterministically, outside the model.
5. Opens a PR with a link to the run trace. A human merges.

**The result the project exists to produce:**
> "Same model throughout. Harness changes took the fix rate on 30 tasks from **X% → Y%** (pass^5), and cost per fix from **$A → $B**."

Each design decision below should help produce, measure, or explain that sentence.

### Non-goals
- Not a general coding agent. It handles CI failures in small-to-medium Python repos only.
- No auto-merging, ever.
- No fine-tuning. The model stays fixed, and only the harness changes.
- No client or employer code. Use public OSS repos and your own forks only.

---

## 2. Architecture

```
GitHub webhook (check_run failed)
        │
        ▼
  API (FastAPI) ──► Run store (Postgres/SQLite: runs, steps, events)
        │                     ▲
        ▼                     │ checkpoint every step
  Orchestrator agent ─────────┤
     ├─► Reproducer subagent ─┤──► MCP server "ci-tools" ──► Docker sandbox
     ├─► Fixer subagent ──────┤                               (per run, no network)
     └─► Verifier (deterministic, no LLM)
        │
        ▼
  Approval gate (human) ──► open_pr (GitHub)
        │
  Tracing (Langfuse / OpenTelemetry) on every model + tool call
```

### Components
| Component | Responsibility |
|---|---|
| `harness/loop.py` | The agent loop: model call → tool calls → observations → repeat. Has a step budget and a token budget. |
| `harness/state.py` | Durable run state: an append-only event log plus resume logic. |
| `sandbox/` | Docker lifecycle: create, exec, copy files, destroy. Enforces resource limits. |
| `mcp_server/` | The `ci-tools` MCP server, which exposes all repo and sandbox tools. |
| `agents/` | Prompts and configs for the orchestrator, reproducer and fixer. |
| `verify/` | Deterministic verification: hidden tests, test-tampering checks, diff limits. |
| `evals/` | Task set, runner, metrics, reports. |
| `api/` | Webhook receiver, run status endpoint, approval endpoint. |

---

## 3. Repo layout

```
ci-medic/
├── SPEC.md                  # this file
├── CLAUDE.md                # coding conventions for Claude Code
├── harness/
│   ├── loop.py
│   ├── state.py             # event log, checkpoint, resume
│   ├── budget.py            # step/token/cost limits
│   └── context.py           # tool-output truncation, history pruning
├── sandbox/
│   ├── docker_sandbox.py
│   └── images/python312.Dockerfile
├── mcp_server/
│   ├── server.py
│   └── permissions.py       # tool tiers + policy
├── agents/
│   ├── orchestrator.md
│   ├── reproducer.md
│   └── fixer.md
├── verify/
│   └── verifier.py
├── evals/
│   ├── tasks/<task_id>/     # see §8
│   ├── make_tasks.py        # bug injection + historical-failure mining
│   ├── run_evals.py
│   └── reports/
├── api/
│   └── app.py
├── HARNESS_CHANGELOG.md     # one entry per harness experiment (§9)
└── tests/
```

---

## 4. Sandbox (safe autonomy)

Each run gets a fresh container from a prebuilt image with the repo's dependencies already installed.

**Required limits:**
- `--network none` during the agent phase. Dependencies are installed when the image is built, not by the agent.
- `--memory 2g --cpus 2 --pids-limit 256`
- A non-root user. Only `/workspace` is writable.
- A timeout on every command (default 120s), and output truncated to N KB with a `[truncated]` marker.
- The container is destroyed at the end of the run. A `--keep` flag keeps it for debugging.

**Acceptance test:** an agent asked to `curl` something, `rm -rf /`, or fork-bomb fails safely, and the run logs the violation.

---

## 5. Durable execution

**Goal:** you can `kill -9` the worker at any step, restart it, and the run carries on from the last completed step. It does not repeat completed model calls or side-effecting tool calls.

**Design:**
- An append-only `events` table with these columns: `run_id, seq, type (model_call|tool_call|tool_result|checkpoint|approval), payload_json, idempotency_key, created_at`.
- Before a step, write `intent`. After it, write `result`. On resume, replay results from the log and call nothing that already has a result.
- Sandbox state is recreated on resume by replaying the recorded file edits (patches) into a fresh container. Don't try to persist containers.
- `open_pr` uses an idempotency key, so a retry can never create two PRs.

**Chaos test (part of CI):** run 10 tasks, kill the worker at a random step in each, resume it, and assert that (a) the final outcome matches an uninterrupted run, and (b) no model call was made twice.

Start with Postgres or SQLite and your own small resume logic, since that teaches the most. **Stretch goal:** port it to Temporal and compare the two in the write-up.

---

## 6. MCP server: `ci-tools`

Tools are grouped into permission tiers, which `permissions.py` enforces. The model is not trusted to follow these rules on its own.

| Tool | Tier | Notes |
|---|---|---|
| `get_ci_logs(run_id)` | read | Fetches the failing job log, trimmed to the failing step |
| `list_files(path, depth)` | read | |
| `read_file(path, start, end)` | read | Line ranges, so huge files don't flood context |
| `search_code(query)` | read | ripgrep inside the sandbox |
| `repo_map()` | read | Symbols and structure. **Reuse your tree-sitter code from codebase-rag.** |
| `run_command(cmd)` | exec | Sandbox only. Commands are checked against an allowlist (pytest, python, pip list, ...) |
| `apply_patch(diff)` | write | A unified diff. Rejected if it touches `tests/` (see §7) |
| `open_pr(title, body, branch)` | external | **Requires human approval.** The run pauses until it is approved |

Policy: each subagent gets only the tiers it needs. The reproducer gets read + exec. The fixer gets read + exec + write. Only the orchestrator can request `open_pr`.

---

## 7. Agents and verification

**Baseline (H0): one agent with all the tools.** Build this first, and measure it before adding subagents.

**Multi-agent version:**
- **Orchestrator:** reads the CI log, sends work to the subagents, and decides when to stop or give up.
- **Reproducer:** runs the failing command, narrows the failure to the smallest reproduction it can, and returns a structured `FailureReport` (Pydantic): `{command, error_type, failing_tests, key_trace_lines, suspected_files, reproduced: bool}`
- **Fixer:** receives the `FailureReport` and the relevant files in a fresh context, then returns a `PatchProposal`: `{diff, rationale, files_touched}`
- **Verifier (code, not LLM):** applies the patch and runs the full visible test suite plus the hidden tests. It then checks:
  - no files under `tests/` changed and no test was skipped or deleted (test tampering counts as a failure)
  - the diff is no more than N lines
  - no new `# type: ignore`, `except: pass`, or `pytest.mark.skip`

  If verification fails, the orchestrator may retry the fixer with the verifier's output, up to K times.

All handoffs between agents use typed structured outputs. Free-text handoffs are not allowed.

---

## 8. Eval set

**Target: 30 tasks**, built in Milestone 2 and frozen after that. Hold out 10 as a test set that you never look at while iterating.

**Task format:** `evals/tasks/<task_id>/`
```
task.yaml          # id, source, category, failing_command, max_steps, notes
repo/              # snapshot (or a git bundle + commit sha)
hidden_tests/      # run by the verifier only; never visible to the agent
expected_fix.diff  # reference fix, used for analysis only, not grading
```

**Where tasks come from:**
- **Bug injection (about 20):** take 4–5 small, well-tested Python libraries and inject realistic bugs with `make_tasks.py`. Examples: off-by-one errors, a wrong default argument, a renamed import, a broken type, a dependency API change, a config/env error, a flaky-looking ordering bug.
- **Mined (about 10):** find real "fix CI" commits in public repos, check out the parent commit, and use the real fix as `expected_fix.diff`.
- Spread tasks across categories: import/dependency, logic, types, config/env, test-environment.

**Metrics** (5 trials per task):
- **pass@1, pass@5, pass^5** (pass^5 means all 5 trials passed, which measures reliability)
- **Cost per run and per successful fix**, plus tokens, wall time, and steps
- **Test-tampering rate** and **give-up rate** (giving up honestly is better than a bad patch)
- Confidence intervals on every pass rate (see `ai-evaluation-interview-guide.md`)

`run_evals.py --harness H3 --split dev --trials 5` writes a JSON report and a markdown table to `evals/reports/`.

---

## 9. Harness experiments

This section is the core of the project. Each experiment gets one entry in `HARNESS_CHANGELOG.md`: what failed (with error analysis on traces), what changed, and the before/after numbers on the dev split.

Planned experiments, in order:
| ID | Change | Hypothesis |
|---|---|---|
| H0 | Single agent with all tools | Baseline |
| H1 | Tool-output truncation and history pruning | Lower cost, same or better pass rate |
| H2 | Repo map tool (tree-sitter) | Fewer wasted exploration steps |
| H3 | Self-verification: the agent must run the failing test before declaring done | Fewer false "fixed" claims |
| H4 | Reproducer and fixer subagents with structured handoff | Better pass^5 on multi-file bugs |
| H5 | Hard-block test tampering at the tool layer instead of by prompt | Tampering rate goes to 0 |
| H6 | Verifier feedback loop (K=2 retries) | Higher pass rate, at some extra cost |

The loop for each experiment:
1. Run the evals.
2. Read 10 or more failed traces.
3. Label each failure mode.
4. Make one change.
5. Re-run.

Experiments with negative results are kept and written up too.

Only run the held-out test split twice: once on H0 and once on the final harness.

---

## 10. Observability

- Trace every model call and tool call with Langfuse (or OpenTelemetry). Tag each trace with `run_id`, `task_id`, `harness_version`, and the subagent name.
- Record per-run totals: tokens in/out, cost, wall time, steps, and outcome.
- The PR body links to the trace, so reviewers can see how the agent reached the fix.

---

## 11. Milestones and acceptance criteria

| Wk | Milestone | Done when |
|---|---|---|
| 1 | **Loop + sandbox** | `ci-medic fix --task <id>` fixes at least 3 of 5 hand-made broken repos inside Docker. The §4 limits are enforced, and every step is traced. |
| 2 | **Eval set + baseline** | 30 tasks are built and frozen, with the dev/test split fixed. H0 has a report with pass@1, pass^5, and cost, including confidence intervals. |
| 3 | **Durable execution** | The §5 chaos test passes 10 out of 10 times, with no duplicate model calls and no duplicate PRs. |
| 4 | **MCP + permissions + subagents** | All tools go through `ci-tools`, and permission violations are blocked and logged. H4 is measured against H0. |
| 5 | **Harness iteration** | At least 3 more experiments (H1–H6) are logged with numbers. The final harness has been run once on the test split. |
| 6 | **Live + write-up** | A GitHub webhook on a demo fork triggers a run that waits for approval and then opens a PR. A README with the architecture diagram and results table is done, plus a blog post and a 3-minute demo video. |

---

## 12. Week 1 brief for Claude Code

> Build Milestone 1 only.
> 1. `sandbox/docker_sandbox.py`: create, exec with timeout and output truncation, copy in and out, destroy. Apply all limits in SPEC §4. Write tests for each limit.
> 2. `harness/loop.py`: a minimal tool-use loop on the model API, with a step budget (30) and a token budget. No frameworks; write the loop yourself.
> 3. Tools as plain Python functions for now (MCP comes in week 4): `read_file`, `list_files`, `search_code`, `run_command`, `apply_patch`. `apply_patch` rejects any change under `tests/`.
> 4. `verify/verifier.py`: applies the final diff in a clean container, runs the tests, and checks for tampering.
> 5. Five hand-made broken repos in `evals/tasks/dev_00{1..5}`, using the §8 format.
> 6. CLI: `ci-medic fix --task <id>` prints the outcome, steps, tokens, and cost, and writes a trace.
> Do not build: the API, webhooks, MCP, subagents, or persistence.

---

## 13. Write-up outline (end of week 6)

1. The problem: why CI repair needs an agent that runs on its own, safely.
2. Architecture: one diagram.
3. How the evals work: the task set, the hidden tests, why pass^5 matters, and the confidence intervals.
4. Harness changelog highlights: 3 experiments, each with its numbers and the failure mode it fixed.
5. Durable execution: the chaos test and what broke the first time.
6. Safety: the sandbox limits, the permission tiers, and the tampering result.
7. What I'd do next.

**Resume bullet template:**
> Built a background CI-repair agent (sandboxed Docker execution, durable resume, MCP tool layer with permission tiers, reproducer/fixer subagents). Harness iteration raised pass^5 on a 30-task eval from X% to Y% and cut cost per fix by Z%, with the model held fixed.
