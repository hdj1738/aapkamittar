"""Tests for request-path consistency validation.

When a request explicitly names exact file paths, the plan must respect them.
This guard prevents the planner from delivering a file at a different location
than the user specified — the exact failure class that surfaced in T2
(inconsistent file path inside planner-written criteria).
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

from orchestrator.agents import AgentRegistry
from orchestrator.config import RuntimeConfig
from orchestrator.planner import (
    _check_request_path_consistency,
    _extract_request_paths,
    _fallback_plan,
    _infer_scope_from_request,
    normalize_plan,
)

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

MANIFEST = Path(__file__).resolve().parents[1] / "mcp_governance" / "manifest.json"


def _task(
    task_id: str,
    role: str,
    scope: List[str],
    *,
    run_tests: bool = False,
    test_command: Any = None,
    acceptance_criteria: Any = None,
    expected_output: Any = None,
) -> Dict[str, Any]:
    return {
        "task_id": task_id,
        "description": f"work for {task_id}",
        "role": role,
        "dependencies": [],
        "scope": scope,
        "acceptance_criteria": acceptance_criteria or [f"{task_id} is done"],
        "expected_output": expected_output or ["a deliverable"],
        "run_tests": run_tests,
        "test_command": test_command,
        "verification": "inspect the result",
    }


class RequestPathExtractionTest(unittest.TestCase):
    """Extraction of file paths and directories from request text."""

    def test_extract_file_path_with_extension(self):
        request = "Create src/components/games/simon/index.html"
        paths = _extract_request_paths(request)
        self.assertIn("src/components/games/simon/index.html", paths["file_paths"])
        self.assertEqual(paths["directories"], [])

    def test_extract_directory_with_trailing_slash(self):
        request = "Create src/components/games/simon/"
        paths = _extract_request_paths(request)
        self.assertIn("src/components/games/simon/", paths["directories"])
        self.assertEqual(paths["file_paths"], [])

    def test_extract_mixed_paths(self):
        request = "Create src/components/games/simon/index.html at src/components/games/simon/"
        paths = _extract_request_paths(request)
        # Both the file and the directory should be extracted
        self.assertIn("src/components/games/simon/index.html", paths["file_paths"])
        self.assertIn("src/components/games/simon/", paths["directories"])

    def test_no_paths_free_form(self):
        request = "build a login form"
        paths = _extract_request_paths(request)
        self.assertEqual(paths["file_paths"], [])
        self.assertEqual(paths["directories"], [])


class RequestPathConsistencyTest(unittest.TestCase):
    """Consistency validation between request file paths and planned tasks."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.config = RuntimeConfig(
            workspace=self.tmpdir.name,
            state_dir=self.tmpdir.name,
            manifest_path=str(MANIFEST),
            test_commands=("python3 -m unittest",),
        )
        self.registry = AgentRegistry(self.config, manifest)

    def _make_plan(
        self,
        tasks: List[Dict[str, Any]],
    ) -> Any:
        payload = {"tasks": tasks}
        plan, errors = normalize_plan(payload, workspace=self.tmpdir.name, max_tasks=12)
        return plan, errors

    def test_request_file_path_plan_wrong_scope_rejected(self):
        """Request names src/components/games/simon/index.html; plan delivers src/components/index.html → rejected."""
        request = "Create src/components/games/simon/index.html"
        paths = _extract_request_paths(request)

        plan, errors = self._make_plan(
            [_task("T1", "frontend_engineer", ["src/components/index.html"])]
        )
        self.assertIsNotNone(plan)

        consistency_errors = _check_request_path_consistency(plan, paths, self.registry)
        self.assertTrue(
            any(
                "does not contain request file directory" in e
                for e in consistency_errors
            ),
            f"Expected scope-dir rejection, got: {consistency_errors}",
        )

    def test_request_file_path_plan_correct_scope_accepted(self):
        """Request names src/components/games/simon/index.html; plan delivers src/components/games/simon/index.html → accepted."""
        request = "Create src/components/games/simon/index.html"
        paths = _extract_request_paths(request)

        plan, errors = self._make_plan(
            [_task("T1", "frontend_engineer", ["src/components/games/simon/index.html"])]
        )
        self.assertIsNotNone(plan)

        consistency_errors = _check_request_path_consistency(plan, paths, self.registry)
        # When scope matches and acceptance criteria use the same path, no errors
        self.assertEqual(
            consistency_errors,
            [],
            f"Expected no errors when scope matches request path, got: {consistency_errors}",
        )

    def test_request_directory_plan_accepts_file_inside(self):
        """Request names a directory src/components/games/simon/; plan delivers src/components/games/simon/index.html → accepted."""
        request = "Create src/components/games/simon/"
        paths = _extract_request_paths(request)

        plan, errors = self._make_plan(
            [_task("T1", "frontend_engineer", ["src/components/games/simon/index.html"])]
        )
        self.assertIsNotNone(plan)

        consistency_errors = _check_request_path_consistency(plan, paths, self.registry)
        # Directory-only request: delivering a file inside that directory is fine
        self.assertEqual(
            consistency_errors,
            [],
            f"Expected no errors for directory request with file inside, got: {consistency_errors}",
        )

    def test_no_file_paths_in_request_no_rejection(self):
        """Request names no paths ('build a login form') → nothing rejected by this check."""
        request = "build a login form"
        paths = _extract_request_paths(request)

        plan, errors = self._make_plan(
            [_task("T1", "frontend_engineer", ["src/components/login.html"])]
        )
        self.assertIsNotNone(plan)

        consistency_errors = _check_request_path_consistency(plan, paths, self.registry)
        self.assertEqual(
            consistency_errors,
            [],
            f"Expected no errors when request has no file paths, got: {consistency_errors}",
        )

    def test_fallback_plan_passes_consistency_check(self):
        """A plan that satisfies the request via the fallback constructor passes the check unchanged."""
        request = "Create src/components/games/simon/index.html"
        plan = _fallback_plan(request, self.registry)

        paths = _extract_request_paths(request)
        consistency_errors = _check_request_path_consistency(plan, paths, self.registry)
        self.assertEqual(
            consistency_errors,
            [],
            f"Expected fallback plan to pass consistency check, got: {consistency_errors}",
        )


