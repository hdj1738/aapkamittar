"""Shared helpers for the HITL test-suite.

The helpers are intentionally small and deterministic: a fake clock, ready-made
principals and a service factory that writes to a temporary database.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from orchestrator.hitl.models import Principal, parse_iso  # noqa: E402
from orchestrator.hitl.service import ApprovalService  # noqa: E402
from orchestrator.hitl.store import ApprovalStore  # noqa: E402

START = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)


class FakeClock:
    """A controllable clock so expiry is deterministic in tests."""

    def __init__(self, start: Optional[datetime] = None) -> None:
        self.current = start or START

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current = self.current + timedelta(seconds=seconds)


def approver(actor: str = "alice", role: str = "approver") -> Principal:
    return Principal(actor=actor, role=role, authenticated=True, source="test")


def agent(actor: str = "agent-1", role: str = "agent") -> Principal:
    return Principal(actor=actor, role=role, authenticated=True, source="test")


def anonymous(actor: str = "", role: str = "agent") -> Principal:
    return Principal(actor=actor, role=role, authenticated=False, source="test")


def make_service(
    tmpdir: str,
    clock: Optional[FakeClock] = None,
    **kwargs: Any,
) -> Tuple[ApprovalStore, ApprovalService, FakeClock]:
    db_path = os.path.join(tmpdir, "approvals.db")
    store = ApprovalStore(db_path)
    the_clock = clock or FakeClock()
    service = ApprovalService(store, clock=the_clock, **kwargs)
    return store, service, the_clock


def request_payload(**overrides: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "run_id": "TASK-20261129120000-ABCDEF",
        "task_id": "T1",
        "requesting_agent": "system_architect",
        "approval_type": "file_modification",
        "description": "The shared contract must change before the next phase.",
        "requested_action": {
            "action": "file.modify",
            "category": "file",
            "target": "src/types/index.ts",
        },
        "risk_level": "high",
        "expires_in": 1800,
    }
    payload.update(overrides)
    return payload


__all__ = [
    "FakeClock",
    "START",
    "agent",
    "anonymous",
    "approver",
    "make_service",
    "parse_iso",
    "request_payload",
]
