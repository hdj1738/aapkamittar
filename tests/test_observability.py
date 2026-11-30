"""Tests for structured model/tool observability and failure isolation."""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.errors import ErrorCategory
from orchestrator.observability import EventLog
from orchestrator.runtime import build
from orchestrator.store import Store
from orchestrator.models import MockBackend


class EventCapture:
    """Collect structured events emitted through an ``event_sink``."""

    def __init__(self, *, explode: bool = False) -> None:
        self.events: list[dict[str, any]] = []
        self.explode = explode

    def __call__(self, event: str, message: str = "", **kwargs: any) -> None:
        if self.explode:
            raise RuntimeError("event sink is broken")
        self.events.append({"event": event, "message": message, **kwargs})

    def names(self) -> list[str]:
        return [entry["event"] for entry in self.events]

    def first(self, name: str) -> dict[str, any]:
        for entry in self.events:
            if entry["event"] == name:
                return entry
        raise AssertionError(f"event '{name}' was not emitted")


class ModelEventTest(unittest.TestCase):
    """Test model event emission through the real supervisor run path."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components",):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# test\n", encoding="utf-8")

    def tearDown(self):
        self.tmpdir.cleanup()

    def _handler(self, request: Any) -> dict[str, any]:
        if request.purpose == "plan":
            return {"notes": "observability", "tasks": [
                {"task_id": "T1", "description": "Create Counter",
                 "role": "frontend_engineer", "dependencies": [],
                 "scope": ["src/components"],
                 "acceptance_criteria": ["Counter exists"],
                 "expected_output": ["src/components/Counter.tsx"],
                 "run_tests": False, "verification": "read the file"}
            ]}
        if request.purpose == "worker":
            import re
            task_id = re.search(r"task_id: (\S+)", request.prompt)
            role = re.search(r"assigned_role: (\S+)", request.prompt)
            return {
                "task_id": task_id.group(1),
                "assigned_agent": role.group(1),
                "objective": "Create Counter",
                "input_artifacts": [],
                "allowed_directories": [],
                "forbidden_directories": [],
                "expected_output": ["src/components/Counter.tsx"],
                "dependencies": [],
                "acceptance_criteria": ["Counter exists"],
                "completion_status": "completed",
                "files_modified": ["src/components/Counter.tsx"],
                "test_results": [],
                "file_changes": [{"path": "src/components/Counter.tsx",
                                 "content": "export const Counter = 1;\n"}],
            }
        if request.purpose == "qa":
            return {
                "decision": "ACCEPT",
                "summary": "accepted",
                "acceptance_criteria": [
                    {"criterion": "Counter exists", "met": True, "evidence": "present"}
                ],
                "tests_run": [], "findings": [],
            }
        if request.purpose == "audit":
            return {
                "decision": "APPROVE",
                "summary": "approved",
                "findings": [],
                "scope_violations": [],
                "acceptance_blocked": False,
            }
        raise AssertionError(f"unexpected purpose: {request.purpose}")

    def test_run_leaves_model_events_in_trail(self):
        """The end-to-end run must emit model_request_started/completed events."""
        plan = {
            "notes": "observability",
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

        def handler(request: Any) -> dict[str, any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_id_match = re.search(r"task_id: (\S+)", request.prompt)
                role_match = re.search(r"assigned_role: (\S+)", request.prompt)
                self.assertIsNotNone(task_id_match)
                self.assertIsNotNone(role_match)
                return {
                    "task_id": task_id_match.group(1),
                    "assigned_agent": role_match.group(1),
                    "objective": "Create Counter",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": ["src/components/Counter.tsx"],
                    "dependencies": [],
                    "acceptance_criteria": ["Counter exists"],
                    "completion_status": "completed",
                    "files_modified": ["src/components/Counter.tsx"],
                    "test_results": [],
                    "file_changes": [
                        {"path": "src/components/Counter.tsx",
                         "content": "export const Counter = 1;\n"}
                    ],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "accepted",
                    "acceptance_criteria": [
                        {"criterion": "Counter exists", "met": True, "evidence": "present"}
                    ],
                    "tests_run": [], "findings": [],
                }
            if request.purpose == "audit":
                return {
                    "decision": "APPROVE",
                    "summary": "approved",
                    "findings": [],
                    "scope_violations": [],
                    "acceptance_blocked": False,
                }
            raise AssertionError(f"unexpected purpose: {request.purpose}")

        orchestrator = build(
            str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_parallel=1,
        )
        try:
            result = orchestrator.run_task("Observability task", quiet=True)
            self.assertEqual(result["run"]["state"], "COMPLETED")
        finally:
            orchestrator.close()

        # Now check the DB for emitted events
        db_path = str(self.workspace / ".orchestrator" / "state.db")
        store = Store(db_path)
        try:
            run_id = result["run"]["run_id"]
            events = store.events(run_id, limit=500)
            names = {event["event"] for event in events}
            self.assertIn("model_request_started", names)
            self.assertIn("model_request_completed", names)
        finally:
            store.close()


class EventLogFailureTest(unittest.TestCase):
    """Test that EventLog failure counting never raises into the run loop."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "state.db")
        self.store = Store(self.db_path)
        self.run = self.store.create_run("log", self.tmpdir.name, "m", "mock")

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()

    def test_persistence_failures_are_counted_not_raised(self):
        log = EventLog(self.store, self.run["run_id"], quiet=True)

        class BrokenStore:
            def record_event(self, *_args: any, **_kwargs: any) -> str:
                raise RuntimeError("database is gone")

            def record_checkpoint(self, *_args: any, **_kwargs: any) -> dict[str, any]:
                raise RuntimeError("database is gone")

        broken = EventLog(BrokenStore(), self.run["run_id"], quiet=True)
        self.assertIsNone(broken.record("run_started", "started"))
        self.assertIsNone(broken.checkpoint("checkpoint", state="RUNNING"))
        self.assertEqual(broken.failures, 2)
        self.assertIn("database is gone", broken.last_error or "")

        # The healthy log still works and the run continues.
        self.assertIsNotNone(log.record("run_started", "started"))
        self.assertEqual(log.failures, 0)


