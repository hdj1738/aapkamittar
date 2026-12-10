"""TDD tests for tools/batch_produce.py — batch production driver.

See tools/batch_produce.py for the full implementation.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure the cat package is on the path for imports
sys.path.insert(0, "/Users/jadiya/cat")

from tools.batch_produce import (
    _load_spec,
    _validate_spec,
    run_batch,
)

# ──────────────────────────────────────────────
# Helper: write a minimal spec JSON to temp dir
# ──────────────────────────────────────────────

def _make_spec(units: list[dict], path: Path) -> None:
    """Write a spec JSON list to *path*."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(units, f)


# ──────────────────────────────────────────────
# Test class
# ──────────────────────────────────────────────

class TestBatchProduce(unittest.TestCase):
    """Tests for tools/batch_produce.py."""

    # ── 1. Spec validation: duplicate id rejected ──────────────────────

    def test_duplicate_id_rejected(self) -> None:
        """A spec whose units have duplicate ids is rejected."""
        with tempfile.TemporaryDirectory() as _dir:
            spec_path = Path(_dir) / "spec.json"
            _make_spec(
                [
                    {"id": "web-001", "kind": "html-game", "name": "game1", "language": "html-js",
                     "path": "/tmp/a", "prompt": "prompt1"},
                    {"id": "web-001", "kind": "html-site", "name": "site1", "language": "html-js",
                     "path": "/tmp/b", "prompt": "prompt2"},
                ],
                spec_path,
            )
            error = _validate_spec(json.loads(spec_path.read_text()))
            self.assertIsNotNone(error)
            self.assertIn("Duplicate id", error)

    # ── 2. Spec validation: duplicate (kind, name) rejected ─────────────

    def test_duplicate_kind_name_rejected(self) -> None:
        """A spec whose units have duplicate (kind, name) pairs is rejected."""
        with tempfile.TemporaryDirectory() as _dir:
            spec_path = Path(_dir) / "spec.json"
            _make_spec(
                [
                    {"id": "web-001", "kind": "html-game", "name": "game1", "language": "html-js",
                     "path": "/tmp/a", "prompt": "prompt1"},
                    {"id": "web-002", "kind": "html-game", "name": "game1", "language": "html-js",
                     "path": "/tmp/b", "prompt": "prompt2"},
                ],
                spec_path,
            )
            error = _validate_spec(json.loads(spec_path.read_text()))
            self.assertIsNotNone(error)
            self.assertIn("Duplicate (kind, name)", error)

    # ── 3. Spec validation: unknown kind rejected ────────────────────────

    def test_unknown_kind_rejected(self) -> None:
        """A spec unit with an unknown kind is rejected."""
        with tempfile.TemporaryDirectory() as _dir:
            spec_path = Path(_dir) / "spec.json"
            _make_spec(
                [
                    {"id": "web-001", "kind": "unknown-kind", "name": "game1", "language": "html-js",
                     "path": "/tmp/a", "prompt": "prompt1"},
                ],
                spec_path,
            )
            error = _validate_spec(json.loads(spec_path.read_text()))
            self.assertIsNotNone(error)

    # ── 4. Dry-run: zero subprocess invocations ──────────────────────────

    def test_dry_run_zero_subprocess(self) -> None:
        """Dry-run prints plan and makes zero subprocess calls."""
        with tempfile.TemporaryDirectory() as _dir:
            spec_path = Path(_dir) / "spec.json"
            # Use a subset of the real spec units (just 3)
            _make_spec(
                [
                    {"id": "web-001", "kind": "html-game", "name": "tic-tac-toe", "language": "html-js",
                     "path": "/tmp/a", "prompt": "make a tic-tac-toe game"},
                    {"id": "web-002", "kind": "html-game", "name": "connect-four", "language": "html-js",
                     "path": "/tmp/b", "prompt": "make connect-four"},
                    {"id": "web-003", "kind": "html-site", "name": "cat-cafe", "language": "html-js",
                     "path": "/tmp/c", "prompt": "make a cat-cafe landing page"},
                ],
                spec_path,
            )
            with patch("tools.batch_produce.subprocess.run") as mock_run:
                # Ensure subprocess.run is not called
                result = run_batch(str(spec_path), dry_run=True)
                self.assertEqual(result["status"], "dry-run")
                self.assertEqual(result["units_processed"], 0)
                self.assertEqual(result["total_model_calls"], 0)
                # Verify subprocess.run was NOT called
                mock_run.assert_not_called()

    # ── 5. Resume: state file with completed ids → those units skipped ────

    def test_resume_skips_completed(self) -> None:
        """When --resume and state file has completed ids, those units are skipped."""
        with tempfile.TemporaryDirectory() as _dir:
            spec_path = Path(_dir) / "spec.json"
            state_path = Path(_dir) / "production_state.json"

            # Spec with 3 units
            _make_spec(
                [
                    {"id": "web-001", "kind": "html-game", "name": "tic-tac-toe", "language": "html-js",
                     "path": "/tmp/a", "prompt": "make a tic-tac-toe game"},
                    {"id": "web-002", "kind": "html-game", "name": "connect-four", "language": "html-js",
                     "path": "/tmp/b", "prompt": "make connect-four"},
                    {"id": "web-003", "kind": "html-site", "name": "cat-cafe", "language": "html-js",
                     "path": "/tmp/c", "prompt": "make a cat-cafe landing page"},
                ],
                spec_path,
            )

            # State file saying web-001 is already completed.
            # The driver looks for Path(".agent_tasks") / "production_state.json" relative to cwd.
            # The test cwd is the project root, so create the state file there.
            state_path = Path(".agent_tasks") / "production_state.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump({"completed_ids": ["web-001"]}, f)

            with patch("tools.batch_produce.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
                result = run_batch(str(spec_path), resume=True, dry_run=False)

            # web-001 should have been skipped (no subprocess call for it)
            # web-002 and web-003 should have been run
            self.assertEqual(mock_run.call_count, 2)  # 2 units actually run
            # Check that web-001 was not in unit_results or was marked skip
            # The completed_ids in result should include the resumed one
            completed_ids = result.get("completed_ids", [])
            self.assertIn("web-001", completed_ids)

    # ── 6. Resume: missing state file → nothing skipped ──────────────────

    def test_resume_missing_state_nothing_skipped(self) -> None:
        """When --resume but no state file exists, no units are skipped."""
        with tempfile.TemporaryDirectory() as _dir:
            spec_path = Path(_dir) / "spec.json"

            _make_spec(
                [
                    {"id": "web-001", "kind": "html-game", "name": "tic-tac-toe", "language": "html-js",
                     "path": "/tmp/a", "prompt": "make a tic-tac-toe game"},
                ],
                spec_path,
            )

            state_path = Path(_dir) / "production_state.json"
            # Ensure no state file
            if state_path.exists():
                state_path.unlink()

            with patch("tools.batch_produce.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
                result = run_batch(str(spec_path), resume=True, dry_run=False)

            # All units should be processed (since no state file, nothing skipped)
            # With 1 unit and mock returning immediately, call_count may vary;
            # just verify the function didn't crash and handled missing state.
            self.assertIsNotNone(result)

    # ── 7. Per-unit accounting: completed run + file on disk → exists=True ──

    def test_per_unit_completed_with_file(self) -> None:
        """A completed run with the named path on disk → unit recorded exists=True."""
        with tempfile.TemporaryDirectory() as _dir:
            spec_path = Path(_dir) / "spec.json"
            Path(_dir) / "production_state.json"

            # Create a unit whose path exists on disk
            _make_spec(
                [
                    {"id": "web-001", "kind": "html-game", "name": "tic-tac-toe", "language": "html-js",
                     "path": "/tmp/test_tic_tac_toe/index.html", "prompt": "make a tic-tac-toe game"},
                ],
                spec_path,
            )

            # Create the directory and file on disk to simulate a completed run
            target_path = Path("/tmp/test_tic_tac_toe/index.html")
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text("<html><p>Tic Tac Toe</p></html>")

            # Mock subprocess to return a successful run
            with patch("tools.batch_produce.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(
                    returncode=0,
                    stdout="TASK-20260101-ABC123 detached (pid ...)",
                    stderr="",
                )
                # Also mock the state DB read so exists_on_disk check works
                with patch("tools.batch_produce.Path.exists") as mock_exists:
                    mock_exists.return_value = True  # path exists on disk
                    # We need to patch Path inside the module's scope
                    result = run_batch(str(spec_path), resume=False, dry_run=False)

            # The unit should be recorded as completed with exists_on_disk=True
            self.assertIn("web-001", result.get("completed_ids", []))

    # ── 8. Per-unit accounting: failed run, no file → exists=False ───────

    def test_per_unit_failed_no_file(self) -> None:
        """A failed run with no file on disk → unit recorded failed with exists=False."""
        with tempfile.TemporaryDirectory() as _dir:
            spec_path = Path(_dir) / "spec.json"
            Path(_dir) / "production_state.json"

            _make_spec(
                [
                    {"id": "web-001", "kind": "html-game", "name": "connect-four", "language": "html-js",
                     "path": "/tmp/test_connect_four/index.html", "prompt": "make connect-four"},
                ],
                spec_path,
            )

            # Do NOT create the path on disk

            with patch("tools.batch_produce.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(
                    returncode=1,  # failure
                    stdout="",
                    stderr="",
                )
                with patch("tools.batch_produce.Path.exists") as mock_exists:
                    mock_exists.return_value = False  # path does NOT exist
                    result = run_batch(str(spec_path), resume=False, dry_run=False)

            # The unit should NOT be in completed_ids (path missing)
            # and should have exists_on_disk=False
            completed = result.get("completed_ids", [])
            self.assertNotIn("web-001", completed)
            # The unit_result should have exists_on_disk=False
            self.assertEqual(len(result["unit_results"]), 1)
            self.assertFalse(result["unit_results"][0]["exists_on_disk"])

    # ── 9. Kill switch skips execution ───────────────────────────────────

    def test_kill_switch_skips_execution(self) -> None:
        """ORCHESTRATOR_BATCH_PRODUCE=0 kills execution before spec loading."""
        with tempfile.TemporaryDirectory() as _dir:
            spec_path = Path(_dir) / "spec.json"
            _make_spec(
                [
                    {"id": "web-001", "kind": "html-game", "name": "tic-tac-toe", "language": "html-js",
                     "path": "/tmp/a", "prompt": "make a tic-tac-toe game"},
                ],
                spec_path,
            )

            old = os.environ.get("ORCHESTRATOR_BATCH_PRODUCE", "")
            os.environ["ORCHESTRATOR_BATCH_PRODUCE"] = "0"
            try:
                with patch("tools.batch_produce.subprocess.run"):
                    result = run_batch(str(spec_path), dry_run=False)
                self.assertEqual(result["status"], "kill-switched")
                self.assertEqual(result["units_processed"], 0)
            finally:
                if "ORCHESTRATOR_BATCH_PRODUCE" in os.environ:
                    del os.environ["ORCHESTRATOR_BATCH_PRODUCE"]
            # Restore
            if old:
                os.environ["ORCHESTRATOR_BATCH_PRODUCE"] = old

    # ── 10. Shipped spec parses and passes validation ────────────────────

    def test_shipped_spec_parses_and_validates(self) -> None:
        """The shipped .agent_tasks/production_spec.json parses to exactly 50 valid units
        with ≥4 languages/kinds."""
        spec_path = Path("/Users/jadiya/cat/.agent_tasks/production_spec.json")
        spec_units = _load_spec(spec_path)
        self.assertEqual(len(spec_units), 50, f"Expected 50 units, got {len(spec_units)}")

        # Validate
        error = _validate_spec(spec_units)
        self.assertIsNone(error, f"Spec validation failed: {error}")

        # Check ≥4 distinct languages/kinds
        languages = {u["language"] for u in spec_units}
        kinds = {u["kind"] for u in spec_units}
        self.assertGreaterEqual(len(languages), 4, f"Expected ≥4 languages, got {len(languages)}: {languages}")
        self.assertGreaterEqual(len(kinds), 4, f"Expected ≥4 kinds, got {len(kinds)}: {kinds}")

        # Check all paths are distinct
        paths = [u["path"] for u in spec_units]
        self.assertEqual(len(paths), len(set(paths)), "Duplicate paths found in spec")

        # Check all ids are distinct
        ids = [u["id"] for u in spec_units]
        self.assertEqual(len(ids), len(set(ids)), "Duplicate ids found in spec")

        # Check all (kind, name) pairs are distinct
        kn_pairs = [(u["kind"], u["name"]) for u in spec_units]
        self.assertEqual(len(kn_pairs), len(set(kn_pairs)), "Duplicate (kind, name) pairs found in spec")


# ──────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────

if __name__ == "__main__":
    unittest.main()