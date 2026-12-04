"""Durable SQLite persistence for evidence-based learning.

The schema is namespaced with ``learning_`` and lives in its own database file
(``<state_dir>/learning.db``). No Phase 1 table is read, altered or migrated.

Three kinds of row are kept apart on purpose:

* ``learning_observations`` — raw facts from runs. Evidence, never rules.
* ``learning_lessons`` — reusable rules with provenance, scope and status.
  Only ``validated`` lessons may influence planning.
* ``learning_applications`` — the record that a lesson was retrieved for a
  later task and what happened, which is the only evidence that learning
  changed an outcome.

Status changes are guarded (``WHERE status = ?``) and every change appends to
``learning_lesson_events`` in the same transaction, so the audit trail cannot
drift from the stored state.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .models import (
    Application,
    ApplicationOutcome,
    LearningError,
    Lesson,
    LessonOrigin,
    LessonStatus,
    NotFound,
    Observation,
    PersistenceError,
    can_transition,
    new_application_id,
    new_lesson_id,
    new_observation_id,
    to_iso,
    utc_now,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS learning_observations (
    observation_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT,
    kind TEXT NOT NULL,
    signature TEXT NOT NULL,
    detail TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS learning_observations_signature
    ON learning_observations(signature);

CREATE TABLE IF NOT EXISTS learning_lessons (
    lesson_id TEXT PRIMARY KEY,
    situation TEXT NOT NULL,
    recommended_action TEXT NOT NULL,
    signature TEXT NOT NULL,
    status TEXT NOT NULL,
    origin TEXT NOT NULL,
    evidence_runs_json TEXT NOT NULL,
    scope TEXT NOT NULL,
    not_applicable_when TEXT NOT NULL,
    limitations TEXT NOT NULL,
    confidence REAL NOT NULL,
    sample_size INTEGER NOT NULL,
    created_by TEXT NOT NULL,
    retired_reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS learning_lessons_signature
    ON learning_lessons(signature, status);

CREATE TABLE IF NOT EXISTS learning_applications (
    application_id TEXT PRIMARY KEY,
    lesson_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    task_id TEXT,
    matched_on TEXT NOT NULL,
    outcome TEXT NOT NULL,
    effect_note TEXT NOT NULL,
    created_at TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'planner'
);
CREATE INDEX IF NOT EXISTS learning_applications_run
    ON learning_applications(run_id, created_at);

CREATE TABLE IF NOT EXISTS learning_lesson_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id TEXT NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS learning_embeddings (
    text_hash TEXT PRIMARY KEY,
    vector_json TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS learning_embeddings_hash
    ON learning_embeddings(text_hash);
"""


def default_db_path(state_dir: Optional[str] = None) -> Path:
    base = Path(state_dir) if state_dir else Path.cwd() / ".orchestrator"
    return base / "learning.db"


