"""Live retrieval: the gateway alias, the vector path, and its fallbacks.

Embeddings stay default-off. With a provider and the durable index, ``retrieve``
answers from the index (one query embedding, no batch); a provider that fails,
an absent provider, or an absent index all fall back to the phase-1 paths —
token overlap last, never raising.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from unittest import mock

import yaml

from orchestrator.learning.cli import main
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import (
    Episode,
    EpisodeOutcome,
    Experience,
    ExperienceKind,
    Lesson,
    LessonOrigin,
    LessonStatus,
    new_experience_id,
)
from orchestrator.learning.store import LearningStore
from orchestrator.learning.vector import DurableVectorIndex

REPO_ROOT = Path(__file__).resolve().parents[1]


class FakeProvider:
    """Deterministic offline embeddings: one-hot token hashing, 16 dims.

    Cosine of two texts is then the share of their (hashed) tokens they
    hold in common, so a query containing a memory's words ranks that
    memory first — the property the vector path must preserve.
    """

    def __init__(self) -> None:
        self.calls: List[int] = []

    def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        self.calls.append(len(texts))
        return [self._vector(text) for text in texts]

    @staticmethod
    def _vector(text: str) -> List[float]:
        vector = [0.0] * 16
        for token in text.lower().split():
            slot = int(hashlib.sha256(token.encode("utf-8")).hexdigest(), 16) % 16
            vector[slot] = 1.0
        return vector


class BrokenProvider:
    def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        raise RuntimeError("ollama is down")


def _episode(**kwargs: Any) -> Episode:
    base = dict(
        episode_id="",
        run_id="RUN-1",
        task_id=None,
        kind="run",
        outcome=EpisodeOutcome.SUCCESS,
        signature="run:verified_success",
        summary="make a counter component",
        role="frontend_engineer",
        model_alias="simple-fast",
        domain_pack="software",
        request="Create a counter component with tests",
        metrics={"tasks": 1},
        context={},
        created_at="",
    )
    base.update(kwargs)
    return Episode(**base)  # type: ignore[arg-type]


def _lesson(**kwargs: Any) -> Lesson:
    base = dict(
        lesson_id="",
        situation="write failing tests first",
        recommended_action="start from a red test",
        signature="qa_reject:tests_missing",
        status=LessonStatus.PROPOSED,
        origin=LessonOrigin.HUMAN_CONFIRMED,
        confidence=0.5,
        sample_size=1,
        evidence_runs=(),
        scope="",
        not_applicable_when="",
        limitations="",
        created_at="",
        updated_at="",
    )
    base.update(kwargs)
    return Lesson(**base)  # type: ignore[arg-type]


def _memory(store: LearningStore, provider: Any = None) -> MemoryCore:
    return MemoryCore(
        store,
        embedding_provider=provider,
        vector_index=DurableVectorIndex(store) if provider is not None else None,
    )


class AliasConfigTest(unittest.TestCase):
    def test_alias_present_in_gateway_configs(self) -> None:
        config = yaml.safe_load((REPO_ROOT / "litellm" / "config.yaml").read_text())
        registry = yaml.safe_load((REPO_ROOT / "litellm" / "model_registry.yaml").read_text())
        entries = {m["model_name"]: m for m in config["model_list"]}
        self.assertIn("nomic-embed", entries)
        entry = entries["nomic-embed"]
        self.assertEqual(entry["litellm_params"]["model"], "ollama/nomic-embed-text")
        self.assertEqual(entry["litellm_params"]["api_base"], "http://127.0.0.1:11434")
        self.assertEqual(entry["model_info"]["provider"], "ollama")
        self.assertEqual(entry["model_info"]["cost_per_1k_tokens_usd"], 0.00)
        aliases = {m["alias"] for m in registry["models"]}
        self.assertIn("nomic-embed", aliases)
        registered = next(m for m in registry["models"] if m["alias"] == "nomic-embed")
        self.assertEqual(registered["model_id"], "nomic-embed-text")
        self.assertEqual(registered["cost_per_1k_tokens_usd"], 0.00)


class VectorRetrievalTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.store.upsert_episode(_episode())
        self.store.upsert_episode(
            _episode(
                run_id="RUN-2",
                signature="run:partial",
                summary="flaky websocket test",
                request="Stabilise the websocket reconnect test",
                outcome=EpisodeOutcome.PARTIAL,
            )
        )
        # A successful trace so procedural memory is non-empty too.
        self.store.insert_experience(
            Experience(
                experience_id=new_experience_id(),
                episode_id=self.store.episode_for_run("RUN-1").episode_id,
                kind=ExperienceKind.SUCCESS,
                source="run",
                source_ref="RUN-1",
                detail="added the counter component and its tests",
                payload={},
                created_at="",
            )
        )

    def tearDown(self) -> None:
        self.store.close()

    def test_retrieve_prefers_the_vector_index(self) -> None:
        provider = FakeProvider()
        memory = _memory(self.store, provider)
        self.assertTrue(memory.embedding_index_available())
        self.assertGreaterEqual(memory.index(), 2)
        calls_after_index = len(provider.calls)
        result = memory.retrieve("counter component with tests", limit=2)
        self.assertFalse(result.fallback)
        self.assertEqual(result.source, "embedding")
        # The index path embeds only the query, not the whole candidate batch.
        self.assertEqual(provider.calls[calls_after_index:], [1])
        top = result.items[0]
        run1_id = memory.episode_for_run("RUN-1").episode_id
        top_is_run1 = getattr(top, "episode_id", None) == run1_id or tuple(
            getattr(top, "evidence_runs", ())
        ) == ("RUN-1",)
        self.assertTrue(top_is_run1)

    def test_retrieve_falls_back_when_provider_fails(self) -> None:
        memory = _memory(self.store, BrokenProvider())
        result = memory.retrieve("counter component with tests", limit=2)
        self.assertEqual(result.source, "token")
        self.assertTrue(result.fallback)
        # Token overlap still answers from episode text; nothing raises.
        self.assertTrue(result.items)

    def test_index_is_idempotent(self) -> None:
        provider = FakeProvider()
        memory = _memory(self.store, provider)
        first = memory.index()
        first_hits = [
            key
            for key, _ in memory.vector_index.search(
                provider.embed_texts(["counter component with tests"])[0], limit=5
            )
        ]
        second = memory.index()
        second_hits = [
            key
            for key, _ in memory.vector_index.search(
                provider.embed_texts(["counter component with tests"])[0], limit=5
            )
        ]
        self.assertGreaterEqual(first, 2)
        self.assertEqual(second, first)
        self.assertEqual(first_hits, second_hits)

    def test_retrieve_never_returns_non_validated_lessons(self) -> None:
        self.store.insert_lesson(_lesson())
        provider = FakeProvider()
        memory = _memory(self.store, provider)
        memory.index()
        result = memory.retrieve("write failing tests first", limit=10)
        statements = [getattr(item, "statement", "") for item in result.items]
        for statement in statements:
            self.assertNotIn("write failing tests first", statement)

    def test_cli_retrieve_emits_json(self) -> None:
        import io
        from contextlib import redirect_stdout

        with mock.patch.dict(os.environ):
            os.environ.pop("LEARNING_EMBEDDING_MODEL", None)
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = main(
                    [
                        "--state-dir",
                        self._dir.name,
                        "retrieve",
                        "counter component with tests",
                        "--json",
                    ]
                )
        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue())
        self.assertIsInstance(payload, list)
        self.assertTrue(payload)
        for item in payload:
            self.assertIn(item["source"], {"embedding", "token"})


class AliasResolutionTest(unittest.TestCase):
    """The env value is an alias; the gateway call needs provider + params."""

    def test_alias_resolves_to_the_provider_qualified_model(self) -> None:
        from orchestrator.learning import embeddings as embeddings_module

        resolved, extra = embeddings_module.resolve_embedding_model("nomic-embed")
        self.assertEqual(resolved, "ollama/nomic-embed-text")
        self.assertEqual(extra.get("api_base"), "http://127.0.0.1:11434")

    def test_a_provider_qualified_model_passes_through_untouched(self) -> None:
        from orchestrator.learning import embeddings as embeddings_module

        resolved, extra = embeddings_module.resolve_embedding_model("ollama/nomic-embed-text")
        self.assertEqual(resolved, "ollama/nomic-embed-text")
        self.assertEqual(extra, {})

    def test_embed_texts_resolves_the_alias_before_calling_the_gateway(self) -> None:
        from orchestrator.learning import embeddings as embeddings_module
        from orchestrator.models import routing_module as real_routing

        sent: Dict[str, Any] = {}

        def fake_embedding(**params: Any) -> Dict[str, Any]:
            sent.update(params)
            return {"data": [{"embedding": [0.1, 0.2]}]}

        class FakeModule:
            litellm_embedding = staticmethod(fake_embedding)

        with mock.patch("orchestrator.models.routing_module", lambda: FakeModule()):
            with mock.patch.dict(os.environ, {"LEARNING_EMBEDDING_MODEL": "nomic-embed"}):
                vectors = embeddings_module.embed_texts(["hello"])
        self.assertEqual(vectors, [[0.1, 0.2]])
        self.assertEqual(sent["model"], "ollama/nomic-embed-text")
        self.assertEqual(sent["api_base"], "http://127.0.0.1:11434")
        self.assertIsNotNone(real_routing())


class AliasCacheRefreshTest(unittest.TestCase):
    """A config edit is picked up without a restart (deferred-minor fix)."""

    def test_alias_table_reloads_when_the_config_file_changes(self) -> None:
        import time

        from orchestrator.learning import embeddings as embeddings_module

        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.yaml"
            config.write_text(
                "model_list:\n"
                "  - model_name: first-alias\n"
                "    litellm_params:\n"
                "      model: ollama/first-model\n",
                encoding="utf-8",
            )
            original = embeddings_module._alias_config_path
            embeddings_module._alias_config_path = lambda: config
            try:
                resolved, _ = embeddings_module.resolve_embedding_model("first-alias")
                self.assertEqual(resolved, "ollama/first-model")
                time.sleep(0.01)
                config.write_text(
                    "model_list:\n"
                    "  - model_name: second-alias\n"
                    "    litellm_params:\n"
                    "      model: ollama/second-model\n",
                    encoding="utf-8",
                )
                resolved, _ = embeddings_module.resolve_embedding_model("second-alias")
                self.assertEqual(resolved, "ollama/second-model")
            finally:
                embeddings_module._alias_config_path = original  # type: ignore[method-assign]
                embeddings_module._ALIAS_CACHE = None


if __name__ == "__main__":
    unittest.main()
