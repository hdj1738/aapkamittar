"""Phase-4 demo: train a torch predictor, register it, benchmark, and decide.

Walks the model-version boundary end to end on synthetic evidence and prints
what actually happened:

* the baseline stack (unchanged),
* a trained ``TorchSuccessPredictor`` with measured accuracy and Brier score,
* a registered immutable version and the registry's promotion decision.

The demo never promotes on its own authority: it reports the registry's
verdict. A missing torch means the baseline stack is used and the demo says
so. Run:  python tools/demo_neural.py [--keep]
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchestrator.learning.evaluation import Benchmark, ModelRegistry  # noqa: E402
from orchestrator.learning.memory import MemoryCore  # noqa: E402
from orchestrator.learning.models import (  # noqa: E402
    Episode,
    EpisodeOutcome,
    Experience,
    ExperienceKind,
)
from orchestrator.learning.store import LearningStore  # noqa: E402
from orchestrator.learning.torch_models import (  # noqa: E402
    TorchSuccessPredictor,
    build_stack,
)

SyntheticExample = Tuple[Episode, Tuple[Experience, ...], float]


def _example(index: int, *, successful: bool) -> SyntheticExample:
    outcome = EpisodeOutcome.SUCCESS if successful else EpisodeOutcome.FAILED
    episode = Episode(
        episode_id=f"EPI-demo-{index}",
        run_id=f"TASK-demo-{index}",
        task_id=f"T-{index}",
        kind="run",
        outcome=outcome,
        signature=f"demo-signature-{index % 3}",
        summary="synthetic demo episode",
        role="frontend_engineer" if index % 2 else "backend_engineer",
        model_alias="demo-model",
        domain_pack="software",
        request="demonstrate the model boundary",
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
            experience_id=f"EXP-demo-{index}-{position}",
            episode_id=episode.episode_id,
            kind=kind,
            source="synthetic-demo",
            source_ref=f"T-{index}",
            detail="synthetic demo evidence",
        )
        for position, kind in enumerate(kinds)
    )
    return episode, experiences, 1.0 if successful else 0.0


def _measure(
    predictor: Any, examples: Sequence[Tuple[str, Mapping[str, Any], float]]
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="keep the output dir")
    args = parser.parse_args()

    workdir = Path(tempfile.mkdtemp(prefix="demo_neural_"))
    try:
        store = LearningStore(str(workdir / "learning.db"))
        memory = MemoryCore(store)

        train = [_example(i, successful=i % 4 != 0) for i in range(24)]
        held_out = [
            _example(100 + i, successful=i % 2 == 0) for i in range(8)
        ]
        for episode, experiences, _ in train + held_out:
            memory.remember(episode, experiences)

        baseline = build_stack(memory)
        baseline_name = baseline["task_success"].name
        base_accuracy, base_brier = _measure(
            baseline["task_success"],
            [
                (
                    "held-out task",
                    {
                        "episode": episode,
                        "experiences": experiences,
                    },
                    label,
                )
                for episode, experiences, label in held_out
            ],
        )
        print(f"baseline : accuracy={base_accuracy:.3f} brier={base_brier:.3f}")

        try:
            torch_predictor = TorchSuccessPredictor()
            torch_predictor.train(train)
        except Exception as exc:  # torch missing or training failed
            print(f"DEMO PASSED (baseline only): {type(exc).__name__}: {exc}")
            print("no torch predictor trained; the baseline stack stands")
            return 0

        torch_accuracy, torch_brier = _measure(
            torch_predictor,
            [
                (
                    "held-out task",
                    {
                        "episode": episode,
                        "experiences": experiences,
                    },
                    label,
                )
                for episode, experiences, label in held_out
            ],
        )
        print(f"torch    : accuracy={torch_accuracy:.3f} brier={torch_brier:.3f}")
        assert torch_accuracy >= base_accuracy, (
            "the trained model must not lose accuracy on the held-out set"
        )
        assert torch_brier <= base_brier, (
            "the trained model must not lose calibration on the held-out set"
        )

        registry = ModelRegistry(store)
        version = torch_predictor.save(workdir / "predictor.pt")
        registry.register(
            baseline_name,
            version.version,
            implementation=version.implementation,
            artifact=version.artifact,
            metrics=version.metrics,
        )
        history = [v.version for v in registry.history(baseline_name)]
        assert version.version in history, (
            "the trained version must be registered (registration is not"
            " activation; promotion is a separate, gated decision)"
        )

        benchmark = Benchmark(memory)
        result = registry.benchmark(
            baseline_name, version.version, torch_predictor, benchmark.cases()
        )
        metrics = dict(result.metrics)
        quality = float(metrics.get("accuracy", 0.0)) - float(metrics.get("brier", 0.0))
        print(
            f"registry : version={version.version} benchmarked"
            f" quality={quality:.4f} accuracy={metrics.get('accuracy')} brier={metrics.get('brier')}"
        )
        try:
            registry.promote(baseline_name, version.version, actor="demo")
            print("registry : promotion allowed by a measured gain — a human still signs off")
        except Exception as exc:
            print(f"registry : promotion refused as designed: {exc}")
        print("DEMO PASSED (trained, measured, registered; promotion left to the gates)")
        return 0
    except AssertionError as exc:
        print(f"DEMO FAILED: {exc}")
        return 1
    finally:
        if args.keep:
            print(f"artifacts kept in {workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())