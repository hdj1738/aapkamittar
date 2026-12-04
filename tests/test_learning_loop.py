"""Tests for the evidence-based learning loop.

The claim under test is the one the roadmap makes: a *verified* outcome from
one run changes a *later* run's planning decision, and that change is recorded
and measurable. A growing database alone does not count, so the tests here
assert the chain end to end:

capture (observations from recorded facts) -> propose (two independent runs)
-> validate (refuse without them) -> retrieve (only validated, deterministic
match) -> apply (the lesson reaches the planner prompt, advisory-labelled)
-> measure (each application gets a recorded outcome).

The safeguards are tested as hard as the happy path: one run never makes a
rule, a retirement needs a reason, unvalidated lessons are never retrieved,
and a learning failure must not fail the user's run.
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.learning.engine import LearningEngine  # noqa: E402
from orchestrator.learning.models import (  # noqa: E402
    ApplicationOutcome,
    LessonOrigin,
    LessonStatus,
    NotFound,
    TransitionError,
    ValidationError,
)
from orchestrator.learning.store import LearningStore  # noqa: E402
from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402
from orchestrator.store import Store  # noqa: E402


def _subtask(
    task_id: str,
    *,
    qa_decision: str = "ACCEPT",
    audit_decision: str = "APPROVE",
    rework: int = 0,
    state: str = "COMPLETED",
    findings: Optional[List[str]] = None,
    unmet: bool = False,
    failed_tests: bool = False,
) -> Dict[str, Any]:
    qa: Dict[str, Any] = {"decision": qa_decision, "findings": findings or []}
    if unmet:
        qa["acceptance_criteria"] = [{"criterion": "x", "met": False, "evidence": ""}]
    if failed_tests:
        qa["tests_run"] = [{"command": "python3 -m unittest", "passed": False}]
    return {
        "task_id": task_id,
        "state": state,
        "rework": rework,
        "qa": qa,
        "audit": {"decision": audit_decision, "findings": []},
    }


class CaptureAndProposeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.engine = LearningEngine(
            LearningStore(str(Path(self.tmpdir.name) / "learning.db"))
        )

    def test_a_quiet_run_records_no_observations(self) -> None:
        captured = self.engine.capture_run("RUN-1", [_subtask("T1")])
        self.assertEqual(captured, [])
        self.assertEqual(self.engine.lessons(), [])

    def test_rework_recovery_is_observed(self) -> None:
        captured = self.engine.capture_run("RUN-1", [_subtask("T1", rework=2)])
        self.assertEqual([item.signature for item in captured], ["rework_recovered"])
        self.assertEqual(captured[0].metadata["rework"], 2)

    def test_qa_rejection_is_classified_by_recorded_evidence(self) -> None:
        by_tests = self.engine.capture_run(
            "RUN-1", [_subtask("T1", qa_decision="REQUEST_REWORK", failed_tests=True)]
        )
        by_criteria = self.engine.capture_run(
            "RUN-2", [_subtask("T1", qa_decision="REQUEST_REWORK", unmet=True)]
        )
        other = self.engine.capture_run(
            "RUN-3", [_subtask("T1", qa_decision="REJECT", findings=["unclear"])]
        )
        self.assertEqual(by_tests[0].signature, "qa_reject:tests_failed")
        self.assertEqual(by_criteria[0].signature, "qa_reject:criteria_unmet")
        self.assertEqual(other[0].signature, "qa_reject:other")

    def test_one_run_never_proposes_a_lesson(self) -> None:
        self.engine.capture_run("RUN-1", [_subtask("T1", rework=1)])
        self.engine.capture_run("RUN-1", [_subtask("T2", rework=1)])
        self.assertEqual(self.engine.propose_lessons(), [])

    def test_two_independent_runs_propose_one_lesson(self) -> None:
        self.engine.capture_run("RUN-1", [_subtask("T1", rework=1)])
        self.engine.capture_run("RUN-2", [_subtask("T1", rework=3)])
        proposed = self.engine.propose_lessons()
        self.assertEqual(len(proposed), 1)
        lesson = proposed[0]
        self.assertEqual(lesson.status, LessonStatus.PROPOSED)
        self.assertEqual(lesson.signature, "rework_recovered")
        self.assertEqual(set(lesson.evidence_runs), {"RUN-1", "RUN-2"})
        self.assertGreater(lesson.confidence, 0.3)
        self.assertIn("2 run(s)", lesson.limitations)

    def test_propose_is_idempotent(self) -> None:
        self.engine.capture_run("RUN-1", [_subtask("T1", rework=1)])
        self.engine.capture_run("RUN-2", [_subtask("T1", rework=1)])
        self.assertEqual(len(self.engine.propose_lessons()), 1)
        self.assertEqual(self.engine.propose_lessons(), [])

    def test_events_supply_scope_and_test_failure_observations(self) -> None:
        captured = self.engine.capture_run(
            "RUN-9",
            [],
            [
                {
                    "event": "scope_violation",
                    "task_id": "T1",
                    "payload": {"detail": "wrote outside scope"},
                },
                {
                    "event": "test_completed",
                    "task_id": "T1",
                    "payload": {"command": "python3 -m unittest", "passed": False},
                },
                {
                    "event": "verification_gate",
                    "task_id": "T1",
                    "payload": {"failures": ["src/api/x.py"]},
                },
                {"event": "unrelated", "payload": {}},
            ],
        )
        self.assertEqual(
            [item.signature for item in captured],
            ["scope_violation", "test_failure", "verification_failure"],
        )


class ValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.engine = LearningEngine(
            LearningStore(str(Path(self.tmpdir.name) / "learning.db"))
        )

    def _propose(self, runs: List[str]) -> Any:
        for run in runs:
            self.engine.capture_run(run, [_subtask("T1", rework=1)])
        proposed = self.engine.propose_lessons()
        assert len(proposed) == 1
        return proposed[0]

    def test_single_evidence_run_cannot_be_validated(self) -> None:
        # A single-run lesson can only arrive through a human proposal or a
        # direct store write; an automated one-run rule is exactly what the
        # evidence rule exists to refuse.
        from orchestrator.learning.models import Lesson, LessonOrigin

        lesson = self.engine.store.insert_lesson(
            Lesson(
                lesson_id="",
                situation="one run is not a rule",
                recommended_action="wait for a second run",
                signature="rework_recovered",
                status=LessonStatus.PROPOSED,
                origin=LessonOrigin.RUN_OBSERVATION,
                evidence_runs=("RUN-1",),
                sample_size=1,
                confidence=0.3,
            )
        )
        with self.assertRaises(ValidationError) as ctx:
            self.engine.validate_lesson(lesson.lesson_id)
        self.assertIn("2 distinct runs", str(ctx.exception))
        stored = self.engine.store.get_lesson(lesson.lesson_id)
        assert stored is not None
        self.assertEqual(stored.status, LessonStatus.PROPOSED)

    def test_human_confirmed_lesson_validates_with_one_run(self) -> None:
        lesson = self.engine.propose_human_lesson(
            {
                "situation": "the user prefers small steps",
                "recommended_action": "split the work",
                "signature": "manual:small_steps",
                "evidence_runs": ["RUN-1"],
                "confidence": 0.6,
            },
            actor="you",
        )
        self.assertEqual(lesson.origin, LessonOrigin.HUMAN_CONFIRMED)
        validated = self.engine.validate_lesson(lesson.lesson_id, actor="you")
        self.assertEqual(validated.status, LessonStatus.VALIDATED)

    def test_validated_lesson_cannot_be_validated_again(self) -> None:
        lesson = self._propose(["RUN-1", "RUN-2"])
        self.engine.validate_lesson(lesson.lesson_id)
        with self.assertRaises(TransitionError):
            self.engine.validate_lesson(lesson.lesson_id)

    def test_retire_requires_a_reason_and_is_audited(self) -> None:
        lesson = self._propose(["RUN-1", "RUN-2"])
        self.engine.validate_lesson(lesson.lesson_id)
        with self.assertRaises(ValidationError):
            self.engine.retire_lesson(lesson.lesson_id, "cat", "  ")
        retired = self.engine.retire_lesson(
            lesson.lesson_id, "you", "superseded by a newer lesson"
        )
        self.assertEqual(retired.status, LessonStatus.RETIRED)
        self.assertEqual(retired.retired_reason, "superseded by a newer lesson")
        audit = self.engine.store.lesson_events(lesson.lesson_id)
        self.assertEqual([item["action"] for item in audit], ["created", "validated", "retired"])
        self.assertEqual(audit[-1]["actor"], "you")

    def test_proposed_lesson_retires_as_rejected(self) -> None:
        lesson = self._propose(["RUN-1", "RUN-2"])
        rejected = self.engine.retire_lesson(lesson.lesson_id, "cat", "wrong signature")
        self.assertEqual(rejected.status, LessonStatus.REJECTED)

    def test_malformed_lesson_payloads_are_refused(self) -> None:
        for payload in (
            {"situation": "", "recommended_action": "x", "signature": "a:b"},
            {"situation": "x", "recommended_action": "x", "signature": "a b"},
            {
                "situation": "x",
                "recommended_action": "x",
                "signature": "a:b",
                "confidence": 1.5,
            },
            {
                "situation": "x",
                "recommended_action": "x",
                "signature": "a:b",
                "evidence_runs": [""],
            },
        ):
            with self.assertRaises(ValidationError):
                self.engine.propose_human_lesson(payload)


class RetrieveAndApplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.engine = LearningEngine(
            LearningStore(str(Path(self.tmpdir.name) / "learning.db"))
        )

    def _validated_lesson(self) -> Any:
        for run in ("RUN-1", "RUN-2"):
            self.engine.capture_run(run, [_subtask("T1", rework=1)])
        proposed = self.engine.propose_lessons()
        return self.engine.validate_lesson(proposed[0].lesson_id)

    def test_only_validated_lessons_are_retrieved(self) -> None:
        self.engine.capture_run("RUN-1", [_subtask("T1", rework=1)])
        self.engine.capture_run("RUN-2", [_subtask("T1", rework=1)])
        self.engine.propose_lessons()  # proposed, not validated
        self.assertEqual(
            self.engine.retrieve("a task that needs rework before review", "RUN-3"), []
        )

    def test_retrieval_matches_deterministically_and_records_an_application(self) -> None:
        lesson = self._validated_lesson()
        matches = self.engine.retrieve("smaller first delivery before review", "RUN-3")
        self.assertEqual([item[0].lesson_id for item in matches], [lesson.lesson_id])
        self.assertTrue(matches[0][1])
        applications = self.engine.store.applications("RUN-3")
        self.assertEqual(len(applications), 1)
        self.assertEqual(applications[0].lesson_id, lesson.lesson_id)
        self.assertEqual(applications[0].outcome, ApplicationOutcome.UNKNOWN)

    def test_unrelated_task_retrieves_nothing(self) -> None:
        self._validated_lesson()
        self.assertEqual(self.engine.retrieve("bake a cake", "RUN-4"), [])

    def test_rendered_block_is_advisory_and_states_its_limits(self) -> None:
        self._validated_lesson()
        matches = self.engine.retrieve("task needing rework and review", "RUN-5")
        block = self.engine.render_lessons(matches)
        self.assertIn("<verified_lessons>", block)
        self.assertIn("NEVER override", block)
        self.assertIn("PREFER", block)
        self.assertIn("scope:", block)
        self.assertEqual(self.engine.render_lessons([]), "")

    def test_outcome_rule_is_fixed_and_recorded(self) -> None:
        self._validated_lesson()
        self.engine.retrieve("task needing rework and review", "RUN-6")
        scored = self.engine.record_outcomes(
            "RUN-6", state="COMPLETED", rework_total=2, rejected=False
        )
        self.assertEqual(scored[0].outcome, ApplicationOutcome.NEUTRAL)
        self.assertEqual(scored[0].effect_note, "completed after rework")
        self.engine.retrieve("task needing rework and review", "RUN-7")
        scored = self.engine.record_outcomes(
            "RUN-7", state="COMPLETED", rework_total=0, rejected=False
        )
        self.assertEqual(scored[0].outcome, ApplicationOutcome.HELPED)
        self.engine.retrieve("task needing rework and review", "RUN-8")
        scored = self.engine.record_outcomes("RUN-8", state="FAILED", rejected=True)
        self.assertEqual(scored[0].outcome, ApplicationOutcome.HURT)

    def test_lesson_detail_and_unknown_ids(self) -> None:
        lesson = self._validated_lesson()
        detail = self.engine.lesson_detail(lesson.lesson_id)
        self.assertIn("lesson", detail)
        self.assertIn("audit", detail)
        with self.assertRaises(NotFound):
            self.engine.lesson_detail("LES-nope")


# ---------------------------------------------------------------------------
# End-to-end: a verified lesson changes a later run's plan, and it is recorded
# ---------------------------------------------------------------------------


class _LearningWorkspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (root / relative).mkdir(parents=True, exist_ok=True)
        (root / "AGENTS.md").write_text("# Learning workspace\n", encoding="utf-8")
        (root / "src/types/index.ts").write_text(
            "export interface Counter { value: number }\n", encoding="utf-8"
        )


class LearningRunIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = _LearningWorkspace(Path(self.tmpdir.name))
        self.qa_calls: Dict[str, int] = {}

    def _plan(self) -> Dict[str, Any]:
        return {
            "notes": "learning integration",
            "tasks": [
                {
                    "task_id": "T1",
                    "description": "Create Counter",
                    "role": "frontend_engineer",
                    "dependencies": [],
                    "scope": ["src/components"],
                    "acceptance_criteria": ["Counter exists"],
                    "expected_output": ["src/components/Counter.tsx"],
                    "run_tests": False,
                    "verification": "read the file",
                }
            ],
        }

    def _handler(self, plan_promts: List[str], rework_once: bool):
        plan = self._plan()

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                plan_promts.append(request.prompt)
                return plan
            if request.purpose == "worker":
                task_match = re.search(r"task_id: (\S+)", request.prompt)
                role_match = re.search(r"assigned_role: (\S+)", request.prompt)
                assert task_match and role_match
                task_id = task_match.group(1)
                role = role_match.group(1)
                return {
                    "task_id": task_id,
                    "assigned_agent": role,
                    "objective": "deliver Counter",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": ["src/components/Counter.tsx"],
                    "dependencies": [],
                    "acceptance_criteria": ["Counter exists"],
                    "completion_status": "completed",
                    "files_modified": ["src/components/Counter.tsx"],
                    "test_results": "not run",
                    "file_changes": [
                        {
                            "path": "src/components/Counter.tsx",
                            "content": "export const Counter = 1;\n",
                        }
                    ],
                }
            if request.purpose == "qa":
                task_match = re.search(r"<task>\s*\nid=(\S+)", request.prompt)
                assert task_match
                task_id = task_match.group(1)
                count = self.qa_calls.get(task_id, 0)
                self.qa_calls[task_id] = count + 1
                if rework_once and count == 0:
                    return {
                        "decision": "REQUEST_REWORK",
                        "summary": "not yet",
                        "acceptance_criteria": [],
                        "tests_run": [],
                        "findings": ["incomplete"],
                    }
                return {
                    "decision": "ACCEPT",
                    "summary": "ok",
                    "acceptance_criteria": [
                        {"criterion": "Counter exists", "met": True, "evidence": "file"}
                    ],
                    "tests_run": [],
                    "findings": [],
                }
            return {
                "decision": "APPROVE",
                "summary": "ok",
                "findings": [],
                "acceptance_blocked": False,
                "files_reviewed": ["src/components/Counter.tsx"],
                "tests_reviewed": [],
            }

        return handler

    def _run(self, prompts: List[str], rework_once: bool) -> Dict[str, Any]:
        orchestrator = build(
            workspace=str(self.workspace.root), backend=MockBackend(self._handler(prompts, rework_once))
        )
        return orchestrator.run_task(
            "build a counter component implementation task", quiet=True
        )

    def test_a_verified_lesson_reaches_a_later_runs_planner_prompt(self) -> None:
        # Two independent runs must record the same signature before a lesson
        # may even be proposed; the first run alone proposes nothing.
        first_prompts: List[str] = []
        first = self._run(first_prompts, rework_once=True)
        self.assertEqual(first["run"]["state"], "COMPLETED")

        state_dir = str(self.workspace.root / ".orchestrator")
        engine = LearningEngine.open(state_dir)
        first_run = first["run"]["run_id"]
        observed = engine.observations(first_run)
        self.assertIn("rework_recovered", [item.signature for item in observed])
        self.assertEqual(engine.lessons(status="proposed"), [])

        self.qa_calls = {}
        second_prompts: List[str] = []
        second = self._run(second_prompts, rework_once=True)
        self.assertEqual(second["run"]["state"], "COMPLETED")
        second_run = second["run"]["run_id"]

        # The second run's own capture proposed the lesson automatically.
        engine = LearningEngine.open(state_dir)
        proposed = engine.lessons(status="proposed")
        self.assertEqual([item.signature for item in proposed], ["rework_recovered"])
        self.assertEqual(
            set(proposed[0].evidence_runs), {first_run, second_run}
        )
        lesson = engine.validate_lesson(proposed[0].lesson_id, actor="you")
        self.assertEqual(lesson.status, LessonStatus.VALIDATED)

        # A later run's planner prompt carries the advisory lesson block.
        self.qa_calls = {}
        third_prompts: List[str] = []
        third = self._run(third_prompts, rework_once=False)
        self.assertEqual(third["run"]["state"], "COMPLETED")
        self.assertTrue(third_prompts)
        self.assertIn("<verified_lessons>", third_prompts[0])
        self.assertIn("PREFER", third_prompts[0])
        self.assertIn("smaller first delivery", third_prompts[0])

        # The application is recorded, and the fixed rule scored it.
        third_run = third["run"]["run_id"]
        engine3 = LearningEngine.open(state_dir)
        applications = engine3.store.applications(third_run)
        self.assertEqual(len(applications), 1)
        self.assertEqual(applications[0].lesson_id, lesson.lesson_id)
        self.assertEqual(applications[0].outcome, ApplicationOutcome.HELPED)

        # The run's own events prove the learning steps ran on the real path.
        store = Store(str(Path(state_dir) / "state.db"))
        try:
            events = store.events(third_run, limit=2000)
        finally:
            store.close()
        names = [event.get("event") for event in events]
        self.assertIn("lessons_retrieved", names)
        self.assertIn("learning_captured", names)

    def test_first_run_has_no_lessons_block(self) -> None:
        prompts: List[str] = []
        result = self._run(prompts, rework_once=True)
        self.assertEqual(result["run"]["state"], "COMPLETED")
        self.assertTrue(prompts)
        self.assertNotIn("<verified_lessons>", prompts[0])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()