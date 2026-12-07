"""The embedding/vector abstraction: protocols, a local index, safe fallbacks.

Optional adapters (Sentence-Transformers, Qdrant) must never import their
heavy dependency at module load, and must report a clear error when the
package is absent.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from unittest import mock

from orchestrator.learning import embeddings as embeddings_module
from orchestrator.learning.vector import (
    EmbeddingProvider,
    LiteLLMEmbeddingProvider,
    LocalVectorIndex,
    QdrantVectorIndex,
    SentenceTransformersProvider,
    VectorIndex,
    VectorUnavailable,
)


class FakeProvider:
    """A minimal provider satisfying the EmbeddingProvider protocol."""

    def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        return [[float(len(text)), 1.0] for text in texts]


class FakeIndex:
    """A minimal index satisfying the VectorIndex protocol."""

    def __init__(self) -> None:
        self.rows: Dict[str, Any] = {}

    def upsert(self, keys, vectors, payloads) -> None:
        for key, vector, payload in zip(keys, vectors, payloads, strict=False):
            self.rows[key] = (vector, payload)

    def search(self, vector, *, limit: int = 10) -> List[Tuple[str, float]]:
        return [(key, float(len(vector))) for key in list(self.rows)[: max(1, limit)]]


class VectorAbstractionTest(unittest.TestCase):
    def test_protocols_are_satisfied_by_a_fake_provider(self) -> None:
        self.assertIsInstance(FakeProvider(), EmbeddingProvider)
        self.assertIsInstance(FakeIndex(), VectorIndex)
        provider: EmbeddingProvider = FakeProvider()
        self.assertEqual(provider.embed_texts(["ab", "abc"]), [[2.0, 1.0], [3.0, 1.0]])

    def test_unconfigured_litellm_provider_returns_none_without_raising(self) -> None:
        provider = LiteLLMEmbeddingProvider()
        with mock.patch.object(embeddings_module, "embed_texts", return_value=None):
            self.assertIsNone(provider.embed_texts(["anything"]))

    def test_litellm_provider_delegates_to_the_existing_gateway(self) -> None:
        provider = LiteLLMEmbeddingProvider()
        with unittest.mock.patch.object(
            embeddings_module, "embed_texts", return_value=[[0.1, 0.2]]
        ) as spy:
            result = provider.embed_texts(["hello"])
        spy.assert_called_once()
        self.assertEqual(result, [[0.1, 0.2]])

    def test_local_index_ranks_by_cosine(self) -> None:
        index = LocalVectorIndex()
        index.upsert(
            ["a", "b"],
            [[1.0, 0.0], [0.0, 1.0]],
            [{"text": "a"}, {"text": "b"}],
        )
        hits = index.search([0.9, 0.1], limit=2)
        self.assertEqual(hits[0][0], "a")
        self.assertGreater(hits[0][1], hits[1][1])

    def test_sentence_transformers_adapter_reports_unavailable_when_not_installed(
        self,
    ) -> None:
        adapter = SentenceTransformersProvider()
        with self.assertRaises(VectorUnavailable) as caught:
            adapter.embed_texts(["hi"])
        self.assertIn("sentence-transformers", str(caught.exception))

    def test_qdrant_adapter_reports_unavailable_when_not_installed(self) -> None:
        adapter = QdrantVectorIndex()
        with self.assertRaises(VectorUnavailable) as caught:
            adapter.upsert(["k"], [[1.0]], [{"x": 1}])
        self.assertIn("qdrant-client", str(caught.exception))

    def test_optional_adapters_are_not_imported_at_module_import(self) -> None:
        # Run in a fresh interpreter: the in-process check this replaced passed
        # for years only because the packages were absent from the venv. Now
        # that the optional neural stack is installed, any earlier test that
        # legitimately imports torch leaves it in sys.modules; what actually
        # matters is that importing the module pulls in no heavy dependency.
        repo_root = Path(__file__).resolve().parents[1]
        probe = (
            "import sys; import orchestrator.learning.vector; "
            "leaked = [n for n in ('qdrant_client', 'sentence_transformers',"
            " 'torch', 'trl', 'transformers') if n in sys.modules];"
            "print(','.join(leaked))"
        )
        done = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            cwd=str(repo_root),
            timeout=300,
        )
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertEqual(
            done.stdout.strip(),
            "",
            f"importing the vector module pulled optional adapters: {done.stdout}",
        )


if __name__ == "__main__":
    unittest.main()
