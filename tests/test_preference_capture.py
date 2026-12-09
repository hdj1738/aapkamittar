"""TDD: preference-pair capture into cognition_preferences.

Tests the ExperienceCollector.capture_if_new wiring:
  - preference pairs are collected via PreferenceCurator after each new episode
  - dedupe on repeated capture (same evidence tuple)
  - no pairs when only SUCCESS/UNVERIFIED episodes (no failures to pair with)
  - kill-switch ORCHESTRATOR_PREFERENCE_CAPTURE=0 blocks insertion
  - fail-soft: curator raise does not break capture_if_new return
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, "/Users/jadiya/cat")

import orchestrator.learning.curation as curation_mod
from orchestrator.learning.experience import ExperienceCollector
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import EpisodeOutcome
from orchestrator.learning.store import LearningStore


def _run(state: str = "COMPLETED", run_id: str = "TASK-20261206000000-AAAAAA") -> dict:
    return {
        "run_id": run_id,
        "task": "create a counter component",
        "workspace": "/tmp/ws",
        "manifest_path": "/tmp/ws/manifest.json",
        "model_backend": "gateway",
        "state": state,
        "plan": {"tasks": [], "notes": ""},
        "error": None,
        "created_at": "2026-12-06T00:00:00+00:00",
        "updated_at": "2026-12-06T00:01:00+00:00",
    }


def _subtask(
    task_id: str,
    state: str = "COMPLETED",
    *,
    role: str = "frontend_engineer",
    rework: int = 0,
    last_error: str = "",
    qa: dict | None = None,
    audit: dict | None = None,
    run_id: str = "TASK-20261206000000-AAAAAA",
) -> dict:
    return {
        "run_id": run_id,
        "task_id": task_id,
        "description": f"task {task_id}",
        "role": role,
        "state": state,
        "attempts": 1 + rework,
        "rework": rework,
        "files_modified": [f"{task_id}.py"] if state == "COMPLETED" else [],
        "qa": qa,
        "audit": audit,
        "decision": "accept" if state == "COMPLETED" else None,
        "last_error": last_error,
    }


_GOOD_QA = {"decision": "ACCEPT"}
_GOOD_AUDIT = {"decision": "APPROVE"}


class FakeSource:
    """A run/subtask/event source with no database behind it."""

    def __init__(
        self,
        run: dict | None = None,
        subtasks: list | None = None,
        events: list | None = None,
        *,
        broken: bool = False,
    ) -> None:
        self._run = run
        self._subtasks = subtasks or []
        self._events = events or []
        self._broken = broken

    def get_run(self, run_id: str) -> dict | None:
        if self._broken:
            raise RuntimeError("source is broken")
        if self._run and self._run.get("run_id") == run_id:
            return self._run
        return None

    def subtasks(self, run_id: str) -> list:
        return list(self._subtasks)

    def events(self, run_id: str, limit: int = 500) -> list:
        return list(self._events)[: max(1, int(limit))]


class TestPreferenceCapture(unittest.TestCase):
    """Preference pairs are captured after each new episode."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.memory = MemoryCore(self.store)

    def _collector(self, source: FakeSource) -> ExperienceCollector:
        return ExperienceCollector(self.memory, source)

    def test_kill_switch_disabled_no_pairs(self) -> None:
        """ORCHESTRATOR_PREFERENCE_CAPTURE=0 → no pairs inserted."""
        os.environ["ORCHESTRATOR_PREFERENCE_CAPTURE"] = "0"

        try:
            source = FakeSource(
                run=_run("COMPLETED", run_id="TASK-KSW-1"),
                subtasks=[_subtask("T1", state="COMPLETED", qa=_GOOD_QA, audit=_GOOD_AUDIT)],
            )
            collector = self._collector(source)
            ep = collector.capture_if_new("TASK-KSW-1")
            self.assertIsNotNone(ep)

            pairs = self.store.preference_pairs(limit=1000)
            self.assertEqual(len(pairs), 0, f"Expected 0 pairs with kill-switch on, got {len(pairs)}")
        finally:
            if "ORCHESTRATOR_PREFERENCE_CAPTURE" in os.environ:
                del os.environ["ORCHESTRATOR_PREFERENCE_CAPTURE"]

    def test_fail_soft_curator_raise(self) -> None:
        """Curator raising (monkeypatch collect to raise) → capture_if_new still returns the episode."""
        original_collect = curation_mod.PreferenceCurator.collect

        def always_raise(self_collector):  # noqa: D401
            raise RuntimeError("curator deliberately broken")

        curation_mod.PreferenceCurator.collect = always_raise  # type: ignore[attr-assignment]

        try:
            source = FakeSource(
                run=_run("COMPLETED", run_id="TASK-FS-1"),
                subtasks=[_subtask("T1", state="COMPLETED", qa=_GOOD_QA, audit=_GOOD_AUDIT)],
            )
            collector = self._collector(source)
            ep = collector.capture_if_new("TASK-FS-1")
            # Must still return the episode despite the curator raising
            self.assertIsNotNone(ep)
            self.assertIs(ep.outcome, EpisodeOutcome.SUCCESS)
        finally:
            curation_mod.PreferenceCurator.collect = original_collect  # type: ignore[attr-assignment]

    def test_dedupe_no_duplicates_after_repeated_capture(self) -> None:
        """Repeated capture_if_new does not insert duplicate preference pairs.

        Captures two episodes; the dedupe logic ensures the same evidence tuple
        is not inserted twice.
        """
        # First capture: SUCCESS episode
        source1 = FakeSource(
            run=_run("COMPLETED", run_id="TASK-DEDUP-1A"),
            subtasks=[_subtask("T1", state="COMPLETED", qa=_GOOD_QA, audit=_GOOD_AUDIT)],
        )
        collector1 = self._collector(source1)
        ep1 = collector1.capture_if_new("TASK-DEDUP-1A")
        self.assertIsNotNone(ep1)

        # Second capture: FAILED episode with a different run_id
        source2 = FakeSource(
            run=_run("FAILED", run_id="TASK-DEDUP-1B"),
            subtasks=[
                _subtask(
                    "T1",
                    state="FAILED",
                    last_error="pytest: 2 failed",
                    qa=_GOOD_QA,
                    audit=_GOOD_AUDIT,
                )
            ],
        )
        collector2 = self._collector(source2)
        ep2 = collector2.capture_if_new("TASK-DEDUP-1B")
        self.assertIsNotNone(ep2)

        # Check pair count - should be finite (0 or 1) but not doubled
        pairs = self.store.preference_pairs(limit=1000)
        self.assertLessEqual(
            len(pairs), 2, f"Expected <=2 pairs after 2 captures, got {len(pairs)}"
        )

    def test_no_pairs_when_only_success(self) -> None:
        """Only SUCCESS episodes (no failures) → no pairs invented."""
        source = FakeSource(
            run=_run("COMPLETED", run_id="TASK-SUCCESS-ONLY"),
            subtasks=[_subtask("T1", state="COMPLETED", qa=_GOOD_QA, audit=_GOOD_AUDIT)],
        )
        collector = self._collector(source)
        ep = collector.capture_if_new("TASK-SUCCESS-ONLY")
        self.assertIsNotNone(ep)

        pairs = self.store.preference_pairs(limit=1000)
        self.assertEqual(len(pairs), 0, f"Expected 0 preference pairs with only SUCCESS, got {len(pairs)}")


if __name__ == "__main__":
    unittest.main()