"""Trainable torch predictions remain measured, deterministic and advisory."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Mapping, Sequence, Tuple
from unittest.mock import patch

from orchestrator.learning import torch_models
from orchestrator.learning.features import features
from orchestrator.learning.interfaces import (
    BaselineSuccessPredictor,
    TaskSuccessPredictor,
    build_baseline_stack,
)
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import (
    Episode,
    EpisodeOutcome,
    Experience,
    ExperienceKind,
    LearningError,
    ModelVersion,
)
from orchestrator.learning.store import LearningStore
from orchestrator.learning.torch_models import TorchSuccessPredictor, build_stack

SyntheticExample = Tuple[Episode, Tuple[Experience, ...], float]
HeldOutExample = Tuple[str, Mapping[str, Any], float]


def _example(index: int, *, successful: bool, signature: str) -> SyntheticExample:
    outcome = EpisodeOutcome.SUCCESS if successful else EpisodeOutcome.FAILED
    episode = Episode(
        episode_id=f"EPI-{signature}-{index}",
        run_id=f"TASK-{signature}-{index}",
        task_id=f"T-{index}",
        kind="run",
        outcome=outcome,
        signature=signature,
        summary=("verified implementation" if successful else "verification failed")
        + " detail" * (index % 3),
        role="qa_engineer" if index % 2 else "frontend_engineer",
        model_alias="test-model",
        domain_pack="software",
        request=("fix the tests" + " carefully" * (index % 4)),
        metrics={
            "tasks": 1,
            "attempts": 1 if successful else 2 + index % 2,
            "rework": 0 if successful else 1,
            "files": 1 + index % 3,
        },
    )
    kinds = (
        (ExperienceKind.SUCCESS, ExperienceKind.EVIDENCE)
        if successful
        else (ExperienceKind.FAILURE, ExperienceKind.CORRECTION)
    )
    experiences = tuple(
        Experience(
            experience_id=f"EXP-{signature}-{index}-{experience_index}",
            episode_id=episode.episode_id,
            kind=kind,
            source="synthetic",
            source_ref=f"T-{index}",
            detail="measured synthetic evidence",
        )
        for experience_index, kind in enumerate(kinds)
    )
    return episode, experiences, 1.0 if successful else 0.0


def _measure(
    predictor: TaskSuccessPredictor, examples: Sequence[HeldOutExample]
) -> Tuple[float, float]:
    predictions = [predictor.predict(task, context) for task, context, _ in examples]
    expected = [label for _, _, label in examples]
    accuracy = sum(
        (predicted >= 0.5) == (actual >= 0.5)
        for predicted, actual in zip(predictions, expected, strict=True)
    ) / len(examples)
    brier = sum(
        (predicted - actual) ** 2
        for predicted, actual in zip(predictions, expected, strict=True)
    ) / len(examples)
    return accuracy, brier


class TorchModelsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.memory = MemoryCore(self.store)

    @staticmethod
    def _require_torch() -> None:
        if torch_models._import_torch() is None:
            raise unittest.SkipTest("optional torch dependency is not installed")

    def _training_data(self) -> Tuple[list[Tuple[Mapping[str, float], float]], list[SyntheticExample]]:
        labeled_features: list[Tuple[Mapping[str, float], float]] = []
        examples: list[SyntheticExample] = []
        for index in range(40):
            for signature, successes in (("sig:good", 32), ("sig:bad", 8)):
                example = _example(index, successful=index < successes, signature=signature)
                episode, experiences, label = example
                self.store.upsert_episode(episode)
                labeled_features.append((features(episode, experiences), label))
                examples.append(example)
        return labeled_features, examples

    @staticmethod
    def _held_out_data() -> list[HeldOutExample]:
        held_out: list[HeldOutExample] = []
        for index in range(12):
            for signature, successful in (("sig:good", True), ("sig:bad", False)):
                episode, experiences, label = _example(
                    100 + index, successful=successful, signature=signature
                )
                held_out.append(
                    (
                        episode.request,
                        {
                            "signature": signature,
                            "features": features(episode, experiences),
                        },
                        label,
                    )
                )
        return held_out

    def test_held_out_quality_tracks_accuracy_and_improves_brier(self) -> None:
        self._require_torch()
        labeled_features, _ = self._training_data()
        held_out = self._held_out_data()
        baseline = BaselineSuccessPredictor(self.memory)
        predictor = TorchSuccessPredictor()
        predictor.train(labeled_features)

        baseline_accuracy, baseline_brier = _measure(baseline, held_out)
        torch_accuracy, torch_brier = _measure(predictor, held_out)
        print(
            f"held-out baseline: accuracy={baseline_accuracy:.10f}, "
            f"brier={baseline_brier:.10f}"
        )
        print(f"held-out torch: accuracy={torch_accuracy:.10f}, brier={torch_brier:.10f}")

        self.assertGreaterEqual(baseline_accuracy, 0.9)
        self.assertGreaterEqual(torch_accuracy, baseline_accuracy)
        self.assertLess(torch_brier, baseline_brier)

    def test_missing_torch_raises_and_preferred_stack_falls_back(self) -> None:
        with patch.object(torch_models, "_import_torch", side_effect=ImportError("hidden")):
            with self.assertRaisesRegex(LearningError, "torch not installed"):
                TorchSuccessPredictor()
            stack = build_stack(self.memory, prefer_torch=True)

        self.assertIsInstance(stack["task_success"], BaselineSuccessPredictor)
        self.assertEqual(set(stack), set(build_baseline_stack(self.memory)))

    def test_build_stack_defaults_to_baseline_and_can_prefer_torch(self) -> None:
        baseline = build_stack(self.memory)
        self.assertIsInstance(baseline["task_success"], BaselineSuccessPredictor)

        preferred = build_stack(self.memory, prefer_torch=True)
        if torch_models._import_torch() is None:
            self.assertIsInstance(preferred["task_success"], BaselineSuccessPredictor)
        else:
            self.assertIsInstance(preferred["task_success"], TorchSuccessPredictor)
            self.assertTrue(preferred["task_success"].describe()["deterministic"])

    def test_state_dict_round_trip_preserves_predictions_and_metadata(self) -> None:
        self._require_torch()
        _, examples = self._training_data()
        predictor = TorchSuccessPredictor()
        predictor.train(examples)
        episode, experiences, _ = examples[0]
        context = {"episode": episode, "experiences": experiences}
        expected = predictor.predict(episode.request, context)

        path = Path(self._dir.name) / "predictor.pt"
        saved = predictor.save(path)
        loaded = TorchSuccessPredictor()
        loaded_metadata = loaded.load(path)

        self.assertIsInstance(saved, ModelVersion)
        self.assertIsInstance(loaded_metadata, ModelVersion)
        self.assertEqual(saved.version, loaded.version)
        self.assertEqual(loaded.predict(episode.request, context), expected)

    def test_training_is_deterministic_and_predict_returns_clamped_float(self) -> None:
        self._require_torch()
        labeled_features, _ = self._training_data()
        first = TorchSuccessPredictor()
        second = TorchSuccessPredictor()
        first.train(labeled_features)
        second.train(labeled_features)
        held_out = self._held_out_data()

        first_predictions = [first.predict(task, context) for task, context, _ in held_out]
        second_predictions = [second.predict(task, context) for task, context, _ in held_out]
        self.assertEqual(first_predictions, second_predictions)
        for prediction in first_predictions:
            self.assertIsInstance(prediction, float)
            self.assertGreaterEqual(prediction, 0.0)
            self.assertLessEqual(prediction, 1.0)

    def test_prediction_context_requires_features_or_an_episode(self) -> None:
        self._require_torch()
        labeled_features, _ = self._training_data()
        predictor = TorchSuccessPredictor()
        predictor.train(labeled_features)
        with self.assertRaisesRegex(LearningError, "features.*episode"):
            predictor.predict("unscorable", {})


if __name__ == "__main__":
    unittest.main()
