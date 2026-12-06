"""The model registry: benchmark, promote, rollback.

The gates this file enforces: promotion is impossible without a benchmark
row, a promotion needs a measured gain over the active version, and a
rollback always leaves an audit row — never a silent weight edit.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, Mapping

from orchestrator.learning.evaluation import (
    Benchmark,
    ModelRegistry,
    RegistryError,
)
from orchestrator.learning.interfaces import (
    TaskSuccessPredictor,
)
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import Episode, EpisodeOutcome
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


class FakePredictor(TaskSuccessPredictor):
    """A predictor driven by a fixed prediction map; never random."""

    name = "task_success"
    version = "fake"

    def __init__(self, rates: Dict[str, float]) -> None:
        self._rates = rates

    def predict(self, task: str, context: Mapping[str, Any]) -> float:
        return self._rates.get(str(context.get("signature") or ""), 0.5)

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "deterministic": True,
            "method": "fixed rates",
        }


class RegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.memory = MemoryCore(self.store)
        self.registry = ModelRegistry(self.store)

    def _seed_episodes(self) -> None:
        for index in range(6):
            self.store.upsert_episode(
                _episode(
                    run_id=f"TASK-OK-{index}",
                    outcome=EpisodeOutcome.SUCCESS,
                )
            )
        for index in range(3):
            self.store.upsert_episode(
                _episode(
                    run_id=f"TASK-BAD-{index}",
                    outcome=EpisodeOutcome.FAILED,
                    signature="run:failed:tests_failed",
                )
            )

    # ------------------------------------------------------------------ cases
    def test_cases_are_deterministic_and_held_out(self) -> None:
        self._seed_episodes()
        benchmark = Benchmark(self.memory)
        first = benchmark.cases()
        second = benchmark.cases()
        self.assertEqual([case.case_id for case in first], [case.case_id for case in second])
        self.assertTrue(first, "the held-out fold must not be empty for this data")
        held_out_runs = {self.store.episode(case.episode_id).run_id for case in first}
        self.assertTrue(held_out_runs)
        for case in first:
            self.assertEqual(case.target, "task_success")
            self.assertIn(case.expected, (0.0, 1.0))

    # -------------------------------------------------------------- benchmarking
    def test_benchmark_scores_a_predictor_with_accuracy_and_brier(self) -> None:
        self._seed_episodes()
        self.registry.register("task_success", "1.0.0", implementation="baseline")
        cases = Benchmark(self.memory).cases()
        result = self.registry.benchmark(
            "task_success",
            "1.0.0",
            FakePredictor({"run:verified_success": 0.9, "run:failed:tests_failed": 0.1}),
            cases,
        )
        self.assertEqual(result.metrics["n"], len(cases))
        self.assertAlmostEqual(result.metrics["accuracy"], 1.0)
        self.assertAlmostEqual(result.metrics["brier"], 0.01, places=6)
        self.assertAlmostEqual(result.metrics["calibration_error"], 1.0 / 30.0, places=6)
        self.assertEqual(result.dataset["seed"], 0)
        self.assertTrue(result.dataset["dataset_hash"])
        self.assertTrue(result.dataset["code_version"])

    # ------------------------------------------------------------- registration
    def test_registering_the_same_version_again_does_not_mutate_artefacts(self) -> None:
        self.registry.register(
            "task_success", "1.0.0", implementation="baseline", artifact={"weights": "a.bin"}
        )
        self.registry.register(
            "task_success", "1.0.0", implementation="torch", artifact={"weights": "b.bin"}
        )
        versions = [
            item for item in self.registry.history("task_success") if item.version == "1.0.0"
        ]
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0].artifact["weights"], "a.bin")
        self.assertEqual(versions[0].implementation, "baseline")

    def test_benchmark_of_an_unregistered_model_raises(self) -> None:
        with self.assertRaises(RegistryError):
            self.registry.benchmark(
                "task_success",
                "9.9.9",
                FakePredictor({}),
                [],
            )

    # ----------------------------------------------------------------- promote
    def test_promote_requires_a_measured_gain(self) -> None:
        self._seed_episodes()
        cases = Benchmark(self.memory).cases()
        good = FakePredictor({"run:verified_success": 0.9, "run:failed:tests_failed": 0.1})
        worse = FakePredictor({"run:verified_success": 0.4})
        for version, implementation, model in (
            ("1.0.0", "baseline", good),
            ("1.1.0", "torch", worse),
        ):
            self.registry.register("task_success", version, implementation=implementation)
            self.registry.benchmark("task_success", version, model, cases)
        self.registry.promote("task_success", "1.0.0", actor="you")
        with self.assertRaises(RegistryError):
            self.registry.promote("task_success", "1.1.0", actor="you")

    def test_promoted_version_becomes_active(self) -> None:
        self._seed_episodes()
        cases = Benchmark(self.memory).cases()
        good = FakePredictor({"run:verified_success": 0.9, "run:failed:tests_failed": 0.1})
        better = FakePredictor({"run:verified_success": 1.0, "run:failed:tests_failed": 0.0})
        for version, implementation, model in (
            ("1.0.0", "baseline", good),
            ("1.1.0", "torch", better),
        ):
            self.registry.register("task_success", version, implementation=implementation)
            self.registry.benchmark("task_success", version, model, cases)
        self.assertIsNone(self.registry.active("task_success"))
        self.registry.promote("task_success", "1.0.0", actor="you")
        self.assertEqual(self.registry.active("task_success").version, "1.0.0")
        self.registry.promote("task_success", "1.1.0", actor="you")
        active = self.registry.active("task_success")
        self.assertEqual(active.version, "1.1.0")
        self.assertEqual(active.promoted_by, "you")
        self.assertIsNotNone(active.promoted_at)
        retired = [
            item for item in self.registry.history("task_success") if item.status == "retired"
        ]
        self.assertEqual(len(retired), 1)
        self.assertIn("superseded", retired[0].retired_reason or "")

    # ---------------------------------------------------------------- rollback
    def test_rollback_restores_the_previous_version_and_records_the_reason(self) -> None:
        self._seed_episodes()
        cases = Benchmark(self.memory).cases()
        good = FakePredictor({"run:verified_success": 0.9, "run:failed:tests_failed": 0.1})
        better = FakePredictor({"run:verified_success": 1.0, "run:failed:tests_failed": 0.0})
        for version, implementation, model in (
            ("1.0.0", "baseline", good),
            ("1.1.0", "torch", better),
        ):
            self.registry.register("task_success", version, implementation=implementation)
            self.registry.benchmark("task_success", version, model, cases)
        self.registry.promote("task_success", "1.0.0", actor="you")
        self.registry.promote("task_success", "1.1.0", actor="you")
        restored = self.registry.rollback("task_success", actor="you", reason="regression")
        self.assertEqual(restored.version, "1.0.0")
        self.assertEqual(self.registry.active("task_success").version, "1.0.0")
        demoted = [
            item for item in self.registry.history("task_success") if item.version == "1.1.0"
        ][0]
        self.assertEqual(demoted.retired_reason, "regression")
        curve = self.registry.improvement_curve("task_success")
        self.assertTrue(curve)
        self.assertEqual(curve[-1]["version"], "1.1.0")

    def test_rollback_without_history_raises_a_clear_error(self) -> None:
        with self.assertRaises(RegistryError) as caught:
            self.registry.rollback("task_success", actor="you", reason="nothing to restore")
        self.assertIn("task_success", str(caught.exception))

    def test_promotion_without_a_benchmark_row_is_impossible(self) -> None:
        self.registry.register("task_success", "1.0.0", implementation="baseline")
        with self.assertRaises(RegistryError):
            self.registry.promote("task_success", "1.0.0", actor="you")
        self.assertIsNone(self.registry.active("task_success"))


if __name__ == "__main__":
    unittest.main()
