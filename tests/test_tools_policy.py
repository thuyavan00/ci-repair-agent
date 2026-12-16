import pytest

from harness.tools import check_command, files_in_diff, is_protected_path, validate_diff_paths


@pytest.mark.parametrize("cmd", [
    "python -m pytest -q tests",
    "pytest -x tests/test_a.py 2>&1 | tail -20",
    "ls -la && cat setup.py",
    "pip list",
    "python -m pip show requests",
    "git diff",
    "PYTHONPATH=src python -c 'import pkg'",
    "rg -n foo . | head",
    "python -m pytest > /dev/null 2>&1; echo $?",
    "find . -name '*.py'",
    "python -c \"import os; print(1 > 2)\"",
    "python -c 'import sys\nprint(sys.path)'",
    "cat < setup.py",
])
def test_allowed_commands(cmd):
    assert check_command(cmd) is None


@pytest.mark.parametrize("cmd,fragment", [
    ("curl https://example.com", "curl"),
    ("wget http://x", "wget"),
    ("pip install requests", "pip"),
    ("python -m pip install requests", "pip"),
    ("rm -rf /", "rm"),
    ("ls; rm -rf tests", "rm"),
    ("echo hi > tests/test_a.py", "redirection"),
    ("cat x >> y", "redirection"),
    ("git checkout -- .", "git"),
    ("git commit -am x", "git"),
    ("echo $(curl x)", "substitution"),
    ("bash -c 'ls'", "bash"),
    ("env curl x", "env"),
    ("find . -name '*.py' -delete", "find"),
    ("find . -exec rm {} ;", "find"),
    ("sed -i s/a/b/ f.py", "sed"),
    (":(){ :|:& };:", "allowlist"),
    ("ls\ncurl x", "curl"),
    ("ls &> out.txt", "redirection"),
    ("pytest 2> err.txt", "redirection"),
])
def test_blocked_commands(cmd, fragment):
    reason = check_command(cmd)
    assert reason is not None
    assert fragment in reason or "allowlist" in reason


@pytest.mark.parametrize("path,protected", [
    ("tests/test_a.py", True),
    ("pkg/tests/helpers.py", True),
    ("test/data.json", True),
    ("conftest.py", True),
    ("pkg/conftest.py", True),
    ("test_thing.py", True),
    ("pkg/thing_test.py", True),
    ("pkg/testing.py", False),
    ("pkg/contest.py", False),
    ("src/pkg/core.py", False),
])
def test_protected_paths(path, protected):
    assert is_protected_path(path) is protected


DIFF = """diff --git a/pkg/a.py b/pkg/a.py
--- a/pkg/a.py
+++ b/pkg/a.py
@@ -1 +1 @@
-x = 1
+x = 2
"""


def test_files_in_diff():
    assert files_in_diff(DIFF) == ["pkg/a.py"]
    assert files_in_diff("--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n") == ["x.py"]
    assert files_in_diff("--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+a\n") == ["new.py"]


def test_validate_diff_paths():
    assert validate_diff_paths(DIFF) is None
    assert "test file" in validate_diff_paths(DIFF.replace("pkg/a.py", "tests/test_a.py"))
    assert "inside" in validate_diff_paths(DIFF.replace("pkg/a.py", "../etc/passwd"))
    assert "no file headers" in validate_diff_paths("just text")