class PlanLoopWiringTest(unittest.TestCase):
    """The consistency check must be wired into the plan loop, not just exist."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.config = RuntimeConfig(
            workspace=self.tmpdir.name,
            state_dir=self.tmpdir.name,
            manifest_path=str(MANIFEST),
            test_commands=("python3 -m unittest",),
        )
        self.registry = AgentRegistry(self.config, manifest)

    def _planner(self, handler) -> Any:
        from orchestrator.agents import Dispatcher
        from orchestrator.planner import Planner

        class _Router:
            def __init__(self) -> None:
                self.prompts: List[str] = []

            def complete(self, **kwargs: Any) -> Any:
                self.prompts.append(kwargs.get("prompt", ""))
                response = handler(kwargs.get("prompt", ""))
                return type(
                    "Response",
                    (),
                    {"text": json.dumps(response) if not isinstance(response, str) else response},
                )()

        router = _Router()
        return (
            Planner(Dispatcher(router, self.registry), self.registry, self.tmpdir.name),
            router,
        )

    def test_wrong_scope_plan_is_rejected_and_fallback_delivers_request_path(self):
        # Live failure TASK-20261209082648-C06650: the planner scoped the task
        # at the pattern-reference file (puzzle2048) while the request named
        # src/components/games/rps/index.html.
        def always_wrong(prompt: str) -> Dict[str, Any]:
            return {
                "tasks": [
                    {
                        "task_id": "T1",
                        "description": "Build the game",
                        "role": "frontend_engineer",
                        "dependencies": [],
                        "scope": ["src/components/games/puzzle2048/index.html"],
                        "acceptance_criteria": ["HTML file generated at inferred path"],
                        "expected_output": [],
                        "run_tests": False,
                    }
                ]
            }

        planner, router = self._planner(always_wrong)
        outcome = planner.plan(
            "Create a Rock Paper Scissors game at src/components/games/rps/index.html.",
            "context",
            max_attempts=2,
        )
        # The rejection feedback must name the request path and the wrong scope.
        feedback = "\n".join(router.prompts)
        self.assertIn("does not contain", feedback)
        self.assertIn("src/components/games/rps", feedback)
        # The run must still deliver: the deterministic fallback plan carries
        # the request's own path.
        task = outcome.plan.tasks[0]
        self.assertEqual(list(task.scope), ["src/components/games/rps/index.html"])


class ReferencePathTest(unittest.TestCase):
    """A pattern-reference path later in the request must not hijack the deliverable."""

    def test_reference_path_does_not_hijack_the_deliverable(self):
        request = (
            "Create a Rock Paper Scissors game at src/components/games/rps/index.html. "
            "Pattern reference for structure and quality: "
            "src/components/games/puzzle2048/index.html (read-only reference)."
        )
        self.assertEqual(
            _infer_scope_from_request(request),
            "src/components/games/rps/index.html",
        )
        paths = _extract_request_paths(request)
        self.assertIn("src/components/games/rps/index.html", paths["file_paths"])
        self.assertIn("src/components/games/puzzle2048/index.html", paths["file_paths"])


if __name__ == "__main__":
    unittest.main()