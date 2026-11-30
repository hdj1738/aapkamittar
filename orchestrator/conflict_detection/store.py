"""SQLite persistence for the conflict detection subsystem.

Follows the same namespacing pattern as HITL's ``hitl_*`` tables: all tables
are prefixed ``conflict_*`` so the schema can safely live in the same database
as Phase 1 tables without colliding.  A dedicated ``conflicts.db`` file is used
by default, but the store can point at any SQLite database.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .models import (
    Conflict,
    ConflictState,
    GateOutcome,
    IntegrationReadiness,
    OwnershipRecord,
    OwnershipScope,
    utc_now,
)

SCHEMA_VERSION = "1"

DEFAULT_DB_ENV = "CONFLICT_DB_PATH"
DEFAULT_STATE_DIR_ENV = "ORCHESTRATOR_STATE_DIR"


def utc_now_str() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_db_path() -> str:
    """Resolve the default conflicts database path.

    Resolution order:
      1. $CONFLICT_DB_PATH (file, or directory -> conflicts.db)
      2. $ORCHESTRATOR_STATE_DIR/conflicts.db
      3. <cwd>/.orchestrator/conflicts.db
    """
    env_value = os.environ.get(DEFAULT_DB_ENV)
    if env_value:
        p = Path(env_value)
        if p.is_dir():
            return str(p / "conflicts.db")
        return str(p)

    state_dir = os.environ.get(DEFAULT_STATE_DIR_ENV)
    if state_dir:
        return str(Path(state_dir) / "conflicts.db")

    return str(Path.cwd() / ".orchestrator" / "conflicts.db")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS conflict_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conflict_ownership (
    record_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    branch TEXT NOT NULL,
    worktree_path TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    files_json TEXT NOT NULL DEFAULT '[]',
    scope_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    released_at TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_conflict_ownership_agent
    ON conflict_ownership(agent_id, status);
CREATE INDEX IF NOT EXISTS idx_conflict_ownership_branch
    ON conflict_ownership(branch);
CREATE INDEX IF NOT EXISTS idx_conflict_ownership_active
    ON conflict_ownership(status, created_at);

CREATE TABLE IF NOT EXISTS conflict_conflicts (
    conflict_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    agents_json TEXT NOT NULL DEFAULT '[]',
    branches_json TEXT NOT NULL DEFAULT '[]',
    files_json TEXT NOT NULL DEFAULT '[]',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    explanation TEXT NOT NULL DEFAULT '',
    recommended_resolution TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'DETECTED',
    detected_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT,
    resolution_note TEXT,
    waiver_reason TEXT,
    waiver_approved_by TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_conflict_conflicts_status
    ON conflict_conflicts(status, detected_at);
CREATE INDEX IF NOT EXISTS idx_conflict_conflicts_severity
    ON conflict_conflicts(severity, detected_at);
CREATE INDEX IF NOT EXISTS idx_conflict_conflicts_agent
    ON conflict_conflicts(agents_json);

CREATE TABLE IF NOT EXISTS conflict_reports (
    report_id TEXT PRIMARY KEY,
    branch TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    readiness TEXT NOT NULL,
    gates_json TEXT NOT NULL DEFAULT '[]',
    conflicts_json TEXT NOT NULL DEFAULT '[]',
    changed_files_json TEXT NOT NULL DEFAULT '[]',
    ownership_violations_json TEXT NOT NULL DEFAULT '[]',
    protected_file_changes_json TEXT NOT NULL DEFAULT '[]',
    test_summary_json TEXT NOT NULL DEFAULT '{}',
    recommendations_json TEXT NOT NULL DEFAULT '[]',
    generated_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_conflict_reports_branch
    ON conflict_reports(branch, generated_at);
CREATE INDEX IF NOT EXISTS idx_conflict_reports_readiness
    ON conflict_reports(readiness, generated_at);
"""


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


