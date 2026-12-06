"""The neural-model interfaces and their deterministic baselines.

A baseline is a real predictor with a real (small) algorithm, not a random
number generator: every number it returns is derived from recorded evidence
or from the documented prior.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from orchestrator.learning.interfaces import (
    ActionQualityEstimator,
    AgentToolSelector,
    BaselineActionQualityEstimator,
    BaselineAgentToolSelector,
    BaselineConfidenceEstimator,
    BaselineFailureClassifier,
    BaselineSuccessPredictor,
    ConfidenceEstimator,
    FailureClassifier,
    NeuralModel,
    SelectionCandidate,
    SelectionDecision,
    TaskSuccessPredictor,
    build_baseline_stack,
)
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import (
    Episode,
    EpisodeOutcome,
    Experience,
    ExperienceKind,
    FailureFamily,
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
        role="frontend_engineer",
        model_alias="moderate-standard",
        domain_pack="software",
        request="fix the failing tests",
        metrics={"tasks": 1},
        context={},
        created_at="",
    )
    base.update(kwargs)
    return Episode(**base)  # type: ignore[arg-type]


class InterfacesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.memory = MemoryCore(self.store)

    def _seed_signature(self, signature: str, successes: int, failures: int) -> None:
        for index in range(successes):
            self.store.upsert_episode(_episode(run_id=f"TASK-OK-{index}", signature=signature))
        for index in range(failures):
            self.store.upsert_episode(
                _episode(
                    run_id=f"TASK-BAD-{index}",
                    signature=signature,
                    outcome=EpisodeOutcome.FAILED,
                )
            )

    # ------------------------------------------------------------------ shapes
    def test_baseline_stack_satisfies_every_protocol(self) -> None:
        stack = build_baseline_stack(self.memory)
        self.assertEqual(
            sorted(stack),
            [
                "action_quality",
                "confidence_estimator",
                "failure_classifier",
                "task_success",
                "tool_selector",
            ],
        )
        self.assertIsInstance(stack["task_success"], TaskSuccessPredictor)
        self.assertIsInstance(stack["action_quality"], ActionQualityEstimator)
        self.assertIsInstance(stack["failure_classifier"], FailureClassifier)
        self.assertIsInstance(stack["tool_selector"], AgentToolSelector)
        self.assertIsInstance(stack["confidence_estimator"], ConfidenceEstimator)
        for model in stack.values():
            self.assertIsInstance(model, NeuralModel)
            self.assertIsInstance(model.name, str)
            self.assertIsInstance(model.version, str)

    # ------------------------------------------------------------- predictors
    def test_success_predictor_uses_signature_base_rate_and_prior(self) -> None:
        self._seed_signature("run:verified_success", 3, 1)
        predictor = BaselineSuccessPredictor(self.memory)
        rate = predictor.predict("fix the tests", {"signature": "run:verified_success"})
        self.assertAlmostEqual(rate, 0.75)
        unknown = predictor.predict("fix the tests", {"signature": "never:seen"})
        self.assertAlmostEqual(unknown, 0.5)
        no_signature = predictor.predict("fix the tests", {})
        self.assertAlmostEqual(no_signature, 0.5)

    def test_action_quality_estimator_is_an_experience_base_rate(self) -> None:
        episode = self.memory.remember(
            _episode(),
            [
                Experience(
                    experience_id="",
                    episode_id="",
                    kind=ExperienceKind.SUCCESS,
                    source="subtask",
                    source_ref="T1",
                    detail="wrote the component",
                    payload={},
                    created_at="",
                ),
                Experience(
                    experience_id="",
                    episode_id="",
                    kind=ExperienceKind.FAILURE,
                    source="subtask",
                    source_ref="T1",
                    detail="described it in prose",
                    payload={},
                    created_at="",
                ),
            ],
        )
        estimator = BaselineActionQualityEstimator(self.memory)
        value = estimator.estimate("wrote the component", {"signature": "run:verified_success"})
        self.assertAlmostEqual(value, 0.5)
        self.assertAlmostEqual(estimator.estimate("anything", {"signature": "never:seen"}), 0.5)
        self.assertEqual(episode.signature, "run:verified_success")

    # -------------------------------------------------------------- classifier
    def test_failure_classifier_is_deterministic_and_evidence_based(self) -> None:
        classifier = BaselineFailureClassifier(self.memory)
        tests_first = classifier.classify("pytest reported 2 failures", {})
        tests_again = classifier.classify("pytest reported 2 failures", {})
        self.assertEqual(tests_first, tests_again)
        self.assertIs(tests_first.family, FailureFamily.VERIFICATION_GAP)
        self.assertIs(
            classifier.classify("tool denied by policy", {}).family,
            FailureFamily.PERMISSION_DENIED,
        )
        self.assertIs(
            classifier.classify("same signature for the third time", {"repeat_count": 3}).family,
            FailureFamily.REWORK_LOOP,
        )
        self.assertIs(classifier.classify("the moon was full", {}).family, FailureFamily.UNKNOWN)

    # ---------------------------------------------------------------- selector
    def test_selector_ranks_history_then_capability_then_least_privilege(self) -> None:
        selector = BaselineAgentToolSelector(self.memory)
        decisions = selector.select(
            [
                SelectionCandidate(
                    capability="write_file",
                    history_success=0.8,
                    history_samples=10,
                    covers=True,
                    least_privilege=0.1,
                    cost=0.2,
                ),
                SelectionCandidate(
                    capability="run_shell",
                    history_success=0.9,
                    history_samples=8,
                    covers=True,
                    least_privilege=0.9,
                    cost=0.9,
                ),
            ],
            {},
        )
        self.assertEqual(len(decisions), 2)
        self.assertEqual(decisions[0].capability, "run_shell")
        self.assertIsInstance(decisions[0], SelectionDecision)

        tie_history = selector.select(
            [
                SelectionCandidate(capability="wide", history_success=0.5, covers=False),
                SelectionCandidate(capability="narrow", history_success=0.5, covers=True),
            ],
            {},
        )
        self.assertEqual(tie_history[0].capability, "narrow")

        tie_capability = selector.select(
            [
                SelectionCandidate(
                    capability="broad", history_success=0.5, covers=True, least_privilege=0.8
                ),
                SelectionCandidate(
                    capability="tight", history_success=0.5, covers=True, least_privilege=0.1
                ),
            ],
            {},
        )
        self.assertEqual(tie_capability[0].capability, "tight")

        tie_privilege = selector.select(
            [
                SelectionCandidate(
                    capability="expensive",
                    history_success=0.5,
                    covers=True,
                    least_privilege=0.1,
                    cost=0.9,
                ),
                SelectionCandidate(
                    capability="cheap",
                    history_success=0.5,
                    covers=True,
                    least_privilege=0.1,
                    cost=0.1,
                ),
            ],
            {},
        )
        self.assertEqual(tie_privilege[0].capability, "cheap")

    # ------------------------------------------------------------- confidence
    def test_confidence_estimator_shrinks_toward_prior_without_samples(self) -> None:
        estimator = BaselineConfidenceEstimator(self.memory)
        self.assertAlmostEqual(estimator.calibrate(0.9, {"sample_size": 0}), 0.5)
        self.assertAlmostEqual(estimator.calibrate(0.9, {"sample_size": 10_000}), 0.9, places=3)
        middle = estimator.calibrate(1.0, {"sample_size": 5})
        self.assertGreater(middle, 0.5)
        self.assertLess(middle, 1.0)
        self.assertAlmostEqual(estimator.calibrate(4.0, {}), 0.5)

    def test_describe_reports_name_and_version(self) -> None:
        stack = build_baseline_stack(self.memory)
        for key, model in stack.items():
            described = model.describe()
            self.assertEqual(described["name"], model.name)
            self.assertEqual(described["version"], model.version)
            self.assertTrue(described["deterministic"], f"{key} must be deterministic")
            self.assertIsInstance(described.get("method"), str)


if __name__ == "__main__":
    unittest.main()
