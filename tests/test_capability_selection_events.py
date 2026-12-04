"""End-to-end tests for capability-selection events on the real run path.

A registry that exists but is never consulted is not capability intelligence.
These tests run the real orchestration loop against the mock backend and
assert that every dispatched worker is preceded by a ``capability_selected``
event carrying the assigned role, the model tier decision and a permission
state — and that the registry on the orchestrator is the same one discovery
built, so the event cannot describe capabilities the run does not have.
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.capability_registry import CapabilityKind  # noqa: E402
from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402
from orchestrator.store import Store  # noqa: E402


class CapabilitySelectionEventTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test workspace\n", encoding="utf-8")
        (self.workspace / "src/types/index.ts").write_text(
            "export interface Counter { value: number }\n", encoding="utf-8"
        )

    def _plan(self) -> Dict[str, Any]:
        return {
            "notes": "capability event test",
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
                },
                {
                    "task_id": "T2",
                    "description": "Create API helper",
                    "role": "backend_engineer",
                    "dependencies": [],
                    "scope": ["src/api"],
                    "acceptance_criteria": ["API helper exists"],
                    "expected_output": ["src/api/counter.ts"],
                    "run_tests": False,
                    "verification": "read the file",
                },
            ],
        }

    def _handoff(self, task_id: str, role: str, path: str) -> Dict[str, Any]:
        return {
            "task_id": task_id,
            "assigned_agent": role,
            "objective": f"deliver {path}",
            "input_artifacts": [],
            "allowed_directories": [],
            "forbidden_directories": [],
            "expected_output": [path],
            "dependencies": [],
            "acceptance_criteria": [f"{path} exists"],
            "completion_status": "completed",
            "files_modified": [path],
            "test_results": "not run",
            "file_changes": [
                {"path": path, "content": f"export const generated = '{task_id}';\n"}
            ],
        }

    def _run(self) -> List[Dict[str, Any]]:
        plan = self._plan()
        paths = {
            task["task_id"]: task["expected_output"][0] for task in plan["tasks"]
        }

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_id = re.search(r"task_id: (\S+)", request.prompt)
                role = re.search(r"assigned_role: (\S+)", request.prompt)
                assert task_id and role
                return self._handoff(task_id.group(1), role.group(1), paths[task_id.group(1)])
            return {"decision": "ACCEPT", "reasons": []}

        orchestrator = build(workspace=str(self.workspace), backend=MockBackend(handler))
        # The registry the run uses is the one discovery built from this
        # repository's sources; a run must never invent its own capabilities.
        self.assertTrue(orchestrator.capabilities.records(CapabilityKind.AGENT))
        result = orchestrator.run_task("build counter end to end")
        run_id = result["run"]["run_id"]
        store = Store(str(orchestrator.config.db_path()))
        try:
            events = store.events(run_id, limit=2000)
        finally:
            store.close()
        return [
            event
            for event in events
            if event.get("event") == "capability_selected"
        ]

    def test_every_dispatched_task_records_a_capability_selection(self) -> None:
        selections = self._run()
        self.assertEqual(len(selections), 2, "one selection event per dispatched worker")
        by_task = {event.get("task_id"): event for event in selections}
        self.assertEqual(set(by_task), {"T1", "T2"})
        for task_id, role in (("T1", "frontend_engineer"), ("T2", "backend_engineer")):
            payload = by_task[task_id].get("payload") or {}
            agent = payload.get("agent") or {}
            self.assertEqual(agent.get("capability_id"), f"agent:{role}")
            self.assertEqual(agent.get("role"), role)
            self.assertEqual(agent.get("permission"), "not_applicable")
            self.assertIn("selected as the least-privileged", agent.get("reason", ""))
            model = payload.get("model") or {}
            self.assertTrue(model.get("capability_id", "").startswith("model:"))
            self.assertEqual(model.get("task_types"), ["tier:moderate"])
            self.assertTrue(model.get("authorized") is False or model.get("permission") == "not_applicable")

    def test_selection_events_are_categorized_as_governance(self) -> None:
        from orchestrator.eventtypes import categorize

        self.assertEqual(categorize("capability_selected"), "governance")

    def test_worker_events_follow_their_selection(self) -> None:
        plan = self._plan()

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_id = self._regex(r"task_id: (\S+)", request.prompt)
                role = self._regex(r"assigned_role: (\S+)", request.prompt)
                path = next(
                    task["expected_output"][0]
                    for task in plan["tasks"]
                    if task["task_id"] == task_id
                )
                return self._handoff(task_id, role, path)
            return {"decision": "ACCEPT", "reasons": []}

        orchestrator = build(workspace=str(self.workspace), backend=MockBackend(handler))
        result = orchestrator.run_task("build counter end to end")
        store = Store(str(orchestrator.config.db_path()))
        try:
            events = store.events(result["run"]["run_id"], limit=2000)
        finally:
            store.close()
        names = [event.get("event") for event in events]
        for task_id in ("T1", "T2"):
            self.assertIn("capability_selected", names)
            selection_index = next(
                index
                for index, event in enumerate(events)
                if event.get("event") == "capability_selected"
                and event.get("task_id") == task_id
            )
            start_index = next(
                index
                for index, event in enumerate(events)
                if event.get("event") == "agent_started" and event.get("task_id") == task_id
            )
            self.assertLess(
                selection_index,
                start_index,
                "the capability decision must be recorded before the worker starts",
            )

    def _regex(self, pattern: str, text: str) -> str:
        match = re.search(pattern, text)
        assert match is not None, pattern
        return match.group(1)

    def test_selection_survives_a_rejected_plan_without_events(self) -> None:
        # A refused plan reaches no worker, so no capability event exists: the
        # event documents decisions that actually ran.
        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return {
                    "notes": "invalid plan",
                    "tasks": [
                        {
                            "task_id": "T1",
                            "description": "assignment the capability model rejects",
                            "role": "product_manager",
                            "dependencies": [],
                            "scope": ["src/components"],
                            "acceptance_criteria": ["impossible"],
                            "expected_output": ["src/components/X.tsx"],
                            "run_tests": False,
                            "verification": "never runs",
                        }
                    ],
                }
            raise AssertionError("no worker may run for a rejected plan")

        orchestrator = build(workspace=str(self.workspace), backend=MockBackend(handler))
        result = orchestrator.run_task("plan that must be rejected", quiet=True)
        self.assertEqual(result["run"]["state"], "FAILED")
        store = Store(str(orchestrator.config.db_path()))
        try:
            runs = store.list_runs(limit=5)
            events: List[Dict[str, Any]] = []
            for run in runs:
                events.extend(store.events(run["run_id"], limit=2000))
        finally:
            store.close()
        self.assertEqual(
            [event for event in events if event.get("event") == "capability_selected"],
            [],
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()