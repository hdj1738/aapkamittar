"""Durable SQLite persistence for approval requests.

The HITL schema is namespaced with ``hitl_`` and lives in its own database file
by default (``<state_dir>/approvals.db``).  It can also be pointed at the main
state database because every table is prefixed; no existing Phase 1 table is
read, altered or migrated by this module.

Guarantees
----------
* A decision is inserted exactly once per approval (unique index).
* State changes use ``UPDATE ... WHERE status = 'PENDING'`` so two concurrent
  decisions cannot both win.
* Every transition writes an append-only audit row in the same transaction.
* Expiry is deterministic and durable; restarting the process loses nothing.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .models import (
    ApprovalDecision,
    ApprovalRequest,
    ApprovalStatus,
    Conflict,
    DecisionKind,
    Expired,
    HITLError,
    NotFound,
    PersistenceError,
    RiskLevel,
    ValidationError,
    compute_dedupe_key,
    new_decision_id,
    parse_iso,
    to_iso,
    utc_now,
)

SCHEMA_VERSION = "1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS hitl_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hitl_approvals (
    approval_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT,
    requesting_agent TEXT NOT NULL,
    approval_type TEXT NOT NULL,
    description TEXT NOT NULL,
    requested_action_json TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    policy_key TEXT,
    context_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    dedupe_key TEXT
);

CREATE INDEX IF NOT EXISTS idx_hitl_approvals_status_created
    ON hitl_approvals(status, created_at);
CREATE INDEX IF NOT EXISTS idx_hitl_approvals_run
    ON hitl_approvals(run_id, created_at);
CREATE INDEX IF NOT EXISTS idx_hitl_approvals_expiry
    ON hitl_approvals(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_hitl_approvals_dedupe
    ON hitl_approvals(dedupe_key, status);

CREATE TABLE IF NOT EXISTS hitl_decisions (
    decision_id TEXT PRIMARY KEY,
    approval_id TEXT NOT NULL UNIQUE,
    decision TEXT NOT NULL,
    actor TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (approval_id) REFERENCES hitl_approvals(approval_id)
);

CREATE INDEX IF NOT EXISTS idx_hitl_decisions_decision
    ON hitl_decisions(decision, decided_at);

CREATE TABLE IF NOT EXISTS hitl_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    approval_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    event TEXT NOT NULL,
    actor TEXT,
    message TEXT NOT NULL,
    data_json TEXT,
    FOREIGN KEY (approval_id) REFERENCES hitl_approvals(approval_id)
);

CREATE INDEX IF NOT EXISTS idx_hitl_audit_approval
    ON hitl_audit(approval_id, id);

CREATE TABLE IF NOT EXISTS hitl_pauses (
    pause_id TEXT PRIMARY KEY,
    approval_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    task_id TEXT,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (approval_id) REFERENCES hitl_approvals(approval_id)
);

CREATE INDEX IF NOT EXISTS idx_hitl_pauses_approval
    ON hitl_pauses(approval_id, created_at);
CREATE INDEX IF NOT EXISTS idx_hitl_pauses_state
    ON hitl_pauses(state, updated_at);
"""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _loads(value: Optional[str], default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def default_db_path() -> str:
    """Resolve the standalone HITL database path.

    ``HITL_DB_PATH`` wins.  Otherwise a state directory is used, matching the
    existing runtime convention.  No existing database is modified unless the
    caller explicitly points ``HITL_DB_PATH`` at it.
    """

    explicit = os.environ.get("HITL_DB_PATH")
    if explicit:
        expanded = os.path.abspath(os.path.expanduser(explicit))
        if expanded.endswith(".db") or expanded.endswith(".sqlite"):
            return expanded
        return os.path.join(expanded, "approvals.db")

    state_dir = os.environ.get("ORCHESTRATOR_STATE_DIR")
    if state_dir:
        return os.path.join(
            os.path.abspath(os.path.expanduser(state_dir)), "approvals.db"
        )
    return os.path.join(os.getcwd(), ".orchestrator", "approvals.db")


class ApprovalStore:
    """SQLite persistence facade for the HITL subsystem."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = os.path.abspath(os.path.expanduser(db_path or default_db_path()))
        self._lock = threading.RLock()
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        try:
            self._conn = sqlite3.connect(
                self.db_path,
                check_same_thread=False,
                timeout=30,
                isolation_level=None,
            )
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._migrate()
        except sqlite3.Error as exc:
            raise PersistenceError(
                f"unable to initialise the HITL database: {exc}"
            ) from exc

    # ------------------------------------------------------------------ setup
    def _migrate(self) -> None:
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.execute(
                "INSERT OR REPLACE INTO hitl_meta(key, value)"
                " VALUES('schema_version', ?)",
                (SCHEMA_VERSION,),
            )

    def schema_version(self) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM hitl_meta WHERE key = 'schema_version'"
            ).fetchone()
        return row["value"] if row else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _transaction(self):
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    # --------------------------------------------------------------- creation
    def create(self, request: ApprovalRequest) -> ApprovalRequest:
        now = to_iso(utc_now())
        dedupe_key = request.dedupe_key or compute_dedupe_key(
            run_id=request.run_id,
            task_id=request.task_id,
            requesting_agent=request.requesting_agent,
            approval_type=request.approval_type,
            requested_action=request.requested_action,
        )
        try:
            action_json = _json(request.requested_action)
            context_json = _json(request.context)
            metadata_json = _json(request.metadata)
        except (TypeError, ValueError) as exc:
            raise ValidationError("approval payload must be JSON serialisable") from exc

        try:
            with self._transaction() as conn:
                conn.execute(
                    "INSERT INTO hitl_approvals("
                    " approval_id, run_id, task_id, requesting_agent, approval_type,"
                    " description, requested_action_json, risk_level, status,"
                    " created_at, expires_at, updated_at, policy_key, context_json,"
                    " metadata_json, dedupe_key"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        request.approval_id,
                        request.run_id,
                        request.task_id,
                        request.requesting_agent,
                        request.approval_type,
                        request.description,
                        action_json,
                        request.risk_level.value,
                        request.status.value,
                        request.created_at,
                        request.expires_at,
                        now,
                        request.policy_key,
                        context_json,
                        metadata_json,
                        dedupe_key,
                    ),
                )
                self._audit_locked(
                    conn,
                    request.approval_id,
                    "APPROVAL_REQUESTED",
                    request.requesting_agent,
                    f"approval requested for {request.approval_type}",
                    {
                        "run_id": request.run_id,
                        "task_id": request.task_id,
                        "risk_level": request.risk_level.value,
                        "policy_key": request.policy_key,
                    },
                    now,
                )
        except sqlite3.IntegrityError as exc:
            raise Conflict(f"approval '{request.approval_id}' already exists") from exc
        except sqlite3.Error as exc:
            raise PersistenceError(f"unable to persist approval request: {exc}") from exc

        stored = self.get(request.approval_id)
        if stored is None:  # pragma: no cover - defensive
            raise PersistenceError("approval request disappeared after insertion")
        return stored

    # ------------------------------------------------------------------ reads
    def get(self, approval_id: str) -> Optional[ApprovalRequest]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM hitl_approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
            if row is None:
                return None
            decision = self._conn.execute(
                "SELECT * FROM hitl_decisions WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        return self._row_to_request(row, decision)

    def require(self, approval_id: str) -> ApprovalRequest:
        request = self.get(approval_id)
        if request is None:
            raise NotFound(f"unknown approval '{approval_id}'")
        return request

    def list(
        self,
        *,
        status: Optional[Any] = None,
        statuses: Optional[Sequence[Any]] = None,
        run_id: Optional[str] = None,
        agent: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        order: str = "desc",
    ) -> Tuple[List[ApprovalRequest], int]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        order_sql = "ASC" if str(order).lower() == "asc" else "DESC"

        clauses: List[str] = []
        params: List[Any] = []
        selected: List[str] = []
        if status is not None:
            selected.append(ApprovalStatus.parse(status).value)
        if statuses:
            selected.extend(ApprovalStatus.parse(item).value for item in statuses)
        if selected:
            placeholders = ", ".join("?" for _ in selected)
            clauses.append(f"status IN ({placeholders})")
            params.extend(selected)
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        if agent:
            clauses.append("requesting_agent = ?")
            params.append(agent)

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            total_row = self._conn.execute(
                f"SELECT COUNT(*) AS total FROM hitl_approvals{where}", params
            ).fetchone()
            rows = self._conn.execute(
                f"SELECT * FROM hitl_approvals{where}"
                f" ORDER BY created_at {order_sql}, approval_id {order_sql}"
                " LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
            decisions = self._decisions_for_rows(rows)
        items = [
            self._row_to_request(row, decisions.get(row["approval_id"]))
            for row in rows
        ]
        return items, int(total_row["total"] if total_row else 0)

    def pending(self, *, limit: int = 50, offset: int = 0, order: str = "asc") -> Tuple[List[ApprovalRequest], int]:
        return self.list(
            status=ApprovalStatus.PENDING, limit=limit, offset=offset, order=order
        )

    def history(self, *, limit: int = 50, offset: int = 0) -> Tuple[List[ApprovalRequest], int]:
        return self.list(
            statuses=(
                ApprovalStatus.APPROVED,
                ApprovalStatus.REJECTED,
                ApprovalStatus.CANCELLED,
                ApprovalStatus.EXPIRED,
            ),
            limit=limit,
            offset=offset,
            order="desc",
        )

    def for_run(self, run_id: str, *, limit: int = 100, offset: int = 0) -> Tuple[List[ApprovalRequest], int]:
        return self.list(run_id=run_id, limit=limit, offset=offset)

    def find_pending_by_dedupe(
        self, dedupe_key: str, *, now: Optional[datetime] = None
    ) -> Optional[ApprovalRequest]:
        current = now or utc_now()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM hitl_approvals WHERE dedupe_key = ? AND status = ?"
                " ORDER BY created_at ASC",
                (dedupe_key, ApprovalStatus.PENDING.value),
            ).fetchall()
            decisions = self._decisions_for_rows(rows)
        for row in rows:
            request = self._row_to_request(row, decisions.get(row["approval_id"]))
            if request is not None and parse_iso(request.expires_at) > current:
                return request
        return None

    def audit_trail(self, approval_id: str, *, limit: int = 500) -> List[Dict[str, Any]]:
        self.require(approval_id)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM hitl_audit WHERE approval_id = ? ORDER BY id ASC LIMIT ?",
                (approval_id, max(1, min(int(limit), 2000))),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "approval_id": row["approval_id"],
                "ts": row["ts"],
                "event": row["event"],
                "actor": row["actor"],
                "message": row["message"],
                "data": _loads(row["data_json"], None),
            }
            for row in rows
        ]

    def add_audit(
        self,
        approval_id: str,
        event: str,
        actor: Optional[str],
        message: str,
        data: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.require(approval_id)
        now = to_iso(utc_now())
        try:
            with self._transaction() as conn:
                self._audit_locked(conn, approval_id, event, actor, message, data, now)
        except sqlite3.Error as exc:
            raise PersistenceError(f"unable to write approval audit record: {exc}") from exc

    # --------------------------------------------------------------- decisions
    def record_decision(
        self,
        approval_id: str,
        decision: Any,
        *,
        actor: str,
        actor_role: str = "approver",
        reason: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> Tuple[ApprovalRequest, bool]:
        """Apply one decision, or return the existing identical decision.

        Returns ``(approval, idempotent)``.  A repeated identical decision is
        safe and returns ``idempotent=True``; a different decision raises
        :class:`Conflict`.  Expired pending requests cannot be approved.
        """

        kind = DecisionKind.parse(decision)
        current_time = now or utc_now()
        now_iso = to_iso(current_time)
        reason = (reason or "")[:2000]
        try:
            metadata_json = _json(metadata or {})
        except (TypeError, ValueError) as exc:
            raise ValidationError("decision metadata must be JSON serialisable") from exc

        try:
            expired_error: Optional[Expired] = None
            with self._transaction() as conn:
                row = conn.execute(
                    "SELECT * FROM hitl_approvals WHERE approval_id = ?",
                    (approval_id,),
                ).fetchone()
                if row is None:
                    raise NotFound(f"unknown approval '{approval_id}'")

                status = ApprovalStatus.parse(row["status"])
                expires_at = parse_iso(row["expires_at"])

                if status == ApprovalStatus.PENDING:
                    if current_time >= expires_at and kind != DecisionKind.EXPIRED:
                        # The expiry is durable; the rejection is raised only
                        # after the transaction has been committed.
                        self._apply_decision_locked(
                            conn,
                            row,
                            DecisionKind.EXPIRED,
                            actor="system:expiry",
                            actor_role="system",
                            reason="request expired before a decision was recorded",
                            metadata={"expired_at": now_iso},
                            decided_at=current_time,
                        )
                        expired_error = Expired(
                            f"approval '{approval_id}' expired at {row['expires_at']}"
                        )
                    else:
                        if kind == DecisionKind.EXPIRED and current_time < expires_at:
                            raise Conflict(
                                "an approval can only be expired after its expires_at time"
                            )
                        self._apply_decision_locked(
                            conn,
                            row,
                            kind,
                            actor=actor,
                            actor_role=actor_role,
                            reason=reason,
                            metadata=metadata or {},
                            decided_at=current_time,
                        )
                else:
                    existing = conn.execute(
                        "SELECT * FROM hitl_decisions WHERE approval_id = ?",
                        (approval_id,),
                    ).fetchone()
                    if existing is not None and existing["decision"] == kind.value:
                        return self._row_to_request(row, existing), True
                    current = existing["decision"] if existing else status.value
                    raise Conflict(
                        f"approval '{approval_id}' is already {current};"
                        f" it cannot become {kind.value}"
                    )

                updated = conn.execute(
                    "SELECT * FROM hitl_approvals WHERE approval_id = ?",
                    (approval_id,),
                ).fetchone()
                decision_row = conn.execute(
                    "SELECT * FROM hitl_decisions WHERE approval_id = ?",
                    (approval_id,),
                ).fetchone()
        except HITLError:
            raise
        except sqlite3.IntegrityError as exc:
            # A concurrent writer won the unique decision index.  Return the
            # durable winner instead of overwriting it.
            existing = self.get(approval_id)
            if existing and existing.decision and existing.decision.decision == kind:
                return existing, True
            raise Conflict(
                f"approval '{approval_id}' was decided concurrently"
            ) from exc
        except sqlite3.Error as exc:
            raise PersistenceError(f"unable to record approval decision: {exc}") from exc

        if expired_error is not None:
            raise expired_error

        return self._row_to_request(updated, decision_row), False

    def _apply_decision_locked(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        kind: DecisionKind,
        *,
        actor: str,
        actor_role: str,
        reason: str,
        metadata: Dict[str, Any],
        decided_at: datetime,
    ) -> None:
        now_iso = to_iso(decided_at)
        updated = conn.execute(
            "UPDATE hitl_approvals SET status = ?, updated_at = ?"
            " WHERE approval_id = ? AND status = ?",
            (
                kind.value,
                now_iso,
                row["approval_id"],
                ApprovalStatus.PENDING.value,
            ),
        )
        if updated.rowcount != 1:
            raise Conflict(
                f"approval '{row['approval_id']}' is no longer pending"
            )
        self._insert_decision_locked(
            conn,
            approval_id=row["approval_id"],
            kind=kind,
            actor=actor,
            actor_role=actor_role,
            reason=reason,
            metadata=metadata,
            decided_at=now_iso,
        )
        self._audit_locked(
            conn,
            row["approval_id"],
            f"APPROVAL_{kind.value}",
            actor,
            f"approval {kind.value.lower()} by {actor}",
            {"reason": reason, "actor_role": actor_role, **metadata},
            now_iso,
        )

    def _insert_decision_locked(
        self,
        conn: sqlite3.Connection,
        *,
        approval_id: str,
        kind: DecisionKind,
        actor: str,
        actor_role: str,
        reason: str,
        metadata: Dict[str, Any],
        decided_at: str,
    ) -> None:
        conn.execute(
            "INSERT INTO hitl_decisions("
            " decision_id, approval_id, decision, actor, actor_role, reason,"
            " decided_at, metadata_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                new_decision_id(),
                approval_id,
                kind.value,
                actor,
                actor_role,
                reason,
                decided_at,
                _json(metadata),
            ),
        )

    def expire_due(self, *, now: Optional[datetime] = None) -> List[str]:
        """Transition every due pending request to EXPIRED and return their ids."""

        current = now or utc_now()
        now_iso = to_iso(current)
        expired: List[str] = []
        try:
            with self._transaction() as conn:
                rows = conn.execute(
                    "SELECT * FROM hitl_approvals WHERE status = ? ORDER BY expires_at ASC",
                    (ApprovalStatus.PENDING.value,),
                ).fetchall()
                for row in rows:
                    if parse_iso(row["expires_at"]) > current:
                        continue
                    self._apply_decision_locked(
                        conn,
                        row,
                        DecisionKind.EXPIRED,
                        actor="system:expiry",
                        actor_role="system",
                        reason="request expired without a human decision",
                        metadata={"expired_at": now_iso},
                        decided_at=current,
                    )
                    expired.append(row["approval_id"])
        except sqlite3.Error as exc:
            raise PersistenceError(f"unable to expire approvals: {exc}") from exc
        return expired

    # ------------------------------------------------------------------ pauses
    def create_pause(
        self,
        *,
        pause_id: str,
        approval_id: str,
        run_id: str,
        task_id: Optional[str],
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = to_iso(utc_now())
        try:
            with self._transaction() as conn:
                conn.execute(
                    "INSERT INTO hitl_pauses("
                    " pause_id, approval_id, run_id, task_id, state, created_at,"
                    " updated_at, metadata_json"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        pause_id,
                        approval_id,
                        run_id,
                        task_id,
                        "PAUSED",
                        now,
                        now,
                        _json(metadata or {}),
                    ),
                )
        except sqlite3.Error as exc:
            raise PersistenceError(f"unable to record execution pause: {exc}") from exc
        return self.get_pause(pause_id)

    def update_pause(self, pause_id: str, state: str, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now = to_iso(utc_now())
        try:
            with self._transaction() as conn:
                row = conn.execute(
                    "SELECT * FROM hitl_pauses WHERE pause_id = ?", (pause_id,)
                ).fetchone()
                if row is None:
                    raise NotFound(f"unknown pause '{pause_id}'")
                conn.execute(
                    "UPDATE hitl_pauses SET state = ?, updated_at = ?, metadata_json = ?"
                    " WHERE pause_id = ?",
                    (state, now, _json(metadata or _loads(row["metadata_json"], {})), pause_id),
                )
        except sqlite3.Error as exc:
            raise PersistenceError(f"unable to update execution pause: {exc}") from exc
        return self.get_pause(pause_id)

    def get_pause(self, pause_id: str) -> Dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM hitl_pauses WHERE pause_id = ?", (pause_id,)
            ).fetchone()
        if row is None:
            raise NotFound(f"unknown pause '{pause_id}'")
        return {
            "pause_id": row["pause_id"],
            "approval_id": row["approval_id"],
            "run_id": row["run_id"],
            "task_id": row["task_id"],
            "state": row["state"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "metadata": _loads(row["metadata_json"], {}),
        }

    def pauses_for_approval(self, approval_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM hitl_pauses WHERE approval_id = ? ORDER BY created_at ASC",
                (approval_id,),
            ).fetchall()
        return [
            {
                "pause_id": row["pause_id"],
                "approval_id": row["approval_id"],
                "run_id": row["run_id"],
                "task_id": row["task_id"],
                "state": row["state"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "metadata": _loads(row["metadata_json"], {}),
            }
            for row in rows
        ]

    # ---------------------------------------------------------------- mapping
    @staticmethod
    def _audit_locked(
        conn: sqlite3.Connection,
        approval_id: str,
        event: str,
        actor: Optional[str],
        message: str,
        data: Optional[Dict[str, Any]],
        ts: str,
    ) -> None:
        conn.execute(
            "INSERT INTO hitl_audit(approval_id, ts, event, actor, message, data_json)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                approval_id,
                ts,
                event,
                actor,
                (message or "")[:4000],
                _json(data) if data else None,
            ),
        )

    def _decisions_for_rows(
        self, rows: Sequence[sqlite3.Row]
    ) -> Dict[str, sqlite3.Row]:
        ids = [row["approval_id"] for row in rows]
        if not ids:
            return {}
        placeholders = ", ".join("?" for _ in ids)
        decisions = self._conn.execute(
            f"SELECT * FROM hitl_decisions WHERE approval_id IN ({placeholders})",
            ids,
        ).fetchall()
        return {row["approval_id"]: row for row in decisions}

    @staticmethod
    def _row_to_request(
        row: Optional[sqlite3.Row],
        decision_row: Optional[sqlite3.Row] = None,
    ) -> ApprovalRequest:
        if row is None:  # pragma: no cover - defensive
            raise PersistenceError("approval row is missing")
        decision = None
        if decision_row is not None:
            decision = ApprovalDecision(
                decision_id=decision_row["decision_id"],
                approval_id=decision_row["approval_id"],
                decision=DecisionKind.parse(decision_row["decision"]),
                actor=decision_row["actor"],
                actor_role=decision_row["actor_role"],
                reason=decision_row["reason"],
                decided_at=decision_row["decided_at"],
                metadata=_loads(decision_row["metadata_json"], {}),
            )
        return ApprovalRequest(
            approval_id=row["approval_id"],
            run_id=row["run_id"],
            task_id=row["task_id"],
            requesting_agent=row["requesting_agent"],
            approval_type=row["approval_type"],
            description=row["description"],
            requested_action=_loads(row["requested_action_json"], {}),
            risk_level=RiskLevel.parse(row["risk_level"]),
            status=ApprovalStatus.parse(row["status"]),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            policy_key=row["policy_key"],
            context=_loads(row["context_json"], {}),
            metadata=_loads(row["metadata_json"], {}),
            dedupe_key=row["dedupe_key"],
            decision=decision,
        )


__all__ = [
    "ApprovalStore",
    "SCHEMA_VERSION",
    "default_db_path",
]
