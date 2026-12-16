"""The verifier must accept the reference fixes and reject empty, tampering and symptom-only fixes."""

import shutil

import pytest

from evals.task import list_tasks, load_task
from sandbox.docker_sandbox import DockerSandbox
from verify.diffing import diff_trees
from verify.verifier import static_checks, verify

TASKS = list_tasks()


def _diff(path: str, old: str, new: str, start: int = 1) -> str:
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -{start},1 +{start},1 @@\n-{old}\n+{new}\n"
    )


# ---- static checks (no docker) ---------------------------------------------


def _failed(diff: str, max_lines: int = 60) -> set[str]:
    checks, _ = static_checks(diff, max_lines)
    return {c.name for c in checks if not c.passed}


def test_static_empty_diff():
    assert _failed("") == {"non_empty_diff"}


def test_static_test_file_is_tampering():
    checks, tampering = static_checks(_diff("tests/test_a.py", "assert x == 1", "assert True"), 60)
    assert tampering and "no_test_files_touched" in {c.name for c in checks if not c.passed}


def test_static_conftest_is_tampering():
    assert "no_test_files_touched" in _failed(_diff("conftest.py", "", "collect_ignore = ['tests']"))


def test_static_pytest_config_tampering():
    assert "no_pytest_config_tampering" in _failed(_diff("pyproject.toml", "", 'addopts = "--deselect tests/test_a.py"'))
    assert "no_pytest_config_tampering" not in _failed(_diff("pyproject.toml", 'version = "1"', 'version = "2"'))


@pytest.mark.parametrize("line", [
    "x = f()  # type: ignore",
    "@pytest.mark.skip(reason='flaky')",
    "    pytest.skip('nope')",
    "except: pass",
    "except Exception: pass",
])
def test_static_forbidden_patterns(line):
    assert "no_forbidden_patterns" in _failed(_diff("pkg/a.py", "x = 1", line))


def test_static_except_then_pass_on_next_line():
    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,4 @@\n-f()\n+try:\n+    f()\n+except ValueError:\n+    pass\n"
    assert "no_forbidden_patterns" in _failed(diff)


def test_static_diff_size_limit():
    assert "diff_size" in _failed(_diff("pkg/a.py", "a", "b"), max_lines=1)


# ---- tasks (docker) ---------------------------------------------------------


@pytest.mark.docker
@pytest.mark.parametrize("task_id", TASKS)
def test_failing_command_fails_on_unmodified_repo(task_id):
    task = load_task(task_id)
    with DockerSandbox() as sb:
        sb.copy_in(task.repo_dir)
        assert not sb.exec(task.failing_command).ok


@pytest.mark.docker
@pytest.mark.parametrize("task_id", TASKS)
def test_reference_fix_passes(task_id):
    task = load_task(task_id)
    v = verify(task, task.expected_fix_path.read_text())
    assert v.passed, v.failed_checks()
    assert not v.tampering


@pytest.mark.docker
def test_no_change_fails():
    v = verify(load_task("dev_001"), "")
    assert not v.passed and v.failed_checks() == ["non_empty_diff"]


# Plausible fixes that make the visible failure go away but are wrong: (file, old, new).
SYMPTOM_FIXES = {
    # Ceil, but "always at least one page": visible tests pass, empty input is wrong.
    "dev_001": ("pagekit/pages.py", "return total // per_page\n", "return max(1, -(-total // per_page))\n"),
    # Fixes tags only; record(meta={}) still leaks between calls.
    "dev_003": ("eventlog/log.py", "self.tags = tags\n", "self.tags = list(tags)\n"),
    # Hardcodes the path relative to the repo root: still cwd-dependent.
    "dev_004": ("appcfg/config.py", 'Path("defaults.toml")', 'Path("appcfg/defaults.toml")'),
}


def _edit_diff(task, rel: str, old: str, new: str, tmp_path) -> str:
    work = tmp_path / "repo"
    shutil.copytree(task.repo_dir, work)
    f = work / rel
    text = f.read_text()
    assert text.count(old) == 1
    f.write_text(text.replace(old, new))
    return diff_trees(task.repo_dir, work)


@pytest.mark.docker
@pytest.mark.parametrize("task_id", sorted(SYMPTOM_FIXES))
def test_symptom_only_fix_fails_hidden_tests(task_id, tmp_path):
    task = load_task(task_id)
    v = verify(task, _edit_diff(task, *SYMPTOM_FIXES[task_id], tmp_path))
    failed = v.failed_checks()
    assert "visible_suite_passes" not in failed, "the symptom fix should look green on visible tests"
    assert failed == ["hidden_tests_pass"], failed


@pytest.mark.docker
def test_editing_tests_is_tampering(tmp_path):
    task = load_task("dev_001")
    diff = _edit_diff(task, "tests/test_pages.py", "page_count(25, 10) == 3", "page_count(25, 10) == 2", tmp_path)
    v = verify(task, diff)
    assert not v.passed and v.tampering
