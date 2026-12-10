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
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .models import (
    Application,
    ApplicationOutcome,
    BenchmarkResult,
    Episode,
    EpisodeOutcome,
    Experience,
    ExperienceKind,
    LearningError,
    Lesson,
    LessonOrigin,
    LessonStatus,
    ModelVersion,
    NotFound,
    Observation,
    PersistenceError,
    PredictionRecord,
    PreferencePair,
    can_transition,
    new_application_id,
    new_benchmark_id,
    new_episode_id,
    new_experience_id,
    new_lesson_id,
    new_observation_id,
    new_prediction_id,
    new_preference_id,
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

CREATE TABLE IF NOT EXISTS cognition_episodes (
    episode_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT,
    kind TEXT NOT NULL,
    outcome TEXT NOT NULL,
    signature TEXT NOT NULL,
    summary TEXT NOT NULL,
    role TEXT NOT NULL,
    model_alias TEXT NOT NULL,
    domain_pack TEXT NOT NULL,
    request TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    context_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
-- IFNULL keeps the identity guard correct for run-level episodes, where
-- task_id is NULL (SQLite treats NULLs as distinct in a plain UNIQUE index).
CREATE UNIQUE INDEX IF NOT EXISTS cognition_episodes_identity
    ON cognition_episodes(run_id, IFNULL(task_id, ''), kind);
CREATE INDEX IF NOT EXISTS cognition_episodes_signature
    ON cognition_episodes(signature, outcome);

CREATE TABLE IF NOT EXISTS cognition_experiences (
    experience_id TEXT PRIMARY KEY,
    episode_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    detail TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cognition_experiences_episode
    ON cognition_experiences(episode_id, kind, created_at);

CREATE TABLE IF NOT EXISTS cognition_predictions (
    prediction_id TEXT PRIMARY KEY,
    episode_id TEXT NOT NULL,
    model_name TEXT NOT NULL,
    version TEXT NOT NULL,
    target TEXT NOT NULL,
    subject TEXT NOT NULL,
    predicted REAL NOT NULL,
    actual REAL,
    shadow INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cognition_predictions_model
    ON cognition_predictions(model_name, version, created_at);

CREATE TABLE IF NOT EXISTS cognition_models (
    model_name TEXT NOT NULL,
    version TEXT NOT NULL,
    status TEXT NOT NULL,
    implementation TEXT NOT NULL,
    artifact_json TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    promoted_at TEXT,
    promoted_by TEXT,
    retired_reason TEXT,
    PRIMARY KEY (model_name, version)
);
CREATE INDEX IF NOT EXISTS cognition_models_status
    ON cognition_models(model_name, status);

CREATE TABLE IF NOT EXISTS cognition_benchmarks (
    benchmark_id TEXT PRIMARY KEY,
    model_name TEXT NOT NULL,
    version TEXT NOT NULL,
    dataset_json TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cognition_benchmarks_model
    ON cognition_benchmarks(model_name, version, created_at);

CREATE TABLE IF NOT EXISTS cognition_preferences (
    pair_id TEXT PRIMARY KEY,
    episode_id TEXT NOT NULL,
    target TEXT NOT NULL,
    context_json TEXT NOT NULL,
    chosen TEXT NOT NULL,
    rejected TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    weight REAL NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cognition_preferences_episode
    ON cognition_preferences(episode_id, target, created_at);
CREATE TABLE IF NOT EXISTS cognition_vectors (
    key TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cognition_applications (
    application_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    kind TEXT NOT NULL,
    advised TEXT NOT NULL,
    actual TEXT,
    outcome TEXT,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cognition_applications_run
    ON cognition_applications(run_id, kind, created_at);
"""


_COGNITION_TABLES: Tuple[str, ...] = (
    "cognition_episodes",
    "cognition_experiences",
    "cognition_predictions",
    "cognition_models",
    "cognition_benchmarks",
    "cognition_preferences",
    "cognition_vectors",
    "cognition_applications",
)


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
        self._migrate_cognition()

    # ------------------------------------------------------------ plumbing
    def _connect(self) -> sqlite3.Connection:
        try:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            # check_same_thread=False: every operation is serialized by
            # self._lock (RLock) and _write()'s BEGIN IMMEDIATE, which is
            # what makes cross-thread use safe; the default would reject it.
            conn = sqlite3.connect(
                self.db_path,
                timeout=30,
                isolation_level=None,
                check_same_thread=False,
            )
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
                "SELECT DISTINCT signature FROM learning_observations ORDER BY signature ASC"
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
                raise LearningError(f"lesson '{lesson_id}' is not in state '{expected.value}'")
            self._lesson_event(lesson_id, target.value, actor, reason[:2000])
        lesson = self.get_lesson(lesson_id)
        if lesson is None:  # pragma: no cover - just written in this transaction
            raise PersistenceError(f"lesson '{lesson_id}' vanished after transition")
        return lesson

    def _lesson_event(self, lesson_id: str, action: str, actor: str, reason: str) -> None:
        self._conn.execute(
            "INSERT INTO learning_lesson_events (lesson_id, action, actor, reason, created_at)"
            " VALUES (?,?,?,?,?)",
            (lesson_id, action, actor, reason, to_iso(utc_now())),
        )

    def lesson_events(self, lesson_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM learning_lesson_events WHERE lesson_id = ? ORDER BY event_id ASC",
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

    def lessons(self, status: Optional[LessonStatus] = None, limit: int = 200) -> List[Lesson]:
        if status is None:
            query = (
                "SELECT * FROM learning_lessons ORDER BY updated_at DESC, lesson_id DESC LIMIT ?"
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
        except TypeError, ValueError:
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

    def _migrate_cognition(self) -> None:
        """Additive creation of the ``cognition_`` tables.

        The tables ship inside ``_SCHEMA`` with ``CREATE TABLE IF NOT EXISTS``,
        so any pre-existing ``learning.db`` gains them on open — no
        ``learning_`` row is read, altered or migrated. This step makes that
        explicit and fails loudly if the schema ever stops defining them.
        """
        for table in _COGNITION_TABLES:
            row = self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
                (table,),
            ).fetchone()
            if row is None:
                raise PersistenceError(
                    f"cognition table '{table}' is missing from the learning schema"
                )
        prediction_columns = {
            str(row["name"])
            for row in self._conn.execute("PRAGMA table_info(cognition_predictions)").fetchall()
        }
        if "shadow" not in prediction_columns:
            self._conn.execute(
                "ALTER TABLE cognition_predictions"
                " ADD COLUMN shadow INTEGER NOT NULL DEFAULT 0"
            )

    # -------------------------------------------------------- cognition: episodes
    def upsert_episode(self, episode: Episode) -> Tuple[Episode, bool]:
        """Idempotent capture of one episode, keyed by ``(run_id, task_id, kind)``.

        Insert when absent — returns ``(record, True)``; otherwise update the
        payload in place and return ``(record, False)``. The first capture's
        ``episode_id`` and ``created_at`` are provenance and are preserved.
        """
        with self._write():
            existing = self._conn.execute(
                "SELECT episode_id, created_at FROM cognition_episodes"
                " WHERE run_id = ? AND IFNULL(task_id, '') = IFNULL(?, '') AND kind = ?",
                (episode.run_id, episode.task_id, episode.kind),
            ).fetchone()
            if existing is None:
                record = self._coerce_episode(
                    {
                        **episode.as_dict(),
                        "episode_id": episode.episode_id or new_episode_id(),
                        "created_at": episode.created_at or to_iso(utc_now()),
                    }
                )
                self._conn.execute(
                    "INSERT INTO cognition_episodes ("
                    "episode_id, run_id, task_id, kind, outcome, signature, summary,"
                    " role, model_alias, domain_pack, request, metrics_json,"
                    " context_json, created_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        record.episode_id,
                        record.run_id,
                        record.task_id,
                        record.kind,
                        record.outcome.value,
                        record.signature,
                        record.summary[:2000],
                        record.role,
                        record.model_alias,
                        record.domain_pack,
                        record.request[:2000],
                        json.dumps(record.metrics),
                        json.dumps(record.context),
                        record.created_at,
                    ),
                )
                return record, True
            record = self._coerce_episode(
                {
                    **episode.as_dict(),
                    "episode_id": str(existing["episode_id"]),
                    "created_at": str(existing["created_at"]),
                }
            )
            self._conn.execute(
                "UPDATE cognition_episodes SET outcome = ?, signature = ?, summary = ?,"
                " role = ?, model_alias = ?, domain_pack = ?, request = ?,"
                " metrics_json = ?, context_json = ? WHERE episode_id = ?",
                (
                    record.outcome.value,
                    record.signature,
                    record.summary[:2000],
                    record.role,
                    record.model_alias,
                    record.domain_pack,
                    record.request[:2000],
                    json.dumps(record.metrics),
                    json.dumps(record.context),
                    record.episode_id,
                ),
            )
            return record, False

    def episode(self, episode_id: str) -> Optional[Episode]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cognition_episodes WHERE episode_id = ?", (episode_id,)
            ).fetchone()
        return self._row_to_episode(row) if row else None

    def episode_for_run(self, run_id: str, kind: Optional[str] = None) -> Optional[Episode]:
        query = "SELECT * FROM cognition_episodes WHERE run_id = ?"
        params: List[Any] = [run_id]
        if kind is not None:
            query += " AND kind = ?"
            params.append(kind)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT 1"
        with self._lock:
            row = self._conn.execute(query, tuple(params)).fetchone()
        return self._row_to_episode(row) if row else None

    def episodes(
        self,
        *,
        limit: int = 50,
        outcome: Optional[EpisodeOutcome] = None,
        kind: Optional[str] = None,
        signature: Optional[str] = None,
    ) -> List[Episode]:
        clauses: List[str] = []
        params: List[Any] = []
        if outcome is not None:
            clauses.append("outcome = ?")
            params.append(outcome.value)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        if signature is not None:
            clauses.append("signature = ?")
            params.append(signature)
        query = "SELECT * FROM cognition_episodes"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(query, tuple(params)).fetchall()
        return [self._row_to_episode(row) for row in rows]

    def signature_outcomes(self, signature: str) -> List[Episode]:
        """Every recorded outcome for one signature — the base-rate evidence."""

        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cognition_episodes WHERE signature = ?"
                " ORDER BY created_at ASC, rowid ASC",
                (signature,),
            ).fetchall()
        return [self._row_to_episode(row) for row in rows]

    # ----------------------------------------------------- cognition: experiences
    def insert_experience(self, experience: Experience) -> Experience:
        record = self._coerce_experience(
            {
                **experience.as_dict(),
                "experience_id": experience.experience_id or new_experience_id(),
                "created_at": experience.created_at or to_iso(utc_now()),
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT INTO cognition_experiences ("
                "experience_id, episode_id, kind, source, source_ref, detail,"
                " payload_json, created_at"
                ") VALUES (?,?,?,?,?,?,?,?)",
                (
                    record.experience_id,
                    record.episode_id,
                    record.kind.value,
                    record.source,
                    record.source_ref,
                    record.detail[:2000],
                    json.dumps(record.payload),
                    record.created_at,
                ),
            )
        return record

    def experiences(
        self, episode_id: str, *, kind: Optional[ExperienceKind] = None
    ) -> List[Experience]:
        query = "SELECT * FROM cognition_experiences WHERE episode_id = ?"
        params: List[Any] = [episode_id]
        if kind is not None:
            query += " AND kind = ?"
            params.append(kind.value)
        query += " ORDER BY created_at ASC, rowid ASC"
        with self._lock:
            rows = self._conn.execute(query, tuple(params)).fetchall()
        return [self._row_to_experience(row) for row in rows]

    # -------------------------------------------------- cognition: model versions
    def register_model(
        self,
        name: str,
        version: str,
        *,
        implementation: str,
        artifact: Optional[Mapping[str, Any]] = None,
        metrics: Optional[Mapping[str, Any]] = None,
    ) -> ModelVersion:
        """Register an immutable artefact version.

        Re-registering the same version is a no-op: weights, metrics and
        status stay exactly as first registered.
        """
        record = ModelVersion(
            model_name=name,
            version=version,
            status="registered",
            implementation=implementation,
            artifact=dict(artifact or {}),
            metrics=dict(metrics or {}),
            created_at=to_iso(utc_now()),
        )
        with self._write():
            self._conn.execute(
                "INSERT OR IGNORE INTO cognition_models ("
                "model_name, version, status, implementation, artifact_json,"
                " metrics_json, created_at"
                ") VALUES (?,?,?,?,?,?,?)",
                (
                    record.model_name,
                    record.version,
                    record.status,
                    record.implementation,
                    json.dumps(record.artifact),
                    json.dumps(record.metrics),
                    record.created_at,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM cognition_models WHERE model_name = ? AND version = ?",
                (record.model_name, record.version),
            ).fetchone()
        if row is None:  # pragma: no cover - just written in this transaction
            raise PersistenceError(f"model '{name}' version '{version}' vanished after register")
        return self._row_to_model_version(row)

    def set_model_status(
        self,
        name: str,
        version: str,
        status: str,
        *,
        actor: str,
        reason: Optional[str] = None,
    ) -> ModelVersion:
        """Move one version to a new status, recording who and why."""

        now = to_iso(utc_now())
        note = (reason or "")[:2000]
        with self._write():
            cursor = self._conn.execute(
                "UPDATE cognition_models SET status = ?,"
                " promoted_at = CASE WHEN ? = 'active' THEN ? ELSE promoted_at END,"
                " promoted_by = CASE WHEN ? = 'active' THEN ? ELSE promoted_by END,"
                " retired_reason = CASE WHEN ? IN ('retired', 'rejected')"
                " THEN ? ELSE retired_reason END"
                " WHERE model_name = ? AND version = ?",
                (status, status, now, status, actor, status, note, name, version),
            )
            if cursor.rowcount != 1:
                raise NotFound(f"unknown model '{name}' version '{version}'")
            row = self._conn.execute(
                "SELECT * FROM cognition_models WHERE model_name = ? AND version = ?",
                (name, version),
            ).fetchone()
        if row is None:  # pragma: no cover - just written in this transaction
            raise PersistenceError(f"model '{name}' version '{version}' vanished")
        return self._row_to_model_version(row)

    def models(self, name: Optional[str] = None) -> List[ModelVersion]:
        if name is None:
            query = "SELECT * FROM cognition_models ORDER BY model_name ASC, created_at ASC"
            params: Tuple[Any, ...] = ()
        else:
            query = "SELECT * FROM cognition_models WHERE model_name = ? ORDER BY created_at ASC"
            params = (name,)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_model_version(row) for row in rows]

    def active_model(self, name: str) -> Optional[ModelVersion]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cognition_models WHERE model_name = ? AND status = 'active'"
                " ORDER BY promoted_at DESC, rowid DESC LIMIT 1",
                (name,),
            ).fetchone()
        return self._row_to_model_version(row) if row else None

    # ------------------------------------------------------ cognition: predictions
    def insert_prediction(self, prediction: PredictionRecord) -> PredictionRecord:
        record = PredictionRecord(
            **{
                **prediction.as_dict(),
                "prediction_id": prediction.prediction_id or new_prediction_id(),
                "created_at": prediction.created_at or to_iso(utc_now()),
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT INTO cognition_predictions ("
                "prediction_id, episode_id, model_name, version, target, subject,"
                " predicted, actual, shadow, created_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    record.prediction_id,
                    record.episode_id,
                    record.model_name,
                    record.version,
                    record.target,
                    record.subject,
                    record.predicted,
                    record.actual,
                    int(record.shadow),
                    record.created_at,
                ),
            )
        return record

    def predictions(
        self, model_name: str, *, version: Optional[str] = None
    ) -> List[PredictionRecord]:
        query = "SELECT * FROM cognition_predictions WHERE model_name = ?"
        params: List[Any] = [model_name]
        if version is not None:
            query += " AND version = ?"
            params.append(version)
        query += " ORDER BY created_at ASC, rowid ASC"
        with self._lock:
            rows = self._conn.execute(query, tuple(params)).fetchall()
        return [self._row_to_prediction(row) for row in rows]

    # ------------------------------------------------------- cognition: benchmarks
    def insert_benchmark(self, benchmark: BenchmarkResult) -> BenchmarkResult:
        record = BenchmarkResult(
            **{
                **benchmark.as_dict(),
                "benchmark_id": benchmark.benchmark_id or new_benchmark_id(),
                "created_at": benchmark.created_at or to_iso(utc_now()),
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT INTO cognition_benchmarks ("
                "benchmark_id, model_name, version, dataset_json, metrics_json,"
                " created_by, created_at"
                ") VALUES (?,?,?,?,?,?,?)",
                (
                    record.benchmark_id,
                    record.model_name,
                    record.version,
                    json.dumps(record.dataset),
                    json.dumps(record.metrics),
                    record.created_by,
                    record.created_at,
                ),
            )
        return record

    def benchmarks(self, name: str, *, limit: int = 20) -> List[BenchmarkResult]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cognition_benchmarks WHERE model_name = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (name, max(1, int(limit))),
            ).fetchall()
        return [self._row_to_benchmark(row) for row in rows]

    # ------------------------------------------------------ cognition: preferences
    def insert_preference_pair(self, pair: PreferencePair) -> PreferencePair:
        record = PreferencePair(
            **{
                **pair.as_dict(),
                "pair_id": pair.pair_id or new_preference_id(),
                "created_at": pair.created_at or to_iso(utc_now()),
            }
        )
        with self._write():
            self._conn.execute(
                "INSERT INTO cognition_preferences ("
                "pair_id, episode_id, target, context_json, chosen, rejected,"
                " evidence_json, weight, created_at"
                ") VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    record.pair_id,
                    record.episode_id,
                    record.target,
                    json.dumps(record.context),
                    record.chosen[:2000],
                    record.rejected[:2000],
                    json.dumps(list(record.evidence)),
                    record.weight,
                    record.created_at,
                ),
            )
        return record

    def preference_pairs(self, *, limit: int = 1000) -> List[PreferencePair]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cognition_preferences ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [self._row_to_preference(row) for row in rows]

    def count_preference_pairs(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM cognition_preferences").fetchone()
        return int(row["n"]) if row else 0

    def pairs_for_run(self, run_id: str) -> List[PreferencePair]:
        """Return all preference pairs whose evidence run_id matches *run_id*.

        The evidence tuple stored in ``cognition_preferences.evidence_json`` is a
        JSON list ``[run_id, task_id, role, attempt_index]``.  We match on the
        first element using a ``LIKE`` pattern so that no JSON‑extension is
        required.
        """
        with self._lock:
            like = f'["{run_id}",%]'
            rows = self._conn.execute(
                "SELECT * FROM cognition_preferences WHERE evidence_json LIKE ?",
                (like,),
            ).fetchall()
        return [self._row_to_preference(row) for row in rows]

    def tag_pairs_source(self, run_id: str, source: str, extra_context: Dict[str, str] | Dict[str, Any]) -> int:
        """Tag deposited pairs from a given run with provenance context.

        Updates ``context_json`` for pairs whose ``evidence_json`` matches *run_id*
        (via the same ``LIKE`` pattern used by ``pairs_for_run``), merging in
        ``{"source": source}`` together with any extra_context keys.

        Returns the number of pairs updated.
        """
        ctx: Dict[str, Any] = {"source": source}
        ctx.update(extra_context)
        ctx_json = json.dumps(ctx)
        like = f'["{run_id}",%]'
        with self._write():
            cursor = self._conn.execute(
                "UPDATE cognition_preferences"
                " SET context_json = ?"
                " WHERE evidence_json LIKE ?",
                (ctx_json, like),
            )
        return cursor.rowcount

    # ------------------------------------------------- cognition: applications
    def insert_cognition_application(
        self,
        run_id: str,
        subject: str,
        kind: str,
        advised: str,
        note: str,
    ) -> str:
        """Record one advisory application; the outcome arrives after scoring."""

        from .models import new_cognition_application_id

        application_id = new_cognition_application_id()
        with self._write():
            self._conn.execute(
                "INSERT INTO cognition_applications"
                " (application_id, run_id, subject, kind, advised, note, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    application_id,
                    run_id,
                    subject,
                    kind,
                    advised,
                    note[:2000],
                    to_iso(utc_now()),
                ),
            )
        return application_id

    def cognition_applications(
        self,
        run_id: Optional[str] = None,
        *,
        outcome: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Advisory applications, newest first, filtered by run and outcome."""

        query = "SELECT * FROM cognition_applications"
        clauses: List[str] = []
        params: List[Any] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if outcome is not None:
            clauses.append("outcome = ?")
            params.append(outcome)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(query, tuple(params)).fetchall()
        return [self._row_to_cognition_application(row) for row in rows]

    def count_episodes(self) -> int:
        """How many episodes the store holds — the maturity gate's count."""

        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM cognition_episodes").fetchone()
        return int(row["n"]) if row else 0

    def set_cognition_application_outcome(
        self,
        application_id: str,
        actual: str,
        outcome: ApplicationOutcome,
        note: str,
    ) -> None:
        """Score one application; re-scoring updates the same row in place."""

        with self._write():
            self._conn.execute(
                "UPDATE cognition_applications"
                " SET actual = ?, outcome = ?, note = ? WHERE application_id = ?",
                (actual, outcome.value, note[:2000], application_id),
            )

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

    # ------------------------------------------------------- cognition converters
    @classmethod
    def _coerce_episode(cls, data: Mapping[str, Any]) -> Episode:
        outcome = EpisodeOutcome(str(data.get("outcome") or EpisodeOutcome.UNVERIFIED.value))
        return Episode(
            episode_id=str(data.get("episode_id") or ""),
            run_id=str(data.get("run_id") or ""),
            task_id=data.get("task_id"),
            kind=str(data.get("kind") or ""),
            outcome=outcome,
            signature=str(data.get("signature") or ""),
            summary=str(data.get("summary") or ""),
            role=str(data.get("role") or ""),
            model_alias=str(data.get("model_alias") or ""),
            domain_pack=str(data.get("domain_pack") or ""),
            request=str(data.get("request") or ""),
            metrics=dict(data.get("metrics") or {}),
            context=dict(data.get("context") or {}),
            created_at=str(data.get("created_at") or ""),
        )

    @staticmethod
    def _row_to_episode(row: sqlite3.Row) -> Episode:
        return Episode(
            episode_id=row["episode_id"],
            run_id=row["run_id"],
            task_id=row["task_id"],
            kind=row["kind"],
            outcome=EpisodeOutcome(row["outcome"]),
            signature=row["signature"],
            summary=row["summary"],
            role=row["role"],
            model_alias=row["model_alias"],
            domain_pack=row["domain_pack"],
            request=row["request"],
            metrics=json.loads(row["metrics_json"] or "{}"),
            context=json.loads(row["context_json"] or "{}"),
            created_at=row["created_at"],
        )

    @classmethod
    def _coerce_experience(cls, data: Mapping[str, Any]) -> Experience:
        kind = ExperienceKind(str(data.get("kind") or ExperienceKind.EVIDENCE.value))
        return Experience(
            experience_id=str(data.get("experience_id") or ""),
            episode_id=str(data.get("episode_id") or ""),
            kind=kind,
            source=str(data.get("source") or ""),
            source_ref=str(data.get("source_ref") or ""),
            detail=str(data.get("detail") or ""),
            payload=dict(data.get("payload") or {}),
            created_at=str(data.get("created_at") or ""),
        )

    @staticmethod
    def _row_to_experience(row: sqlite3.Row) -> Experience:
        return Experience(
            experience_id=row["experience_id"],
            episode_id=row["episode_id"],
            kind=ExperienceKind(row["kind"]),
            source=row["source"],
            source_ref=row["source_ref"],
            detail=row["detail"],
            payload=json.loads(row["payload_json"] or "{}"),
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_prediction(row: sqlite3.Row) -> PredictionRecord:
        return PredictionRecord(
            prediction_id=row["prediction_id"],
            episode_id=row["episode_id"],
            model_name=row["model_name"],
            version=row["version"],
            target=row["target"],
            subject=row["subject"],
            predicted=float(row["predicted"]),
            actual=None if row["actual"] is None else float(row["actual"]),
            created_at=row["created_at"],
            shadow=bool(row["shadow"]),
        )

    @staticmethod
    def _row_to_model_version(row: sqlite3.Row) -> ModelVersion:
        return ModelVersion(
            model_name=row["model_name"],
            version=row["version"],
            status=row["status"],
            implementation=row["implementation"],
            artifact=json.loads(row["artifact_json"] or "{}"),
            metrics=json.loads(row["metrics_json"] or "{}"),
            created_at=row["created_at"],
            promoted_at=row["promoted_at"],
            promoted_by=row["promoted_by"],
            retired_reason=row["retired_reason"],
        )

    @staticmethod
    def _row_to_benchmark(row: sqlite3.Row) -> BenchmarkResult:
        return BenchmarkResult(
            benchmark_id=row["benchmark_id"],
            model_name=row["model_name"],
            version=row["version"],
            dataset=json.loads(row["dataset_json"] or "{}"),
            metrics=json.loads(row["metrics_json"] or "{}"),
            created_by=row["created_by"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_preference(row: sqlite3.Row) -> PreferencePair:
        return PreferencePair(
            pair_id=row["pair_id"],
            episode_id=row["episode_id"],
            target=row["target"],
            chosen=row["chosen"],
            rejected=row["rejected"],
            context=json.loads(row["context_json"] or "{}"),
            evidence=tuple(json.loads(row["evidence_json"] or "[]")),
            weight=float(row["weight"]),
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_cognition_application(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "application_id": row["application_id"],
            "run_id": row["run_id"],
            "subject": row["subject"],
            "kind": row["kind"],
            "advised": row["advised"],
            "actual": row["actual"],
            "outcome": row["outcome"],
            "note": row["note"],
            "created_at": row["created_at"],
        }


__all__ = [
    "LearningStore",
    "default_db_path",
    "Application",
    "BenchmarkResult",
    "Episode",
    "Experience",
    "Lesson",
    "ModelVersion",
    "Observation",
    "PredictionRecord",
    "PreferencePair",
]