class ConflictStore:
    """Durable persistence for ownership records, conflicts and reports."""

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
                    "INSERT OR REPLACE INTO conflict_meta(key, value) VALUES('schema_version', ?)",
                    (SCHEMA_VERSION,),
                )
        except sqlite3.Error as exc:
            raise RuntimeError(
                f"unable to initialise the conflict database: {exc}"
            ) from exc

    # ---------------------------------------------------------------- schema
    def schema_version(self) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM conflict_meta WHERE key = 'schema_version'"
            ).fetchone()
        return row["value"] if row else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -------------------------------------------------------------- ownership
    def create_ownership(self, record: OwnershipRecord) -> OwnershipRecord:
        now = utc_now_str()
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO conflict_ownership
                   (record_id, agent_id, task_id, branch, worktree_path,
                    base_commit, files_json, scope_json, status,
                    created_at, updated_at, expires_at, released_at, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.record_id,
                    record.agent_id,
                    record.task_id,
                    record.branch,
                    record.worktree_path,
                    record.base_commit,
                    _json(list(record.files)),
                    _json(list(record.scope)),
                    record.status,
                    record.created_at or now,
                    record.updated_at or now,
                    record.expires_at,
                    record.released_at,
                    _json(record.metadata),
                ),
            )
        return record

    def get_ownership(self, record_id: str) -> Optional[OwnershipRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM conflict_ownership WHERE record_id = ?",
                (record_id,),
            ).fetchone()
        return self._row_to_ownership(row) if row else None

    def list_ownership(
        self,
        *,
        agent_id: Optional[str] = None,
        branch: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[OwnershipRecord]:
        query = "SELECT * FROM conflict_ownership"
        params: List[Any] = []
        conditions: List[str] = []
        if agent_id is not None:
            conditions.append("agent_id = ?")
            params.append(agent_id)
        if branch is not None:
            conditions.append("branch = ?")
            params.append(branch)
        if status is not None:
            conditions.append("status = ?")
            params.append(status)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY created_at DESC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_ownership(row) for row in rows]

    def update_ownership(
        self,
        record_id: str,
        *,
        files: Optional[Sequence[str]] = None,
        scope: Optional[Sequence[str]] = None,
        status: Optional[str] = None,
        expires_at: Optional[str] = None,
        released_at: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[OwnershipRecord]:
        updates: Dict[str, Any] = {"updated_at": utc_now_str()}
        if files is not None:
            updates["files_json"] = _json(list(files))
        if scope is not None:
            updates["scope_json"] = _json(list(scope))
        if status is not None:
            updates["status"] = status
        if expires_at is not None:
            updates["expires_at"] = expires_at
        if metadata is not None:
            updates["metadata_json"] = _json(metadata)
        if status == "RELEASED" or released_at is not None:
            updates["released_at"] = released_at or utc_now_str()
        if not updates:
            return self.get_ownership(record_id)

        assignments = ", ".join(f"{name} = ?" for name in updates)
        values = list(updates.values()) + [record_id]
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE conflict_ownership SET {assignments} WHERE record_id = ?",
                values,
            )
        return self.get_ownership(record_id)

    def release_ownership(self, record_id: str) -> Optional[OwnershipRecord]:
        return self.update_ownership(
            record_id, status="RELEASED", released_at=utc_now_str()
        )

    def find_overlapping_ownership(
        self,
        *,
        exclude_agent: Optional[str] = None,
        exclude_record: Optional[str] = None,
    ) -> List[Tuple[OwnershipRecord, OwnershipRecord]]:
        """Find pairs of active ownership records whose file scopes overlap."""
        records = self.list_ownership(status="ACTIVE")
        pairs: List[Tuple[OwnershipRecord, OwnershipRecord]] = []
        for i, a in enumerate(records):
            if exclude_agent and a.agent_id == exclude_agent:
                continue
            if exclude_record and a.record_id == exclude_record:
                continue
            for b in records[i + 1:]:
                if exclude_agent and b.agent_id == exclude_agent:
                    continue
                if exclude_record and b.record_id == exclude_record:
                    continue
                if a.agent_id == b.agent_id:
                    continue
                if _ownership_scopes_overlap(a, b):
                    pairs.append((a, b))
        return pairs

    def find_owner_for_file(
        self,
        file_path: str,
        *,
        exclude_agent: Optional[str] = None,
    ) -> List[OwnershipRecord]:
        """Find active ownership records that cover a given file path."""
        normalized = _normalize_path(file_path)
        results: List[OwnershipRecord] = []
        for record in self.list_ownership(status="ACTIVE"):
            if exclude_agent and record.agent_id == exclude_agent:
                continue
            if _file_covered_by_ownership(normalized, record):
                results.append(record)
        return results

    # ---------------------------------------------------------------- conflicts
    def create_conflict(self, conflict: Conflict) -> Conflict:
        now = utc_now_str()
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO conflict_conflicts
                   (conflict_id, category, severity, agents_json, branches_json,
                    files_json, evidence_json, explanation, recommended_resolution,
                    status, detected_at, resolved_at, resolved_by, resolution_note,
                    waiver_reason, waiver_approved_by, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    conflict.conflict_id,
                    conflict.category,
                    conflict.severity,
                    _json(list(conflict.agents)),
                    _json(list(conflict.branches)),
                    _json(list(conflict.files)),
                    _json(conflict.evidence),
                    conflict.explanation,
                    conflict.recommended_resolution,
                    conflict.status,
                    conflict.detected_at or now,
                    conflict.resolved_at,
                    conflict.resolved_by,
                    conflict.resolution_note,
                    conflict.waiver_reason,
                    conflict.waiver_approved_by,
                    _json(conflict.metadata),
                ),
            )
        return conflict

    def get_conflict(self, conflict_id: str) -> Optional[Conflict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM conflict_conflicts WHERE conflict_id = ?",
                (conflict_id,),
            ).fetchone()
        return self._row_to_conflict(row) if row else None

    def list_conflicts(
        self,
        *,
        status: Optional[str] = None,
        severity: Optional[str] = None,
        agent: Optional[str] = None,
        branch: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Conflict]:
        query = "SELECT * FROM conflict_conflicts"
        params: List[Any] = []
        conditions: List[str] = []
        if status is not None:
            conditions.append("status = ?")
            params.append(status)
        if severity is not None:
            conditions.append("severity = ?")
            params.append(severity)
        if agent is not None:
            conditions.append("agents_json LIKE ?")
            params.append(f"%{agent}%")
        if branch is not None:
            conditions.append("branches_json LIKE ?")
            params.append(f"%{branch}%")
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY detected_at DESC LIMIT ? OFFSET ?"
        params.extend([max(1, int(limit)), max(0, int(offset))])
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_conflict(row) for row in rows]

    def update_conflict_state(
        self,
        conflict_id: str,
        *,
        status: Optional[str] = None,
        resolved_by: Optional[str] = None,
        resolution_note: Optional[str] = None,
        waiver_reason: Optional[str] = None,
        waiver_approved_by: Optional[str] = None,
    ) -> Optional[Conflict]:
        updates: Dict[str, Any] = {}
        if status is not None:
            updates["status"] = status
            if status in (ConflictState.RESOLVED.value, ConflictState.WAIVED.value,
                          ConflictState.BLOCKED.value):
                updates["resolved_at"] = utc_now_str()
            if resolved_by is not None:
                updates["resolved_by"] = resolved_by
            if resolution_note is not None:
                updates["resolution_note"] = resolution_note
        if waiver_reason is not None:
            updates["waiver_reason"] = waiver_reason
        if waiver_approved_by is not None:
            updates["waiver_approved_by"] = waiver_approved_by
        if not updates:
            return self.get_conflict(conflict_id)

        assignments = ", ".join(f"{name} = ?" for name in updates)
        values = list(updates.values()) + [conflict_id]
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE conflict_conflicts SET {assignments} WHERE conflict_id = ?",
                values,
            )
        return self.get_conflict(conflict_id)

    # ---------------------------------------------------------------- reports
    def create_report(self, report: IntegrationReport) -> IntegrationReport:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO conflict_reports
                   (report_id, branch, agent_id, base_commit, readiness,
                    gates_json, conflicts_json, changed_files_json,
                    ownership_violations_json, protected_file_changes_json,
                    test_summary_json, recommendations_json, generated_at, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    report.report_id,
                    report.branch,
                    report.agent_id,
                    report.base_commit,
                    report.readiness,
                    _json([g.as_dict() for g in report.gates]),
                    _json([c.as_dict() for c in report.conflicts]),
                    _json(list(report.changed_files)),
                    _json(list(report.ownership_violations)),
                    _json(list(report.protected_file_changes)),
                    _json(report.test_summary),
                    _json(list(report.recommendations)),
                    report.generated_at,
                    _json(report.metadata),
                ),
            )
        return report

    def get_report(self, report_id: str) -> Optional[IntegrationReport]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM conflict_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
        return self._row_to_report(row) if row else None

    # ---------------------------------------------------------------- mapping
    @staticmethod
    def _row_to_ownership(row: sqlite3.Row) -> OwnershipRecord:
        return OwnershipRecord(
            record_id=row["record_id"],
            agent_id=row["agent_id"],
            task_id=row["task_id"],
            branch=row["branch"],
            worktree_path=row["worktree_path"],
            base_commit=row["base_commit"],
            files=tuple(_loads(row["files_json"]) or []),
            scope=tuple(_loads(row["scope_json"]) or []),
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            expires_at=row["expires_at"],
            released_at=row["released_at"],
            metadata=_loads(row["metadata_json"]) or {},
        )

    @staticmethod
    def _row_to_conflict(row: sqlite3.Row) -> Conflict:
        return Conflict(
            conflict_id=row["conflict_id"],
            category=row["category"],
            severity=row["severity"],
            agents=tuple(_loads(row["agents_json"]) or []),
            branches=tuple(_loads(row["branches_json"]) or []),
            files=tuple(_loads(row["files_json"]) or []),
            evidence=_loads(row["evidence_json"]) or {},
            explanation=row["explanation"],
            recommended_resolution=row["recommended_resolution"],
            status=row["status"],
            detected_at=row["detected_at"],
            resolved_at=row["resolved_at"],
            resolved_by=row["resolved_by"],
            resolution_note=row["resolution_note"],
            waiver_reason=row["waiver_reason"],
            waiver_approved_by=row["waiver_approved_by"],
            metadata=_loads(row["metadata_json"]) or {},
        )

    @staticmethod
    def _row_to_report(row: sqlite3.Row) -> IntegrationReport:
        return IntegrationReport(
            report_id=row["report_id"],
            branch=row["branch"],
            agent_id=row["agent_id"],
            base_commit=row["base_commit"],
            readiness=row["readiness"],
            gates=tuple(
                _gate_from_dict(d)
                for d in (_loads(row["gates_json"]) or [])
            ),
            conflicts=tuple(
                Conflict(
                    conflict_id=c["conflict_id"],
                    category=c["category"],
                    severity=c["severity"],
                    agents=tuple(c.get("agents", [])),
                    branches=tuple(c.get("branches", [])),
                    files=tuple(c.get("files", [])),
                    evidence=c.get("evidence", {}),
                    explanation=c.get("explanation", ""),
                    recommended_resolution=c.get("recommended_resolution", ""),
                    status=c.get("status", "DETECTED"),
                    detected_at=c.get("detected_at", ""),
                    resolved_at=c.get("resolved_at"),
                    resolved_by=c.get("resolved_by"),
                    resolution_note=c.get("resolution_note"),
                    waiver_reason=c.get("waiver_reason"),
                    waiver_approved_by=c.get("waiver_approved_by"),
                    metadata=c.get("metadata", {}),
                )
                for c in (_loads(row["conflicts_json"]) or [])
            ),
            changed_files=tuple(_loads(row["changed_files_json"]) or []),
            ownership_violations=tuple(
                _loads(row["ownership_violations_json"]) or []
            ),
            protected_file_changes=tuple(
                _loads(row["protected_file_changes_json"]) or []
            ),
            test_summary=_loads(row["test_summary_json"]) or {},
            recommendations=tuple(_loads(row["recommendations_json"]) or []),
            generated_at=row["generated_at"],
            metadata=_loads(row["metadata_json"]) or {},
        )


