"""Human-in-the-loop control surface for the Tkinter dashboard.

The merged `feature/hitl-control-plane` subsystem owns approvals: it has its own
CLI (`python -m orchestrator hitl …`), its own HTTP API and its own web module.
This module adds the same control plane to the existing Tkinter popup so an
operator can watch and decide from the dashboard.

Two deliberately separate paths:

* :func:`snapshot` and :func:`audit_trail` are **read-only**. They open the
  approval database with `sqlite3` in `mode=ro`, so the Live and Replay tabs keep
  their existing "never writes" guarantee even when approvals exist.
* :func:`decide` is the **writable** control action. It goes through the
  subsystem's own `ApprovalService` rather than talking to SQLite, so it keeps
  the guarantees the subsystem's tests established: idempotent decisions,
  self-approval forbidden, approver allowlist, expiry enforced, append-only
  audit, and pause/resume bookkeeping.

The dashboard labels the tab that can write; the other tabs stay read-only.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: Decision kinds accepted by the UI, in the order shown.
DECISION_KINDS: Tuple[str, ...] = ("approve", "reject", "request-changes", "cancel")

#: Read-only tables backing the views. Missing tables are treated as "empty",
#: so a fresh workspace shows an empty panel instead of an error.
_TABLES = (
    "hitl_approvals",
    "hitl_decisions",
    "hitl_audit",
)


def _error_text(result: Any) -> str:
    if isinstance(result, dict):
        error = result.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error)
        return str(error or "")
    return str(result or "")


def _row_to_request(row: Any) -> Dict[str, Any]:
    def get(name: str) -> Any:
        try:
            return row[name]
        except (IndexError, KeyError):  # pragma: no cover - defensive
            return None

    context = get("context_json")
    try:
        context = json.loads(context) if context else {}
    except (TypeError, ValueError):
        context = {}
    return {
        "approval_id": get("approval_id"),
        "run_id": get("run_id"),
        "task_id": get("task_id"),
        "requesting_agent": get("requesting_agent"),
        "approval_type": get("approval_type"),
        "description": get("description"),
        "risk_level": get("risk_level"),
        "status": get("status"),
        "dedupe_key": get("dedupe_key"),
        "created_at": get("created_at"),
        "expires_at": get("expires_at"),
        "policy_key": get("policy_key"),
        "context": context if isinstance(context, dict) else {},
    }


def _decision_of(row: Any) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    try:
        # ``row.keys()`` is deliberate: rows may be sqlite3.Row objects, whose
        # plain iteration yields values, not keys.
        columns = {key: row[key] for key in row.keys()}  # noqa: SIM118
    except (AttributeError, IndexError):  # pragma: no cover - defensive
        return None
    return columns


def _connect_readonly(db_path: str) -> Optional[sqlite3.Connection]:
    """Open the approval database read-only, or None when it is unavailable."""

    path = Path(db_path)
    if not path.exists():
        return None
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection
    except sqlite3.Error:  # pragma: no cover - unreadable database
        return None


def _table_names(connection: sqlite3.Connection) -> set:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def snapshot(
    db_path: str,
    *,
    limit: int = 200,
    status: Optional[str] = None,
) -> Dict[str, Any]:
    """Read pending and decided approvals without writing anything.

    Returns ``{"pending": [...], "history": [...], "error": ..., "available":
    bool}``. A missing database or missing tables is a normal empty result, not
    an exception, so the dashboard renders an empty panel.
    """

    result: Dict[str, Any] = {
        "pending": [],
        "history": [],
        "error": None,
        "available": False,
    }
    connection = _connect_readonly(db_path)
    if connection is None:
        result["error"] = "no approval database yet"
        return result
    try:
        tables = _table_names(connection)
        if "hitl_approvals" not in tables:
            result["error"] = "no approvals recorded in this database"
            return result
        result["available"] = True
        rows = connection.execute(
            "SELECT * FROM hitl_approvals ORDER BY created_at DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        approvals = [_row_to_request(row) for row in rows]

        decisions: Dict[str, Dict[str, Any]] = {}
        if "hitl_decisions" in tables:
            for row in connection.execute("SELECT * FROM hitl_decisions").fetchall():
                record = _decision_of(row)
                if record:
                    decisions.setdefault(str(record.get("approval_id")), record)

        for approval in approvals:
            record = decisions.get(str(approval["approval_id"]))
            if record:
                approval["decision"] = {
                    "kind": record.get("kind") or record.get("decision"),
                    "actor": record.get("actor"),
                    "reason": record.get("reason"),
                    "decided_at": record.get("decided_at") or record.get("created_at"),
                }
                approval["decided"] = True
            else:
                approval["decision"] = None
                approval["decided"] = False

        pending = [item for item in approvals if item["status"] == "PENDING"]
        history = [item for item in approvals if item["status"] != "PENDING"]
        if status:
            pending = [item for item in pending if item["status"] == status]
        result["pending"] = pending
        result["history"] = history
        return result
    except sqlite3.Error as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    finally:
        connection.close()


def audit_trail(db_path: str, approval_id: str, *, limit: int = 100) -> List[Dict[str, Any]]:
    """The append-only audit records for one approval, oldest first.

    The subsystem's schema stores the timestamp in ``ts`` and the human detail
    in ``message``/``data_json``; both are returned as-is so the UI can show
    exactly what was recorded.
    """

    connection = _connect_readonly(db_path)
    if connection is None:
        return []
    try:
        if "hitl_audit" not in _table_names(connection):
            return []
        rows = connection.execute(
            "SELECT * FROM hitl_audit WHERE approval_id = ?"
            " ORDER BY ts ASC, id ASC LIMIT ?",
            (approval_id, max(1, int(limit))),
        ).fetchall()
        trail: List[Dict[str, Any]] = []
        for row in rows:
            record = _decision_of(row)
            if record is not None:
                record.pop("id", None)
                trail.append(record)
        return trail
    except sqlite3.Error:  # pragma: no cover - unreadable database
        return []
    finally:
        connection.close()


def default_db_path(state_dir: Optional[str] = None) -> str:
    """Where the subsystem keeps approvals, matching its own default."""

    if state_dir:
        return str(Path(state_dir) / "hitl.db")
    return "hitl.db"


def resolve_db_path(
    state_db_path: Optional[str] = None,
    state_dir: Optional[str] = None,
) -> str:
    """Best-effort approval database next to the state database."""

    if state_dir:
        return default_db_path(state_dir)
    if state_db_path:
        candidate = Path(state_db_path).expanduser().resolve().parent / "hitl.db"
        return str(candidate)
    return "hitl.db"


def decide(
    db_path: str,
    approval_id: str,
    kind: str,
    *,
    actor: str,
    role: str = "approver",
    reason: str = "",
) -> Tuple[bool, str]:
    """Record one decision through the HITL subsystem's own service.

    Returns ``(ok, message)``. Every rule the subsystem enforces (self-approval,
    expiry, allowlist, idempotency) is enforced here too, because this goes
    through :class:`~orchestrator.hitl.service.ApprovalService` over its
    :class:`~orchestrator.hitl.store.ApprovalStore` — not a direct SQL write.
    """

    from .hitl.models import Principal
    from .hitl.service import ApprovalService
    from .hitl.store import ApprovalStore

    normalised = (kind or "").strip().lower()
    if normalised not in DECISION_KINDS:
        return False, f"unknown decision '{kind}'"

    store: Optional[ApprovalStore] = None
    try:
        store = ApprovalStore(db_path)
        service = ApprovalService(store)
        principal = Principal(
            actor=actor or "operator", role=role, authenticated=True, source="dashboard"
        )
        if normalised == "approve":
            service.approve(approval_id, principal, reason=reason)
        elif normalised == "reject":
            service.reject(approval_id, principal, reason=reason)
        elif normalised == "cancel":
            service.cancel(approval_id, principal, reason=reason)
        else:  # request-changes
            service.request_changes(
                approval_id, principal, message=reason or "changes requested"
            )
        return True, f"{normalised} recorded for {approval_id}"
    except Exception as exc:  # noqa: BLE001 - subsystem raises typed errors
        return False, str(exc)
    finally:
        if store is not None:
            with contextlib.suppress(Exception):  # pragma: no cover - defensive
                store.close()


def summarise(pending: Sequence[Dict[str, Any]], history: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Counters shown in the panel header."""

    by_risk: Dict[str, int] = {}
    for approval in pending:
        risk = str(approval.get("risk_level") or "unknown")
        by_risk[risk] = by_risk.get(risk, 0) + 1
    return {
        "pending": len(pending),
        "history": len(history),
        "by_risk": by_risk,
    }


