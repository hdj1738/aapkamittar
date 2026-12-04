"""Durable SQLite persistence for the Assigned-to-Human workspace.

The schema is namespaced with ``human_tasks_`` and lives in its own database
file by default (``<state_dir>/assignments.db``). No Phase 1 table is read,
altered or migrated by this module.

Guarantees
----------
* Every status change writes an append-only transition row in the same
  transaction as the update, so the audit history cannot drift from state.
* Status updates are guarded (``WHERE status = ?``), so two concurrent
  transitions cannot both win.
* Expiry is deterministic: ``expire_due`` compares stored ISO timestamps and
  loses nothing across a restart.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, List, Optional, Tuple

from .models import (
    Assignment,
    AssignmentStatus,
    Difficulty,
    HumanTaskError,
    PersistenceError,
    Priority,
    Review,
    ReviewDecision,
    Submission,
    SubmissionKind,
    Transition,
    can_transition,
    new_assignment_id,
    new_review_id,
    new_submission_id,
    to_iso,
    utc_now,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS human_tasks_assignments (
    assignment_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    objective TEXT NOT NULL,
    why_human TEXT NOT NULL,
    instructions_json TEXT NOT NULL,
    prerequisites_json TEXT NOT NULL,
    expected_output TEXT NOT NULL,
    example TEXT NOT NULL,
    estimated_minutes INTEGER NOT NULL,
    difficulty TEXT NOT NULL,
    acceptance_criteria_json TEXT NOT NULL,
    learning_value TEXT NOT NULL,
    priority TEXT NOT NULL,
    dependencies_json TEXT NOT NULL,
    due_at TEXT,
    linked_run_id TEXT,
    linked_task_id TEXT,
    status TEXT NOT NULL,
    created_by TEXT NOT NULL,
    assigned_to TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS human_tasks_assignments_status
    ON human_tasks_assignments(status);
CREATE INDEX IF NOT EXISTS human_tasks_assignments_run
    ON human_tasks_assignments(linked_run_id);

CREATE TABLE IF NOT EXISTS human_tasks_submissions (
    submission_id TEXT PRIMARY KEY,
    assignment_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS human_tasks_submissions_assignment
    ON human_tasks_submissions(assignment_id, created_at);

CREATE TABLE IF NOT EXISTS human_tasks_transitions (
    transition_id INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS human_tasks_transitions_assignment
    ON human_tasks_transitions(assignment_id, created_at);

CREATE TABLE IF NOT EXISTS human_tasks_reviews (
    review_id TEXT PRIMARY KEY,
    assignment_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    feedback TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS human_tasks_reviews_assignment
    ON human_tasks_reviews(assignment_id, created_at);
"""


def default_db_path(state_dir: Optional[str] = None) -> Path:
    base = Path(state_dir) if state_dir else Path.cwd() / ".orchestrator"
    return base / "assignments.db"


