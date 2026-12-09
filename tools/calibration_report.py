#!/usr/bin/env python3
"""Calibration report: shadow predictions vs actual outcomes.

Reads shadow predictions from cognition_predictions (shadow=1) and joins
with cognition_episodes outcomes to compute accuracy, brier score, and
calibration-by-bin measurements.

Read-only DB access mandatory (uri=file:...?mode=ro).
Pure stdlib + sqlite3; no new deps.
"""

import argparse
import sqlite3
import sys
from collections import defaultdict
from typing import Dict, List

# Outcome mapping: episode outcome -> actual success value (0.0 to 1.0)
OUTCOME_TO_ACTUAL = {
    "success": 1.0,
    "partial": 0.5,
    "failed": 0.0,
}


def clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def brier(predicted: float, actual: float) -> float:
    """Brier score for one prediction: (predicted - actual)^2."""
    p = clamp(predicted)
    a = clamp(actual)
    return (p - a) ** 2


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibration report over shadow predictions")
    parser.add_argument("--db", default=".orchestrator/learning.db",
                        help="Path to learning.db (default: .orchestrator/learning.db)")
    args = parser.parse_args()

    db_path = args.db

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception as exc:
        print(f"Error opening DB '{db_path}' read-only: {exc}", file=sys.stderr)
        sys.exit(1)
    conn.row_factory = sqlite3.Row

    try:
        # Fetch shadow predictions joined with episode outcomes
        # shadow=1 means these are shadow predictions (never applied)
        rows = conn.execute("""
            SELECT cp.prediction_id, cp.episode_id, cp.predicted, co.outcome
            FROM cognition_predictions cp
            JOIN cognition_episodes co ON cp.episode_id = co.episode_id
            WHERE cp.shadow = 1
            ORDER BY cp.predicted
        """).fetchall()

        total = len(rows)
        if total == 0:
            print("No shadow predictions found.")
            return

        # All fetched rows are resolved since we JOINed with cognition_episodes
        resolved = total
        unresolved = 0

        # Buckets for calibration
        # We'll use 10 bins: [0.0-0.1), [0.1-0.2), ..., [0.9-1.0]
        bins: Dict[int, List[float]] = defaultdict(list)  # bin_index -> [predicted]
        bin_actual: Dict[int, List[float]] = defaultdict(list)  # bin_index -> [actual]

        accuracy_correct = 0
        accuracy_total = 0
        brier_sum = 0.0

        # Per-outcome tracking
        outcome_stats: Dict[str, Dict[str, float]] = defaultdict(
            lambda: {"count": 0, "correct": 0, "brier_sum": 0.0}
        )

        for row in rows:
            predicted = float(row["predicted"])
            outcome = row["outcome"]

            # Get actual value from outcome mapping
            actual = OUTCOME_TO_ACTUAL.get(outcome)

            # Determine if prediction was "correct" (predicted > 0.5 matches outcome direction)
            predicted_success = predicted > 0.5
            actual_success = actual is not None and actual >= 0.5  # success=1.0 >= 0.5, partial=0.5 >= 0.5, failed=0.0 < 0.5

            if actual is not None:
                # Resolved: we have an actual outcome
                accuracy_total += 1
                if predicted_success == actual_success:
                    accuracy_correct += 1

                brier_sum += brier(predicted, actual)

                # Calibration bin
                bin_index = int(predicted * 10)  # 0..9
                # Handle bin 1.0 exactly -> bin 9
                if predicted == 1.0:
                    bin_index = 9
                bins[bin_index].append(predicted)
                bin_actual[bin_index].append(actual)

                # Per-outcome stats
                outcome_stats[outcome]["count"] += 1
                outcome_stats[outcome]["brier_sum"] += brier(predicted, actual)
                if predicted_success == actual_success:
                    outcome_stats[outcome]["correct"] += 1

        # Overall metrics
        overall_accuracy = accuracy_correct / accuracy_total if accuracy_total > 0 else 0.0
        overall_brier = brier_sum / total if total > 0 else 0.0

        # Per-outcome metrics
        outcome_metrics: Dict[str, Dict[str, float]] = {}
        for cls in ("success", "partial", "failed"):
            stats = outcome_stats.get(cls, {"count": 0, "correct": 0, "brier_sum": 0.0})
            count = stats["count"]
            outcome_metrics[cls] = {
                "accuracy": stats["correct"] / count if count > 0 else 0.0,
                "brier": stats["brier_sum"] / count if count > 0 else 0.0,
                "count": count,
            }

        # Print report
        print("Shadow Prediction Calibration Report")
        print("======================================")
        print(f"DB: {db_path}")
        print(f"Total shadow predictions: {total}")
        print(f"Resolved (matched to episode outcome): {resolved}")
        print(f"Unresolved: {unresolved}")
        print()
        print(f"Overall accuracy: {overall_accuracy:.4f} ({accuracy_correct}/{accuracy_total})")
        print(f"Overall brier score: {overall_brier:.4f}")
        print()

        # Per-outcome breakdown
        print("Accuracy and Brier per outcome class:")
        print(f"{'Class':<12} {'Count':>5} {'Accuracy':>8} {'Brier':>8}")
        print("-" * 40)
        for cls in ("success", "partial", "failed"):
            m = outcome_metrics.get(cls, {"accuracy": 0.0, "brier": 0.0, "count": 0})
            print(f"{cls:<12} {m['count']:>5} {m['accuracy']:>8.4f} {m['brier']:>8.4f}")
        print()

        # Calibration table (bins vs observed frequency)
        print("Calibration table (predicted-probability bins vs observed frequency):")
        print(f"{'Bin':<12} {'Pred Count':>10} {'Observed freq':>14} {'Mean predicted':>13}")
        print("-" * 55)
        for i in range(10):
            low = i / 10.0
            high = (i + 1) / 10.0
            bin_preds = bins.get(i, [])
            if len(bin_preds) == 0:
                print(f"[{low:.1f}-{high:.1f})   {'':>10} {'N/A':>14} {'N/A':>13}")
                continue
            observed_success = sum(1 for a in bin_actual.get(i, []) if a >= 0.5)
            observed_freq = observed_success / len(bin_preds)
            mean_predicted = sum(bin_preds) / len(bin_preds)
            print(f"[{low:.1f}-{high:.1f})   {len(bin_preds):>10} {observed_freq:>14.4f} {mean_predicted:>13.4f}")
        print()

    finally:
        conn.close()


if __name__ == "__main__":
    main()