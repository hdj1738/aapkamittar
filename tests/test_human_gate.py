"""Tests for the Assigned-to-Human execution gate.

The gate's job is narrow and safety-critical: work that genuinely needs a
human must never be dispatched, the run must pause durably instead of failing,
independent work must continue, and everything must survive a restart and
resume cleanly once the assignment is ACCEPTED.

Covered here:
* the plan contract for the two gate fields;
* pause on a genuine human decision, with the assignment auto-proposed;
* independent tasks continuing while a gate task waits;
* transitive waiting for tasks that depend on a gated task;
* resume before acceptance (still paused, nothing dispatched);
* resume after acceptance (the gated task runs, the run completes);
* the revision loop (NEEDS_REVISION keeps the run paused);
* unknown and cancelled assignments blocking instead of pausing forever;
* state preservation across a full restart (new Orchestrator, same stores);
* ``waiting_on`` reporting for the operator.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.contracts import normalize_plan  # noqa: E402
from orchestrator.human_tasks.models import AssignmentStatus  # noqa: E402
from orchestrator.human_tasks.service import AssignmentService  # noqa: E402
from orchestrator.human_tasks.store import AssignmentStore  # noqa: E402
from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402
from orchestrator.store import RunState, Store, can_transition  # noqa: E402


class PlanContractTests(unittest.TestCase):
    def test_a_gated_task_declares_its_human_dependency(self) -> None:
        plan, errors = normalize_plan(
            {
                "tasks": [
                    {
                        "task_id": "T1",
                        "description": "build",
                        "role": "frontend_engineer",
                        "scope": ["src/components"],
                        "acceptance_criteria": ["x"],
                        "requires_human_decision": "pick the accent color",
                    },
                    {
                        "task_id": "T2",
                        "description": "build",
                        "role": "backend_engineer",
                        "scope": ["src/api"],
                        "acceptance_criteria": ["y"],
                        "requires_human_assignment": "HAT-abc123def456",
                    },
                ]
            }
        )
        self.assertEqual(errors, [])
        assert plan is not None
        self.assertEqual(plan.tasks[0].requires_human_decision, "pick the accent color")
        self.assertEqual(plan.tasks[1].requires_human_assignment, "HAT-abc123def456")
        payload = json.dumps(plan.as_dict())
        self.assertIn("requires_human_decision", payload)

    def test_malformed_gate_fields_are_refused(self) -> None:
        base = {
            "task_id": "T1",
            "description": "build",
            "role": "frontend_engineer",
            "scope": ["src/components"],
            "acceptance_criteria": ["x"],
        }
        bad_ids = ["HAT-nope", "hat-abc123def456", "HAT-ABC123DEF456", "HAT-short"]
        for value in bad_ids:
            plan, errors = normalize_plan({"tasks": [{**base, "requires_human_assignment": value}]})
            self.assertIsNone(plan)
            self.assertTrue(any("requires_human_assignment" in e for e in errors), value)
        plan, errors = normalize_plan(
            {"tasks": [{**base, "requires_human_decision": "   "}]}
        )
        self.assertIsNone(plan)
        plan, errors = normalize_plan(
            {
                "tasks": [
                    {
                        **base,
                        "requires_human_assignment": "HAT-abc123def456",
                        "requires_human_decision": "both is one too many",
                    }
                ]
            }
        )
        self.assertIsNone(plan)
        self.assertTrue(any("cannot declare both" in e for e in errors))


class RunStateTests(unittest.TestCase):
    def test_pause_and_resume_transitions_exist(self) -> None:
        self.assertTrue(can_transition(RunState.RUNNING, RunState.PAUSED))
        self.assertTrue(can_transition(RunState.PAUSED, RunState.RUNNING))
        self.assertTrue(can_transition(RunState.PAUSED, RunState.CANCELLED))
        self.assertFalse(can_transition(RunState.PAUSED, RunState.COMPLETED))
        self.assertIn(RunState.PAUSED, RunState.ACTIVE)
        self.assertNotIn(RunState.PAUSED, RunState.TERMINAL)


class HumanGateRunTest(unittest.TestCase):
    """Full runs with a mock backend, driving the gate end to end."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Gate workspace\n", encoding="utf-8")
        (self.workspace / "src/types/index.ts").write_text(
            "export interface Counter { value: number }\n", encoding="utf-8"
        )
        self.worker_tasks: List[str] = []

    # ------------------------------------------------------------- helpers
    def _task(
        self,
        task_id: str,
        role: str,
        scope: List[str],
        **extra: Any,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "task_id": task_id,
            "description": f"deliver {task_id}",
            "role": role,
            "dependencies": [],
            "scope": scope,
            "acceptance_criteria": [f"{task_id} exists"],
            "expected_output": [f"{scope[0]}/{task_id}.tsx"],
            "run_tests": False,
            "verification": "read the file",
        }
        payload.update(extra)
        return payload

    def _plan(self, tasks: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {"notes": "gate test", "tasks": tasks}

    def _handler(self, plan: Dict[str, Any]) -> Any:
        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_match = re.search(r"task_id: (\S+)", request.prompt)
                role_match = re.search(r"assigned_role: (\S+)", request.prompt)
                assert task_match and role_match
                task_id = task_match.group(1)
                self.worker_tasks.append(task_id)
                path = next(
                    task["expected_output"][0]
                    for task in plan["tasks"]
                    if task["task_id"] == task_id
                )
                return {
                    "task_id": task_id,
                    "assigned_agent": role_match.group(1),
                    "objective": f"deliver {task_id}",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": [path],
                    "dependencies": [],
                    "acceptance_criteria": [f"{task_id} exists"],
                    "completion_status": "completed",
                    "files_modified": [path],
                    "test_results": "not run",
                    "file_changes": [
                        {"path": path, "content": f"export const {task_id} = 1;\n"}
                    ],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "ok",
                    "acceptance_criteria": [],
                    "tests_run": [],
                    "findings": [],
                }
            return {
                "decision": "APPROVE",
                "summary": "ok",
                "findings": [],
                "acceptance_blocked": False,
            }

        return handler

    def _run(self, plan: Dict[str, Any], task: str = "build the gate demo") -> Dict[str, Any]:
        orchestrator = build(
            workspace=str(self.workspace), backend=MockBackend(self._handler(plan))
        )
        return orchestrator.run_task(task, quiet=True)

    def _service(self) -> AssignmentService:
        state_dir = str(self.workspace / ".orchestrator")
        return AssignmentService(AssignmentStore(str(Path(state_dir) / "assignments.db")))

    def _accept(self, service: AssignmentService, assignment_id: str) -> None:
        assignment = service.store.get_assignment(assignment_id)
        assert assignment is not None
        if assignment.status is AssignmentStatus.ASSIGNED:
            service.start(assignment_id, "operator")
        elif assignment.status is AssignmentStatus.NEEDS_REVISION:
            service.resume_after_revision(assignment_id, "operator")
        service.submit(assignment_id, "operator", kind="decision", content="approved")
        service.begin_review(assignment_id, "cat")
        service.decide(assignment_id, "accept", "decision recorded", "cat")

    def _events(self, result: Dict[str, Any]) -> List[Dict[str, Any]]:
        return result["events"]

    # ---------------------------------------------------------------- tests
    def test_pause_on_decision_and_independent_task_continues(self) -> None:
        plan = self._plan(
            [
                self._task(
                    "T1",
                    "frontend_engineer",
                    ["src/components"],
                    requires_human_decision="pick the accent color",
                ),
                self._task("T2", "backend_engineer", ["src/api"]),
            ]
        )
        result = self._run(plan)
        self.assertEqual(result["run"]["state"], RunState.PAUSED)
        states = {task["task_id"]: task["state"] for task in result["subtasks"]}
        self.assertEqual(states["T1"], "PENDING")
        self.assertEqual(states["T2"], "COMPLETED")
        self.assertIn("T2", self.worker_tasks)
        self.assertNotIn("T1", self.worker_tasks)

        names = [event["event"] for event in self._events(result)]
        self.assertIn("human_assignment_proposed", names)
        self.assertIn("execution_paused", names)
        pause = next(e for e in self._events(result) if e["event"] == "execution_paused")
        assignments = (pause.get("payload") or {}).get("assignments") or []
        self.assertEqual(len(assignments), 1)
        self.assertEqual(assignments[0]["status"], "assigned")

        service = self._service()
        waiting = service.waiting_on(result["run"]["run_id"])
        self.assertEqual(len(waiting), 1)
        self.assertEqual(waiting[0].linked_task_id, "T1")
        self.assertEqual(waiting[0].status, AssignmentStatus.ASSIGNED)
        self.assertIn("accent color", waiting[0].why_human)

    def test_resume_before_acceptance_pauses_again(self) -> None:
        plan = self._plan(
            [
                self._task(
                    "T1",
                    "frontend_engineer",
                    ["src/components"],
                    requires_human_decision="pick the accent color",
                )
            ]
        )
        first = self._run(plan)
        self.assertEqual(first["run"]["state"], RunState.PAUSED)
        before = list(self.worker_tasks)

        orchestrator = build(
            workspace=str(self.workspace), backend=MockBackend(self._handler(plan))
        )
        second = orchestrator.resume(first["run"]["run_id"], quiet=True)
        self.assertEqual(second["run"]["state"], RunState.PAUSED)
        self.assertEqual(self.worker_tasks, before)  # nothing dispatched
        events = [event["event"] for event in second["events"]]
        self.assertIn("execution_paused", events)

    def test_acceptance_resumes_and_completes(self) -> None:
        plan = self._plan(
            [
                self._task(
                    "T1",
                    "frontend_engineer",
                    ["src/components"],
                    requires_human_decision="pick the accent color",
                )
            ]
        )
        first = self._run(plan)
        run_id = first["run"]["run_id"]
        service = self._service()
        assignment = service.waiting_on(run_id)[0]
        self._accept(service, assignment.assignment_id)

        orchestrator = build(
            workspace=str(self.workspace), backend=MockBackend(self._handler(plan))
        )
        second = orchestrator.resume(run_id, quiet=True)
        self.assertEqual(second["run"]["state"], RunState.COMPLETED)
        self.assertIn("T1", self.worker_tasks)
        states = {task["task_id"]: task["state"] for task in second["subtasks"]}
        self.assertEqual(states["T1"], "COMPLETED")
        events = [event["event"] for event in second["events"]]
        self.assertIn("execution_resumed", events)
        self.assertIn("run_completed", events)

    def test_revision_keeps_the_run_paused_until_accepted(self) -> None:
        plan = self._plan(
            [
                self._task(
                    "T1",
                    "frontend_engineer",
                    ["src/components"],
                    requires_human_decision="pick the accent color",
                )
            ]
        )
        first = self._run(plan)
        run_id = first["run"]["run_id"]
        service = self._service()
        assignment = service.waiting_on(run_id)[0]
        service.start(assignment.assignment_id, "operator")

        service.submit(assignment.assignment_id, "operator", kind="decision", content="blue")
        service.begin_review(assignment.assignment_id, "cat")
        service.decide(
            assignment.assignment_id, "needs_revision", "state the hex value too", "cat"
        )
        orchestrator = build(
            workspace=str(self.workspace), backend=MockBackend(self._handler(plan))
        )
        second = orchestrator.resume(run_id, quiet=True)
        self.assertEqual(second["run"]["state"], RunState.PAUSED)
        self.assertNotIn("T1", self.worker_tasks)

        self._accept(service, assignment.assignment_id)
        third = orchestrator.resume(run_id, quiet=True)
        self.assertEqual(third["run"]["state"], RunState.COMPLETED)
        self.assertIn("T1", self.worker_tasks)

    def test_unknown_assignment_blocks_the_task_not_the_run(self) -> None:
        plan = self._plan(
            [
                self._task(
                    "T1",
                    "frontend_engineer",
                    ["src/components"],
                    requires_human_assignment="HAT-ffffffffffff",
                ),
                self._task("T2", "backend_engineer", ["src/api"]),
            ]
        )
        result = self._run(plan)
        self.assertEqual(result["run"]["state"], RunState.BLOCKED)
        states = {task["task_id"]: task["state"] for task in result["subtasks"]}
        self.assertEqual(states["T1"], "BLOCKED")
        self.assertEqual(states["T2"], "COMPLETED")
        names = [event["event"] for event in self._events(result)]
        self.assertIn("human_assignment_unknown", names)
        self.assertNotIn("execution_paused", names)

    def test_cancelled_assignment_blocks_the_task(self) -> None:
        service = self._service()
        assignment = service.create(
            {
                "title": "a cancelled decision",
                "objective": "never answered",
                "why_human": "the operator withdrew it",
                "instructions": ["do nothing"],
                "expected_output": "nothing",
                "acceptance_criteria": ["nothing"],
                "estimated_minutes": 5,
            }
        )
        service.assign(assignment.assignment_id, "operator")
        service.cancel(assignment.assignment_id, "operator", "no longer needed")

        plan = self._plan(
            [
                self._task(
                    "T1",
                    "frontend_engineer",
                    ["src/components"],
                    requires_human_assignment=assignment.assignment_id,
                )
            ]
        )
        result = self._run(plan)
        self.assertEqual(result["run"]["state"], RunState.BLOCKED)
        states = {task["task_id"]: task["state"] for task in result["subtasks"]}
        self.assertEqual(states["T1"], "BLOCKED")
        names = [event["event"] for event in self._events(result)]
        self.assertIn("human_assignment_unusable", names)

    def test_dependent_tasks_wait_transitively(self) -> None:
        plan = self._plan(
            [
                self._task(
                    "T1",
                    "frontend_engineer",
                    ["src/components"],
                    requires_human_decision="pick the accent color",
                ),
                self._task("T2", "backend_engineer", ["src/api"], dependencies=["T1"]),
            ]
        )
        first = self._run(plan)
        self.assertEqual(first["run"]["state"], RunState.PAUSED)
        states = {task["task_id"]: task["state"] for task in first["subtasks"]}
        self.assertEqual(states["T1"], "PENDING")
        self.assertEqual(states["T2"], "PENDING")
        self.assertEqual(self.worker_tasks, [])

        run_id = first["run"]["run_id"]
        service = self._service()
        still_waiting = service.waiting_on(run_id)
        assert still_waiting
        self._accept(service, still_waiting[0].assignment_id)
        orchestrator = build(
            workspace=str(self.workspace), backend=MockBackend(self._handler(plan))
        )
        second = orchestrator.resume(run_id, quiet=True)
        self.assertEqual(second["run"]["state"], RunState.COMPLETED)
        self.assertEqual(sorted(self.worker_tasks), ["T1", "T2"])

    def test_state_survives_a_restart_with_fresh_objects(self) -> None:
        plan = self._plan(
            [
                self._task(
                    "T1",
                    "frontend_engineer",
                    ["src/components"],
                    requires_human_decision="pick the accent color",
                )
            ]
        )
        first = self._run(plan)
        run_id = first["run"]["run_id"]

        # Simulate a restart: new store, new service, new orchestrator. No
        # in-memory state may be needed to resume.
        store = Store(str(self.workspace / ".orchestrator" / "state.db"))
        try:
            persisted = store.get_run(run_id)
        finally:
            store.close()
        assert persisted is not None
        self.assertEqual(persisted["state"], RunState.PAUSED)

        service = AssignmentService(
            AssignmentStore(str(self.workspace / ".orchestrator" / "assignments.db"))
        )
        self.assertEqual(len(service.waiting_on(run_id)), 1)

        resumed = build(
            workspace=str(self.workspace), backend=MockBackend(self._handler(plan))
        )
        still_paused = resumed.resume(run_id, quiet=True)
        self.assertEqual(still_paused["run"]["state"], RunState.PAUSED)

        assignment = service.waiting_on(run_id)[0]
        self._accept(service, assignment.assignment_id)
        finished = resumed.resume(run_id, quiet=True)
        self.assertEqual(finished["run"]["state"], RunState.COMPLETED)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()