"""SQLite persistence and the run state machine.

SQLite is sufficient for a single-host orchestrator: it requires no server,
supports WAL for concurrent readers, and keeps the complete task history
inspectable. All writes are serialised through a lock in this process.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .contracts import Plan, PlannedTask
from .errors import ErrorCategory, OrchestratorError

SCHEMA_VERSION = "1"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RunState:
    CREATED = "CREATED"
    ANALYZING = "ANALYZING"
    PLANNING = "PLANNING"
    READY = "READY"
    RUNNING = "RUNNING"
    BLOCKED = "BLOCKED"
    REVIEW = "REVIEW"
    REWORK = "REWORK"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    ALL = (
        CREATED,
        ANALYZING,
        PLANNING,
        READY,
        RUNNING,
        BLOCKED,
        REVIEW,
        REWORK,
        COMPLETED,
        FAILED,
        CANCELLED,
    )

    TERMINAL = (COMPLETED, FAILED, CANCELLED)
    ACTIVE = (CREATED, ANALYZING, PLANNING, READY, RUNNING, REVIEW, REWORK, BLOCKED)


TRANSITIONS: Dict[str, Tuple[str, ...]] = {
    RunState.CREATED: (
        RunState.ANALYZING,
        RunState.BLOCKED,
        RunState.CANCELLED,
        RunState.FAILED,
    ),
    RunState.ANALYZING: (
        RunState.PLANNING,
        RunState.FAILED,
        RunState.BLOCKED,
        RunState.CANCELLED,
    ),
    RunState.PLANNING: (
        RunState.READY,
        RunState.ANALYZING,
        RunState.FAILED,
        RunState.BLOCKED,
        RunState.CANCELLED,
    ),
    RunState.READY: (
        RunState.RUNNING,
        RunState.FAILED,
        RunState.BLOCKED,
        RunState.CANCELLED,
    ),
    RunState.RUNNING: (
        RunState.REVIEW,
        RunState.FAILED,
        RunState.BLOCKED,
        RunState.CANCELLED,
    ),
    RunState.REVIEW: (
        RunState.REWORK,
        RunState.RUNNING,
        RunState.COMPLETED,
        RunState.FAILED,
        RunState.BLOCKED,
        RunState.CANCELLED,
    ),
    RunState.REWORK: (
        RunState.RUNNING,
        RunState.FAILED,
        RunState.BLOCKED,
        RunState.CANCELLED,
    ),
    RunState.BLOCKED: (RunState.CANCELLED,),
    RunState.COMPLETED: (),
    RunState.FAILED: (),
    RunState.CANCELLED: (),
}

SUBTASK_STATES = (
    "PENDING",
    "READY",
    "RUNNING",
    "REVIEW",
    "REWORK",
    "COMPLETED",
    "FAILED",
    "BLOCKED",
)

SUBTASK_TRANSITIONS: Dict[str, Tuple[str, ...]] = {
    "PENDING": ("READY", "RUNNING", "FAILED", "BLOCKED"),
    "READY": ("RUNNING", "FAILED", "BLOCKED"),
    "RUNNING": ("REVIEW", "FAILED", "BLOCKED", "REWORK"),
    "REVIEW": ("COMPLETED", "REWORK", "FAILED", "BLOCKED"),
    "REWORK": ("RUNNING", "FAILED", "BLOCKED"),
    "COMPLETED": (),
    "FAILED": (),
    "BLOCKED": (),
}


def can_transition(current: str, target: str) -> bool:
    if current == target:
        return True
    return target in TRANSITIONS.get(current, ())


def can_transition_subtask(current: str, target: str) -> bool:
    if current == target:
        return True
    return target in SUBTASK_TRANSITIONS.get(current, ())


def _json(value: Any) -> Optional[str]:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _loads(value: Optional[str]) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    task TEXT NOT NULL,
    workspace TEXT NOT NULL,
    manifest_path TEXT NOT NULL,
    model_backend TEXT NOT NULL,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    analysis_json TEXT,
    plan_json TEXT,
    context_json TEXT,
    final_report TEXT,
    error_json TEXT,
    round INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS subtasks (
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    description TEXT NOT NULL,
    role TEXT NOT NULL,
    dependencies_json TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    acceptance_json TEXT NOT NULL,
    expected_json TEXT NOT NULL,
    verification TEXT NOT NULL,
    test_command TEXT,
    run_tests INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    rework INTEGER NOT NULL DEFAULT 0,
    files_modified_json TEXT,
    handoff_json TEXT,
    qa_json TEXT,
    audit_json TEXT,
    decision TEXT,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, task_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    event TEXT NOT NULL,
    role TEXT,
    task_id TEXT,
    message TEXT NOT NULL,
    data_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
CREATE INDEX IF NOT EXISTS idx_subtasks_run ON subtasks(run_id);
CREATE INDEX IF NOT EXISTS idx_transitions_run ON transitions(run_id, id);
CREATE INDEX IF NOT EXISTS idx_runs_state ON runs(state, updated_at);
"""

