"""MemoryCore: three memory kinds, real base rates, retrieval fallbacks.

The exit gate this file enforces: retrieval NEVER returns a non-validated
lesson, and nothing here calls the network.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import List, Optional, Sequence

from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import (
    Episode,
    EpisodeOutcome,
    Experience,
    ExperienceKind,
    Lesson,
    LessonStatus,
    MemoryKind,
    new_lesson_id,
)
from orchestrator.learning.store import LearningStore


def _episode(**kwargs) -> Episode:
    base = dict(
        episode_id="",
        run_id="TASK-20261206000000-AAAAAA",
        task_id=None,
        kind="run",
        outcome=EpisodeOutcome.SUCCESS,
        signature="run:verified_success",
        summary="one task, verified",
        role="qa_engineer",
        model_alias="moderate-standard",
        domain_pack="software",
        request="fix the failing tests",
        metrics={"tasks": 1, "attempts": 1, "rework": 0, "files": 3},
        context={},
        created_at="",
    )
    base.update(kwargs)
    return Episode(**base)  # type: ignore[arg-type]


def _experience(episode_id: str, kind: ExperienceKind, detail: str) -> Experience:
    return Experience(
        experience_id="",
        episode_id=episode_id,
        kind=kind,
        source="subtask",
        source_ref="T1",
        detail=detail,
        payload={},
        created_at="",
    )


class FakeProvider:
    """Deterministic embeddings: the query token 'fixing' pulls near item A."""

    def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        rows: List[List[float]] = []
        for text in texts:
            rows.append([1.0, 0.0] if "fixing" in text else [0.0, 1.0])
        return rows


class MemoryCoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.memory = MemoryCore(self.store)

    def _lesson(
        self,
        *,
        situation: str,
        signature: str,
        status: LessonStatus = LessonStatus.VALIDATED,
    ) -> None:
        self.store.insert_lesson(
            Lesson(
                lesson_id=new_lesson_id(),
                situation=situation,
                recommended_action="act on it",
                signature=signature,
                status=status,
                evidence_runs=("TASK-1", "TASK-2"),
                confidence=0.5,
                sample_size=2,
            )
        )

    # ------------------------------------------------------------- three kinds
    def test_three_memory_kinds_return_distinct_types(self) -> None:
        episode = self.memory.remember(
            _episode(),
            [_experience("", ExperienceKind.SUCCESS, "wrote the fix")],
        )
        self.assertTrue(self.memory.episodes())
        self.assertEqual(self.memory.episode(episode.episode_id).signature, "run:verified_success")
        self.assertEqual(len(self.memory.experiences(episode.episode_id)), 1)
        facts = self.memory.semantic_memory()
        self.assertTrue(all(hasattr(item, "statement") for item in facts))
        strategies = self.memory.procedural_memory()
        self.assertTrue(all(hasattr(item, "steps") for item in strategies))
        kinds = {MemoryKind.EPISODIC, MemoryKind.SEMANTIC, MemoryKind.PROCEDURAL}
        self.assertEqual(len(kinds), 3)

    def test_semantic_memory_ignores_proposed_lessons(self) -> None:
        self._lesson(situation="validated one", signature="qa_reject:tests_failed")
        self._lesson(
            situation="proposed only", signature="plan_rework", status=LessonStatus.PROPOSED
        )
        facts = self.memory.semantic_memory()
        statements = [item.statement for item in facts if item.source == "lesson"]
        self.assertEqual(statements, ["validated one"])

    def test_signature_statistic_is_a_real_base_rate(self) -> None:
        for index in range(3):
            self.store.upsert_episode(
                _episode(run_id=f"TASK-OK-{index}", outcome=EpisodeOutcome.SUCCESS)
            )
        self.store.upsert_episode(_episode(run_id="TASK-BAD", outcome=EpisodeOutcome.FAILED))
        facts = [
            item
            for item in self.memory.semantic_memory(signature="run:verified_success")
            if item.source == "signature_statistics"
        ]
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0].sample_size, 4)
        self.assertAlmostEqual(facts[0].confidence, 0.75)
        self.assertIn("3 successes / 4 episodes", facts[0].statement)

    def test_procedural_traces_come_from_successful_episodes(self) -> None:
        good = self.memory.remember(
            _episode(run_id="TASK-GOOD"),
            [_experience("", ExperienceKind.SUCCESS, "added the regression test")],
        )
        bad = self.memory.remember(
            _episode(run_id="TASK-BAD", outcome=EpisodeOutcome.FAILED),
            [_experience("", ExperienceKind.SUCCESS, "should not become a trace")],
        )
        strategies = self.memory.procedural_memory()
        runs = {item.evidence_runs[0] for item in strategies if item.evidence_runs}
        self.assertIn("TASK-GOOD", runs)
        self.assertNotIn("TASK-BAD", runs)
        self.assertEqual(
            self.memory.experiences(bad.episode_id)[0].detail, "should not become a trace"
        )
        self.assertEqual(self.memory.episode(good.episode_id).run_id, "TASK-GOOD")

    # ---------------------------------------------------------------- retrieval
    def test_retrieve_falls_back_to_token_matching_without_a_provider(self) -> None:
        self._lesson(situation="tests failed", signature="qa_reject:tests_failed")
        result = self.memory.retrieve("tests failed in the suite")
        self.assertEqual(result.source, "token")
        self.assertTrue(result.fallback)
        self.assertTrue(result.items)

    def test_retrieve_never_returns_a_non_validated_lesson(self) -> None:
        self._lesson(
            situation="tests failed",
            signature="plan_rework",
            status=LessonStatus.PROPOSED,
        )
        self._lesson(
            situation="split the task first",
            signature="plan_rework",
            status=LessonStatus.VALIDATED,
        )
        episode = self.memory.remember(
            _episode(), [_experience("", ExperienceKind.SUCCESS, "tests passed after fixing")]
        )
        self.assertTrue(episode.episode_id)
        result = self.memory.retrieve("tests failed")
        self.assertTrue(result.items, "token fallback must return something for this query")
        for item in result.items:
            if isinstance(item, Lesson):
                self.assertIs(item.status, LessonStatus.VALIDATED)
            statement = getattr(item, "statement", "")
            self.assertNotEqual(statement, "tests failed")

    def test_retrieve_uses_the_embedding_provider_when_supplied(self) -> None:
        self._lesson(situation="tests failed", signature="qa_reject:tests_failed")
        self._lesson(situation="fixing flaky timeouts", signature="flake:timeouts")
        memory = MemoryCore(self.store, embedding_provider=FakeProvider())
        result = memory.retrieve("fixing the durations")
        self.assertEqual(result.source, "embedding")
        self.assertFalse(result.fallback)
        self.assertTrue(result.items)

    # ----------------------------------------------------------------- features
    def test_features_are_deterministic_and_explainable(self) -> None:
        episode = self.memory.remember(
            _episode(),
            [
                _experience("", ExperienceKind.SUCCESS, "one"),
                _experience("", ExperienceKind.FAILURE, "two"),
                _experience("", ExperienceKind.CORRECTION, "three"),
            ],
        )
        experiences = self.memory.experiences(episode.episode_id)
        first = self.memory.features(episode, experiences)
        second = self.memory.features(episode, experiences)
        self.assertEqual(first, second)
        self.assertIsInstance(first, dict)
        for key, value in first.items():
            self.assertIsInstance(key, str)
            self.assertIsInstance(value, float)
        self.assertIn("outcome_success", first)
        self.assertIn("experience_total", first)
        self.assertEqual(first["experience_total"], 3.0)
        self.assertEqual(first["failure_experience_count"], 1.0)
        self.assertEqual(first["outcome_success"], 1.0)


if __name__ == "__main__":
    unittest.main()
