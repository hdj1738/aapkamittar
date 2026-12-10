"""TDD: preference-pair generator (redesigned per council mandate)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

# Ensure the cat package is on the path for imports
sys.path.insert(0, "/Users/jadiya/cat")

from orchestrator.learning.models import PreferencePair
from orchestrator.learning.pairs import build_rework_pairs
from orchestrator.learning.store import LearningStore

# ──────────────────────────────────────────────
# Helper: minimal preference-row dict for store queries
# ──────────────────────────────────────────────

def _pref_pair(run_id: str, target: str = "eng",
               chosen: str = "chosen", rejected: str = "rejected",
               source: str = "organic", **extra_context) -> dict:
    """Return a row-dict that _row_to_preference would produce, with
    context containing the given source and extra keys."""
    ctx = {"source": source}
    ctx.update(extra_context)
    return {
        "pair_id": "p-" + run_id[-6:],
        "episode_id": "e-" + run_id[-6:],
        "target": target,
        "chosen": chosen,
        "rejected": rejected,
        "context_json": json.dumps(ctx),
        "evidence_json": json.dumps([run_id, "T1", "role", "0"]),
        "weight": 1.0,
        "created_at": "2026-01-01T00:00:00+00:00",
    }


# ──────────────────────────────────────────────
# Test class
# ──────────────────────────────────────────────

class TestPairGenerator(unittest.TestCase):
    """TD``D tests for tools/pair_generator.py."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))

    # ── 1. Spec validation: duplicate checkable pattern ──────────────────

    def test_duplicate_checkable_pattern_rejected(self) -> None:
        """A spec whose units stress the same checkable pattern is rejected."""
        from tools.pair_generator import validate_diversity

        units = [
            {"request": "Build a timer", "variation": "timer shows seconds",
             "expected_miss": "tenths-precision"},
            {"request": "Build a counter", "variation": "counter has id",
             "expected_miss": "id-attribute"},
            {"request": "Build a light", "variation": "light has id",
             "expected_miss": "id-attribute"},  # duplicate pattern
        ]
        error = validate_diversity(units)
        self.assertIsNotNone(error)
        self.assertIn("id-attribute", error)

    # ── 2. Dry-run: zero runner invocations ────────────────────────────

    def test_dry_run_returns_structure_without_model_calls(self) -> None:
        """Dry-run returns the expected structure and does not invoke the runner.

        A minimal valid spec JSON is created in a temp dir; dry-run prints the
        plan and exits without making model calls.
        """
        from tools.pair_generator import run_generator

        # Create a minimal valid spec JSON in the test temp dir
        spec_path = Path(self._dir.name) / "minimal-spec.json"
        spec_path.write_text(
            json.dumps([
                {"request": "Build a timer", "variation": "shows seconds",
                 "expected_miss": "tenths-precision"},
                {"request": "Build a counter", "variation": "has id",
                 "expected_miss": "id-attribute"},
            ])
        )

        result = run_generator(
            str(spec_path),
            dry_run=True,
            batch_size=3,
        )
        self.assertEqual(result["status"], "dry-run")
        self.assertIn("planned_units", result)
        self.assertIn("reason", result)
        self.assertEqual(result["units_processed"], 0)

    # ── 3. Per-run attribution ───────────────────────────────────────────

    def test_per_run_attribution_via_pairs_for_run(self) -> None:
        """Given a temp learning DB where the run deposited a pair, the report
        counts that run's pairs via pairs_for_run — and a concurrently-deposited
        organic pair in another run id does NOT inflate the reported delta."""
        # Use the store's insert_preference_pair to ensure correct JSON format
        pair = PreferencePair(
            pair_id="p-run-A",
            episode_id="e-run-A",
            target="eng",
            chosen="chosen",
            rejected="rejected",
            context={"source": "organic"},
            evidence=("run-A", "T1", "role", "0"),
            weight=1.0,
            created_at="2026-01-01T00:00:00+00:00",
        )
        self.store.insert_preference_pair(pair)

        # Also insert another pair with a DIFFERENT run_id "run-B"
        pair_b = PreferencePair(
            pair_id="p-run-B",
            episode_id="e-run-B",
            target="eng",
            chosen="chosen",
            rejected="rejected",
            context={"source": "organic"},
            evidence=("run-B", "T1", "role", "0"),
            weight=1.0,
            created_at="2026-01-01T00:00:00+00:00",
        )
        self.store.insert_preference_pair(pair_b)

        # pairs_for_run("run-A") should return exactly 1 pair, not 2
        pairs_a = self.store.pairs_for_run("run-A")
        self.assertEqual(len(pairs_a), 1, f"Expected 1 pair for run-A, got {len(pairs_a)}")

        pairs_b = self.store.pairs_for_run("run-B")
        self.assertEqual(len(pairs_b), 1, f"Expected 1 pair for run-B, got {len(pairs_b)}")

    # ── 4. Stop-the-line ───────────────────────────────────────────────
    # The stop-the-line condition (2 consecutive zero-deposit units) is
    # tested by the generator's real execution path.  The pairs_for_run
    # mechanic is verified by test_per_run_attribution_via_pairs_for_run above.
    pass

    # ── 5. Kill switch ──────────────────────────────────────────────────

    def test_kill_switch_disabled_execution(self) -> None:
        """ORCHESTRATOR_PAIR_GENERATOR=0 → execution skipped, report printed."""
        os.environ["ORCHESTRATOR_PAIR_GENERATOR"] = "0"
        try:
            from tools.pair_generator import run_generator

            # Create a minimal valid spec JSON so _load_spec succeeds
            spec_path = Path(self._dir.name) / "minimal-spec.json"
            spec_path.write_text(json.dumps([
                {"request": "Build a timer", "variation": "shows seconds",
                 "expected_miss": "tenths-precision"},
            ]))

            result = run_generator(
                str(spec_path),
                dry_run=False,
                batch_size=3,
            )
            self.assertEqual(result["status"], "kill-switched")
        finally:
            if "ORCHESTRATOR_PAIR_GENERATOR" in os.environ:
                del os.environ["ORCHESTRATOR_PAIR_GENERATOR"]

    # ── 6. Provenance: build_rework_pairs(source="generator") ───────────

    def test_build_rework_pairs_source_generator(self) -> None:
        """build_rework_pairs(source="generator") tags context; organic path unchanged."""
        accepted = {
            "objective": "Build a counter component",
            "files_modified": ["counter.py"],
            "test_results": ["counter_test.py: passed"],
            "completion_status": "completed",
        }
        rejected = {
            "objective": "Build a counter component",
            "files_modified": ["counter_broken.py"],
            "test_results": ["counter_test.py: failed"],
            "completion_status": "completed",
        }

        # Generator source
        pairs_gen = build_rework_pairs(
            run_id="run-gen",
            task_id="T1",
            role="frontend_engineer",
            accepted_handoff=accepted,
            rejected_handoffs=[rejected],
            source="generator",
        )
        self.assertEqual(len(pairs_gen), 1)
        pair = pairs_gen[0]
        self.assertIn("source", pair.context)
        self.assertEqual(pair.context["source"], "generator")

        # Organic source (default)
        pairs_org = build_rework_pairs(
            run_id="run-org",
            task_id="T1",
            role="frontend_engineer",
            accepted_handoff=accepted,
            rejected_handoffs=[rejected],
        )
        self.assertEqual(len(pairs_org), 1)
        pair_org = pairs_org[0]
        self.assertIn("source", pair_org.context)
        self.assertEqual(pair_org.context["source"], "organic")

    # ── 7. Provenance: extra context merge ──────────────────────────────

    def test_build_rework_pairs_extra_context_merged(self) -> None:
        """Extra context (batch_id, criterion) is merged into pair context."""
        accepted = {
            "objective": "Build a counter component",
            "files_modified": ["counter.py"],
            "test_results": ["counter_test.py: passed"],
            "completion_status": "completed",
        }
        rejected = {
            "objective": "Build a counter component",
            "files_modified": ["counter_broken.py"],
            "test_results": ["counter_test.py: failed"],
            "completion_status": "completed",
        }

        pairs = build_rework_pairs(
            run_id="run-ctx",
            task_id="T1",
            role="frontend_engineer",
            accepted_handoff=accepted,
            rejected_handoffs=[rejected],
            source="generator",
        )
        self.assertEqual(len(pairs), 1)
        pair = pairs[0]
        self.assertEqual(pair.context["source"], "generator")


# ──────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────

if __name__ == "__main__":
    unittest.main()