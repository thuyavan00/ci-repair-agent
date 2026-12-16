"""Compute a run's final diff on the host, from the original snapshot and the
sandbox's /workspace. Computed outside the sandbox so the agent cannot shape it
(e.g. by rewriting .git inside the container)."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from sandbox.docker_sandbox import IGNORED_NAMES, DockerSandbox

_GIT = ["git", "-c", "user.name=ci-medic", "-c", "user.email=ci-medic@localhost", "-c", "core.autocrlf=false"]


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run([*_GIT, *args], cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc.stdout


def _copy_tree(src: Path, dest: Path) -> None:
    shutil.copytree(src, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*IGNORED_NAMES))


def diff_trees(original: Path, modified: Path) -> str:
    """git-style unified diff (a/ b/ prefixes) from `original` to `modified`."""
    with tempfile.TemporaryDirectory(prefix="ci-medic-diff-") as tmp:
        work = Path(tmp)
        _git(work, "init", "-q")
        _copy_tree(original, work)
        _git(work, "add", "-A")
        _git(work, "commit", "-q", "--allow-empty", "-m", "base")
        for child in work.iterdir():
            if child.name == ".git":
                continue
            shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
        _copy_tree(modified, work)
        _git(work, "add", "-A")
        return _git(work, "diff", "--cached", "--no-color", "--no-ext-diff")


def sandbox_diff(sandbox: DockerSandbox, original: Path) -> str:
    with tempfile.TemporaryDirectory(prefix="ci-medic-out-") as tmp:
        out = Path(tmp) / "workspace"
        sandbox.copy_out(out)
        return diff_trees(original, out)
