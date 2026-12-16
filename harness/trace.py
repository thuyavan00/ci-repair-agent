"""Per-run trace: an append-only JSONL file with every model call and tool call.

Week 1 writes local JSONL (runs/<run_id>/trace.jsonl). Each record carries
run_id, task_id, harness_version and agent name so it can be shipped to
Langfuse/OpenTelemetry later without changing call sites.
"""

from __future__ import annotations

import base64
import json
import secrets
import time
from enum import Enum
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RUNS_DIR = Path("runs")


def new_run_id(task_id: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{task_id}-{secrets.token_hex(3)}"


def jsonable(obj: Any) -> Any:
    """SDK objects, dataclasses and bytes (e.g. Gemini thought signatures) to JSON-able data."""
    if hasattr(obj, "model_dump"):
        return jsonable(obj.model_dump(exclude_none=True))
    if isinstance(obj, (list, tuple)):
        return [jsonable(o) for o in obj]
    if isinstance(obj, dict):
        return {k: jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (bytes, bytearray)):
        return {"base64": base64.b64encode(bytes(obj)).decode()}
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    return obj


class Tracer:
    def __init__(self, run_id: str, task_id: str, harness_version: str, runs_dir: Path = RUNS_DIR):
        self.run_id = run_id
        self.task_id = task_id
        self.harness_version = harness_version
        self.dir = runs_dir / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "trace.jsonl"
        self._seq = 0

    def event(self, type_: str, agent: str = "agent", **payload: Any) -> None:
        self._seq += 1
        record = {
            "seq": self._seq,
            "ts": time.time(),
            "type": type_,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "harness_version": self.harness_version,
            "agent": agent,
            **jsonable(payload),
        }
        with self.path.open("a") as f:
            f.write(json.dumps(record, default=str) + "\n")

    def write_file(self, name: str, content: str | dict | list) -> Path:
        path = self.dir / name
        if isinstance(content, str):
            path.write_text(content)
        else:
            path.write_text(json.dumps(jsonable(content), indent=2, default=str))
        return path
