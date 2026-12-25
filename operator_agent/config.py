"""Settings from the environment and the git-ignored .env file. Values are never logged.

Reused from the Week 2 harness (delivery-harness/harness/config.py), shortened."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def get(key: str, default: str = "") -> str:
    if os.environ.get(key):
        return os.environ[key]
    env_file = Path(os.environ.get("OPERATOR_ENV_FILE", ROOT / ".env"))
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip('"').strip("'")
    return default


def data_dir() -> Path:
    d = Path(os.environ.get("OPERATOR_DATA_DIR", ROOT / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d