class AssignmentStore:
    """Every durable operation the Assigned-to-Human workspace needs."""

    def __init__(self, db_path: str) -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._conn = self._connect()

    # ------------------------------------------------------------ plumbing
    def _connect(self) -> sqlite3.Connection:
        try:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            # The lock is taken directly (not through ``_write``) because the
            # connection is not published to ``self`` yet.
            with self._lock:
                conn.executescript(_SCHEMA)
            return conn
        except sqlite3.Error as exc:
            raise PersistenceError(f"cannot open assignment store: {exc}") from exc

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
                raise PersistenceError(f"cannot close assignment store: {exc}") from exc

    # ----------------------------------------------------------- row mapping
    @staticmethod
    def _row_to_assignment(row: sqlite3.Row) -> Assignment:
        return Assignment(
            assignment_id=row["assignment_id"],
            title=row["title"],
            objective=row["objective"],
            why_human=row["why_human"],
            instructions=tuple(json.loads(row["instructions_json"])),
            prerequisites=tuple(json.loads(row["prerequisites_json"])),
            expected_output=row["expected_output"],
            example=row["example"],
            estimated_minutes=int(row["estimated_minutes"]),
            difficulty=Difficulty(row["difficulty"]),
            acceptance_criteria=tuple(json.loads(row["acceptance_criteria_json"])),
            learning_value=row["learning_value"],
            priority=Priority(row["priority"]),
            dependencies=tuple(json.loads(row["dependencies_json"])),
            due_at=row["due_at"],
            linked_run_id=row["linked_run_id"],
            linked_task_id=row["linked_task_id"],
            status=AssignmentStatus(row["status"]),
            created_by=row["created_by"],
            assigned_to=row["assigned_to"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_submission(row: sqlite3.Row) -> Submission:
        return Submission(
            submission_id=row["submission_id"],
            assignment_id=row["assignment_id"],
            kind=SubmissionKind(row["kind"]),
            content=row["content"],
            evidence=tuple(json.loads(row["evidence_json"])),
            actor=row["actor"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_review(row: sqlite3.Row) -> Review:
        return Review(
            review_id=row["review_id"],
            assignment_id=row["assignment_id"],
            decision=ReviewDecision(row["decision"]),
            feedback=row["feedback"],
            actor=row["actor"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_transition(row: sqlite3.Row) -> Transition:
        return Transition(
            transition_id=row["transition_id"],
            assignment_id=row["assignment_id"],
            from_status=row["from_status"],
            to_status=row["to_status"],
            actor=row["actor"],
            reason=row["reason"],
            created_at=row["created_at"],
        )

    # ------------------------------------------------------------- commands
    def insert_assignment(self, assignment: Assignment) -> Assignment:
        now = to_iso(utc_now())
        assignment_id = assignment.assignment_id or new_assignment_id()
        record = Assignment.from_dict(
            {
                **assignment.as_dict(),
                "assignment_id": assignment_id,
                "created_at": assignment.created_at or now,
                "updated_at": now,
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT INTO human_tasks_assignments ("
                "assignment_id, title, objective, why_human, instructions_json,"
                " prerequisites_json, expected_output, example, estimated_minutes,"
                " difficulty, acceptance_criteria_json, learning_value, priority,"
                " dependencies_json, due_at, linked_run_id, linked_task_id, status,"
                " created_by, assigned_to, created_at, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record.assignment_id,
                    record.title,
                    record.objective,
                    record.why_human,
                    json.dumps(list(record.instructions)),
                    json.dumps(list(record.prerequisites)),
                    record.expected_output,
                    record.example,
                    record.estimated_minutes,
                    record.difficulty.value,
                    json.dumps(list(record.acceptance_criteria)),
                    record.learning_value,
                    record.priority.value,
                    json.dumps(list(record.dependencies)),
                    record.due_at,
                    record.linked_run_id,
                    record.linked_task_id,
                    record.status.value,
                    record.created_by,
                    record.assigned_to,
                    record.created_at,
                    record.updated_at,
                ),
            )
            self._insert_transition(
                record.assignment_id, None, record.status, record.created_by, "created"
            )
        return record

    def transition(
        self,
        assignment_id: str,
        expected: AssignmentStatus,
        target: AssignmentStatus,
        actor: str,
        reason: str = "",
    ) -> Assignment:
        """Move one assignment, guarded so a stale state can never be overwritten."""

        if not can_transition(expected, target):
            raise HumanTaskError(
                f"assignment '{assignment_id}' cannot move from {expected.value}"
                f" to {target.value}"
            )
        now = to_iso(utc_now())
        with self._write():
            cursor = self._conn.execute(
                "UPDATE human_tasks_assignments SET status = ?, updated_at = ?,"
                " assigned_to = COALESCE(assigned_to, ?)"
                " WHERE assignment_id = ? AND status = ?",
                (
                    target.value,
                    now,
                    actor,
                    assignment_id,
                    expected.value,
                ),
            )
            if cursor.rowcount != 1:
                raise HumanTaskError(
                    f"assignment '{assignment_id}' is not in state"
                    f" '{expected.value}' (concurrent change?)"
                )
            self._insert_transition(assignment_id, expected.value, target, actor, reason)
        assignment = self.get_assignment(assignment_id)
        if assignment is None:  # pragma: no cover - just written in this transaction
            raise PersistenceError(
                f"assignment '{assignment_id}' vanished after its transition"
            )
        return assignment

    def assign(self, assignment_id: str, actor: str) -> Assignment:
        assignment = self.get_assignment(assignment_id)
        if assignment is None:
            raise HumanTaskError(f"unknown assignment '{assignment_id}'")
        now = to_iso(utc_now())
        with self._write():
            self._conn.execute(
                "UPDATE human_tasks_assignments SET assigned_to = ?, updated_at = ?"
                " WHERE assignment_id = ?",
                (actor, now, assignment_id),
            )
        updated = self.get_assignment(assignment_id)
        if updated is None:  # pragma: no cover - just updated in this transaction
            raise PersistenceError(
                f"assignment '{assignment_id}' vanished after assignment"
            )
        return updated

    def insert_submission(
        self, submission: Submission
    ) -> Submission:
        record = Submission.from_dict(
            {
                **submission.as_dict(),
                "submission_id": submission.submission_id or new_submission_id(),
                "created_at": submission.created_at or to_iso(utc_now()),
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT INTO human_tasks_submissions ("
                "submission_id, assignment_id, kind, content, evidence_json, actor, created_at"
                ") VALUES (?,?,?,?,?,?,?)",
                (
                    record.submission_id,
                    record.assignment_id,
                    record.kind.value,
                    record.content,
                    json.dumps(list(record.evidence)),
                    record.actor,
                    record.created_at,
                ),
            )
        return record

    def insert_review(self, review: Review) -> Review:
        record = Review.from_dict(
            {
                **review.as_dict(),
                "review_id": review.review_id or new_review_id(),
                "created_at": review.created_at or to_iso(utc_now()),
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT INTO human_tasks_reviews ("
                "review_id, assignment_id, decision, feedback, actor, created_at"
                ") VALUES (?,?,?,?,?,?)",
                (
                    record.review_id,
                    record.assignment_id,
                    record.decision.value,
                    record.feedback,
                    record.actor,
                    record.created_at,
                ),
            )
        return record

    @staticmethod
    def _status_value(status: Any) -> str:
        """Accept an enum or its serialized value."""

        return status.value if isinstance(status, AssignmentStatus) else str(status)

    def _insert_transition(
        self,
        assignment_id: str,
        from_status: Any,
        to_status: Any,
        actor: str,
        reason: str,
    ) -> None:
        self._conn.execute(
            "INSERT INTO human_tasks_transitions ("
            "assignment_id, from_status, to_status, actor, reason, created_at"
            ") VALUES (?,?,?,?,?,?)",
            (
                assignment_id,
                self._status_value(from_status) if from_status else None,
                self._status_value(to_status),
                actor,
                reason[:2000],
                to_iso(utc_now()),
            ),
        )

    # -------------------------------------------------------------- queries
    def get_assignment(self, assignment_id: str) -> Optional[Assignment]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM human_tasks_assignments WHERE assignment_id = ?",
                (assignment_id,),
            ).fetchone()
        return self._row_to_assignment(row) if row else None

    def list_assignments(
        self,
        *,
        status: Optional[AssignmentStatus] = None,
        linked_run_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[Assignment]:
        clauses: List[str] = []
        params: List[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if linked_run_id is not None:
            clauses.append("linked_run_id = ?")
            params.append(linked_run_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM human_tasks_assignments{where}"
                " ORDER BY created_at DESC, assignment_id DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_assignment(row) for row in rows]

    def submissions(self, assignment_id: str) -> List[Submission]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM human_tasks_submissions WHERE assignment_id = ?"
                " ORDER BY created_at ASC, submission_id ASC",
                (assignment_id,),
            ).fetchall()
        return [self._row_to_submission(row) for row in rows]

    def reviews(self, assignment_id: str) -> List[Review]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM human_tasks_reviews WHERE assignment_id = ?"
                " ORDER BY created_at ASC, review_id ASC",
                (assignment_id,),
            ).fetchall()
        return [self._row_to_review(row) for row in rows]

    def history(self, assignment_id: str) -> List[Transition]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM human_tasks_transitions WHERE assignment_id = ?"
                " ORDER BY transition_id ASC",
                (assignment_id,),
            ).fetchall()
        return [self._row_to_transition(row) for row in rows]

    def expirable(self, now_iso: str) -> List[Assignment]:
        """Non-terminal assignments past their due date, deterministically."""

        from .models import AUTO_EXPIRING

        placeholders = ",".join("?" for _ in AUTO_EXPIRING)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM human_tasks_assignments WHERE status IN ({placeholders})"
                " AND due_at IS NOT NULL AND due_at <= ?"
                " ORDER BY due_at ASC, assignment_id ASC",
                tuple(status.value for status in AUTO_EXPIRING) + (now_iso,),
            ).fetchall()
        return [self._row_to_assignment(row) for row in rows]

    def dependency_ids(self) -> Tuple[str, ...]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT assignment_id FROM human_tasks_assignments"
            ).fetchall()
        return tuple(row["assignment_id"] for row in rows)