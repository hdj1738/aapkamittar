"""The experience collector: run → episode + granular experiences.

Capture is fail-soft and idempotent: an unknown or non-terminal run yields
``None``, a malformed source never raises, and a re-capture updates the same
episode instead of duplicating it. The one test against a real
``orchestrator.store.Store`` proves the shapes match production data.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

from orchestrator.contracts import Plan, PlannedTask
from orchestrator.learning.experience import (
    ExperienceCollector,
    episode_signature,
    run_outcome,
)
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import (
    EpisodeOutcome,
    ExperienceKind,
    MemoryKind,
)
from orchestrator.learning.store import LearningStore
from orchestrator.store import RunState, Store


def _run(state: str = "COMPLETED") -> Dict[str, Any]:
    return {
        "run_id": "TASK-20261206000000-AAAAAA",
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
    qa: Optional[Dict[str, Any]] = None,
    audit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "run_id": "TASK-20261206000000-AAAAAA",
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
        run: Optional[Dict[str, Any]] = None,
        subtasks: Optional[List[Dict[str, Any]]] = None,
        events: Optional[List[Dict[str, Any]]] = None,
        *,
        broken: bool = False,
    ) -> None:
        self._run = run
        self._subtasks = subtasks or []
        self._events = events or []
        self._broken = broken

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        if self._broken:
            raise RuntimeError("source is broken")
        if self._run and self._run.get("run_id") == run_id:
            return self._run
        return None

    def subtasks(self, run_id: str) -> List[Dict[str, Any]]:
        return list(self._subtasks)

    def events(self, run_id: str, limit: int = 500) -> List[Dict[str, Any]]:
        return list(self._events)[: max(1, int(limit))]


class ExperienceCollectorTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.memory = MemoryCore(self.store)

    def _collector(self, source: FakeSource) -> ExperienceCollector:
        return ExperienceCollector(self.memory, source)

    def test_capture_writes_run_level_episode_with_outcome_and_metrics(self) -> None:
        source = FakeSource(
            run=_run(),
            subtasks=[_subtask("T1", qa=_GOOD_QA, audit=_GOOD_AUDIT)],
            events=[
                {
                    "event": "model_call",
                    "role": "frontend_engineer",
                    "task_id": "T1",
                    "data": {"usage": {"prompt_tokens": 10, "completion_tokens": 5}},
                },
            ],
        )
        episode = self._collector(source).capture("TASK-20261206000000-AAAAAA")
        self.assertIsNotNone(episode)
        self.assertIs(episode.outcome, EpisodeOutcome.SUCCESS)
        self.assertEqual(episode.kind, "run")
        self.assertEqual(episode.signature, "run:verified_success")
        self.assertEqual(episode.metrics["tasks"], 1)
        self.assertEqual(episode.metrics["prompt_tokens"], 10)
        self.assertEqual(len(self.memory.experiences(episode.episode_id)), 2)

    def test_unverified_when_qa_or_audit_missing(self) -> None:
        source = FakeSource(run=_run(), subtasks=[_subtask("T1")])
        episode = self._collector(source).capture("TASK-20261206000000-AAAAAA")
        self.assertIs(episode.outcome, EpisodeOutcome.UNVERIFIED)

    def test_partial_when_one_subtask_failed(self) -> None:
        source = FakeSource(
            run=_run("FAILED"),
            subtasks=[
                _subtask("T1", qa=_GOOD_QA, audit=_GOOD_AUDIT),
                _subtask("T2", state="FAILED", last_error="pytest: 2 failed"),
            ],
        )
        episode = self._collector(source).capture("TASK-20261206000000-AAAAAA")
        self.assertIs(episode.outcome, EpisodeOutcome.PARTIAL)
        failures = self.memory.experiences(episode.episode_id, kind=ExperienceKind.FAILURE)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].payload["signature"], "tests_failed")
        self.assertEqual(failures[0].payload["last_error"], "pytest: 2 failed")

    def test_failure_experience_carries_signature_and_error(self) -> None:
        source = FakeSource(
            run=_run("FAILED"),
            subtasks=[_subtask("T1", state="FAILED", last_error="permission denied by policy")],
        )
        episode = self._collector(source).capture("TASK-20261206000000-AAAAAA")
        failures = self.memory.experiences(episode.episode_id, kind=ExperienceKind.FAILURE)
        self.assertEqual(failures[0].payload["signature"], "permission_denied")

    def test_rework_yields_correction_experience(self) -> None:
        source = FakeSource(
            run=_run(),
            subtasks=[
                _subtask("T1", rework=2, qa=_GOOD_QA, audit=_GOOD_AUDIT),
            ],
        )
        episode = self._collector(source).capture("TASK-20261206000000-AAAAAA")
        corrections = self.memory.experiences(episode.episode_id, kind=ExperienceKind.CORRECTION)
        self.assertEqual(len(corrections), 1)
        self.assertEqual(corrections[0].payload["rework"], 2)
        self.assertIn("T1", corrections[0].source_ref)
        self.assertEqual(
            episode_signature(_run("FAILED"), [_subtask("T2", state="FAILED", last_error="boom")]),
            "run:failed:unknown",
        )
        self.assertEqual(
            episode_signature(_run(), [_subtask("T1", qa=_GOOD_QA, audit=_GOOD_AUDIT)]),
            "run:verified_success",
        )

    def test_approval_events_yield_feedback_experiences(self) -> None:
        source = FakeSource(
            run=_run(),
            subtasks=[_subtask("T1", qa=_GOOD_QA, audit=_GOOD_AUDIT)],
            events=[
                {
                    "event": "approval_approved",
                    "role": "hitl",
                    "task_id": "T1",
                    "data": {"decision": "APPROVE", "reason": "user approved"},
                },
                {
                    "event": "approval_rejected",
                    "role": "hitl",
                    "task_id": "T1",
                    "data": {"decision": "REJECT", "reason": "not safe"},
                },
            ],
        )
        episode = self._collector(source).capture("TASK-20261206000000-AAAAAA")
        feedback = self.memory.experiences(episode.episode_id, kind=ExperienceKind.FEEDBACK)
        self.assertEqual(len(feedback), 2)
        self.assertEqual(feedback[0].source, "approval_approved")
        self.assertEqual(feedback[0].payload["decision"], "APPROVE")
        self.assertEqual(feedback[1].payload["reason"], "not safe")

    def test_denied_and_failed_tool_events_yield_evidence_experiences(self) -> None:
        source = FakeSource(
            run=_run(),
            subtasks=[_subtask("T1", qa=_GOOD_QA, audit=_GOOD_AUDIT)],
            events=[
                {
                    "event": "test_completed",
                    "role": "qa_engineer",
                    "task_id": "T1",
                    "data": {"command": "pytest", "passed": False},
                },
                {
                    "event": "tool_denied",
                    "role": "frontend_engineer",
                    "task_id": "T1",
                    "data": {"tool": "shell", "reason": "outside scope"},
                },
            ],
        )
        episode = self._collector(source).capture("TASK-20261206000000-AAAAAA")
        evidence = self.memory.experiences(episode.episode_id, kind=ExperienceKind.EVIDENCE)
        details = [item.detail for item in evidence]
        self.assertTrue(any("pytest" in item.detail for item in evidence))
        self.assertTrue(
            any(item.payload.get("denied") for item in evidence),
            "a denied tool call must be recorded as evidence",
        )
        self.assertGreaterEqual(len(evidence), 2)
        self.assertIsInstance(details, list)

    def test_capture_returns_none_for_unknown_or_non_terminal_run(self) -> None:
        unknown = self._collector(FakeSource(run=None)).capture("TASK-NOPE")
        self.assertIsNone(unknown)
        running = self._collector(FakeSource(run=_run("RUNNING"), subtasks=[])).capture(
            "TASK-20261206000000-AAAAAA"
        )
        self.assertIsNone(running)

    def test_capture_never_raises_on_malformed_source(self) -> None:
        broken = self._collector(FakeSource(broken=True)).capture("TASK-20261206000000-AAAAAA")
        self.assertIsNone(broken)
        stateless = self._collector(
            FakeSource(run={"run_id": "TASK-20261206000000-AAAAAA"})
        ).capture("TASK-20261206000000-AAAAAA")
        self.assertIsNone(stateless, "a run with no state is not terminal")
        source = FakeSource(
            run=_run(),
            subtasks=[None, {"state": "COMPLETED", "task_id": None}],
            events=[None, {"event": None}],
        )
        episode = self._collector(source).capture("TASK-20261206000000-AAAAAA")
        self.assertIsNotNone(episode)
        self.assertIs(episode.outcome, EpisodeOutcome.UNVERIFIED)

    def test_capture_is_idempotent_on_resume(self) -> None:
        source = FakeSource(run=_run(), subtasks=[_subtask("T1", qa=_GOOD_QA, audit=_GOOD_AUDIT)])
        collector = self._collector(source)
        first = collector.capture("TASK-20261206000000-AAAAAA")
        again = collector.capture("TASK-20261206000000-AAAAAA")
        self.assertEqual(first.episode_id, again.episode_id)
        self.assertEqual(len(self.store.episodes()), 1)
        self.assertIsNone(
            collector.capture_if_new("TASK-20261206000000-AAAAAA"),
            "an already captured run must not be captured again",
        )

    def test_run_outcome_maps_the_reporting_verdict_vocabulary(self) -> None:
        self.assertIs(run_outcome(_run("CANCELLED"), []), EpisodeOutcome.CANCELLED)
        self.assertIs(run_outcome(_run("BLOCKED"), []), EpisodeOutcome.BLOCKED)
        self.assertIs(
            run_outcome(_run("FAILED"), [_subtask("T1", state="FAILED")]),
            EpisodeOutcome.FAILED,
        )

    def test_capture_against_a_real_state_database(self) -> None:
        state_dir = Path(self._dir.name) / "state"
        state = Store(str(state_dir / "state.db"))
        self.addCleanup(state.close)
        run = state.create_run(
            "create a counter component",
            workspace=".",
            manifest_path="manifest.json",
            model_backend="gateway",
        )
        run_id = run["run_id"]
        for target in (
            RunState.ANALYZING,
            RunState.PLANNING,
            RunState.READY,
            RunState.RUNNING,
            RunState.REVIEW,
        ):
            state.set_state(run_id, target)
        state.save_plan(
            run_id,
            Plan(
                tasks=(
                    PlannedTask(
                        task_id="T1",
                        description="build the component",
                        role="frontend_engineer",
                    ),
                ),
                notes="one task",
            ),
        )
        state.set_subtask_state(run_id, "T1", "RUNNING")
        state.set_subtask_state(run_id, "T1", "REVIEW")
        state.set_subtask_state(run_id, "T1", "COMPLETED")
        state.save_subtask_results(
            run_id,
            "T1",
            files_modified=["counter.py"],
            qa={"decision": "ACCEPT"},
            audit={"decision": "APPROVE"},
        )
        state.record_event(
            run_id,
            "INFO",
            "test_completed",
            "pytest ok",
            role="qa_engineer",
            task_id="T1",
            data={"command": "pytest", "passed": True},
        )
        state.record_event(
            run_id,
            "INFO",
            "approval_approved",
            "approval resolved",
            role="hitl",
            task_id="T1",
            data={"decision": "APPROVE", "reason": "user approved"},
        )
        state.set_state(run_id, RunState.REVIEW)
        state.set_state(run_id, RunState.COMPLETED)

        collector = ExperienceCollector(self.memory, state)
        episode = collector.capture(run_id)
        self.assertIsNotNone(episode)
        self.assertIs(episode.outcome, EpisodeOutcome.SUCCESS)
        self.assertEqual(episode.signature, "run:verified_success")
        self.assertEqual(episode.metrics["tasks"], 1)
        kinds = {item.kind for item in self.memory.experiences(episode.episode_id)}
        self.assertIn(ExperienceKind.SUCCESS, kinds)
        self.assertIn(ExperienceKind.FEEDBACK, kinds)
        self.assertIn(ExperienceKind.EVIDENCE, kinds)
        self.assertEqual(self.memory.episode_for_run(run_id).episode_id, episode.episode_id)
        self.assertIn(MemoryKind.EPISODIC, tuple(MemoryKind))


if __name__ == "__main__":
    unittest.main()
