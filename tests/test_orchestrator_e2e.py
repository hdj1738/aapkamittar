"""Offline E2E tests for the real orchestration loop.

These tests use the injectable mock backend, so they exercise planning, worker
dispatch, governed file writes, QA, independent audit, dependency ordering and
bounded rework without provider credentials or network access.
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402


class OrchestratorE2ETest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text(
            "# Test workspace\n", encoding="utf-8"
        )
        (self.workspace / "src/types/index.ts").write_text(
            "export interface Counter { value: number }\n", encoding="utf-8"
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def _plan(self, workers: int) -> Dict[str, Any]:
        tasks: List[Dict[str, Any]] = [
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
        ]
        if workers == 3:
            tasks.append(
                {
                    "task_id": "T3",
                    "description": "Create Badge after Counter",
                    "role": "frontend_engineer",
                    "dependencies": ["T1"],
                    "scope": ["src/components"],
                    "acceptance_criteria": ["Badge exists"],
                    "expected_output": ["src/components/Badge.tsx"],
                    "run_tests": False,
                    "verification": "read the file",
                }
            )
        return {"notes": "offline E2E", "tasks": tasks}

    def _handoff(
        self, task_id: str, role: str, path: str
    ) -> Dict[str, Any]:
        return {
            "task_id": task_id,
            "assigned_agent": role,
            "objective": f"Complete {task_id}",
            "input_artifacts": [],
            "allowed_directories": [],
            "forbidden_directories": [],
            "expected_output": [path],
            "dependencies": [],
            "acceptance_criteria": ["Task completed"],
            "completion_status": "completed",
            "files_modified": [path],
            "test_results": [],
            "file_changes": [
                {
                    "path": path,
                    "content": f"export const generated = '{task_id}';\n",
                }
            ],
        }

    def _run(
        self,
        workers: int,
        *,
        rework_first_task: bool = False,
    ) -> Dict[str, Any]:
        plan = self._plan(workers)
        paths = {
            task["task_id"]: task["expected_output"][0]
            for task in plan["tasks"]
        }
        qa_calls: Dict[str, int] = {}
        # QA calls for different tasks can overlap when max_parallel > 1, so the
        # counter must be updated atomically or the rework assertion races.
        qa_lock = threading.Lock()

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_id = re.search(r"task_id: (\S+)", request.prompt)
                role = re.search(r"assigned_role: (\S+)", request.prompt)
                self.assertIsNotNone(task_id)
                self.assertIsNotNone(role)
                return self._handoff(
                    task_id.group(1), role.group(1), paths[task_id.group(1)]
                )
            if request.purpose == "qa":
                # The QA prompt carries the task id as "<task>\nid=<ID> role=...".
                # It never contains "task_id: " (that is the worker brief), so the
                # old regex silently fell back to "T1" and reworked whichever task
                # happened to be reviewed first.
                task_id_match = re.search(r"<task>\s*\nid=(\S+)", request.prompt)
                if task_id_match is None:
                    raise AssertionError("QA prompt has no '<task> id='; format changed")
                task_id = task_id_match.group(1)
                with qa_lock:
                    qa_calls[task_id] = qa_calls.get(task_id, 0) + 1
                    call_number = qa_calls[task_id]
                if rework_first_task and task_id == "T1" and call_number == 1:
                    return {
                        "decision": "REQUEST_REWORK",
                        "summary": "needs one correction",
                        "acceptance_criteria": [
                            {
                                "criterion": "Task completed",
                                "met": False,
                                # Concrete evidence (path + specific gap): the QA
                                # evidence gate blocks only rejections the worker
                                # can act on, so this fixture must cite one to
                                # exercise the rework machinery.
                                "evidence": "src/api/service.py missing greet function",
                            }
                        ],
                        "tests_run": [],
                        "findings": ["correct the output"],
                    }
                return {
                    "decision": "ACCEPT",
                    "summary": "accepted",
                    "acceptance_criteria": [
                        {
                            "criterion": "Task completed",
                            "met": True,
                            "evidence": "present",
                        }
                    ],
                    "tests_run": [],
                    "findings": [],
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
            max_rework=2,
            max_parallel=2,
        )
        try:
            return orchestrator.run_task("Offline E2E task", quiet=True)
        finally:
            orchestrator.close()

    def test_two_worker_tasks_complete(self):
        result = self._run(2)
        self.assertEqual(result["run"]["state"], "COMPLETED")
        self.assertEqual(result["report"]["verdict"], "verified_success")
        self.assertEqual(
            {task["task_id"] for task in result["subtasks"]}, {"T1", "T2"}
        )
        self.assertEqual(
            set(result["report"]["files_changed"]),
            {"src/components/Counter.tsx", "src/api/counter.ts"},
        )

    def test_three_worker_tasks_with_dependency_complete(self):
        result = self._run(3)
        self.assertEqual(result["run"]["state"], "COMPLETED")
        self.assertEqual(
            {task["task_id"] for task in result["subtasks"]},
            {"T1", "T2", "T3"},
        )
        states = {task["task_id"]: task["state"] for task in result["subtasks"]}
        self.assertEqual(states, {"T1": "COMPLETED", "T2": "COMPLETED", "T3": "COMPLETED"})
        self.assertIn("src/components/Badge.tsx", result["report"]["files_changed"])

    def test_rework_is_bounded_and_retried(self):
        result = self._run(2, rework_first_task=True)
        self.assertEqual(result["run"]["state"], "COMPLETED")
        task = next(
            task for task in result["subtasks"] if task["task_id"] == "T1"
        )
        self.assertEqual(task["attempts"], 2)
        self.assertEqual(task["rework"], 1)
        self.assertEqual(task["state"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
