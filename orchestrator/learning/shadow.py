"""Fail-soft task-success predictions that are recorded, never applied.

The supervisor invokes :class:`ShadowRunner` only after the existing terminal
experience-capture hook and only when ``shadow_predictions`` is enabled. The
runner's sole successful side effect is a ``cognition_predictions`` row tagged
``shadow=True``. It never renders advice, changes a verdict, or writes an audit
or capability decision.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional, Protocol, Tuple

from ..models import redact
from .evaluation import ModelRegistry
from .interfaces import BaselineSuccessPredictor, TaskSuccessPredictor
from .memory import MemoryCore
from .models import Episode, LearningError, ModelVersion, PredictionRecord


class TaskSource(Protocol):
    """The read-only subtask surface already implemented by the run store."""

    def subtasks(self, run_id: str) -> List[Dict[str, Any]]: ...


class WarningLog(Protocol):
    """The existing event logger's warning surface."""

    def warn(self, event: str, message: str, **fields: Any) -> Any: ...


class ShadowRunner:
    """Load the active predictor and record one row per dispatched subtask."""

    def __init__(
        self, memory: MemoryCore, registry: Optional[ModelRegistry] = None
    ) -> None:
        self.memory = memory
        self.registry = registry or ModelRegistry(memory.store)

    @staticmethod
    def _is_torch(version: ModelVersion) -> bool:
        return (
            version.artifact.get("format") == "cat.torch_success_predictor"
            or "torch" in version.implementation.lower()
        )

    def _predictor(self, log: WarningLog) -> Tuple[TaskSuccessPredictor, str]:
        """Resolve the active artefact, degrading to the honest baseline."""

        baseline = BaselineSuccessPredictor(self.memory)
        active = self.registry.active(BaselineSuccessPredictor.name)
        if active is None:
            self._warn(
                log,
                LearningError("no active task_success model; using baseline-1"),
            )
            return baseline, BaselineSuccessPredictor.version

        if not self._is_torch(active):
            if "baseline" in active.implementation.lower():
                return baseline, active.version
            self._warn(
                log,
                LearningError(
                    f"active task_success implementation '{active.implementation}'"
                    " is not loadable; using baseline-1"
                ),
            )
            return baseline, BaselineSuccessPredictor.version

        try:
            from .torch_models import TorchSuccessPredictor

            artifact = active.artifact.get("path")
            if not isinstance(artifact, str) or not artifact:
                raise LearningError("active torch predictor has no artifact path")
            predictor = TorchSuccessPredictor()
            predictor.load(artifact)
            return predictor, active.version
        except Exception as exc:  # noqa: BLE001 - every model failure falls back
            self._warn(
                log,
                LearningError(
                    f"active torch predictor {active.version} unavailable"
                    f" ({type(exc).__name__}: {exc}); using baseline-1"
                ),
            )
            return baseline, BaselineSuccessPredictor.version

    def record(
        self,
        episode: Episode,
        source: TaskSource,
        log: WarningLog,
    ) -> List[PredictionRecord]:
        """Record dispatched-task predictions; no exception escapes this hook.

        A task with zero attempts was never dispatched and is skipped. Model,
        context, and persistence failures produce ``shadow_prediction_failed``
        at WARN level. A failure in one task does not prevent later tasks from
        being recorded, and fallback to the baseline is itself visible in the
        warning log when an active model is absent or unusable.
        """

        try:
            tasks = source.subtasks(episode.run_id)
        except Exception as exc:  # noqa: BLE001 - the run must reach its verdict
            self._warn(log, exc)
            return []

        candidates: List[Mapping[str, Any]] = []
        for task in tasks:
            try:
                if not isinstance(task, Mapping):
                    raise LearningError("shadow task context must be a mapping")
                attempts = task.get("attempts")
                if attempts is not None and int(attempts) <= 0:
                    continue
                candidates.append(task)
            except Exception as exc:  # noqa: BLE001 - skip only the bad task
                self._warn(log, exc)

        if not candidates:
            return []

        try:
            predictor, version = self._predictor(log)
            experiences = tuple(self.memory.experiences(episode.episode_id))
        except Exception as exc:  # noqa: BLE001 - the run must reach its verdict
            self._warn(log, exc)
            return []

        records: List[PredictionRecord] = []
        for task in candidates:
            task_id = str(task.get("task_id") or "").strip() or None
            try:
                if task_id is None:
                    raise LearningError("shadow task context has no task_id")
                task_text = str(task.get("description") or episode.request)
                predicted = float(
                    predictor.predict(
                        task_text,
                        {
                            "signature": episode.signature,
                            "episode": episode,
                            "experiences": experiences,
                            "task_id": task_id,
                            "role": str(task.get("role") or ""),
                        },
                    )
                )
                if not math.isfinite(predicted) or not 0.0 <= predicted <= 1.0:
                    raise LearningError("shadow prediction must be finite and within [0, 1]")
                records.append(
                    self.memory.store.insert_prediction(
                        PredictionRecord(
                            prediction_id="",
                            episode_id=episode.episode_id,
                            model_name=BaselineSuccessPredictor.name,
                            version=version,
                            target="task_success",
                            subject=task_id,
                            predicted=predicted,
                            actual=None,
                            shadow=True,
                        )
                    )
                )
            except Exception as exc:  # noqa: BLE001 - skip only the bad task
                self._warn(log, exc, task_id=task_id)
        return records

    @staticmethod
    def _warn(log: WarningLog, exc: Exception, *, task_id: Optional[str] = None) -> None:
        """Best-effort failure telemetry; even a broken logger cannot fail work."""

        message = f"shadow prediction failed: {type(exc).__name__}: {redact(exc, 300)}"
        with __import__("contextlib").suppress(Exception):
            log.warn(
                "shadow_prediction_failed",
                message,
                role="orchestrator",
                task_id=task_id,
                data={"shadow": True},
                category="governance",
            )


__all__ = ["ShadowRunner"]
