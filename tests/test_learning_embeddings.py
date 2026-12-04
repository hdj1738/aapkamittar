"""Tests for learning step 3: semantic retrieval, env-gated, never authoritative."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, List, Tuple
from unittest.mock import patch

from orchestrator.learning.embeddings import embed_texts, rank_lessons
from orchestrator.learning.engine import LearningEngine
from orchestrator.learning.models import Lesson, LessonStatus
from orchestrator.learning.store import LearningStore

_MODEL_ENV = "LEARNING_EMBEDDING_MODEL"


class _EnvGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._env_backup = {
            key: os.environ.get(key)
            for key in (_MODEL_ENV, "LEARNING_EMBEDDING_THRESHOLD")
        }
        os.environ.pop(_MODEL_ENV, None)
        os.environ.pop("LEARNING_EMBEDDING_THRESHOLD", None)

    def tearDown(self) -> None:
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _lesson(lesson_id: str, situation: str, status: LessonStatus = LessonStatus.VALIDATED) -> Lesson:
    return Lesson(
        lesson_id=lesson_id,
        situation=situation,
        recommended_action=f"action_{lesson_id}",
        signature=f"sig_{lesson_id}",
        status=status,
    )


def _fresh_engine(test: unittest.TestCase, tmpdir: str) -> LearningEngine:
    store = LearningStore(str(Path(tmpdir) / "learning.db"))
    test.addCleanup(store.close)
    return LearningEngine(store)


class TestFeatureOffByDefault(_EnvGuard):
    """With no LEARNING_EMBEDDING_MODEL, retrieval is byte-identical to legacy."""

    def test_legacy_order_unchanged_when_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            engine = _fresh_engine(self, tmpdir)
            near = _lesson("LES-NEAR", "alpha beta gamma delta")
            far = _lesson("LES-FAR", "alpha")
            engine.store.insert_lesson(near)
            engine.store.insert_lesson(far)

            with patch(
                "orchestrator.learning.embeddings.embed_texts",
                side_effect=AssertionError("provider must not be called when off"),
            ):
                matches = engine.retrieve(
                    "alpha beta gamma delta epsilon", "RUN-OFF", role="planner"
                )
            self.assertEqual([m[0].lesson_id for m in matches], ["LES-NEAR", "LES-FAR"])

    def test_embed_texts_returns_none_when_unset(self) -> None:
        self.assertIsNone(embed_texts(["hello world"], model=None))


class TestRankLessonsPure(unittest.TestCase):
    """rank_lessons computes real cosine similarity, threshold-floored."""

    def test_cosine_above_threshold_promotes(self) -> None:
        strong = _lesson("LES-STRONG", "s")
        weak = _lesson("LES-WEAK", "s")
        candidates: List[Tuple[Any, float]] = [(strong, 0.0), (weak, 0.5)]
        # unit vectors: query [1,0]; LES-STRONG at cosine exactly 0.9, LES-WEAK at 0.1
        result = rank_lessons(
            [1.0, 0.0],
            candidates,
            [[0.9, (1 - 0.81) ** 0.5], [0.1, (1 - 0.01) ** 0.5]],
            threshold=0.72,
        )
        self.assertEqual(result[0][0].lesson_id, "LES-STRONG")
        self.assertAlmostEqual(result[0][1], 0.9, places=5)
        # below-threshold cosine keeps the token score
        self.assertEqual(result[1][1], 0.5)

    def test_threshold_boundary(self) -> None:
        lesson = _lesson("LES-T", "s")
        at_threshold = rank_lessons(
            [1.0, 0.0], [(lesson, 0.3)], [[0.72, (1 - 0.72**2) ** 0.5]], threshold=0.72
        )
        self.assertAlmostEqual(at_threshold[0][1], 0.72, places=5)
        below = rank_lessons(
            [1.0, 0.0], [(lesson, 0.3)], [[0.72, 0.8]], threshold=0.72
        )
        self.assertEqual(below[0][1], 0.3)

    def test_tie_breaks_by_lesson_id(self) -> None:
        a = _lesson("LES-B", "s")
        b = _lesson("LES-A", "s")
        result = rank_lessons(None, [(a, 2.0), (b, 2.0)])
        self.assertEqual([item[0].lesson_id for item in result], ["LES-A", "LES-B"])

    def test_missing_lesson_vector_scores_zero(self) -> None:
        lesson = _lesson("LES-NOVEC", "s")
        result = rank_lessons(
            [1.0, 0.0], [(lesson, 1.0)], [None], threshold=0.72
        )
        self.assertEqual(result[0][1], 1.0)


class TestGatewayFailureFallsBack(_EnvGuard):
    """Provider failure falls back to token matching and fires on_fallback once."""

    def test_fallback_keeps_legacy_order_and_calls_back(self) -> None:
        os.environ[_MODEL_ENV] = "groq/test"
        with tempfile.TemporaryDirectory() as tmpdir:
            engine = _fresh_engine(self, tmpdir)
            near = _lesson("LES-NEAR", "alpha beta gamma")
            far = _lesson("LES-FAR", "alpha")
            engine.store.insert_lesson(near)
            engine.store.insert_lesson(far)

            seen: List[str] = []
            with patch(
                "orchestrator.learning.embeddings.embed_texts", return_value=None
            ):
                matches = engine.retrieve(
                    "alpha beta gamma",
                    "RUN-FAIL",
                    role="planner",
                    on_fallback=seen.append,
                )
            self.assertEqual([m[0].lesson_id for m in matches], ["LES-NEAR", "LES-FAR"])
            self.assertEqual(len(seen), 1)
            self.assertIn("learning_retrieval_fallback", seen[0])


class TestCacheReuse(_EnvGuard):
    """Embeddings are cached per text hash; a repeat retrieval makes no new call."""

    def test_second_retrieval_hits_cache(self) -> None:
        os.environ[_MODEL_ENV] = "groq/test"
        calls = {"count": 0, "texts": []}

        def fake_embed(texts, model=None):
            calls["count"] += 1
            calls["texts"].extend(texts)
            return [[1.0, 0.0] for _ in texts]

        with tempfile.TemporaryDirectory() as tmpdir:
            engine = _fresh_engine(self, tmpdir)
            lesson = _lesson("LES-CACHED", "needs rework before review")
            engine.store.insert_lesson(lesson)

            with patch(
                "orchestrator.learning.embeddings.embed_texts",
                side_effect=fake_embed,
            ):
                engine.retrieve("a task that needs rework before review", "RUN-1")
                self.assertEqual(calls["count"], 1)
                engine.retrieve("a task that needs rework before review", "RUN-2")
                self.assertEqual(calls["count"], 1)  # cache hit, no new call

            # the cache row really is in the learning_embeddings table:
            # the cached text is the lesson's situation + " " + scope
            import hashlib

            cached_text = "needs rework before review " + ""
            row = engine.store.cached_embedding(
                hashlib.sha256(cached_text.encode("utf-8")).hexdigest()
            )
            self.assertIsNotNone(row)
            self.assertEqual(len(row), 2)


class TestOnlyValidatedReturned(_EnvGuard):
    """Semantic retrieval never promotes a proposed lesson."""

    def test_validated_only_with_embeddings_on(self) -> None:
        os.environ[_MODEL_ENV] = "groq/test"
        with tempfile.TemporaryDirectory() as tmpdir:
            engine = _fresh_engine(self, tmpdir)
            proposed = _lesson("LES-PROPOSED", "needs rework before review", LessonStatus.PROPOSED)
            validated = _lesson("LES-VALIDATED", "needs rework before review", LessonStatus.VALIDATED)
            engine.store.insert_lesson(proposed)
            engine.store.insert_lesson(validated)

            with patch(
                "orchestrator.learning.embeddings.embed_texts",
                return_value=[[1.0, 0.0]],
            ):
                matches = engine.retrieve(
                    "a task that needs rework before review", "RUN-V", limit=5
                )
            ids = [lesson.lesson_id for lesson, _ in matches]
            self.assertIn("LES-VALIDATED", ids)
            self.assertNotIn("LES-PROPOSED", ids)


class TestGatewayShape(unittest.TestCase):
    """embed_texts parses the gateway response shape and fails soft."""

    def setUp(self) -> None:
        os.environ[_MODEL_ENV] = "groq/test"
        self.addCleanup(os.environ.pop, _MODEL_ENV, None)
        from orchestrator.models import routing_module

        self.gateway = routing_module()
        self._patcher = patch.object(self.gateway, "litellm_embedding")
        self.fake = self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def test_parses_data_shape(self) -> None:
        self.fake.return_value = {"data": [{"embedding": [0.25, -0.5]}]}
        self.assertEqual(embed_texts(["hello"]), [[0.25, -0.5]])

    def test_gateway_exception_returns_none(self) -> None:
        self.fake.side_effect = RuntimeError("quota exceeded")
        self.assertIsNone(embed_texts(["hello"]))

    def test_wrong_length_returns_none(self) -> None:
        self.fake.return_value = {"data": [{"embedding": [1.0]}, {"embedding": [1.0]}]}
        self.assertIsNone(embed_texts(["only one text"]))


if __name__ == "__main__":
    unittest.main()