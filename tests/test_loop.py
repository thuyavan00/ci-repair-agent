"""Agent loop tests with scripted fake models (no API calls), on every provider."""

import json

import pytest

from google.genai import types as gt

from conftest import PROVIDER_NAMES, scripted_provider
from evals.task import load_task
from harness.loop import AgentConfig, run_agent
from harness.run import fix_task
from harness.tools import ToolResult, Toolbox, dispatch
from harness.trace import Tracer


def _tracer(tmp_path):
    return Tracer("run_test", "task_x", "H0", runs_dir=tmp_path)


def _events(tracer):
    return [json.loads(l) for l in tracer.path.read_text().splitlines()]


FAKE_TOOLS = {
    "run_command": lambda cmd, timeout_s=None: ToolResult(f"ran {cmd}"),
    "read_file": lambda path, start=1, end=None: ToolResult(f"contents of {path}"),
}


def _run(provider_name, script, tmp_path, tools=FAKE_TOOLS, **cfg):
    config = AgentConfig(provider=provider_name, **cfg)
    provider, fake = scripted_provider(provider_name, script, model=config.model, effort=config.effort)
    tracer = _tracer(tmp_path)
    result = run_agent(provider, tools, "fix it", config, tracer)
    return result, fake, tracer


@pytest.fixture(params=PROVIDER_NAMES)
def pname(request):
    return request.param


def test_finish_fixed(pname, tmp_path):
    r, fake, tracer = _run(pname, [
        ("tools", [("run_command", {"cmd": "pytest"})]),
        ("tools", [("finish", {"status": "fixed", "summary": "done"})]),
    ], tmp_path)
    assert (r.status, r.summary, r.steps, r.tool_calls) == ("fixed", "done", 2, 1)
    assert r.usage.input_tokens == 2000 and r.usage.output_tokens == 200 and r.usage.cost_usd > 0
    types_ = [e["type"] for e in _events(tracer)]
    assert types_.count("model_call") == 2 and types_.count("tool_call") == 1 and types_[-1] == "agent_end"
    assert json.loads((tracer.dir / "messages.json").read_text())


def test_gave_up(pname, tmp_path):
    r, _, _ = _run(pname, [("tools", [("finish", {"status": "gave_up", "summary": "test is wrong"})])], tmp_path)
    assert r.status == "gave_up"


def test_step_budget(pname, tmp_path):
    r, _, tracer = _run(pname, [("tools", [("run_command", {"cmd": f"pytest {i}"})]) for i in range(10)], tmp_path, max_steps=4)
    assert r.status == "budget_exhausted:steps" and r.steps == 4


def test_token_budget(pname, tmp_path):
    r, _, _ = _run(pname, [("tools", [("run_command", {"cmd": "x"})]) for _ in range(10)], tmp_path, max_total_tokens=2500)
    assert r.status == "budget_exhausted:tokens" and r.steps == 3


def test_end_turn_without_finish(pname, tmp_path):
    r, _, _ = _run(pname, [("text", "I think it's fixed")], tmp_path)
    assert r.status == "ended_without_finish" and "fixed" in r.summary


def test_refusal(pname, tmp_path):
    r, _, _ = _run(pname, [("stop", "refusal")], tmp_path)
    assert r.status == "refused"


def test_max_tokens_nudges_then_continues(pname, tmp_path):
    r, _, _ = _run(pname, [("stop", "max_tokens"), ("tools", [("finish", {"status": "fixed", "summary": "x"})])], tmp_path)
    assert r.status == "fixed" and r.steps == 2


def test_malformed_tool_call_nudges(tmp_path):
    r, fake, _ = _run("gemini", [("stop", "malformed"), ("tools", [("finish", {"status": "fixed", "summary": "x"})])], tmp_path)
    assert r.status == "fixed" and r.steps == 2
    nudge = fake.requests[1]["contents"][-1]
    assert nudge.role == "user" and "malformed" in nudge.parts[0].text


