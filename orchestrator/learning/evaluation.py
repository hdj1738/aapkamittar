"""The model registry: versions, benchmarks, promotion, rollback.

Versions are immutable artefacts; "better" is only ever a
:class:`BenchmarkResult` — same held-out cases, same metrics, same
reproducibility record (seed + dataset hash + code version pinned in the
row). Promotion needs a measured gain over the active version, and a
rollback is an audited status change, never a silent weight edit: both
paths go through :meth:`ModelRegistry`'s single guarded transition.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .interfaces import (
    ActionQualityEstimator,
    NeuralModel,
    TaskSuccessPredictor,
)
from .memory import MemoryCore
from .models import (
    BenchmarkResult,
    EvalCase,
    LearningError,
    ModelVersion,
)
from .store import LearningStore

#: The scoring code's own version. Bumped when the metric computation
#: changes, so an old benchmark row is never compared against new maths.
CODE_VERSION = "cognitive-core/1"

#: Deterministic seed pinned into every dataset record.
SEED = 0

#: Runs are sorted and every 4th run forms the held-out fold: a run's
#: episodes stay together, so no episode leaks between train and test.
HOLD_OUT_EVERY = 4


class RegistryError(LearningError):
    """A registry operation the evidence does not allow."""


class Benchmark:
    """Deterministic held-out cases built from recorded episodes."""

    def __init__(self, memory: MemoryCore, *, limit: int = 20) -> None:
        self._memory = memory
        self._limit = max(1, int(limit))

    def cases(self) -> List[EvalCase]:
        """The held-out fold, stable across calls.

        Runs are ordered by id and every ``HOLD_OUT_EVERY``-th run is held
        out whole — a run's episodes never split across folds. Each case is
        one episode: ``task_success`` target, binary expectation.
        """
        episodes = self._memory.store.episodes(limit=1000)
        by_run: Dict[str, List[Any]] = {}
        for episode in episodes:
            by_run.setdefault(episode.run_id, []).append(episode)
        held_out: List[EvalCase] = []
        for index, run_id in enumerate(sorted(by_run)):
            if index % HOLD_OUT_EVERY != 0:
                continue
            for episode in by_run[run_id]:
                held_out.append(
                    EvalCase(
                        case_id=f"CASE-{episode.episode_id}",
                        episode_id=episode.episode_id,
                        target="task_success",
                        subject=episode.signature,
                        # The signature stays for the baseline predictors; the
                        # episode and its experiences travel too so any
                        # predictor behind the protocol (a torch model reading
                        # derived features) can score the same case. Baseline
                        # predictors ignore the extra keys.
                        context={
                            "signature": episode.signature,
                            "episode": episode,
                            "experiences": self._memory.store.experiences(
                                episode.episode_id
                            ),
                        },
                        expected=(1.0 if episode.outcome.value == "success" else 0.0),
                        created_at=episode.created_at,
                    )
                )
                if len(held_out) >= self._limit:
                    return held_out
        return held_out


class ModelRegistry:
    """Register, benchmark, promote and roll back model versions."""

    def __init__(self, store: LearningStore) -> None:
        self.store = store

    # ----------------------------------------------------------- registration
    def register(
        self,
        name: str,
        version: str,
        *,
        implementation: str,
        artifact: Optional[Mapping[str, Any]] = None,
        metrics: Optional[Mapping[str, Any]] = None,
    ) -> ModelVersion:
        """Register an immutable version; a repeat registration is a no-op."""

        return self.store.register_model(
            name, version, implementation=implementation, artifact=artifact, metrics=metrics
        )

    # ------------------------------------------------------------ benchmarking
    def benchmark(
        self,
        name: str,
        version: str,
        model: NeuralModel,
        cases: Sequence[EvalCase],
    ) -> BenchmarkResult:
        """Score one registered version against held-out cases.

        Only a registered version can be benchmarked, and the row pins the
        dataset hash and code version so "better" is always a claim about
        the same evidence and the same maths.
        """
        registered = self.store.models(name)
        if not any(item.version == version for item in registered):
            raise RegistryError(f"model '{name}' version '{version}' is not registered")
        if not cases:
            raise RegistryError("benchmark requires at least one case")
        predictions: List[float] = []
        for case in cases:
            score = self._score(model, case)
            predictions.append(min(1.0, max(0.0, score)))
        expected = [float(case.expected) for case in cases]
        hits = sum(
            1
            for predicted, actual in zip(predictions, expected, strict=False)
            if (predicted >= 0.5) == (actual >= 0.5)
        )
        brier = sum(
            (predicted - actual) ** 2
            for predicted, actual in zip(predictions, expected, strict=False)
        ) / len(cases)
        calibration = abs(sum(predictions) / len(cases) - sum(expected) / len(cases))
        runs = set()
        for case in cases:
            episode = self.store.episode(case.episode_id)
            if episode is not None:
                runs.add(episode.run_id)
        return self.store.insert_benchmark(
            BenchmarkResult(
                benchmark_id="",
                model_name=name,
                version=version,
                dataset={
                    "seed": SEED,
                    "dataset_hash": _dataset_hash(cases),
                    "code_version": CODE_VERSION,
                    "case_count": len(cases),
                    "held_out_runs": sorted(runs),
                },
                metrics={
                    "accuracy": hits / len(cases),
                    "brier": brier,
                    "calibration_error": calibration,
                    "n": len(cases),
                },
                created_by="benchmark",
                created_at="",
            )
        )

    @staticmethod
    def _score(model: NeuralModel, case: EvalCase) -> float:
        target = case.target
        if isinstance(model, TaskSuccessPredictor) and target == "task_success":
            return float(model.predict(case.subject, case.context))
        if isinstance(model, ActionQualityEstimator) and target == "action_quality":
            return float(model.estimate(case.subject, case.context))
        raise RegistryError(f"model of type {type(model).__name__} cannot score target '{target}'")

    # ---------------------------------------------------------------- reading
    def active(self, name: str) -> Optional[ModelVersion]:
        return self.store.active_model(name)

    def history(self, name: Optional[str] = None) -> List[ModelVersion]:
        return self.store.models(name)

    def improvement_curve(self, name: str) -> List[Dict[str, Any]]:
        """Benchmark rows oldest first — the measured improvement so far."""

        rows = list(reversed(self.store.benchmarks(name)))
        return [
            {
                "created_at": row.created_at,
                "version": row.version,
                "accuracy": float(row.metrics.get("accuracy") or 0.0),
                "brier": float(row.metrics.get("brier") or 0.0),
            }
            for row in rows
        ]

    # -------------------------------------------------------------- promotion
    def promote(
        self, name: str, version: str, *, actor: str, min_gain: float = 0.01
    ) -> ModelVersion:
        """Promote a version, but only with a measured gain.

        Impossible without a benchmark row; and against an active version
        the quality score (``accuracy - brier`` — both headline metrics, one
        deterministic number) must improve by at least *min_gain*, or the
        promotion is refused and nothing changes.
        """
        new_quality = self._best_quality(name, version)
        if new_quality is None:
            raise RegistryError(
                f"model '{name}' version '{version}' has no benchmark row;"
                " promotion is impossible without one"
            )
        active = self.store.active_model(name)
        if active is not None:
            active_quality = self._best_quality(name, active.version)
            if active_quality is not None and new_quality - active_quality < min_gain:
                raise RegistryError(
                    f"model '{name}' version '{version}' scores {new_quality:.4f}"
                    f" against active {active.version} at {active_quality:.4f};"
                    f" a gain of at least {min_gain} is required"
                )
        if active is not None:
            self.store.set_model_status(
                name,
                active.version,
                "retired",
                actor=actor,
                reason=f"superseded by {version}",
            )
        return self.store.set_model_status(
            name, version, "active", actor=actor, reason=f"promoted by {actor}"
        )

    def rollback(self, name: str, *, actor: str, reason: str) -> ModelVersion:
        """Restore the previously active version, recording why on both rows."""

        active = self.store.active_model(name)
        if active is None:
            raise RegistryError(f"model '{name}' has no active model to roll back")
        retired = [
            item
            for item in self.store.models(name)
            if item.status == "retired" and item.version != active.version
        ]
        if not retired:
            raise RegistryError(f"model '{name}' has no retired version to restore")
        previous = max(retired, key=lambda item: (item.promoted_at or "", item.version))
        self.store.set_model_status(name, active.version, "retired", actor=actor, reason=reason)
        return self.store.set_model_status(
            name,
            previous.version,
            "active",
            actor=actor,
            reason=f"rollback from {active.version}: {reason}",
        )

    # ----------------------------------------------------------------- helpers
    def _best_quality(self, name: str, version: str) -> Optional[float]:
        """Best ``accuracy - brier`` over a version's benchmark rows.

        Both headline metrics in one deterministic number: a version that
        predicts the same outcomes with sharper probabilities beats the
        active one, which accuracy alone cannot see.
        """
        rows = [
            row
            for row in self.store.benchmarks(name)
            if row.version == version
            and isinstance(row.metrics.get("accuracy"), (int, float))
            and isinstance(row.metrics.get("brier"), (int, float))
        ]
        if not rows:
            return None
        return max(float(row.metrics["accuracy"]) - float(row.metrics["brier"]) for row in rows)


def _dataset_hash(cases: Sequence[EvalCase]) -> str:
    payload = "\n".join(
        f"{case.case_id}|{case.target}|{case.subject}|{case.expected:.6f}"
        for case in sorted(cases, key=lambda item: item.case_id)
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


__all__ = [
    "Benchmark",
    "ModelRegistry",
    "RegistryError",
]
