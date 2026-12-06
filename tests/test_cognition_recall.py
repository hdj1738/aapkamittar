"""The recall@k benchmark: honest scoring over one shared candidate set.

The three retrieval paths (token overlap, batch embedding, durable vector
index) are scored against the same episodes and the same candidate list, so
the comparison is apples-to-apples: a query is an episode's own request and it
counts as a hit when that episode's key lands in the path's top-k.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, List, Optional, Sequence
from unittest import mock

from orchestrator.learning.cli import main
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import Episode, EpisodeOutcome
from orchestrator.learning.recall import RecallBenchmark
from orchestrator.learning.store import LearningStore
from orchestrator.learning.vector import DurableVectorIndex

_DIMS = 8


class TokenHashProvider:
    """Deterministic offline embeddings: one-hot over hashed tokens, 8 dims.

    Texts sharing words cluster (paraphrases); a strictly more verbose text
    has a strictly lower cosine against a contained query — the property the
    token path cannot express and the vector path can.
    """

    def __init__(self) -> None:
        self.calls: List[int] = []

    def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        self.calls.append(len(texts))
        vectors = []
        for text in texts:
            vector = [0.0] * _DIMS
            for token in text.lower().split():
                slot = int(hashlib.sha256(token.encode("utf-8")).hexdigest(), 16) % _DIMS
                vector[slot] = 1.0
            vectors.append(vector)
        return vectors


def _episode(episode_id: str, run_id: str, request: str) -> Episode:
    return Episode(
        episode_id=episode_id,
        run_id=run_id,
        task_id=None,
        kind="run",
        outcome=EpisodeOutcome.SUCCESS,
        signature=f"sig:{run_id}",
        summary=request[:40],
        role="frontend_engineer",
        model_alias="simple-fast",
        domain_pack="software",
        request=request,
        metrics={},
        context={},
        created_at="",
    )


class RecallBenchmarkTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))

    def tearDown(self) -> None:
        self.store.close()

    def _memory(self, provider: Any = None) -> MemoryCore:
        if provider is None:
            return MemoryCore(self.store)
        return MemoryCore(
            self.store,
            embedding_provider=provider,
            vector_index=DurableVectorIndex(self.store),
        )

    def test_vector_path_beats_token_path_on_paraphrases(self) -> None:
        # Five candidates tie at token score 3 (each contains alpha/beta/gamma);
        # ties break by key ascending, so the relevant episode — the exact
        # match, by design holding the largest key — falls outside top-3.
        # The vector path scores the exact match at cosine 1.0, above every
        # superset, so its top-k contains the relevant key.
        self.store.upsert_episode(_episode("EPI-zzz1", "RUN-1", "alpha beta gamma"))
        self.store.upsert_episode(_episode("EPI-aaa1", "RUN-2", "alpha beta gamma delta"))
        for index in range(3):
            episode_id = f"EPI-f0{index}"
            self.store.upsert_episode(
                _episode(episode_id, f"RUN-F{index}", f"alpha beta gamma filler{index}")
            )
        provider = TokenHashProvider()
        memory = self._memory(provider)
        memory.index()
        report = RecallBenchmark(memory).run(k=3, limit=10)
        token = report["paths"]["token"]
        vector = report["paths"]["vector"]
        self.assertGreaterEqual(vector["recall"], token["recall"])
        self.assertGreater(vector["recall"], token["recall"])

    def test_empty_memory_reports_zeros(self) -> None:
        provider = TokenHashProvider()
        report = RecallBenchmark(self._memory(provider)).run(k=5, limit=10)
        self.assertEqual(report["n"], 0)
        for name in ("token", "embedding", "vector"):
            self.assertEqual(report["paths"][name], {"hits": 0, "recall": 0.0})
        self.assertEqual(report["queries"], [])

    def test_recall_is_one_when_candidates_fit_under_k(self) -> None:
        self.store.upsert_episode(_episode("EPI-1", "RUN-1", "alpha beta gamma"))
        self.store.upsert_episode(_episode("EPI-2", "RUN-2", "delta epsilon zeta"))
        provider = TokenHashProvider()
        memory = self._memory(provider)
        memory.index()
        report = RecallBenchmark(memory).run(k=50, limit=10)
        for name in ("token", "embedding", "vector"):
            self.assertEqual(report["paths"][name]["recall"], 1.0)

    def test_no_provider_reports_zeros_without_raising(self) -> None:
        self.store.upsert_episode(_episode("EPI-1", "RUN-1", "alpha beta gamma"))
        report = RecallBenchmark(self._memory()).run(k=5, limit=10)
        self.assertEqual(report["paths"]["embedding"], {"hits": 0, "recall": 0.0})
        self.assertEqual(report["paths"]["vector"], {"hits": 0, "recall": 0.0})
        self.assertEqual(report["paths"]["token"]["recall"], 1.0)

    def test_report_shape_is_stable(self) -> None:
        self.store.upsert_episode(_episode("EPI-1", "RUN-1", "alpha beta gamma"))
        provider = TokenHashProvider()
        memory = self._memory(provider)
        memory.index()
        report = RecallBenchmark(memory).run(k=3, limit=10)
        self.assertEqual(set(report), {"k", "n", "paths", "queries"})
        self.assertEqual(set(report["paths"]), {"token", "embedding", "vector"})
        for stats in report["paths"].values():
            self.assertEqual(set(stats), {"hits", "recall"})
        self.assertEqual(report["k"], 3)
        for row in report["queries"]:
            self.assertEqual(set(row["hits"]), {"token", "embedding", "vector"})

    def test_cli_recall_emits_json(self) -> None:
        self.store.upsert_episode(_episode("EPI-1", "RUN-1", "alpha beta gamma"))
        with mock.patch.dict(os.environ):
            os.environ.pop("LEARNING_EMBEDDING_MODEL", None)
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = main(["--state-dir", self._dir.name, "recall", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(buffer.getvalue())
        self.assertEqual(set(report), {"k", "n", "paths", "queries"})
        self.assertEqual(set(report["paths"]), {"token", "embedding", "vector"})


if __name__ == "__main__":
    unittest.main()