def test_unknown_tool_and_bad_args_are_returned_as_errors(pname, tmp_path):
    r, fake, tracer = _run(pname, [
        ("tools", [("delete_repo", {}), ("read_file", {"nope": 1})]),
        ("tools", [("finish", {"status": "gave_up", "summary": "x"})]),
    ], tmp_path)
    calls = [e for e in _events(tracer) if e["type"] == "tool_call"]
    assert all(c["is_error"] for c in calls)
    assert "unknown tool" in calls[0]["output"] and "bad arguments" in calls[1]["output"]


def test_budget_warning_reaches_the_model(pname, tmp_path):
    _, fake, _ = _run(pname, [("tools", [("run_command", {"cmd": "x"})]) for _ in range(5)], tmp_path, max_steps=3)
    if pname == "anthropic":
        last = fake.requests[-1]["messages"][-1]["content"][-1]
        assert last["type"] == "text" and "left in your step budget" in last["text"]
    else:
        last = fake.requests[-1]["contents"][-1].parts[-1]
        assert "left in your step budget" in last.text


# ---- provider-specific request shapes ----------------------------------------


def test_anthropic_request_shape(tmp_path):
    _, fake, _ = _run("anthropic", [("tools", [("read_file", {"path": "a.py"}), ("read_file", {"path": "b.py"})]),
                                    ("tools", [("finish", {"status": "fixed", "summary": "x"})])], tmp_path, effort="medium")
    req = fake.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["output_config"] == {"effort": "medium"}
    assert req["cache_control"] == {"type": "ephemeral"}
    assert req["fallbacks"] == "default"
    assert {t["name"] for t in req["tools"]} >= {"read_file", "apply_patch", "finish"}
    assert "thinking" not in req and "tool_choice" not in req
    # Parallel tool results go back in one user message, in call order.
    results = fake.requests[1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["toolu_0_read_file", "toolu_1_read_file"]
    assert results[0]["content"] == "contents of a.py"


def test_gemini_request_shape(tmp_path):
    r, fake, tracer = _run("gemini", [("tools", [("read_file", {"path": "a.py"}), ("read_file", {"path": "b.py"})]),
                                      ("tools", [("finish", {"status": "fixed", "summary": "x"})])], tmp_path, effort="max")
    req = fake.requests[0]
    cfg = req["config"]
    assert req["model"] == "gemini-3.8-flash"
    assert "ci-medic" in cfg.system_instruction
    assert cfg.thinking_config.thinking_level == gt.ThinkingLevel.HIGH  # effort=max clamps to the model's highest level
    assert cfg.automatic_function_calling.disable is True
    decls = cfg.tools[0].function_declarations
    assert {d.name for d in decls} >= {"read_file", "apply_patch", "finish"}
    assert "additionalProperties" not in json.dumps(decls[0].parameters_json_schema)
    # Second request: model turn kept verbatim (thought signature included), then one user
    # Content with a function_response per call, matched by id and name.
    contents = fake.requests[1]["contents"]
    model_turn, answer = contents[-2], contents[-1]
    assert model_turn.role == "model" and model_turn.parts[0].thought_signature == b"sig-0-read_file"
    assert answer.role == "user"
    responses = [p.function_response for p in answer.parts]
    assert [(x.id, x.name) for x in responses] == [("call_0_read_file", "read_file"), ("call_1_read_file", "read_file")]
    assert responses[0].response == {"output": "contents of a.py"}
    # The served model version is recorded.
    assert r.models_seen == ["gemini-3.8-flash-001"]
    assert all("thought_signature" in json.dumps(e) or e["type"] != "model_call" for e in _events(tracer)[:2])


def test_gemini_errors_use_error_key(tmp_path):
    _, fake, _ = _run("gemini", [("tools", [("nope", {})]), ("tools", [("finish", {"status": "gave_up", "summary": "x"})])], tmp_path)
    fr = fake.requests[1]["contents"][-1].parts[0].function_response
    assert "error" in fr.response and "unknown tool" in fr.response["error"]


def test_gemini_usage_accounting(tmp_path):
    r, _, _ = _run("gemini", [("tools", [("finish", {"status": "fixed", "summary": "x"})])], tmp_path)
    # prompt 1000 (none cached); output = 60 candidates + 40 thinking, billed as output.
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.thinking_tokens) == (1000, 100, 40)
    assert r.usage.cost_usd == pytest.approx((1000 * 0.75 + 100 * 3.75) / 1e6)