def _gate_from_dict(d: Dict[str, Any]) -> GateResult:
    return GateResult(
        gate_name=d["gate_name"],
        outcome=d["outcome"],
        explanation=d["explanation"],
        details=d.get("details", {}),
        conflicts=tuple(d.get("conflicts", [])),
        requires_human_approval=bool(d.get("requires_human_approval", False)),
    )


# ---------------------------------------------------------------------------
# Path / ownership scope helpers
# ---------------------------------------------------------------------------

def _normalize_path(path: str) -> str:
    """Normalise a file path for comparison."""
    normalized = path.replace("\\", "/").strip("/")
    # Collapse duplicate slashes
    while "//" in normalized:
        normalized = normalized.replace("//", "/")
    return normalized


def _ownership_scopes_overlap(
    a: OwnershipRecord, b: OwnershipRecord
) -> bool:
    """Return True if two ownership records cover any common file path."""
    for fa in a.files:
        for fb in b.files:
            na = _normalize_path(fa)
            nb = _normalize_path(fb)
            if na == nb:
                return True
            # Directory overlap: one is a prefix of the other
            if na.startswith(nb + "/") or nb.startswith(na + "/"):
                return True
    return False


def _file_covered_by_ownership(
    file_path: str, record: OwnershipRecord
) -> bool:
    """Return True if a file path is covered by an ownership record."""
    for entry, scope in zip(record.files, record.scope):
        norm_entry = _normalize_path(entry)
        norm_file = _normalize_path(file_path)
        if scope == OwnershipScope.EXACT.value:
            if norm_entry == norm_file:
                return True
        elif scope == OwnershipScope.DIRECTORY.value:
            if norm_file == norm_entry or norm_file.startswith(norm_entry + "/"):
                return True
        elif scope == OwnershipScope.PATTERN.value:
            import fnmatch
            if fnmatch.fnmatch(norm_file, norm_entry):
                return True
    return False
