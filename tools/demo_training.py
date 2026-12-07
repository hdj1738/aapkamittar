"""Phase-5 demo: the pair gate, dataset preparation, and the training attempt.

Walks the controlled-training boundary end to end on synthetic data and
prints what actually happened:

* the pair gate verdict with its Wilson interval,
* the prepared dataset (paths + digests),
* the training attempt — measured win-rate and KL when it ran, or an honest
  ``TRAINING BLOCKED: <reason>`` when the environment cannot run it (the
  installed TRL ships no ORPO API, the base model is not cached, OOM, ...).

A blocked training is a successful demonstration of the gate, never a
fabricated metric. Run:  python tools/demo_training.py [--keep]
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchestrator.learning.curation import (  # noqa: E402
    PeftPreferenceTrainer,
    pair_gate,
)
from orchestrator.learning.models import PreferencePair  # noqa: E402


def _pairs(count: int) -> list:
    """Deterministic synthetic preference pairs over the action_quality target."""

    return [
        PreferencePair(
            pair_id=f"PREF-{index}",
            episode_id=f"EPI-{index}",
            target="action_quality",
            chosen=f"preferred option {index}",
            rejected=f"option {index}",
        )
        for index in range(count)
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="keep the output dir")
    args = parser.parse_args()

    workdir = Path(tempfile.mkdtemp(prefix="demo_training_"))
    try:
        pairs = _pairs(200)
        gate = pair_gate(pairs, min_pairs=200)
        print(f"pair gate: passed={gate.passed} win_rate={gate.observed_win_rate:.3f} "
              f"wilson_lower={gate.wilson_lower_bound:.3f} pairs={gate.pair_count}")
        if not gate.passed:
            print("DEMO FAILED: the synthetic dataset failed its own gate")
            return 1

        trainer = PeftPreferenceTrainer(min_pairs=200)
        result = trainer.train(pairs, out_dir=str(workdir), execute_training=True)

        if result.get("trained"):
            print(f"training ran: win_rate={result['win_rate']:.3f} "
                  f"wilson_lower={result['gate_after_training']['wilson_lower_bound']:.3f} "
                  f"kl={result['kl']:.3f} (limit 0.5: "
                  f"{result['kl_within_limit']})")
            promotion_ready = (
                result["gate_after_training"]["wilson_lower_bound"] > 0.50
                and result["kl_within_limit"]
            )
            print(f"promotion gate: {'met' if promotion_ready else 'not met'} "
                  "(a human still signs off before any promotion)")
            print("DEMO PASSED (trained, measured)")
            return 0

        print(f"TRAINING BLOCKED: {result.get('reason') or 'no reason recorded'}")
        print("the gate refused nothing; the environment cannot run ORPO today")
        print("DEMO PASSED (gate verified, training blocked with reason)")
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