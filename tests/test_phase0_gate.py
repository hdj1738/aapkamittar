"""Tests for the Phase-0 contract-driven gate.

Two layers:

* Unit tests for ``orchestrator.phase0.validate_task_spec`` / ``task_spec_guidance``
  (no model backend required).
* An integration test that a declared-but-invalid task specification fails the
  run before any model call, using the injectable mock backend.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.phase0 import task_spec_guidance, validate_task_spec  # noqa: E402
from orchestrator.runtime import build  # noqa: E402


class Phase0ValidationTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        (self.workspace / "src" / "types").mkdir(parents=True, exist_ok=True)
        (self.workspace / "src" / "types" / "index.ts").write_text(
            "export interface Counter { value: number }\n", encoding="utf-8"
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def _spec(self, **overrides: Any) -> Dict[str, Any]:
        spec: Dict[str, Any] = {
            "version": "1.0",
            "project_name": "Demo",
            "contract_file": "src/types/index.ts",
            "tasks": [
                {"task_id": "T_UI", "target_directory": "src/components"},
                {"task_id": "T_API", "target_directory": "src/api"},
            ],
        }
        spec.update(overrides)
        return spec

    def test_valid_spec_passes(self):
        result = validate_task_spec(self._spec(), workspace=str(self.workspace))
        self.assertTrue(result.ok)
        self.assertEqual(result.task_ids, ("T_UI", "T_API"))
        self.assertEqual(result.contract_file, "src/types/index.ts")
        self.assertEqual(result.problems, ())

    def test_missing_contract_file_fails(self):
        spec = self._spec(contract_file="src/types/missing.ts")
        result = validate_task_spec(spec, workspace=str(self.workspace))
        self.assertFalse(result.ok)
        self.assertTrue(
            any("does not exist" in problem for problem in result.problems),
            result.problems,
        )

    def test_empty_contract_file_fails(self):
        (self.workspace / "src" / "types" / "empty.ts").write_text("", encoding="utf-8")
        spec = self._spec(contract_file="src/types/empty.ts")
        result = validate_task_spec(spec, workspace=str(self.workspace))
        self.assertFalse(result.ok)
        self.assertTrue(any("empty" in p for p in result.problems), result.problems)

    def test_contract_escaping_workspace_fails(self):
        spec = self._spec(contract_file="../secret.ts")
        result = validate_task_spec(spec, workspace=str(self.workspace))
        self.assertFalse(result.ok)
        self.assertTrue(any("escapes the workspace" in p for p in result.problems))

    def test_overlapping_directories_fail(self):
        spec = self._spec(
            tasks=[
                {"task_id": "T_UI", "target_directory": "src/components"},
                {"task_id": "T_API", "target_directory": "src/components/ui"},
            ]
        )
        result = validate_task_spec(spec, workspace=str(self.workspace))
        self.assertFalse(result.ok)
        self.assertTrue(any("overlap" in p.lower() for p in result.problems))

    def test_identical_directories_fail(self):
        spec = self._spec(
            tasks=[
                {"task_id": "T_A", "target_directory": "src/api"},
                {"task_id": "T_B", "target_directory": "src/api"},
            ]
        )
        result = validate_task_spec(spec, workspace=str(self.workspace))
        self.assertFalse(result.ok)
        self.assertTrue(any("overlap" in p.lower() for p in result.problems))

    def test_missing_target_directory_fails(self):
        spec = self._spec(tasks=[{"task_id": "T_A"}])
        result = validate_task_spec(spec, workspace=str(self.workspace))
        self.assertFalse(result.ok)
        self.assertTrue(
            any("target_directory" in p for p in result.problems), result.problems
        )

    def test_duplicate_task_ids_fail(self):
        spec = self._spec(
            tasks=[
                {"task_id": "T_A", "target_directory": "src/api"},
                {"task_id": "T_A", "target_directory": "src/components"},
            ]
        )
        result = validate_task_spec(spec, workspace=str(self.workspace))
        self.assertFalse(result.ok)
        self.assertTrue(any("duplicate" in p.lower() for p in result.problems))

    def test_missing_tasks_list_fails(self):
        result = validate_task_spec({"tasks": []}, workspace=str(self.workspace))
        self.assertFalse(result.ok)
        self.assertTrue(any("tasks" in p.lower() for p in result.problems))

    def test_non_object_spec_fails(self):
        result = validate_task_spec(["not", "a", "dict"], workspace=str(self.workspace))
        self.assertFalse(result.ok)

    def test_guidance_mentions_contract_and_ownership(self):
        guidance = task_spec_guidance(self._spec(), contract_rel="src/types/index.ts")
        self.assertIn("src/types/index.ts", guidance)
        self.assertIn("T_UI", guidance)
        self.assertIn("untrusted", guidance)


class Phase0SupervisorGateTest(unittest.TestCase):
    """A declared-but-invalid Phase-0 spec must fail the run before any model call."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
        (self.workspace / "src/types/index.ts").write_text(
            "export interface X {}\n", encoding="utf-8"
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_task_spec(self, tasks: List[Dict[str, Any]]) -> None:
        import json

        (self.workspace / ".agent_tasks" / "task_spec.json").write_text(
            json.dumps(
                {"version": "1.0", "contract_file": "src/types/index.ts", "tasks": tasks}
            ),
            encoding="utf-8",
        )

    def _planning_handler(self, called: List[str]):
        def handler(request: ModelRequest):
            called.append(request.purpose)
            if request.purpose == "plan":
                return {"notes": "should not be used", "tasks": []}  # invalid plan
            raise AssertionError("no model should be called past the Phase-0 gate")

        return handler

    def test_invalid_phase0_blocks_before_any_model_call(self):
        # Overlapping ownership: the Phase-0 gate must reject before planning.
        self._write_task_spec(
            [
                {"task_id": "T_A", "target_directory": "src/api"},
                {"task_id": "T_B", "target_directory": "src/api"},
            ]
        )
        called: List[str] = []
        orchestrator = build(
            str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(self._planning_handler(called)),
        )
        try:
            result = orchestrator.run_task("build something", quiet=True)
            events = result["events"]
        finally:
            orchestrator.close()
        self.assertNotIn("plan", called)
        self.assertNotEqual(result["run"]["state"], "COMPLETED")
        gate_events = [e for e in events if e.get("event") == "phase0_gate"]
        self.assertTrue(gate_events, "a phase0_gate event must be recorded")
        self.assertFalse(gate_events[-1].get("data", {}).get("ok"))

    def test_no_task_spec_passes_by_default(self):
        # No .agent_tasks/task_spec.json.json -> the gate is a no-op and planning runs.
        import re as _re

        def handler(request: ModelRequest):
            if request.purpose == "plan":
                return {
                    "notes": "ok",
                    "tasks": [
                        {
                            "task_id": "T1",
                            "description": "do it",
                            "role": "frontend_engineer",
                            "dependencies": [],
                            "scope": ["src/components"],
                            "acceptance_criteria": ["file exists"],
                            "expected_output": ["src/components/a.tsx"],
                            "run_tests": False,
                            "verification": "read",
                        }
                    ],
                }
            if request.purpose == "worker":
                m = _re.search(r"task_id: (\S+)", request.prompt)
                r = _re.search(r"assigned_role: (\S+)", request.prompt)
                return {
                    "task_id": m.group(1),
                    "assigned_agent": r.group(1),
                    "objective": "x",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": ["src/components/a.tsx"],
                    "dependencies": [],
                    "acceptance_criteria": ["ok"],
                    "completion_status": "completed",
                    "files_modified": ["src/components/a.tsx"],
                    "test_results": [],
                    "file_changes": [
                        {"path": "src/components/a.tsx", "content": "export const a = 1;\n"}
                    ],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "ok",
                    "acceptance_criteria": [
                        {"criterion": "file exists", "met": True, "evidence": "present"}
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

        orchestrator = build(
            str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
        )
        try:
            result = orchestrator.run_task("build something", quiet=True)
        finally:
            orchestrator.close()
        self.assertEqual(result["run"]["state"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()