class FullRunObservabilityTest(unittest.TestCase):
    """Test that a full run leaves a replayable event trail."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# test\n", encoding="utf-8")

    def tearDown(self):
        self.tmpdir.cleanup()

    def _run(self) -> dict[str, any]:
        plan = {
            "notes": "observability",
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

        def handler(request: Any) -> dict[str, any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                import re
                task_id_match = re.search(r"task_id: (\S+)", request.prompt)
                role_match = re.search(r"assigned_role: (\S+)", request.prompt)
                self.assertIsNotNone(task_id_match)
                self.assertIsNotNone(role_match)
                return {
                    "task_id": task_id_match.group(1),
                    "assigned_agent": role_match.group(1),
                    "objective": "Create Counter",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": ["src/components/Counter.tsx"],
                    "dependencies": [],
                    "acceptance_criteria": ["Counter exists"],
                    "completion_status": "completed",
                    "files_modified": ["src/components/Counter.tsx"],
                    "test_results": [],
                    "file_changes": [
                        {"path": "src/components/Counter.tsx",
                         "content": "export const Counter = 1;\n"}
                    ],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "accepted",
                    "acceptance_criteria": [
                        {"criterion": "Counter exists", "met": True, "evidence": "present"}
                    ],
                    "tests_run": [], "findings": [],
                }
            if request.purpose == "audit":
                return {
                    "decision": "APPROVE",
                    "summary": "approved",
                    "findings": [],
                    "scope_violations": [],
                    "acceptance_blocked": False,
                }
            raise AssertionError(f"unexpected purpose: {request.purpose}")

        orchestrator = build(
            str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_parallel=1,
        )
        try:
            return orchestrator.run_task("Observability task", quiet=True)
        finally:
            orchestrator.close()

    def test_run_leaves_a_replayable_trail(self):
        result = self._run()
        self.assertEqual(result["run"]["state"], "COMPLETED")
        db_path = str(self.workspace / ".orchestrator" / "state.db")

        store = Store(db_path)
        try:
            run_id = result["run"]["run_id"]
            events = store.events(run_id, limit=500)
            names = {event["event"] for event in events}
            self.assertIn("run_started", names)
            self.assertIn("run_completed", names)
            self.assertIn("agent_started", names)
            self.assertIn("agent_completed", names)
            self.assertIn("model_request_started", names)
            self.assertIn("model_request_completed", names)
            self.assertIn("tool_call_started", names)
            self.assertIn("permission_check", names)
            self.assertIn("tool_call_completed", names)

            checkpoints = store.checkpoints(run_id)
            self.assertTrue(checkpoints)
            self.assertTrue(
                all(checkpoint["label"] for checkpoint in checkpoints)
            )

            sequences = [event["sequence"] for event in events]
            self.assertEqual(sequences, sorted(sequences))
            self.assertEqual(len(set(sequences)), len(sequences))
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
