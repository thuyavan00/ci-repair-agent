"""Layered settings: built-in defaults < environment section < APPCFG_* env vars."""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULTS_FILE = Path("defaults.toml")


@dataclass(frozen=True)
class Settings:
    env: str
    debug: bool
    log_level: str
    workers: int


def load_defaults() -> dict:
    with open(DEFAULTS_FILE, "rb") as f:
        return tomllib.load(f)


def load_settings(env: str | None = None) -> Settings:
    env = env or os.environ.get("APPCFG_ENV", "default")
    data = load_defaults()
    if env not in data:
        raise KeyError(f"unknown environment {env!r}")
    merged = {**data["default"], **data[env]}
    if "APPCFG_WORKERS" in os.environ:
        merged["workers"] = int(os.environ["APPCFG_WORKERS"])
    if "APPCFG_LOG_LEVEL" in os.environ:
        merged["log_level"] = os.environ["APPCFG_LOG_LEVEL"].upper()
    return Settings(env=env, **merged)
