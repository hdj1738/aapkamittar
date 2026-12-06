"""The durable vector index: cosine ranking, persistence, rebuilds, safety.

``DurableVectorIndex`` keeps vectors inside the store's ``learning.db``
(invariant 2: no second authoritative store) as fp32-packed BLOBs beside the
JSON payload, with the same cosine scoring the in-process index uses. The
project's Python runtime cannot load SQLite extensions (python.org macOS
build without loadable-extension support), so this packed-BLOB index is the
durable backend that works there — no optional package is involved.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from typing import List, Sequence, Tuple

from orchestrator.learning.models import Lesson, LessonOrigin, LessonStatus
from orchestrator.learning.store import LearningStore
from orchestrator.learning.vector import DurableVectorIndex, VectorUnavailable


class DurableVectorIndexTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = str(Path(self._dir.name) / "learning.db")
        self.store = LearningStore(self.path)
        self.index = DurableVectorIndex(self.store)

    def tearDown(self) -> None:
        self.store.close()

    def test_upsert_and_search_ranks_by_cosine(self) -> None:
        self.index.upsert(
            ["a", "b", "c"],
            [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.9, 0.1, 0.0]],
            [{"text": "a"}, {"text": "b"}, {"text": "c"}],
        )
        hits = self.index.search([1.0, 0.0, 0.0], limit=3)
        self.assertEqual(hits[0][0], "a")
        self.assertGreater(hits[0][1], hits[1][1])
        self.assertEqual(len(hits), 3)

    def test_index_is_durable_across_reopen(self) -> None:
        self.index.upsert(["a"], [[0.5, 0.5]], [{"text": "a"}])
        self.store.close()
        reopened = LearningStore(self.path)
        try:
            fresh = DurableVectorIndex(reopened)
            hits = fresh.search([0.5, 0.5], limit=5)
            self.assertEqual([key for key, _ in hits], ["a"])
            self.assertEqual(fresh.count(), 1)
        finally:
            reopened.close()

    def test_upsert_replaces_existing_key(self) -> None:
        self.index.upsert(["a", "b"], [[1.0, 0.0], [0.0, 1.0]], [{"n": 1}, {"n": 2}])
        self.index.upsert(["a"], [[0.0, 1.0]], [{"n": 3}])
        self.assertEqual(self.index.count(), 2)
        hits = self.index.search([0.0, 1.0], limit=2)
        self.assertEqual(hits[0][0], "a")

    def test_dimension_change_rebuilds_index(self) -> None:
        self.index.upsert(["a"], [[1.0, 0.0, 0.0, 0.0]], [{"text": "a"}])
        self.index.upsert(["b"], [[1.0] * 8], [{"text": "b"}])
        hits = self.index.search([1.0] * 8, limit=5)
        self.assertEqual([key for key, _ in hits], ["b"])
        self.assertEqual(self.index.dimension(), 8)

    def test_concurrent_upserts_lose_no_rows(self) -> None:
        errors: List[BaseException] = []

        def worker(offset: int) -> None:
            try:
                for i in range(25):
                    key = f"k{offset}-{i}"
                    self.index.upsert([key], [[float(offset), float(i)]], [{"key": key}])
            except BaseException as exc:  # noqa: BLE001 - surfaced via assert
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(offset,)) for offset in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.index.count(), 50)

    def test_search_respects_limit_and_key_ties(self) -> None:
        self.index.upsert(
            ["b", "a"],
            [[1.0, 0.0], [1.0, 0.0]],
            [{"text": "b"}, {"text": "a"}],
        )
        hits: Sequence[Tuple[str, float]] = self.index.search([1.0, 0.0], limit=1)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][0], "a")

    def test_search_with_a_foreign_dimension_raises(self) -> None:
        self.index.upsert(["a"], [[1.0, 0.0]], [{"text": "a"}])
        with self.assertRaises(VectorUnavailable):
            self.index.search([1.0, 0.0, 0.0])

    def test_invalid_table_name_is_rejected(self) -> None:
        with self.assertRaises(VectorUnavailable):
            DurableVectorIndex(self.store, table="cognition vectors; DROP")

    def test_drop_clears_every_key(self) -> None:
        self.index.upsert(["a", "b"], [[1.0, 0.0], [0.0, 1.0]], [{}, {}])
        self.index.drop()
        self.assertEqual(self.index.count(), 0)
        self.assertEqual(self.index.search([1.0, 0.0], limit=5), [])

    def test_each_row_keeps_its_own_payload_and_model(self) -> None:
        self.index.upsert(
            ["a", "b"],
            [[1.0, 0.0], [0.0, 1.0]],
            [{"key": "a", "text": "first", "model": "m-one"}, {"key": "b", "text": "second"}],
        )
        rows = {
            row["key"]: (row["model"], row["payload_json"])
            for row in self.store._conn.execute(
                "SELECT key, model, payload_json FROM cognition_vectors ORDER BY key"
            ).fetchall()
        }
        self.assertEqual(rows["a"][0], "m-one")
        self.assertEqual(json.loads(rows["a"][1])["text"], "first")
        self.assertEqual(rows["b"][0], "")
        self.assertEqual(json.loads(rows["b"][1])["text"], "second")


class PhaseOneMigrationTest(unittest.TestCase):
    """Review Focus: a pre-phase-2 ``learning.db`` gains the table on open."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = str(Path(self._dir.name) / "learning.db")
        store = LearningStore(self.path)
        store.insert_lesson(
            Lesson(
                lesson_id="",
                situation="old row",
                recommended_action="keep",
                signature="old:sig",
                status=LessonStatus.VALIDATED,
                origin=LessonOrigin.HUMAN_CONFIRMED,
                confidence=0.9,
                sample_size=3,
                evidence_runs=("RUN-OLD",),
                scope="",
                not_applicable_when="",
                limitations="",
                created_at="",
                updated_at="",
            )
        )
        store.close()
        # Simulate the phase-1 schema: the vector table does not exist yet.
        conn = sqlite3.connect(self.path)
        conn.execute("DROP TABLE cognition_vectors")
        conn.commit()
        conn.close()

    def test_reopen_adds_the_vector_table_and_keeps_legacy_rows(self) -> None:
        store = LearningStore(self.path)
        try:
            index = DurableVectorIndex(store)
            index.upsert(["k"], [[1.0, 0.0]], [{"key": "k"}])
            legacy = store._conn.execute(
                "SELECT COUNT(*) FROM learning_lessons WHERE signature = 'old:sig'"
            ).fetchone()[0]
            self.assertEqual(legacy, 1)
            self.assertEqual(index.count(), 1)
            self.assertEqual([key for key, _ in index.search([1.0, 0.0])], ["k"])
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
