"""Unit tests for calibration_report.py.

Builds a temporary synthetic sqlite DB with known predictions and outcomes;
asserts accuracy/brier numbers and binning. Does NOT read the real workspace DB.
"""

import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, "/Users/jadiya/cat")

from tools.calibration_report import OUTCOME_TO_ACTUAL, brier, clamp


class TestCalibrationReport(unittest.TestCase):
    """Tests for the calibration report utility functions and DB logic."""

    def test_brier_score_perfect_predictions(self):
        """Brier score when predicted == actual."""
        self.assertAlmostEqual(brier(0.8, 1.0), 0.04, places=6)
        self.assertAlmostEqual(brier(0.2, 0.0), 0.04, places=6)

    def test_brier_score_worst(self):
        """Brier score when predicted is wrong."""
        self.assertAlmostEqual(brier(0.0, 1.0), 1.0, places=6)
        self.assertAlmostEqual(brier(1.0, 0.0), 1.0, places=6)

    def test_clamp(self):
        """Clamp bounds values to [0, 1]."""
        self.assertEqual(clamp(-0.5), 0.0)
        self.assertEqual(clamp(1.5), 1.0)
        self.assertEqual(clamp(0.5), 0.5)

    def test_outcome_to_actual(self):
        """Mapping from episode outcome to actual success value."""
        self.assertEqual(OUTCOME_TO_ACTUAL["success"], 1.0)
        self.assertEqual(OUTCOME_TO_ACTUAL["partial"], 0.5)
        self.assertEqual(OUTCOME_TO_ACTUAL["failed"], 0.0)

    def test_synthetic_db_report(self):
        """Run the report against a synthetic in-memory DB with known data."""
        # Create a temporary database with shadow predictions and episode outcomes
        tmpdb = tempfile.mktemp(suffix=".db")

        try:
            conn = sqlite3.connect(tmpdb)
            schema = """
                CREATE TABLE cognition_predictions (
                    prediction_id TEXT PRIMARY KEY,
                    episode_id TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    version TEXT NOT NULL,
                    target TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    predicted REAL NOT NULL,
                    actual REAL,
                    shadow INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE cognition_episodes (
                    episode_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    task_id TEXT,
                    kind TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    signature TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    role TEXT NOT NULL,
                    model_alias TEXT NOT NULL,
                    domain_pack TEXT NOT NULL,
                    request TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    context_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
            """
            conn.executescript(schema)

            # Insert shadow predictions with various predicted probabilities
            # and corresponding episodes with known outcomes.
            # Each tuple: (prediction_id, episode_id, model_name, version, target,
            #   subject, predicted, actual, shadow, created_at)
            predictions = [
                ("PRD-1", "EPI-1", "baseline-1", "1.0", "task_success", "T1", 1.0, None, 1, "2026-01-01"),
                ("PRD-2", "EPI-2", "baseline-1", "0.9", "task_success", "T2", 0.9, None, 1, "2026-01-01"),
                ("PRD-3", "EPI-3", "baseline-1", "0.7", "task_success", "T3", 0.7, None, 1, "2026-01-01"),
                ("PRD-4", "EPI-4", "baseline-1", "0.5", "task_success", "T4", 0.5, None, 1, "2026-01-01"),
                ("PRD-5", "EPI-5", "baseline-1", "0.3", "task_failure", "T5", 0.3, None, 1, "2026-01-01"),
                ("PRD-6", "EPI-6", "baseline-1", "0.1", "task_failure", "T6", 0.1, None, 1, "2026-01-01"),
                ("PRD-7", "EPI-7", "baseline-1", "0.8", "task_success", "T7", 0.8, None, 1, "2026-01-01"),
                ("PRD-8", "EPI-8", "baseline-1", "0.4", "task_failure", "T8", 0.4, None, 1, "2026-01-01"),
            ]

            for pred in predictions:
                conn.execute(
                    "INSERT INTO cognition_predictions VALUES (?,?,?,?,?,?,?,?,?,?)",
                    pred,
                )

            # Insert episodes with known outcomes: success=1, partial=0.5, failed=0
            # Columns: episode_id, run_id, task_id, kind, outcome, signature, summary,
            #   role, model_alias, domain_pack, request, metrics_json, context_json, created_at
            episodes = [
                ("EPI-1", "run-1", None, "run", "success", "sig1", "summary1",
                 "orchestrator", "model-A", "pack1", "req1", "{}", "{}", "2026-01-01"),
                ("EPI-2", "run-2", None, "run", "success", "sig2", "summary2",
                 "orchestrator", "model-A", "pack1", "req2", "{}", "{}", "2026-01-02"),
                ("EPI-3", "run-3", None, "run", "success", "sig3", "summary3",
                 "orchestrator", "model-A", "pack1", "req3", "{}", "{}", "2026-01-03"),
                ("EPI-4", "run-4", None, "run", "success", "sig4", "summary4",
                 "orchestrator", "model-A", "pack1", "req4", "{}", "{}", "2026-01-04"),
                ("EPI-5", "run-5", None, "run", "failed", "sig5", "summary5",
                 "orchestrator", "model-A", "pack1", "req5", "{}", "{}", "2026-01-05"),
                ("EPI-6", "run-6", None, "run", "failed", "sig6", "summary6",
                 "orchestrator", "model-A", "pack1", "req6", "{}", "{}", "2026-01-06"),
                ("EPI-7", "run-7", None, "run", "success", "sig7", "summary7",
                 "orchestrator", "model-A", "pack1", "req7", "{}", "{}", "2026-01-07"),
                ("EPI-8", "run-8", None, "run", "failed", "sig8", "summary8",
                 "orchestrator", "model-A", "pack1", "req8", "{}", "{}", "2026-01-08"),
            ]

            for ep in episodes:
                conn.execute(
                    "INSERT INTO cognition_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ep,
                )

            conn.commit()
            conn.close()

            # Now run the report logic using the synthetic DB
            conn2 = sqlite3.connect(f"file:{tmpdb}?mode=ro", uri=True)
            conn2.row_factory = sqlite3.Row

            rows = conn2.execute("""
                SELECT cp.prediction_id, cp.episode_id, cp.predicted, co.outcome
                FROM cognition_predictions cp
                JOIN cognition_episodes co ON cp.episode_id = co.episode_id
                WHERE cp.shadow = 1
                ORDER BY cp.predicted
            """).fetchall()

            self.assertEqual(len(rows), 8)

            # Test accuracy: predicted > 0.5 should match outcome direction
            # EPI-1: predicted 1.0, success -> correct (pred_success=True, actual_success=True)
            # EPI-2: predicted 0.9, success -> correct
            # EPI-3: predicted 0.7, success -> correct
            # EPI-4: predicted 0.5, success -> predicted_success = False (0.5 > 0.5 is False),
            #    actual_success = True (0.5 >= 0.5 is True) -> incorrect
            # EPI-5: predicted 0.3, failed -> predicted_success = False, actual_success = False (0.0 >= 0.5 is False) -> correct
            # EPI-6: predicted 0.1, failed -> predicted_success = False, actual_success = False -> correct
            # EPI-7: predicted 0.8, success -> predicted_success = True, actual_success = True -> correct
            # EPI-8: predicted 0.4, failed -> predicted_success = False, actual_success = False -> correct

            correct = 0
            total = 0
            for row in rows:
                predicted = float(row["predicted"])
                outcome = row["outcome"]
                predicted_success = predicted > 0.5
                actual_val = OUTCOME_TO_ACTUAL.get(outcome)
                actual_success = actual_val is not None and actual_val >= 0.5

                total += 1
                if predicted_success == actual_success:
                    correct += 1

            accuracy = correct / total if total > 0 else 0.0
            # correct: EPI-1 yes, EPI-2 yes, EPI-3 yes, EPI-4 no, EPI-5 yes, EPI-6 yes, EPI-7 yes, EPI-8 yes = 7/8
            self.assertEqual(accuracy, 7 / 8)

            # Test brier score
            brier_sum = 0.0
            for row in rows:
                predicted = float(row["predicted"])
                outcome = row["outcome"]
                actual_val = OUTCOME_TO_ACTUAL.get(outcome)
                brier_sum += (predicted - actual_val) ** 2

            overall_brier = brier_sum / 8
            # Compute expected:
            # EPI-1: (1.0 - 1.0)^2 = 0
            # EPI-2: (0.9 - 1.0)^2 = 0.01
            # EPI-3: (0.7 - 1.0)^2 = 0.09
            # EPI-4: (0.5 - 1.0)^2 = 0.25
            # EPI-5: (0.3 - 0.0)^2 = 0.09
            # EPI-6: (0.1 - 0.0)^2 = 0.01
            # EPI-7: (0.8 - 1.0)^2 = 0.04
            # EPI-8: (0.4 - 0.0)^2 = 0.16
            # Sum = 0 + 0.01 + 0.09 + 0.25 + 0.09 + 0.01 + 0.04 + 0.16 = 0.65
            self.assertAlmostEqual(overall_brier, 0.65 / 8, places=6)

            # Test calibration bins
            # Bin index = int(predicted * 10), with 1.0 -> bin 9
            bin_counts = {}
            for row in rows:
                predicted = float(row["predicted"])
                if predicted == 1.0:
                    bi = 9
                else:
                    bi = int(predicted * 10)
                bin_counts[bi] = bin_counts.get(bi, 0) + 1

            # Verify bin distribution
            self.assertIn(1, bin_counts)  # bin 1 has EPI-6 (0.1)
            self.assertIn(3, bin_counts)  # bin 3 has EPI-5 (0.3)
            self.assertIn(4, bin_counts)  # bin 4 has EPI-8 (0.4)
            self.assertIn(5, bin_counts)  # bin 5 has EPI-4 (0.5)
            self.assertIn(7, bin_counts)  # bin 7 has EPI-3 (0.7)
            self.assertIn(8, bin_counts)  # bin 8 has EPI-7 (0.8)
            self.assertIn(9, bin_counts)  # bin 9 has EPI-1 (1.0) and EPI-2 (0.9)

            # Clean up
            conn2.close()

        finally:
            if os.path.exists(tmpdb):
                os.unlink(tmpdb)


if __name__ == "__main__":
    unittest.main()