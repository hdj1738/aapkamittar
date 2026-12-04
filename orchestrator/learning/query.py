"""Read-only query service over the learning lessons database.

Follows the ``connect_readonly`` discipline from ``orchestrator/replay.py``:
the database is opened in ``mode=ro`` and never mutated.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .models import LessonStatus


def connect_readonly_learning(db_path: str) -> sqlite3.Connection:
    """Open the learning database read-only; never creates a missing file.

    The ``?mode=ro`` flag mirrors the pattern used by ``replay.py``.
    """

    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"learning database not found: {path}")
    uri = "file:" + quote(path.as_posix(), safe="/:") + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


class LearningQuery:
    """Read-only service over ``learning.db`` for the HTTP API.

    Methods return plain ``dict`` payloads; they never expose observation
    fields and never perform writes.
    """

    def __init__(self, db_path: str) -> None:
        self.db_path = str(db_path)

    def _connect(self) -> sqlite3.Connection:
        return connect_readonly_learning(self.db_path)

    def lessons(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """List lessons, optionally filtered by *status*.

        Returns a list of dicts; each dict contains the lesson fields from
        ``learning_lessons`` plus an ``event_history`` key populated from
        ``learning_lesson_events``.
        """

        conn = self._connect()
        if status is None:
            rows = conn.execute(
                "SELECT * FROM learning_lessons ORDER BY updated_at DESC, lesson_id DESC"
            ).fetchall()
        else:
            try:
                LessonStatus(status)
            except ValueError:
                return []
            rows = conn.execute(
                "SELECT * FROM learning_lessons WHERE status = ? "
                "ORDER BY confidence DESC, lesson_id DESC",
                (status,),
            ).fetchall()

        result: List[Dict[str, Any]] = []
        for row in rows:
            lesson = dict(row)
            lesson_id = lesson["lesson_id"]
            events = conn.execute(
                "SELECT action, actor, reason, created_at "
                "FROM learning_lesson_events WHERE lesson_id = ? "
                "ORDER BY event_id ASC",
                (lesson_id,),
            ).fetchall()
            lesson["event_history"] = [
                {
                    "action": e["action"],
                    "actor": e["actor"],
                    "reason": e["reason"],
                    "created_at": e["created_at"],
                }
                for e in events
            ]
            result.append(lesson)
        return result

    def lesson(self, lesson_id: str) -> Optional[Dict[str, Any]]:
        """Get a single lesson with its event history.

        Returns ``None`` when the lesson does not exist.
        """

        conn = self._connect()
        row = conn.execute(
            "SELECT * FROM learning_lessons WHERE lesson_id = ?",
            (lesson_id,),
        ).fetchone()
        if row is None:
            return None

        lesson = dict(row)
        events = conn.execute(
            "SELECT action, actor, reason, created_at "
            "FROM learning_lesson_events WHERE lesson_id = ? "
            "ORDER BY event_id ASC",
            (lesson_id,),
        ).fetchall()
        lesson["event_history"] = [
            {
                "action": e["action"],
                "actor": e["actor"],
                "reason": e["reason"],
                "created_at": e["created_at"],
            }
            for e in events
        ]
        return lesson

    def counts(self) -> Dict[str, int]:
        """Return per‑status counts of lessons in the store."""

        conn = self._connect()
        rows = conn.execute(
            "SELECT status, COUNT(*) as count FROM learning_lessons GROUP BY status"
        ).fetchall()
        return {row["status"]: row["count"] for row in rows}