_RUN_UPDATE_FIELDS = {
    "state",
    "cancel_requested",
    "analysis_json",
    "plan_json",
    "context_json",
    "final_report",
    "error_json",
    "round",
    "updated_at",
}


class Store:
    """Persistence facade for runs, subtasks, transitions and events."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        try:
            self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=30000")
            with self._conn:
                self._conn.executescript(_SCHEMA)
                self._conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                    (SCHEMA_VERSION,),
                )
        except sqlite3.Error as exc:
            raise OrchestratorError(
                ErrorCategory.PERSISTENCE_FAILURE,
                f"unable to initialise the state database: {exc}",
            ) from exc

    # ------------------------------------------------------------------ config
    def schema_version(self) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
        return row["value"] if row else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------- runs
    def create_run(
        self,
        task: str,
        workspace: str,
        manifest_path: str,
        model_backend: str,
    ) -> Dict[str, Any]:
        run_id = "TASK-" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-"
        run_id += uuid.uuid4().hex[:6].upper()
        now = utc_now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO runs(run_id, task, workspace, manifest_path, model_backend,"
                " state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    task,
                    workspace,
                    manifest_path,
                    model_backend,
                    RunState.CREATED,
                    now,
                    now,
                ),
            )
            self._conn.execute(
                "INSERT INTO transitions(run_id, from_state, to_state, reason, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (run_id, "", RunState.CREATED, "task created", now),
            )
        return self.get_run(run_id)  # type: ignore[return-value]

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return self._row_to_run(row) if row else None

    def resolve_run(self, identifier: str) -> Optional[Dict[str, Any]]:
        """Resolve an exact run id or a unique suffix (case-insensitive)."""

        exact = self.get_run(identifier)
        if exact is not None:
            return exact
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM runs WHERE UPPER(run_id) LIKE ? ORDER BY created_at DESC",
                (f"%{identifier.upper()}",),
            ).fetchall()
        if len(rows) == 1:
            return self._row_to_run(rows[0])
        return None

    def list_runs(self, limit: int = 20, workspace: Optional[str] = None) -> List[Dict[str, Any]]:
        query = "SELECT * FROM runs"
        params: List[Any] = []
        if workspace:
            query += " WHERE workspace = ?"
            params.append(workspace)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_run(row) for row in rows]

    def active_runs(self, workspace: Optional[str] = None) -> List[Dict[str, Any]]:
        placeholders = ", ".join("?" for _ in RunState.ACTIVE)
        query = f"SELECT * FROM runs WHERE state IN ({placeholders})"
        params: List[Any] = list(RunState.ACTIVE)
        if workspace:
            query += " AND workspace = ?"
            params.append(workspace)
        query += " ORDER BY created_at DESC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_run(row) for row in rows]

    def update_run(self, run_id: str, **fields: Any) -> None:
        unknown = set(fields) - _RUN_UPDATE_FIELDS
        if unknown:
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"unsupported run fields: {', '.join(sorted(unknown))}",
            )
        fields.setdefault("updated_at", utc_now())
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values()) + [run_id]
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE runs SET {assignments} WHERE run_id = ?", values)

    def set_state(self, run_id: str, target: str, reason: str = "") -> str:
        if target not in RunState.ALL:
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR, f"unknown run state '{target}'"
            )
        current = self.get_run(run_id)
        if current is None:
            raise OrchestratorError(
                ErrorCategory.PERSISTENCE_FAILURE, f"unknown run '{run_id}'"
            )
        current_state = current["state"]
        if not can_transition(current_state, target):
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"invalid state transition {current_state} -> {target} for run {run_id}",
            )
        if current_state == target:
            return target
        now = utc_now()
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE runs SET state = ?, updated_at = ? WHERE run_id = ?",
                (target, now, run_id),
            )
            self._conn.execute(
                "INSERT INTO transitions(run_id, from_state, to_state, reason, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (run_id, current_state, target, reason, now),
            )
        return target

    def transitions(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM transitions WHERE run_id = ? ORDER BY id ASC", (run_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def request_cancel(self, run_id: str) -> None:
        self.update_run(run_id, cancel_requested=1)
        self.record_event(run_id, "WARN", "cancel_requested", "cancellation requested")

    def is_cancel_requested(self, run_id: str) -> bool:
        run = self.get_run(run_id)
        return bool(run and run["cancel_requested"])

    # --------------------------------------------------------------- subtasks
    def save_plan(self, run_id: str, plan: Plan) -> None:
        self.update_run(run_id, plan_json=_json(plan.as_dict()))
        now = utc_now()
        with self._lock, self._conn:
            for task in plan.tasks:
                self._conn.execute(
                    "INSERT INTO subtasks(run_id, task_id, description, role,"
                    " dependencies_json, scope_json, acceptance_json, expected_json,"
                    " verification, test_command, run_tests, state, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(run_id, task_id) DO NOTHING",
                    (
                        run_id,
                        task.task_id,
                        task.description,
                        task.role,
                        _json(list(task.dependencies)),
                        _json(list(task.scope)),
                        _json(list(task.acceptance_criteria)),
                        _json(list(task.expected_output)),
                        task.verification,
                        task.test_command,
                        1 if task.run_tests else 0,
                        "PENDING",
                        now,
                    ),
                )

    def subtasks(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM subtasks WHERE run_id = ? ORDER BY task_id ASC", (run_id,)
            ).fetchall()
        return [self._row_to_subtask(row) for row in rows]

    def get_subtask(self, run_id: str, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM subtasks WHERE run_id = ? AND task_id = ?", (run_id, task_id)
            ).fetchone()
        return self._row_to_subtask(row) if row else None

    def set_subtask_state(self, run_id: str, task_id: str, target: str, reason: str = "") -> None:
        if target not in SUBTASK_STATES:
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR, f"unknown subtask state '{target}'"
            )
        current = self.get_subtask(run_id, task_id)
        if current is None:
            raise OrchestratorError(
                ErrorCategory.PERSISTENCE_FAILURE,
                f"unknown subtask {task_id} in run {run_id}",
            )
        if not can_transition_subtask(current["state"], target):
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"invalid subtask transition {current['state']} -> {target}"
                f" for {task_id}",
            )
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE subtasks SET state = ?, updated_at = ? WHERE run_id = ? AND task_id = ?",
                (target, utc_now(), run_id, task_id),
            )

    def increment_subtask_attempt(self, run_id: str, task_id: str, *, rework: bool) -> int:
        column = "rework" if rework else "attempts"
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE subtasks SET {column} = {column} + 1, updated_at = ?"
                " WHERE run_id = ? AND task_id = ?",
                (utc_now(), run_id, task_id),
            )
        row = self.get_subtask(run_id, task_id)
        return int(row[column]) if row else 0

    def save_subtask_results(
        self,
        run_id: str,
        task_id: str,
        *,
        files_modified: Optional[Sequence[str]] = None,
        handoff: Optional[Dict[str, Any]] = None,
        qa: Optional[Dict[str, Any]] = None,
        audit: Optional[Dict[str, Any]] = None,
        decision: Optional[str] = None,
        last_error: Optional[str] = None,
    ) -> None:
        updates: Dict[str, Any] = {"updated_at": utc_now()}
        if files_modified is not None:
            updates["files_modified_json"] = _json(list(files_modified))
        if handoff is not None:
            updates["handoff_json"] = _json(handoff)
        if qa is not None:
            updates["qa_json"] = _json(qa)
        if audit is not None:
            updates["audit_json"] = _json(audit)
        if decision is not None:
            updates["decision"] = decision
        if last_error is not None:
            updates["last_error"] = last_error
        assignments = ", ".join(f"{name} = ?" for name in updates)
        values = list(updates.values()) + [run_id, task_id]
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE subtasks SET {assignments} WHERE run_id = ? AND task_id = ?",
                values,
            )

    # ------------------------------------------------------------------ events
    def record_event(
        self,
        run_id: str,
        level: str,
        event: str,
        message: str,
        *,
        role: Optional[str] = None,
        task_id: Optional[str] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO events(run_id, ts, level, event, role, task_id, message, data_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    utc_now(),
                    level,
                    event,
                    role,
                    task_id,
                    message[:4000],
                    _json(data) if data else None,
                ),
            )

    def events(self, run_id: str, limit: int = 500) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY id ASC LIMIT ?",
                (run_id, max(1, int(limit))),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "ts": row["ts"],
                "level": row["level"],
                "event": row["event"],
                "role": row["role"],
                "task_id": row["task_id"],
                "message": row["message"],
                "data": _loads(row["data_json"]),
            }
            for row in rows
        ]

    # ---------------------------------------------------------------- mapping
    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "run_id": row["run_id"],
            "task": row["task"],
            "workspace": row["workspace"],
            "manifest_path": row["manifest_path"],
            "model_backend": row["model_backend"],
            "state": row["state"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "cancel_requested": bool(row["cancel_requested"]),
            "analysis": _loads(row["analysis_json"]),
            "plan": _loads(row["plan_json"]),
            "context": _loads(row["context_json"]),
            "final_report": _loads(row["final_report"]),
            "error": _loads(row["error_json"]),
            "round": row["round"],
        }

    @staticmethod
    def _row_to_subtask(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "run_id": row["run_id"],
            "task_id": row["task_id"],
            "description": row["description"],
            "role": row["role"],
            "dependencies": _loads(row["dependencies_json"]) or [],
            "scope": _loads(row["scope_json"]) or [],
            "acceptance_criteria": _loads(row["acceptance_json"]) or [],
            "expected_output": _loads(row["expected_json"]) or [],
            "verification": row["verification"],
            "test_command": row["test_command"],
            "run_tests": bool(row["run_tests"]),
            "state": row["state"],
            "attempts": int(row["attempts"]),
            "rework": int(row["rework"]),
            "files_modified": _loads(row["files_modified_json"]) or [],
            "handoff": _loads(row["handoff_json"]),
            "qa": _loads(row["qa_json"]),
            "audit": _loads(row["audit_json"]),
            "decision": row["decision"],
            "last_error": row["last_error"],
            "updated_at": row["updated_at"],
        }