def time_left(expires_at: Any, *, now: Optional[datetime] = None) -> str:
    """Human-readable remaining time for an approval, or why it is gone."""

    if not expires_at:
        return "-"
    try:
        deadline = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except ValueError:
        return str(expires_at)
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    remaining = deadline - (now or datetime.now(timezone.utc))
    seconds = int(remaining.total_seconds())
    if seconds <= 0:
        return "expired"
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m left"
    if minutes:
        return f"{minutes}m {secs}s left"
    return f"{secs}s left"


def escalation_reason(approval: Dict[str, Any]) -> str:
    """Why this approval was required, from the recorded escalation policy."""

    context = approval.get("context") or {}
    escalation = context.get("escalation") if isinstance(context, dict) else None
    if not isinstance(escalation, dict):
        return approval.get("policy_key") or "approval required by policy"
    reason = escalation.get("reason") or escalation.get("explanation") or ""
    rules = ", ".join(escalation.get("matched_rules") or [])
    policy = escalation.get("policy_key") or approval.get("policy_key") or ""
    parts = [part for part in (policy, reason, rules) if part]
    return " · ".join(str(part) for part in parts) or "approval required by policy"


__all__ = [
    "DECISION_KINDS",
    "audit_trail",
    "decide",
    "default_db_path",
    "escalation_reason",
    "resolve_db_path",
    "snapshot",
    "summarise",
    "time_left",
]