"""``python -m orchestrator.hitl`` entry point."""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":  # pragma: no cover - CLI boundary
    raise SystemExit(main())
