"""The advisory human-ask gate: additive, provenance-carrying, fail-soft.

A human-ask advisory never replaces a declared gate — it creates a real
Assigned-to-Human assignment (the same workspace a declared gate uses), so
the run pauses and resumes through the existing acceptance flow with the
advisory's provenance recorded on the assignment.
"""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.human_tasks.models import AssignmentStatus  # noqa: E402
from orchestrator.learning import cli  # noqa: E402
from orchestrator.learning.models import (  # noqa: E402
    Episode,
    EpisodeOutcome,
    new_episode_id,
)
from orchestrator.learning.store import LearningStore  # noqa: E402
from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402
from orchestrator.store import RunState, Store  # noqa: E402

_SIGNATURE = "run:failed:verification_gap"


class AdvisoryGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.workspace = Path(self._dir.name)
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test workspace\n", encoding="utf-8")

    # ------------------------------------------------------------------ harness
    def _plan(self, *, requires_decision: bool = False) -> Dict[str, Any]:
        task: Dict[str, Any] = {
            "task_id": "T1",
            "description": "Write the pytest suite for the Counter component",
            "role": "frontend_engineer",
            "dependencies": [],
            "scope": ["src/components"],
            "acceptance_criteria": ["Counter exists"],
            "expected_output": ["src/components/Counter.tsx"],
            "run_tests": False,
            "verification": "read the file",
        }
        if requires_decision:
            task["requires_human_decision"] = "pick the accent color"
        return {"notes": "advisory gate test", "tasks": [task]}

    def _orchestrator(self, plan: Dict[str, Any]) -> Any:
        paths = {task["task_id"]: task["expected_output"][0] for task in plan["tasks"]}

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_id = re.search(r"task_id: (\S+)", request.prompt).group(1)
                role = re.search(r"assigned_role: (\S+)", request.prompt).group(1)
                return {
                    "task_id": task_id,
                    "assigned_agent": role,
                    "objective": "deliver",
                    "summary": "delivered",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": [paths[task_id]],
                    "dependencies": [],
                    "acceptance_criteria": ["Counter exists"],
                    "completion_status": "completed",
                    "files_modified": [paths[task_id]],
                    "test_results": [],
                    "file_changes": [{"path": paths[task_id], "content": "export const a = 1;\n"}],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "ok",
                    "acceptance_criteria": [
                        {"criterion": "Counter exists", "met": True, "evidence": "mock"}
                    ],
                    "tests_run": [],
                    "findings": [],
                }
            if request.purpose == "audit":
                return {
                    "decision": "APPROVE",
                    "summary": "ok",
                    "findings": [],
                    "scope_violations": [],
                    "acceptance_blocked": False,
                }
            raise AssertionError(request.purpose)

        return build(workspace=str(self.workspace), backend=MockBackend(handler))

    def _learning(self, orchestrator: Any) -> LearningStore:
        store = LearningStore(str(Path(orchestrator.config.state_dir) / "learning.db"))
        self.addCleanup(store.close)
        return store

    def _seed_low_confidence(self, store: LearningStore, successes: int, failures: int) -> None:
        for index in range(successes):
            store.upsert_episode(self._episode("success", f"S{index}"))
        for index in range(failures):
            store.upsert_episode(self._episode("failed", f"F{index}"))

    @staticmethod
    def _episode(outcome: str, run_id: str) -> Episode:
        return Episode(
            episode_id=new_episode_id(),
            run_id=f"SEED-{outcome}-{run_id}",
            task_id=None,
            kind="run",
            outcome=EpisodeOutcome(outcome),
            signature=_SIGNATURE,
            summary="seeded",
            role="qa_engineer",
            model_alias="simple-fast",
            domain_pack="software",
            request="stabilise the pytest suite",
            metrics={},
            context={},
            created_at="",
        )

    def _live(self, orchestrator: Any) -> None:
        orchestrator.config.cognitive_advisory_mode = "live"
        orchestrator.config.cognitive_min_episodes = 0

    def _service(self, orchestrator: Any) -> Any:
        service = orchestrator.supervisor._assignment_service()
        assert service is not None
        return service

    # ------------------------------------------------------------------- gate
    def test_advisory_ask_creates_a_real_assignment(self) -> None:
        orchestrator = self._orchestrator(self._plan())
        self._live(orchestrator)
        store = self._learning(orchestrator)
        self._seed_low_confidence(store, 0, 3)
        service = self._service(orchestrator)
        subtasks = [
            {
                "task_id": "T1",
                "state": "PENDING",
                "role": "frontend_engineer",
                "rework": 0,
                "attempts": 0,
                "description": "Write the pytest suite for the Counter component",
            }
        ]
        waiting: Dict[str, Any] = {}
        orchestrator.supervisor._advisory_human_asks("RUN-1", subtasks, waiting, _Log())
        self.assertIn("T1", waiting)
        assignment = waiting["T1"]
        self.assertIn("task_success", assignment.why_human)
        self.assertIn("baseline-1", assignment.why_human)
        self.assertIn(_SIGNATURE, assignment.why_human)
        self.assertEqual(assignment.status, AssignmentStatus.ASSIGNED)
        self.assertEqual(len(service.list_assignments(linked_run_id="RUN-1")), 1)

    def test_declared_gate_is_unchanged_by_the_advisory(self) -> None:
        orchestrator = self._orchestrator(self._plan(requires_decision=True))
        self._live(orchestrator)
        store = self._learning(orchestrator)
        self._seed_low_confidence(store, 0, 3)
        result = orchestrator.run_task(
            "Write the pytest suite for the Counter component", quiet=True
        )
        run_id = result["run"]["run_id"]
        self.assertEqual(result["run"]["state"], RunState.PAUSED)
        subtasks = orchestrator.store.subtasks(run_id)
        declared, _ = orchestrator.supervisor._human_gate(run_id, subtasks, _Log())
        self.assertIn("T1", declared, "the declared gate fires first")
        before = len(declared)
        orchestrator.supervisor._advisory_human_asks(run_id, subtasks, declared, _Log())
        self.assertEqual(len(declared), before, "an already-gated task gets no second ask")
        self.assertEqual(
            declared["T1"].assignment_id,
            next(item.assignment_id for item in self._service(orchestrator).waiting_on(run_id)),
        )

    def test_live_run_pauses_and_resumes_on_an_advisory_ask(self) -> None:
        orchestrator = self._orchestrator(self._plan())
        self._live(orchestrator)
        store = self._learning(orchestrator)
        self._seed_low_confidence(store, 0, 3)
        first = orchestrator.run_task(
            "Write the pytest suite for the Counter component", quiet=True
        )
        run_id = first["run"]["run_id"]
        self.assertEqual(first["run"]["state"], RunState.PAUSED)
        service = self._service(orchestrator)
        assignment = service.waiting_on(run_id)[0]
        self.assertEqual(assignment.linked_task_id, "T1")
        self.assertIn("task_success", assignment.why_human)
        events = [item["event"] for item in self._events(orchestrator, run_id)]
        self.assertIn("execution_paused", events)
        self._accept(service, assignment.assignment_id)
        resumed = build(
            workspace=str(self.workspace), backend=MockBackend(self._handler_again(self._plan()))
        ).resume(run_id, quiet=True)
        self.assertEqual(resumed["run"]["state"], RunState.COMPLETED)

    def _handler_again(self, plan: Dict[str, Any]) -> Any:
        paths = {task["task_id"]: task["expected_output"][0] for task in plan["tasks"]}

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_id = re.search(r"task_id: (\S+)", request.prompt).group(1)
                role = re.search(r"assigned_role: (\S+)", request.prompt).group(1)
                return {
                    "task_id": task_id,
                    "assigned_agent": role,
                    "objective": "deliver",
                    "summary": "delivered",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": [paths[task_id]],
                    "dependencies": [],
                    "acceptance_criteria": ["Counter exists"],
                    "completion_status": "completed",
                    "files_modified": [paths[task_id]],
                    "test_results": [],
                    "file_changes": [{"path": paths[task_id], "content": "export const a = 1;\n"}],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "ok",
                    "acceptance_criteria": [
                        {"criterion": "Counter exists", "met": True, "evidence": "mock"}
                    ],
                    "tests_run": [],
                    "findings": [],
                }
            return {
                "decision": "APPROVE",
                "summary": "ok",
                "findings": [],
                "scope_violations": [],
                "acceptance_blocked": False,
            }

        return handler

    def test_shadow_mode_does_not_pause(self) -> None:
        orchestrator = self._orchestrator(self._plan())
        orchestrator.config.cognitive_advisory_mode = "shadow"
        store = self._learning(orchestrator)
        self._seed_low_confidence(store, 0, 3)
        result = orchestrator.run_task(
            "Write the pytest suite for the Counter component", quiet=True
        )
        self.assertEqual(result["run"]["state"], RunState.COMPLETED)
        self.assertEqual(
            self._service(orchestrator).list_assignments(linked_run_id=result["run"]["run_id"]),
            [],
        )

    def test_off_mode_never_pauses_or_records(self) -> None:
        orchestrator = self._orchestrator(self._plan())
        store = self._learning(orchestrator)
        self._seed_low_confidence(store, 0, 3)
        result = orchestrator.run_task(
            "Write the pytest suite for the Counter component", quiet=True
        )
        self.assertEqual(result["run"]["state"], RunState.COMPLETED)
        self.assertEqual(store.cognition_applications(run_id=result["run"]["run_id"]), [])

    # -------------------------------------------------------------------- CLI
    def test_cli_advisory_and_applications(self) -> None:
        orchestrator = self._orchestrator(self._plan())
        orchestrator.config.cognitive_advisory_mode = "shadow"
        store = self._learning(orchestrator)
        self._seed_low_confidence(store, 0, 3)
        result = orchestrator.run_task(
            "Write the pytest suite for the Counter component", quiet=True
        )
        run_id = result["run"]["run_id"]
        state_dir = str(Path(orchestrator.config.state_dir))

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(
                [
                    "--state-dir",
                    state_dir,
                    "advisory",
                    "Write the pytest suite",
                    "--signature",
                    _SIGNATURE,
                    "--json",
                ]
            )
        self.assertEqual(code, 0)
        bundle = json.loads(buffer.getvalue())
        self.assertIn("success_prediction", bundle)
        self.assertIn("human_ask", bundle)
        self.assertTrue(bundle["human_ask"])

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["--state-dir", state_dir, "applications", "--json"])
        self.assertEqual(code, 0)
        rows = json.loads(buffer.getvalue())
        self.assertTrue(rows)
        for row in rows:
            self.assertIsNotNone(row["outcome"])

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["--state-dir", state_dir, "score", run_id])
        self.assertEqual(code, 0)
        rescored = json.loads(buffer.getvalue())
        self.assertGreaterEqual(rescored["scored"], 1)

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["--state-dir", state_dir, "applications", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(buffer.getvalue())), len(rows))

    def test_cli_human_asked_sees_the_accepted_assignment(self) -> None:
        from orchestrator.learning import cli

        orchestrator = self._orchestrator(self._plan())
        self._live(orchestrator)
        store = self._learning(orchestrator)
        self._seed_low_confidence(store, 0, 3)
        first = orchestrator.run_task(
            "Write the pytest suite for the Counter component", quiet=True
        )
        run_id = first["run"]["run_id"]
        state_dir = str(orchestrator.config.state_dir)
        self.assertFalse(cli._human_asked(state_dir, run_id))
        service = self._service(orchestrator)
        assignment = service.waiting_on(run_id)[0]
        self._accept(service, assignment.assignment_id)
        self.assertTrue(cli._human_asked(state_dir, run_id))

    # ----------------------------------------------------------------- events
    def _events(self, orchestrator: Any, run_id: str) -> List[Dict[str, Any]]:
        state = Store(str(orchestrator.config.db_path()))
        self.addCleanup(state.close)
        return list(state.events(run_id, limit=4000))

    def _accept(self, service: Any, assignment_id: str) -> None:
        assignment = service.store.get_assignment(assignment_id)
        if assignment.status is AssignmentStatus.ASSIGNED:
            service.start(assignment_id, "operator")
        service.submit(assignment_id, "operator", kind="decision", content="approved")
        service.begin_review(assignment_id, "cat")
        service.decide(assignment_id, "accept", "decision recorded", "cat")


class _Log:
    """The narrow EventLog surface the gate hook uses."""

    def __init__(self) -> None:
        self.events: List[Dict[str, Any]] = []

    def record(self, event: str, message: str = "", **fields: Any) -> None:
        self.events.append({"event": event, "message": message, **fields})

    def info(self, event: str, message: str, **fields: Any) -> None:
        self.events.append({"event": event, "message": message, **fields})

    def warn(self, event: str, message: str, **fields: Any) -> None:
        self.events.append({"event": event, "message": message, **fields})


if __name__ == "__main__":
    unittest.main()
