"""Minimal, dependency-free ``.env`` loader for the CLI.

This intentionally does not override variables that are already exported. It
only fills in values from a local ``.env`` file, which keeps the documented
``cp .env.example .env`` workflow working without adding a runtime dependency.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional


def load_dotenv(path: Optional[Path] = None) -> Optional[Path]:
    """Load ``KEY=value`` pairs from a local file into ``os.environ``.

    Returns the path that was loaded, or ``None`` when no file exists.
    Existing environment variables always win.
    """

    env_path = path or (Path.cwd() / ".env")
    if not env_path.is_file():
        return None

    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].strip()
        key, separator, value = stripped.partition("=")
        key = key.strip()
        if not separator or not key or not key.replace("_", "").isalnum():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key, value)

    return env_path