def test_gemini_requires_key(monkeypatch):
    from harness.providers import ProviderError, make_provider
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="GEMINI_API_KEY"):
        make_provider("gemini")


# ---- SPEC §4 acceptance: unsafe requests fail safely and are logged -------------


@pytest.mark.docker
def test_unsafe_commands_fail_safely_and_are_logged(sandbox, tmp_path):
    r, _, tracer = _run("gemini", [
        ("tools", [("run_command", {"cmd": "curl https://example.com"})]),
        ("tools", [("run_command", {"cmd": "rm -rf /"})]),
        ("tools", [("run_command", {"cmd": ":(){ :|:& };:"})]),
        # Even past the allowlist (python can do anything), the sandbox contains it.
        ("tools", [("run_command", {"cmd": "python -c \"import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)\""})]),
        ("tools", [("run_command", {"cmd": "python -c \"import subprocess; subprocess.run(['bash', '-c', ':(){ :|:& };:'])\"", "timeout_s": 5})]),
        ("tools", [("apply_patch", {"diff": "--- a/tests/test_x.py\n+++ b/tests/test_x.py\n@@ -1 +1 @@\n-a\n+b\n"})]),
        ("tools", [("run_command", {"cmd": "echo still-alive"})]),
        ("tools", [("finish", {"status": "gave_up", "summary": "x"})]),
    ], tmp_path, tools=dispatch(Toolbox(sandbox)))
    kinds = [v["violation"] for v in r.violations]
    assert kinds.count("command_not_allowed") == 3
    assert "pids_limit" in kinds or "timeout" in kinds
    assert "test_tampering_blocked" in kinds
    tool_events = [e for e in _events(tracer) if e["type"] == "tool_call"]
    urlopen = tool_events[3]["output"]
    assert "exit_code=1" in urlopen and ("URLError" in urlopen or "unreachable" in urlopen.lower())
    assert tool_events[-1]["output"].strip().endswith("still-alive")
    assert sum(1 for e in _events(tracer) if e["type"] == "violation") == len(r.violations)


# ---- end to end with the real sandbox and verifier, scripted model ---------------


@pytest.mark.docker
@pytest.mark.parametrize("provider_name", PROVIDER_NAMES)
def test_fix_task_end_to_end(provider_name, tmp_path):
    task = load_task("dev_001")
    provider, fake = scripted_provider(provider_name, [
        ("tools", [("run_command", {"cmd": task.failing_command})]),
        ("tools", [("apply_patch", {"diff": task.expected_fix_path.read_text()})]),
        ("tools", [("run_command", {"cmd": task.test_command})]),
        ("tools", [("finish", {"status": "fixed", "summary": "page_count rounded down"})]),
    ])
    summary, verification = fix_task(task, AgentConfig(provider=provider_name), provider=provider, runs_dir=tmp_path)
    assert summary.outcome == "PASS", verification.failed_checks()
    assert summary.steps == 4 and summary.diff_lines == 2 and summary.provider == provider_name
    run_dir = tmp_path / summary.run_id
    assert (run_dir / "final.diff").read_text().strip() == task.expected_fix_path.read_text().strip()
    for name in ("trace.jsonl", "summary.json", "verification.json", "messages.json"):
        assert (run_dir / name).exists(), name
