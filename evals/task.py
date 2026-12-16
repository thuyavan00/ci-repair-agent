"""Eval task format (SPEC §8): evals/tasks/<task_id>/{task.yaml, repo/, hidden_tests/, expected_fix.diff}."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel

TASKS_DIR = Path(__file__).resolve().parent / "tasks"


class Task(BaseModel):
    id: str
    source: str
    category: str
    failing_command: str
    test_command: str = "python -m pytest -q"
    max_steps: int = 30
    ci_context: str = ""
    notes: str = ""
    dir: Path

    @property
    def repo_dir(self) -> Path:
        return self.dir / "repo"

    @property
    def hidden_tests_dir(self) -> Path:
        return self.dir / "hidden_tests"

    @property
    def expected_fix_path(self) -> Path:
        return self.dir / "expected_fix.diff"


def load_task(task_id_or_path: str) -> Task:
    path = Path(task_id_or_path)
    if not (path / "task.yaml").exists():
        path = TASKS_DIR / task_id_or_path
    meta_file = path / "task.yaml"
    if not meta_file.exists():
        raise FileNotFoundError(f"no task.yaml for task {task_id_or_path!r} (looked in {path})")
    data = yaml.safe_load(meta_file.read_text())
    return Task(**data, dir=path.resolve())


def list_tasks() -> list[str]:
    return sorted(p.name for p in TASKS_DIR.iterdir() if (p / "task.yaml").exists())
