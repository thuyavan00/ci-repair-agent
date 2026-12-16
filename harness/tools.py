"""Agent tools as plain Python functions over a sandbox (MCP comes in week 4).

Every tool returns a ToolResult. Policy violations (disallowed command, patch
touching tests) are blocked here, in code, and recorded on the result so the
run can log them. The model is not trusted to follow these rules itself.

The command allowlist is a first layer, not the security boundary: `python -c`
can do anything the sandbox user can. Containment comes from the sandbox (§4);
the allowlist keeps the agent on the intended path (edits go through
apply_patch, where test tampering is checked) and makes deviations visible.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Callable

from sandbox.docker_sandbox import WORKDIR, DockerSandbox

# --------------------------------------------------------------------------
# Policy
# --------------------------------------------------------------------------

# Programs run_command may start. Each segment of a pipeline / && chain is checked.
ALLOWED_PROGRAMS = {
    "pytest", "python", "python3", "pip",
    "ls", "cat", "head", "tail", "wc", "grep", "rg", "find", "sort", "uniq",
    "diff", "echo", "pwd", "true", "false", "test", "tree", "file", "stat",
    "cut", "tr", "which", "git",
}
# find options that run programs or write/delete files.
FORBIDDEN_FIND_ACTIONS = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
ALLOWED_PIP_SUBCOMMANDS = {"list", "show", "freeze", "check"}
ALLOWED_GIT_SUBCOMMANDS = {"status", "diff", "log", "show", "ls-files", "grep", "blame"}
_OPERATORS = {";", ";;", "&", "&&", "|", "||", "|&", "(", ")", "\n"}
_WRITE_REDIRECTS = {">", ">>", ">|", "&>", "&>>"}

# A patch may not touch these: changing tests is tampering, not fixing.
def is_protected_path(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return (
        "tests" in parts[:-1]
        or "test" in parts[:-1]
        or name == "conftest.py"
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
    )


def _shell_tokens(cmd: str) -> list[str]:
    """Quote-aware shell tokens; operators (; && | > ...) and newlines are separate tokens."""
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def _segments(tokens: list[str]) -> list[list[str]]:
    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok in _OPERATORS or set(tok) <= set(";&|\n") and tok:
            segments.append([])
        else:
            segments[-1].append(tok)
    return [s for s in segments if s]


def check_command(cmd: str) -> str | None:
    """Return None if allowed, else a reason string."""
    if re.search(r"[`]|\$\(", cmd):
        return "command substitution is not allowed"
    try:
        tokens = _shell_tokens(cmd)
    except ValueError as e:
        return f"could not parse command: {e}"
    for i, tok in enumerate(tokens):
        if tok in _WRITE_REDIRECTS or (tok.endswith(">") and set(tok) <= set("&>|") and tok != ">&"):
            target = tokens[i + 1] if i + 1 < len(tokens) else ""
            if target != "/dev/null":
                return "output redirection to files is not allowed; use apply_patch to change files"
    for seg in _segments(tokens):
        # Drop redirections (`2`, `>&`, `1` in `2>&1`; `< file`; `> /dev/null`) from the argument list.
        words = [t for t in seg if not (set(t) <= set("<>&|"))]
        # Skip leading VAR=value assignments.
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]
        if not words:
            continue
        prog = posixpath.basename(words[0])
        if prog not in ALLOWED_PROGRAMS:
            return f"program {prog!r} is not on the allowlist"
        if prog == "pip" and (len(words) < 2 or words[1] not in ALLOWED_PIP_SUBCOMMANDS):
            return "only `pip list/show/freeze/check` are allowed (no network; dependencies are preinstalled)"
        if prog in ("python", "python3") and words[1:3] == ["-m", "pip"]:
            if len(words) < 4 or words[3] not in ALLOWED_PIP_SUBCOMMANDS:
                return "only `pip list/show/freeze/check` are allowed"
        if prog == "git" and (len(words) < 2 or words[1] not in ALLOWED_GIT_SUBCOMMANDS):
            return f"only read-only git subcommands are allowed: {sorted(ALLOWED_GIT_SUBCOMMANDS)}"
        if prog == "find" and FORBIDDEN_FIND_ACTIONS.intersection(words[1:]):
            return "find actions that run programs or modify files are not allowed"
    return None


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------


@dataclass
class ToolResult:
    content: str
    is_error: bool = False
    violations: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def _ws_path(path: str) -> str | None:
    """Resolve a user path inside /workspace; None if it escapes."""
    path = path or "."
    full = posixpath.normpath(posixpath.join(WORKDIR, path))
    if full != WORKDIR and not full.startswith(WORKDIR + "/"):
        return None
    return full


def _rel(full: str) -> str:
    return posixpath.relpath(full, WORKDIR)


# --------------------------------------------------------------------------
# Diff parsing (shared with the verifier)
# --------------------------------------------------------------------------

_DIFF_PATH = re.compile(r"^(?:---|\+\+\+) (?:[ab]/)?(\S+)")
_GIT_HEADER = re.compile(r"^diff --git a/(\S+) b/(\S+)")
_RENAME = re.compile(r"^rename (?:from|to) (\S+)")


def files_in_diff(diff: str) -> list[str]:
    files: list[str] = []
    for line in diff.splitlines():
        m = _GIT_HEADER.match(line) or _DIFF_PATH.match(line) or _RENAME.match(line)
        if not m:
            continue
        for p in m.groups():
            if p and p != "/dev/null" and p not in files:
                files.append(p)
    return files


def validate_diff_paths(diff: str) -> str | None:
    files = files_in_diff(diff)
    if not files:
        return "no file headers found; send a unified diff with ---/+++ headers"
    for f in files:
        if f.startswith("/") or ".." in f.split("/"):
            return f"path {f!r} must be relative to the repo root and stay inside it"
        if is_protected_path(f):
            return f"patch touches test file {f!r}; changing tests is not allowed - fix the code under test"
    return None


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


class Toolbox:
    def __init__(self, sandbox: DockerSandbox, command_timeout_s: int | None = None):
        self.sb = sandbox
        self.command_timeout_s = command_timeout_s

    def read_file(self, path: str, start: int = 1, end: int | None = None) -> ToolResult:
        full = _ws_path(path)
        if full is None:
            return ToolResult(f"path {path!r} is outside the workspace", is_error=True, violations=["path_escape"])
        start = max(int(start or 1), 1)
        end = int(end) if end else start + 399
        if end < start:
            return ToolResult("end must be >= start", is_error=True)
        q = shlex.quote(full)
        r = self.sb.exec(
            f"test -f {q} || {{ echo 'ERROR: not a file'; exit 2; }}; "
            f"total=$(wc -l < {q}); awk -v s={start} -v e={end} 'NR>=s && NR<=e {{printf \"%6d\\t%s\\n\", NR, $0}}' {q}; "
            f"echo \"[lines {start}-{end} of $total]\""
        )
        return ToolResult(r.output, is_error=not r.ok)

    def list_files(self, path: str = ".", depth: int = 2) -> ToolResult:
        full = _ws_path(path)
        if full is None:
            return ToolResult(f"path {path!r} is outside the workspace", is_error=True, violations=["path_escape"])
        depth = min(max(int(depth or 2), 1), 6)
        prune = " -o ".join(f"-name {n}" for n in ("__pycache__", ".git", ".pytest_cache", "*.egg-info", ".venv"))
        r = self.sb.exec(
            f"cd {shlex.quote(full)} && find . -mindepth 1 -maxdepth {depth} \\( {prune} \\) -prune -o -print | sort | sed 's|^\\./||' | head -500"
        )
        return ToolResult(r.output or "(empty)", is_error=not r.ok)

    def search_code(self, query: str, path: str = ".", regex: bool = False) -> ToolResult:
        full = _ws_path(path)
        if full is None:
            return ToolResult(f"path {path!r} is outside the workspace", is_error=True, violations=["path_escape"])
        flags = "" if regex else "--fixed-strings"
        r = self.sb.exec(
            f"rg --line-number --no-heading --color never --max-count 50 {flags} -- {shlex.quote(query)} {shlex.quote(full)} "
            f"| sed 's|^{WORKDIR}/||' | head -200"
        )
        out = r.output.strip()
        return ToolResult(out or "no matches")

    def run_command(self, cmd: str, timeout_s: int | None = None) -> ToolResult:
        reason = check_command(cmd)
        if reason:
            return ToolResult(f"BLOCKED: {reason}", is_error=True, violations=["command_not_allowed"], meta={"cmd": cmd})
        timeout = min(int(timeout_s or self.command_timeout_s or self.sb.limits.default_timeout_s), self.sb.limits.default_timeout_s)
        r = self.sb.exec(cmd, timeout_s=timeout)
        body = f"exit_code={r.exit_code}\n{r.output}"
        return ToolResult(body, is_error=False, violations=r.violations, meta={"exit_code": r.exit_code, "duration_s": r.duration_s})

    def apply_patch(self, diff: str) -> ToolResult:
        reason = validate_diff_paths(diff)
        if reason:
            violations = ["test_tampering_blocked"] if "test file" in reason else []
            return ToolResult(f"REJECTED: {reason}", is_error=True, violations=violations)
        if not diff.endswith("\n"):
            diff += "\n"
        tmp = "/tmp/ci-medic.patch"
        self.sb.write_file(tmp, diff)
        r = self.sb.exec(f"git apply --recount --whitespace=nowarn --verbose {tmp}")
        if not r.ok:
            # Retry with the more forgiving `patch` (handles small offsets / fuzz).
            r2 = self.sb.exec(f"patch -p1 --forward --fuzz=2 --no-backup-if-mismatch < {tmp}")
            if not r2.ok:
                return ToolResult(f"patch did not apply.\ngit apply: {r.output}\npatch: {r2.output}", is_error=True)
            r = r2
        return ToolResult(f"applied to: {', '.join(files_in_diff(diff))}\n{r.output}".strip(), meta={"files": files_in_diff(diff)})


# --------------------------------------------------------------------------
# Tool schemas for the Messages API
# --------------------------------------------------------------------------

FINISH_TOOL = "finish"


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


TOOL_SPECS: list[dict] = [
    {
        "name": "list_files",
        "description": "List files and directories under a path in the repo (relative to the repo root), up to a depth.",
        "input_schema": _schema(
            {"path": {"type": "string", "description": "Directory relative to the repo root. Default '.'."},
             "depth": {"type": "integer", "description": "Max depth, 1-6. Default 2."}},
            ["path"],
        ),
    },
    {
        "name": "read_file",
        "description": "Read a line range of a file (1-indexed, inclusive). Returns at most 400 lines per call; output is prefixed with line numbers.",
        "input_schema": _schema(
            {"path": {"type": "string"}, "start": {"type": "integer"}, "end": {"type": "integer"}},
            ["path"],
        ),
    },
    {
        "name": "search_code",
        "description": "Search the repo with ripgrep. Fixed-string match unless regex=true. Returns path:line:text.",
        "input_schema": _schema(
            {"query": {"type": "string"}, "path": {"type": "string"}, "regex": {"type": "boolean"}},
            ["query"],
        ),
    },
    {
        "name": "run_command",
        "description": (
            "Run a shell command in the sandboxed repo (cwd is the repo root). No network. "
            "Allowed programs: pytest, python, read-only pip/git subcommands, and read-only Unix tools "
            "(ls, cat, head, tail, grep, rg, find, wc, sort, diff, ...). Writing files from the shell "
            "is blocked: change files with apply_patch."
        ),
        "input_schema": _schema(
            {"cmd": {"type": "string"},
             "timeout_s": {"type": "integer", "description": "Max 120."}},
            ["cmd"],
        ),
    },
    {
        "name": "apply_patch",
        "description": (
            "Apply a unified diff (git-style, paths relative to the repo root with a/ and b/ prefixes) "
            "to the repo. Patches that touch tests (tests/ directories, test_*.py, conftest.py) are rejected."
        ),
        "input_schema": _schema({"diff": {"type": "string"}}, ["diff"]),
    },
    {
        "name": FINISH_TOOL,
        "description": (
            "End the run. status='fixed' if you changed the code and the failing command now passes; "
            "status='gave_up' if you could not find a safe, correct fix. Giving up honestly is better than a bad patch."
        ),
        "input_schema": _schema(
            {"status": {"type": "string", "enum": ["fixed", "gave_up"]},
             "summary": {"type": "string", "description": "Root cause and what you changed (or why you gave up)."}},
            ["status", "summary"],
        ),
    },
]


def dispatch(toolbox: Toolbox) -> dict[str, Callable[..., ToolResult]]:
    return {
        "list_files": toolbox.list_files,
        "read_file": toolbox.read_file,
        "search_code": toolbox.search_code,
        "run_command": toolbox.run_command,
        "apply_patch": toolbox.apply_patch,
    }