class LearningStore:
    """Every durable operation the learning subsystem needs."""

    def __init__(self, db_path: str) -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._conn = self._connect()
        self._migrate_applications()
        self._migrate_embeddings()

    # ------------------------------------------------------------ plumbing
    def _connect(self) -> sqlite3.Connection:
        try:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            with self._lock:
                conn.executescript(_SCHEMA)
            return conn
        except sqlite3.Error as exc:
            raise PersistenceError(f"cannot open learning store: {exc}") from exc

    @contextmanager
    def _write(self) -> Any:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error as exc:  # pragma: no cover - defensive
                raise PersistenceError(f"cannot close learning store: {exc}") from exc

    # ----------------------------------------------------------- observations
    def insert_observation(self, observation: Observation) -> Observation:
        record = Observation(
            **{
                **observation.as_dict(),
                "observation_id": observation.observation_id or new_observation_id(),
                "created_at": observation.created_at or to_iso(utc_now()),
                "kind": observation.kind,
                "signature": observation.signature,
                "run_id": observation.run_id,
                "detail": observation.detail,
                "task_id": observation.task_id,
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT OR IGNORE INTO learning_observations ("
                "observation_id, run_id, task_id, kind, signature, detail,"
                " metadata_json, created_at"
                ") VALUES (?,?,?,?,?,?,?,?)",
                (
                    record.observation_id,
                    record.run_id,
                    record.task_id,
                    record.kind,
                    record.signature,
                    record.detail[:2000],
                    json.dumps(record.metadata),
                    record.created_at,
                ),
            )
        return record

    def observations_by_signature(self, signature: str) -> List[Observation]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM learning_observations WHERE signature = ?"
                " ORDER BY created_at ASC, observation_id ASC",
                (signature,),
            ).fetchall()
        return [self._row_to_observation(row) for row in rows]

    def observations(self, run_id: str) -> List[Observation]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM learning_observations WHERE run_id = ?"
                " ORDER BY created_at ASC, observation_id ASC",
                (run_id,),
            ).fetchall()
        return [self._row_to_observation(row) for row in rows]

    def distinct_signatures(self) -> Tuple[str, ...]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT signature FROM learning_observations"
                " ORDER BY signature ASC"
            ).fetchall()
        return tuple(row["signature"] for row in rows)

    # ----------------------------------------------------------------- lessons
    def insert_lesson(self, lesson: Lesson) -> Lesson:
        record = Lesson.from_dict(
            {
                **lesson.as_dict(),
                "lesson_id": lesson.lesson_id or new_lesson_id(),
                "created_at": lesson.created_at or to_iso(utc_now()),
                "updated_at": to_iso(utc_now()),
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT INTO learning_lessons ("
                "lesson_id, situation, recommended_action, signature, status, origin,"
                " evidence_runs_json, scope, not_applicable_when, limitations,"
                " confidence, sample_size, created_by, retired_reason, created_at, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record.lesson_id,
                    record.situation,
                    record.recommended_action,
                    record.signature,
                    record.status.value,
                    record.origin.value,
                    json.dumps(list(record.evidence_runs)),
                    record.scope,
                    record.not_applicable_when,
                    record.limitations,
                    record.confidence,
                    record.sample_size,
                    record.created_by,
                    record.retired_reason,
                    record.created_at,
                    record.updated_at,
                ),
            )
            self._lesson_event(record.lesson_id, "created", record.created_by, "")
        return record

    def transition_lesson(
        self,
        lesson_id: str,
        expected: LessonStatus,
        target: LessonStatus,
        actor: str,
        reason: str = "",
    ) -> Lesson:
        if not can_transition(expected, target):
            raise LearningError(
                f"lesson '{lesson_id}' cannot move from {expected.value} to {target.value}"
            )
        now = to_iso(utc_now())
        with self._write():
            cursor = self._conn.execute(
                "UPDATE learning_lessons SET status = ?, updated_at = ?,"
                " retired_reason = CASE WHEN ? IN ('retired', 'rejected') THEN ?"
                " ELSE retired_reason END"
                " WHERE lesson_id = ? AND status = ?",
                (
                    target.value,
                    now,
                    target.value,
                    reason[:2000],
                    lesson_id,
                    expected.value,
                ),
            )
            if cursor.rowcount != 1:
                raise LearningError(
                    f"lesson '{lesson_id}' is not in state '{expected.value}'"
                )
            self._lesson_event(lesson_id, target.value, actor, reason[:2000])
        lesson = self.get_lesson(lesson_id)
        if lesson is None:  # pragma: no cover - just written in this transaction
            raise PersistenceError(f"lesson '{lesson_id}' vanished after transition")
        return lesson

    def _lesson_event(
        self, lesson_id: str, action: str, actor: str, reason: str
    ) -> None:
        self._conn.execute(
            "INSERT INTO learning_lesson_events (lesson_id, action, actor, reason, created_at)"
            " VALUES (?,?,?,?,?)",
            (lesson_id, action, actor, reason, to_iso(utc_now())),
        )

    def lesson_events(self, lesson_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM learning_lesson_events WHERE lesson_id = ?"
                " ORDER BY event_id ASC",
                (lesson_id,),
            ).fetchall()
        return [
            {
                "action": row["action"],
                "actor": row["actor"],
                "reason": row["reason"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def lessons(
        self, status: Optional[LessonStatus] = None, limit: int = 200
    ) -> List[Lesson]:
        if status is None:
            query = (
                "SELECT * FROM learning_lessons ORDER BY updated_at DESC, lesson_id DESC"
                " LIMIT ?"
            )
            params: Tuple[Any, ...] = (max(1, int(limit)),)
        else:
            query = (
                "SELECT * FROM learning_lessons WHERE status = ?"
                " ORDER BY confidence DESC, lesson_id ASC LIMIT ?"
            )
            params = (status.value, max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_lesson(row) for row in rows]

    def lesson_by_signature(self, signature: str) -> Optional[Lesson]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM learning_lessons WHERE signature = ?"
                " ORDER BY created_at ASC LIMIT 1",
                (signature,),
            ).fetchone()
        return self._row_to_lesson(row) if row else None

    def get_lesson(self, lesson_id: str) -> Optional[Lesson]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM learning_lessons WHERE lesson_id = ?", (lesson_id,)
            ).fetchone()
        return self._row_to_lesson(row) if row else None

    # ------------------------------------------------------------ applications
    @staticmethod
    def _row_to_application(row: sqlite3.Row) -> Application:
        return Application(
            application_id=row["application_id"],
            lesson_id=row["lesson_id"],
            run_id=row["run_id"],
            task_id=row["task_id"],
            matched_on=row["matched_on"],
            outcome=ApplicationOutcome(row["outcome"]),
            effect_note=row["effect_note"],
            created_at=row["created_at"],
            role=row["role"],
        )

    @classmethod
    def _coerce_application(cls, data: Dict[str, Any]) -> Application:
        """Rebuild an application, coercing the serialized outcome back."""

        return Application(
            application_id=str(data["application_id"]),
            lesson_id=str(data["lesson_id"]),
            run_id=str(data["run_id"]),
            task_id=data.get("task_id"),
            matched_on=str(data.get("matched_on") or ""),
            outcome=ApplicationOutcome(data.get("outcome") or ApplicationOutcome.UNKNOWN.value),
            effect_note=str(data.get("effect_note") or ""),
            created_at=str(data.get("created_at") or ""),
            role=str(data.get("role", "planner")),
        )

    def insert_application(self, application: Application) -> Application:
        record = self._coerce_application(
            {
                **application.as_dict(),
                "application_id": application.application_id or new_application_id(),
                "created_at": application.created_at or to_iso(utc_now()),
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT INTO learning_applications ("
                "application_id, lesson_id, run_id, task_id, matched_on, outcome,"
                " effect_note, created_at, role"
                ") VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    record.application_id,
                    record.lesson_id,
                    record.run_id,
                    record.task_id,
                    record.matched_on[:2000],
                    record.outcome.value,
                    record.effect_note[:2000],
                    record.created_at,
                    record.role,
                ),
            )
        return record

    def set_application_outcome(
        self,
        application_id: str,
        outcome: ApplicationOutcome,
        note: str = "",
    ) -> None:
        with self._write():
            cursor = self._conn.execute(
                "UPDATE learning_applications SET outcome = ?, effect_note = ?"
                " WHERE application_id = ?",
                (outcome.value, note[:2000], application_id),
            )
            if cursor.rowcount != 1:
                raise NotFound(f"unknown application '{application_id}'")

    def applications(self, run_id: str) -> List[Application]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM learning_applications WHERE run_id = ?"
                " ORDER BY created_at ASC, application_id ASC",
                (run_id,),
            ).fetchall()
        return [self._row_to_application(row) for row in rows]

    def applications_of_lesson(self, lesson_id: str) -> List[Application]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM learning_applications WHERE lesson_id = ?"
                " ORDER BY created_at ASC, application_id ASC",
                (lesson_id,),
            ).fetchall()
        return [self._row_to_application(row) for row in rows]

    # ------------------------------------------------------------ embeddings
    def cached_embedding(self, text_hash: str) -> Optional[List[float]]:
        """Return the cached embedding for a text hash, or ``None``.

        The cache is an optimisation only: a miss or an unreadable row means
        the caller must (re)embed; it never fails retrieval.
        """

        with self._lock:
            row = self._conn.execute(
                "SELECT vector_json FROM learning_embeddings WHERE text_hash = ?",
                (text_hash,),
            ).fetchone()
        if row is None:
            return None
        try:
            return [float(x) for x in json.loads(row["vector_json"])]
        except (TypeError, ValueError):
            return None

    def store_embedding(self, text_hash: str, vector: List[float], model: str) -> None:
        """Cache one embedding, keyed by text hash."""

        with self._write():
            self._conn.execute(
                "INSERT OR REPLACE INTO learning_embeddings"
                " (text_hash, vector_json, model, created_at)"
                " VALUES (?, ?, ?, ?)",
                (
                    text_hash,
                    json.dumps([float(x) for x in vector]),
                    model,
                    to_iso(utc_now()),
                ),
            )

    def _migrate_applications(self) -> None:
        """Additive v1 -> v2 upgrade for the applications table.

        Adds a ``role`` column (DEFAULT 'planner') so that existing databases
        gain the new field without data loss. New rows default to ``planner``.
        """
        columns = {
            str(row["name"])
            for row in self._conn.execute("PRAGMA table_info(learning_applications)").fetchall()
        }
        if "role" not in columns:
            self._conn.execute(
                "ALTER TABLE learning_applications ADD COLUMN role TEXT NOT NULL DEFAULT 'planner'"
            )

    def _migrate_embeddings(self) -> None:
        """Additive migration for the learning_embeddings table.

        Ensures the table exists; idempotent because of ``CREATE TABLE IF NOT EXISTS``.
        """
        # The schema definition uses CREATE TABLE IF NOT EXISTS, so this is
        # purely documentation/confirmation that the migration step ran.
        pass

    # ------------------------------------------------------------ row mapping
    @staticmethod
    def _row_to_observation(row: sqlite3.Row) -> Observation:
        return Observation(
            observation_id=row["observation_id"],
            run_id=row["run_id"],
            task_id=row["task_id"],
            kind=row["kind"],
            signature=row["signature"],
            detail=row["detail"],
            created_at=row["created_at"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

    @staticmethod
    def _row_to_lesson(row: sqlite3.Row) -> Lesson:
        return Lesson(
            lesson_id=row["lesson_id"],
            situation=row["situation"],
            recommended_action=row["recommended_action"],
            signature=row["signature"],
            status=LessonStatus(row["status"]),
            origin=LessonOrigin(row["origin"]),
            evidence_runs=tuple(json.loads(row["evidence_runs_json"] or "[]")),
            scope=row["scope"],
            not_applicable_when=row["not_applicable_when"],
            limitations=row["limitations"],
            confidence=float(row["confidence"]),
            sample_size=int(row["sample_size"]),
            created_by=row["created_by"],
            retired_reason=row["retired_reason"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


__all__ = ["LearningStore", "default_db_path", "Observation", "Lesson", "Application"]