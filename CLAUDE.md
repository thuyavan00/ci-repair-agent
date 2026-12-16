# ci-medic: conventions for Claude Code

Read SPEC.md first. Work one milestone at a time (SPEC §11); don't build ahead.

## Setup and commands
- Python 3.12 via uv: `uv sync`, `uv run pytest -q`, `uv run ci-medic --help`.
- Sandbox image: `uv run ci-medic build-image` (needed by tests marked `docker`; they skip without it).
- Model credentials: `GEMINI_API_KEY` (default provider) or Anthropic credentials, from the environment or a git-ignored `.env`.
- One run: `uv run ci-medic fix --task dev_001 [--provider gemini|anthropic] [--model ID]` → `runs/<run_id>/{trace.jsonl,final.diff,verification.json,summary.json,messages.json}`.
- Check a diff without the model: `uv run ci-medic verify --task dev_001 [--diff file]`.

## Layout
- `harness/` loop (hand-written, provider-neutral), `harness/providers/` (one adapter per model API: Gemini, Claude), tools (plain functions + policy), budget/pricing, trace, run orchestration, CLI.
- `sandbox/` Docker lifecycle and limits; `sandbox/images/` Dockerfile and the PID-1 reaper.
- `verify/` deterministic verifier and host-side diffing. No LLM calls here, ever.
- `evals/tasks/<id>/` task.yaml, repo/, hidden_tests/, expected_fix.diff.
- `agents/` system prompts.

## Rules
- The model is fixed for the whole experiment series (default: Gemini provider, `gemini-3.8-flash`, a stable model on the free tier); only the harness changes. Runs record the model version the API served; a change of served version invalidates comparisons. Every harness change is an experiment: log it in HARNESS_CHANGELOG.md with before/after numbers (SPEC §9).
- Safety lives in code, not prompts: sandbox limits (§4), command allowlist and test-path protection in `harness/tools.py`, tampering checks in `verify/verifier.py`.
- The final diff is computed on the host from the original snapshot, never trusted from inside the sandbox.
- Hidden tests never enter the agent's sandbox, prompt or trace.
- The loop never touches API message formats; everything API-specific lives in a provider. Add features to both providers or document why one can't.
- Conversation history is append-only. Gemini model turns carry thought signatures and Claude turns carry thinking blocks; both must go back unchanged, so history pruning (H1) must not rewrite earlier turns in place.
- Claude (Opus 5.5): don't send `thinking: disabled`, `budget_tokens`, sampling params or forced `tool_choice` (all 400); effort goes in `output_config`.
- Gemini: effort maps to `thinking_level` (clamped per model); `max_output_tokens` includes thinking; cost is reported at paid-tier list prices even on the free tier.
- New tasks must pass `ci-medic verify` with their expected_fix.diff, fail on the unmodified repo, and have hidden tests that reject at least one plausible symptom-only fix (see tests/test_verifier.py).
- Tests: every sandbox limit and policy has a test. Model behaviour is tested with the scripted fake clients in tests/conftest.py (every loop test runs on every provider); real API calls never run in the test suite.
