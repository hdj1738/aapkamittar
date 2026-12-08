"""Shadow predictions are durable, fail-soft, and never promotion shortcuts."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import Mock, patch

from orchestrator.config import RuntimeConfig
from orchestrator.learning.evaluation import ModelRegistry, RegistryError
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import (
    BenchmarkResult,
    Episode,
    EpisodeOutcome,
    LearningError,
    PredictionRecord,
)
from orchestrator.learning.shadow import ShadowRunner
from orchestrator.learning.store import LearningStore


def _shadow_runner(memory: MemoryCore) -> Any:
    from orchestrator.learning.shadow import ShadowRunner

    return ShadowRunner(memory)


class _Source:
    def __init__(self, tasks: List[Dict[str, Any]]) -> None:
        self.tasks = tasks

    def subtasks(self, run_id: str) -> List[Dict[str, Any]]:
        return self.tasks


class _Log:
    def __init__(self) -> None:
        self.events: List[Dict[str, Any]] = []

    def warn(self, event: str, message: str, **fields: Any) -> None:
        self.events.append({"event": event, "level": "WARN", "message": message, **fields})

    def failures(self) -> List[Dict[str, Any]]:
        return [item for item in self.events if item["event"] == "shadow_prediction_failed"]


class ShadowRunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.addCleanup(self.store.close)
        self.memory = MemoryCore(self.store)
        self.registry = ModelRegistry(self.store)
        self.episode = self._episode()

    def _episode(self) -> Episode:
        episode, _ = self.store.upsert_episode(
            Episode(
                episode_id="",
                run_id="TASK-SHADOW-1",
                task_id=None,
                kind="run",
                outcome=EpisodeOutcome.SUCCESS,
                signature="run:verified_success",
                summary="two tasks verified",
                role="orchestrator",
                model_alias="mock",
                domain_pack="software",
                request="build two components",
                metrics={"tasks": 2},
                context={},
                created_at="",
            )
        )
        return episode

    @staticmethod
    def _tasks() -> List[Dict[str, Any]]:
        return [
            {
                "task_id": "T1",
                "description": "build the first component",
                "role": "frontend_engineer",
                "attempts": 1,
            },
            {
                "task_id": "T2",
                "description": "build the second component",
                "role": "frontend_engineer",
                "attempts": 2,
            },
            {
                "task_id": "NEVER-DISPATCHED",
                "description": "blocked by a dependency",
                "role": "frontend_engineer",
                "attempts": 0,
            },
        ]

    def _activate_baseline(self) -> None:
        self.registry.register("task_success", "baseline-1", implementation="baseline")
        self.store.set_model_status(
            "task_success", "baseline-1", "active", actor="test", reason="fixture"
        )

    def _activate_torch(self) -> str:
        artifact = str(Path(self._dir.name) / "predictor.pt")
        self.registry.register(
            "task_success",
            "2.0.0",
            implementation="deterministic torch logistic regression with BCE loss",
            artifact={"format": "cat.torch_success_predictor", "path": artifact},
        )
        self.store.set_model_status(
            "task_success", "2.0.0", "active", actor="test", reason="fixture"
        )
        return artifact

    def test_config_defaults_shadow_predictions_off(self) -> None:
        config = RuntimeConfig(
            workspace=self._dir.name,
            state_dir=self._dir.name,
            manifest_path="unused",
        )
        self.assertFalse(config.shadow_predictions)

    def test_records_one_shadow_row_per_dispatched_task_with_baseline_fallback(self) -> None:
        log = _Log()
        rows = _shadow_runner(self.memory).record(self.episode, _Source(self._tasks()), log)

        self.assertEqual([row.subject for row in rows], ["T1", "T2"])
        persisted = self.store.predictions("task_success")
        self.assertEqual(len(persisted), 2)
        self.assertEqual([row.subject for row in persisted], ["T1", "T2"])
        for row in persisted:
            self.assertTrue(row.shadow)
            self.assertTrue(row.as_dict()["shadow"])
            self.assertEqual(row.version, "baseline-1")
            self.assertIsNone(row.actual)
        self.assertEqual(len(log.failures()), 1, "no active model is a logged fallback")
        self.assertEqual(log.failures()[0]["level"], "WARN")

    def test_loads_the_active_torch_artifact_and_records_its_registry_version(self) -> None:
        artifact = self._activate_torch()
        predictor = Mock()
        predictor.predict.return_value = 0.625
        log = _Log()

        with patch(
            "orchestrator.learning.torch_models.TorchSuccessPredictor",
            return_value=predictor,
        ) as constructor:
            rows = _shadow_runner(self.memory).record(
                self.episode, _Source(self._tasks()[:1]), log
            )

        constructor.assert_called_once_with()
        predictor.load.assert_called_once_with(artifact)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].version, "2.0.0")
        self.assertEqual(rows[0].predicted, 0.625)
        self.assertTrue(rows[0].shadow)
        self.assertEqual(log.failures(), [])

    def test_missing_torch_falls_back_to_baseline_and_warns(self) -> None:
        self._activate_torch()
        log = _Log()
        with patch(
            "orchestrator.learning.torch_models.TorchSuccessPredictor",
            side_effect=LearningError("torch not installed"),
        ):
            rows = _shadow_runner(self.memory).record(
                self.episode, _Source(self._tasks()[:1]), log
            )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].version, "baseline-1")
        self.assertTrue(rows[0].shadow)
        self.assertEqual(len(log.failures()), 1)
        self.assertIn("torch not installed", log.failures()[0]["message"])

    def test_bad_task_context_warns_and_does_not_block_other_tasks(self) -> None:
        self._activate_baseline()
        tasks = self._tasks()[:2]
        del tasks[0]["task_id"]
        log = _Log()

        rows = _shadow_runner(self.memory).record(self.episode, _Source(tasks), log)

        self.assertEqual([row.subject for row in rows], ["T2"])
        self.assertEqual(len(log.failures()), 1)
        self.assertEqual(log.failures()[0]["level"], "WARN")

    def test_prediction_store_failure_warns_and_never_propagates(self) -> None:
        self._activate_baseline()
        log = _Log()
        with patch.object(self.store, "insert_prediction", side_effect=RuntimeError("db down")):
            rows = _shadow_runner(self.memory).record(
                self.episode, _Source(self._tasks()[:1]), log
            )

        self.assertEqual(rows, [])
        self.assertEqual(len(log.failures()), 1)
        self.assertIn("db down", log.failures()[0]["message"])

    def test_prediction_shadow_column_is_added_to_a_legacy_database(self) -> None:
        legacy = Path(self._dir.name) / "legacy.db"
        connection = sqlite3.connect(legacy)
        connection.execute(
            """
            CREATE TABLE cognition_predictions (
                prediction_id TEXT PRIMARY KEY,
                episode_id TEXT NOT NULL,
                model_name TEXT NOT NULL,
                version TEXT NOT NULL,
                target TEXT NOT NULL,
                subject TEXT NOT NULL,
                predicted REAL NOT NULL,
                actual REAL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.close()

        store = LearningStore(str(legacy))
        self.addCleanup(store.close)
        store.insert_prediction(
            PredictionRecord(
                prediction_id="",
                episode_id=self.episode.episode_id,
                model_name="task_success",
                version="baseline-1",
                target="task_success",
                subject="T1",
                predicted=0.5,
                shadow=True,
            )
        )
        self.assertTrue(store.predictions("task_success")[0].shadow)


class ShadowPromotionRegressionTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.addCleanup(self.store.close)
        self.registry = ModelRegistry(self.store)

    def _benchmark(self, version: str, quality: float) -> None:
        self.store.insert_benchmark(
            BenchmarkResult(
                benchmark_id="",
                model_name="task_success",
                version=version,
                dataset={"fixture": True},
                metrics={"accuracy": quality, "brier": 0.0},
                created_by="test",
                created_at="",
            )
        )

    def _activate(self, version: str = "1.0.0", quality: float = 0.8) -> None:
        self.registry.register("task_success", version, implementation="baseline")
        self._benchmark(version, quality)
        self.store.set_model_status(
            "task_success", version, "active", actor="test", reason="fixture"
        )

    def test_promotion_without_a_benchmark_row_is_refused(self) -> None:
        self.registry.register("task_success", "1.0.0", implementation="baseline")
        with self.assertRaises(RegistryError):
            self.registry.promote("task_success", "1.0.0", actor="test")
        self.assertIsNone(self.registry.active("task_success"))

    def test_promotion_below_min_gain_is_refused(self) -> None:
        self._activate()
        self.registry.register("task_success", "1.1.0", implementation="torch")
        self._benchmark("1.1.0", 0.805)

        with self.assertRaisesRegex(RegistryError, "gain"):
            self.registry.promote("task_success", "1.1.0", actor="test", min_gain=0.01)

        self.assertEqual(self.registry.active("task_success").version, "1.0.0")

    def test_equal_or_worse_quality_is_refused(self) -> None:
        self._activate()
        for version, quality in (("1.1.0", 0.8), ("1.0.1", 0.7)):
            with self.subTest(version=version, quality=quality):
                self.registry.register("task_success", version, implementation="torch")
                self._benchmark(version, quality)
                with self.assertRaises(RegistryError):
                    self.registry.promote("task_success", version, actor="test")
                self.assertEqual(self.registry.active("task_success").version, "1.0.0")


if __name__ == "__main__":
    unittest.main()


class ShadowFallbackVersionTest(unittest.TestCase):
    """A fallback must record the version that actually made the prediction."""

    def test_a_corrupted_artifact_records_the_baseline_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LearningStore(str(Path(tmp) / "learning.db"))
            memory = MemoryCore(store)
            registry = ModelRegistry(store)
            episode, _ = store.upsert_episode(
                Episode(
                    episode_id="",
                    run_id="TASK-SHADOW-FALLBACK",
                    task_id=None,
                    kind="run",
                    outcome=EpisodeOutcome.SUCCESS,
                    signature="run:verified_success",
                    summary="fallback version probe",
                    role="orchestrator",
                    model_alias="mock",
                    domain_pack="software",
                    request="probe the shadow fallback",
                    metrics={"tasks": 1},
                    context={},
                    created_at="",
                )
            )
            bad_artifact = Path(tmp) / "corrupt.pt"
            bad_artifact.write_bytes(b"not a torch checkpoint")
            registry.register(
                "task_success",
                "9.9.9-broken",
                implementation="deterministic torch logistic regression",
                artifact={"format": "cat.torch_success_predictor", "path": str(bad_artifact)},
            )
            warnings: List[str] = []

            class _Log:
                def warn(self, event, message, **fields):
                    warnings.append(event)

            class _Source:
                def subtasks(self, run_id):
                    return [
                        {
                            "task_id": "T1",
                            "attempts": 1,
                            "description": "shadow fallback probe",
                            "role": "frontend_engineer",
                        }
                    ]

            records = ShadowRunner(memory, registry).record(episode, _Source(), _Log())
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].version, "baseline-1")
            self.assertIn("shadow_prediction_failed", warnings)


