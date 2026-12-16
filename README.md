# ci-medic

An agent that fixes failing CI in a sandbox and opens a PR for human approval. See [SPEC.md](SPEC.md).

**Status:** Milestone 1 (loop + sandbox).

```bash
uv sync
uv run ci-medic build-image          # sandbox image (python 3.12, pytest, no network at run time)
uv run pytest -q                     # unit + docker tests, no API calls
uv run ci-medic tasks
uv run ci-medic fix --task dev_001   # needs GEMINI_API_KEY (env or .env); --provider anthropic for Claude
```

Each run writes `runs/<run_id>/` with `trace.jsonl` (every model and tool call), `final.diff`, `verification.json` and `summary.json`.
