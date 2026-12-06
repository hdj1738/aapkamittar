"""The durable vector index: cosine ranking, persistence, rebuilds, safety.

``DurableVectorIndex`` keeps vectors inside the store's ``learning.db``
(invariant 2: no second authoritative store) as fp32-packed BLOBs beside the
JSON payload, with the same cosine scoring the in-process index uses. The
project's Python runtime cannot load SQLite extensions (python.org macOS
build without loadable-extension support), so this packed-BLOB index is the
durable backend that works there — no optional package is involved.
"""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from typing import List, Sequence, Tuple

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


if __name__ == "__main__":
    unittest.main()