class CognitiveEnvPlumbingTests(unittest.TestCase):
    """The accumulation engine used to be constructor-only: shadow mode and the
    advisory mode could not be switched on from the environment, so an operator
    had to edit code to start recording. Both are env-driven now, still
    default-off, and validation still rejects an unknown mode."""

    def test_env_flags_reach_the_config(self):
        import os

        from orchestrator.config import RuntimeConfig

        with patch.dict(
            os.environ,
            {
                "ORCHESTRATOR_SHADOW_PREDICTIONS": "1",
                "ORCHESTRATOR_COGNITIVE_ADVISORY_MODE": "shadow",
            },
        ):
            config = RuntimeConfig.build(workspace=".")
        self.assertTrue(config.shadow_predictions)
        self.assertEqual(config.cognitive_advisory_mode, "shadow")

    def test_defaults_stay_off(self):
        import os
        from unittest.mock import patch

        from orchestrator.config import RuntimeConfig

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ORCHESTRATOR_SHADOW_PREDICTIONS", None)
            os.environ.pop("ORCHESTRATOR_COGNITIVE_ADVISORY_MODE", None)
            config = RuntimeConfig.build(workspace=".")
        self.assertFalse(config.shadow_predictions)
        self.assertEqual(config.cognitive_advisory_mode, "off")

    def test_unknown_mode_is_still_rejected(self):
        import os
        from unittest.mock import patch

        from orchestrator.config import ConfigurationError, RuntimeConfig

        with patch.dict(
            os.environ, {"ORCHESTRATOR_COGNITIVE_ADVISORY_MODE": "yolo"}
        ):
            with self.assertRaises(ConfigurationError):
                RuntimeConfig.build(workspace=".")
