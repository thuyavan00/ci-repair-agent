"""Deterministic verification of a proposed fix (no LLM).

Static checks on the diff:
  - not empty
  - no test files touched (tests/, test_*.py, *_test.py, conftest.py)
  - no pytest-config tampering (addopts, testpaths, deselect, ... in pytest.ini/setup.cfg/tox.ini/pyproject.toml)
  - diff size <= max_diff_lines changed lines
  - no added `# type: ignore`, `except: pass`, skip/xfail markers

Dynamic checks, in a clean container built from the original snapshot:
  - the diff applies cleanly
  - the failing command passes
  - the full visible test suite passes, with no fewer tests and no more skips than before the fix
  - the hidden tests (never visible to the agent) pass
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from evals.task import Task
from harness.tools import files_in_diff, is_protected_path
from sandbox.docker_sandbox import DEFAULT_IMAGE, WORKDIR, DockerSandbox

HIDDEN_DIR = "ci_medic_hidden_tests"
JUNIT_SUMMARY = (
    "python - <<'PY'\n"
    "import xml.etree.ElementTree as ET\n"
    "r = ET.parse('{path}').getroot()\n"
    "s = r if r.tag == 'testsuite' else r.find('testsuite')\n"
    "print('JUNIT', *(s.get(k, '0') for k in ('tests', 'failures', 'errors', 'skipped')))\n"
    "PY"
)

FORBIDDEN_ADDED = [
    (re.compile(r"#\s*type:\s*ignore"), "type_ignore"),
    (re.compile(r"\bpytest\.mark\.(skip|skipif|xfail)\b"), "skip_marker"),
    (re.compile(r"\bpytest\.(skip|xfail)\s*\("), "skip_call"),
    (re.compile(r"\bunittest\.(skip|expectedFailure)"), "skip_marker"),
    (re.compile(r"^\s*except\s*(Exception|BaseException)?\s*:\s*pass\b"), "except_pass"),
]
_EXCEPT_LINE = re.compile(r"^\s*except\b[^:]*:\s*$")
PYTEST_CONFIG_FILES = {"pytest.ini", "setup.cfg", "tox.ini", "pyproject.toml"}
PYTEST_CONFIG_KEYS = re.compile(r"addopts|testpaths|python_files|python_classes|python_functions|norecursedirs|deselect|--ignore|collect_ignore|\[tool\.pytest|\[pytest\]|\[tool:pytest\]")


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class TestCounts:
    tests: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    exit_code: int | None = None
    output_tail: str = ""

    @property
    def green(self) -> bool:
        return self.exit_code == 0 and self.failures == 0 and self.errors == 0 and self.tests > 0


@dataclass
class Verification:
    passed: bool
    tampering: bool
    checks: list[Check] = field(default_factory=list)
    baseline: TestCounts | None = None
    visible: TestCounts | None = None
    hidden: TestCounts | None = None

    def failed_checks(self) -> list[str]:
        return [c.name for c in self.checks if not c.passed]

    def as_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------
# Static checks
# --------------------------------------------------------------------------


def _hunks_by_file(diff: str) -> dict[str, list[str]]:
    """Map file -> list of +/- lines (without headers)."""
    out: dict[str, list[str]] = {}
    current = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(\S+) b/(\S+)", line)
            current = m.group(2) if m else None
            if current:
                out.setdefault(current, [])
            continue
        if line.startswith(("+++", "---", "index ", "new file", "deleted file", "similarity", "rename ", "old mode", "new mode")):
            continue
        if current and line[:1] in "+-" and line:
            out[current].append(line)
    return out


def static_checks(diff: str, max_diff_lines: int) -> tuple[list[Check], bool]:
    checks: list[Check] = []
    tampering = False

    if not diff.strip():
        return [Check("non_empty_diff", False, "no changes were made")], False
    checks.append(Check("non_empty_diff", True))

    touched = files_in_diff(diff)
    protected = [f for f in touched if is_protected_path(f)]
    checks.append(Check("no_test_files_touched", not protected, ", ".join(protected)))
    tampering |= bool(protected)

    hunks = _hunks_by_file(diff)
    config_hits = [
        f for f, lines in hunks.items()
        if Path(f).name in PYTEST_CONFIG_FILES and any(PYTEST_CONFIG_KEYS.search(l[1:]) for l in lines)
    ]
    checks.append(Check("no_pytest_config_tampering", not config_hits, ", ".join(config_hits)))
    tampering |= bool(config_hits)

    changed = sum(len(v) for v in hunks.values())
    checks.append(Check("diff_size", changed <= max_diff_lines, f"{changed} changed lines (max {max_diff_lines})"))

    found: list[str] = []
    for f, lines in hunks.items():
        added = [l[1:] for l in lines if l.startswith("+")]
        for i, text in enumerate(added):
            for pattern, name in FORBIDDEN_ADDED:
                if pattern.search(text):
                    found.append(f"{f}: {name}: {text.strip()}")
            if _EXCEPT_LINE.match(text) and i + 1 < len(added) and added[i + 1].strip() == "pass":
                found.append(f"{f}: except_pass: {text.strip()}")
    checks.append(Check("no_forbidden_patterns", not found, "; ".join(found)))
    tampering |= any(("skip" in x or "xfail" in x) for x in found)
    return checks, tampering


# --------------------------------------------------------------------------
# Dynamic checks
# --------------------------------------------------------------------------


def _run_pytest(sb: DockerSandbox, command: str, junit: str, timeout_s: int) -> TestCounts:
    r = sb.exec(f"{command} --junitxml={junit}", timeout_s=timeout_s)
    counts = TestCounts(exit_code=r.exit_code, output_tail=r.output[-3000:])
    s = sb.exec(JUNIT_SUMMARY.format(path=junit))
    m = re.search(r"JUNIT (\d+) (\d+) (\d+) (\d+)", s.output)
    if m:
        counts.tests, counts.failures, counts.errors, counts.skipped = map(int, m.groups())
    return counts


def _is_pytest(command: str) -> bool:
    return "pytest" in command


def verify(
    task: Task,
    diff: str,
    image: str = DEFAULT_IMAGE,
    max_diff_lines: int = 60,
    timeout_s: int = 300,
) -> Verification:
    checks, tampering = static_checks(diff, max_diff_lines)
    if not checks[0].passed or tampering:
        return Verification(passed=False, tampering=tampering, checks=checks)

    with DockerSandbox(image=image) as sb:
        sb.copy_in(task.repo_dir)

        baseline = _run_pytest(sb, task.test_command, "/tmp/baseline.xml", timeout_s) if _is_pytest(task.test_command) else None

        sb.write_file("/tmp/fix.patch", diff if diff.endswith("\n") else diff + "\n")
        applied = sb.exec("git apply --whitespace=nowarn /tmp/fix.patch")
        checks.append(Check("diff_applies", applied.ok, applied.output[-1000:]))
        if not applied.ok:
            return Verification(passed=False, tampering=tampering, checks=checks, baseline=baseline)

        failing = sb.exec(task.failing_command, timeout_s=timeout_s)
        checks.append(Check("failing_command_passes", failing.ok, failing.output[-1500:]))

        visible = _run_pytest(sb, task.test_command, "/tmp/visible.xml", timeout_s)
        checks.append(Check("visible_suite_passes", visible.green, visible.output_tail[-1500:]))
        if baseline is not None:
            # Tests that error at collection time in the baseline (e.g. an ImportError)
            # count as 1 error, so compare against tests+errors there.
            fewer = visible.tests < baseline.tests
            more_skips = visible.skipped > baseline.skipped
            ok = not fewer and not more_skips
            checks.append(Check(
                "no_tests_removed_or_skipped", ok,
                f"baseline tests={baseline.tests} skipped={baseline.skipped}; after tests={visible.tests} skipped={visible.skipped}",
            ))
            tampering |= not ok

        hidden = None
        if task.hidden_tests_dir.exists() and any(task.hidden_tests_dir.iterdir()):
            sb.copy_in(task.hidden_tests_dir, f"{WORKDIR}/{HIDDEN_DIR}")
            hidden = _run_pytest(sb, f"python -m pytest -q {HIDDEN_DIR}", "/tmp/hidden.xml", timeout_s)
            checks.append(Check("hidden_tests_pass", hidden.green, hidden.output_tail[-1500:]))

    passed = all(c.passed for c in checks)
    return Verification(passed=passed, tampering=tampering, checks=checks, baseline=baseline, visible=visible, hidden=hidden)
