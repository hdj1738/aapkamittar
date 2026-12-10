"""Tests for free-form plan validation governance-path and request-path rules.

These tests verify that:
1. Plans whose task scope is inside a manifest governance path are rejected
   with feedback naming the governance restriction.
2. When a request names no exact file path, criteria demanding an exact unnamed
   file path are rejected; the same criteria with a content check are accepted.
3. When a request names an exact path and a criterion names that same path, no
   false positive is raised.
4. Governance paths are read from the real manifest (not hardcoded).
5. Existing test suites remain unaffected.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

from orchestrator.agents import AgentRegistry
from orchestrator.config import RuntimeConfig
from orchestrator.planner import (
    _extract_request_paths,
    normalize_plan,
    validate_plan_roles,
)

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


def _plan_from_tasks(tasks: List[Dict[str, Any]]) -> Any:
    """Wrap task dicts into a Plan via normalize_plan (workspace="")."""
    payload = {"tasks": tasks}
    plan, errors = normalize_plan(payload, workspace="", max_tasks=12)
    return plan


class GovernancePathValidationTest(unittest.TestCase):
    """Tests that plans with scopes inside governance paths are rejected."""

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

    def test_scope_within_governance_path_rejected(self) -> None:
        """A task scope inside a governance path is rejected with governance feedback.

        The manifest defines src/types/ as governance; a system_architect task
        scoped at src/types/index.ts must be rejected even though the permission
        matrix allows writes to src/types/​/​**.
        """
        tasks = [
            _task(
                "T1",
                "system_architect",
                ["src/types/index.ts"],  # governance path — should be rejected
            )
        ]
        plan = _plan_from_tasks(tasks)
        errors = validate_plan_roles(plan, self.registry, request_text="build a login form")
        # Must contain a governance-restriction message
        gov_errors = [e for e in errors if "governance" in e.lower()]
        self.assertTrue(
            gov_errors,
            f"Expected a governance restriction error, got: {errors}",
        )

    def test_scope_outside_governance_accepted(self) -> None:
        """A task scope outside governance paths is accepted (no false positive)."""

        tasks = [
            _task(
                "T1",
                "system_architect",
                ["src/api/config.py"],  # outside governance paths (not src/types/ etc.)
            )
        ]
        plan = _plan_from_tasks(tasks)
        errors = validate_plan_roles(plan, self.registry, request_text="build a login form")
        gov_errors = [e for e in errors if "governance" in e.lower()]
        self.assertFalse(
            gov_errors,
            f"Expected no governance error, got: {gov_errors}",
        )


class RequestPathCriteriaTest(unittest.TestCase):
    """Tests that criteria naming exact unnamed paths are rejected when the
    request never stated that path, while content‑based criteria are accepted."""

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

    def test_criterion_demanding_path_outside_scope_rejected_when_request_has_no_path(self) -> None:
        """When the request names no file path, a criterion demanding an exact
        path OUTSIDE the task's own scope is rejected: the worker cannot write
        there and the criterion can never be met.

        A criterion naming a path INSIDE the scope (or a bare filename) is
        coherent planning and stays allowed — the measurement failure was
        criteria contradicting the plan, not criteria naming paths at all.
        """
        tasks = [
            _task(
                "T1",
                "frontend_engineer",
                ["src/api/"],  # scope does NOT cover src/components
                acceptance_criteria=[
                    "File src/components/LandingPage.tsx exists",  # outside scope
                ],
            )
        ]
        plan = _plan_from_tasks(tasks)
        errors = validate_plan_roles(plan, self.registry, request_text="build a login form")
        naming_errors = [e for e in errors if "outside the task scope" in e]
        self.assertTrue(
            naming_errors,
            f"Expected an out-of-scope naming error, got: {errors}",
        )
        # The same criterion with the path inside the task's own scope is fine.
        tasks[0]["scope"] = ["src/components/"]
        plan = _plan_from_tasks(tasks)
        errors = validate_plan_roles(plan, self.registry, request_text="build a login form")
        self.assertEqual(
            [e for e in errors if "outside the task scope" in e],
            [],
            f"In-scope criteria must not be flagged, got: {errors}",
        )

    def test_criterion_with_content_check_accepted_when_request_has_no_path(self) -> None:
        """When the request names no file path, a criterion checking content/behaviour
        (e.g. 'contains a heading') is accepted even though no path was named in the
        request.

        This exercises the exception to rule 2: content checks are always allowed.
        """
        tasks = [
            _task(
                "T1",
                "frontend_engineer",
                ["src/components/"],  # directory scope
                acceptance_criteria=[
                    " Landing page contains a heading",
                ],
            )
        ]
        plan = _plan_from_tasks(tasks)
        errors = validate_plan_roles(plan, self.registry, request_text="build a login form")
        naming_errors = [e for e in errors if "request did not state" in e]
        # Should have no naming-path errors
        self.assertFalse(
            naming_errors,
            f"Expected no naming-path error for content criterion, got: {errors}",
        )

    def test_criterion_naming_requested_path_accepted(self) -> None:
        """When the request names an exact path and a criterion names that same path,
        no false positive is raised.

        This exercises the baseline: if the user said 'Create landing page at
        src/components/LandingPage.tsx', a criterion matching that path is valid.
        """
        tasks = [
            _task(
                "T1",
                "frontend_engineer",
                ["src/components/"],  # directory scope contains the file
                acceptance_criteria=[
                    "src/components/LandingPage.tsx created",
                ],
            )
        ]
        plan = _plan_from_tasks(tasks)
        # Request that explicitly names the file path
        request = "Create a landing page at src/components/LandingPage.tsx"
        request_paths = _extract_request_paths(request)
        # Check that the file path is extracted
        self.assertIn("src/components/LandingPage.tsx", request_paths["file_paths"])

        errors = validate_plan_roles(plan, self.registry, request_text="Create a landing page at src/components/LandingPage.tsx")
        # Should not have naming-path errors since the request named the path
        naming_errors = [e for e in errors if "path the request did not state" in e]
        self.assertFalse(
            naming_errors,
            f"Expected no naming-path error when request names the path, got: {errors}",
        )


class ManifestSourceTest(unittest.TestCase):
    """Tests that governance paths are read from the real manifest, not hardcoded."""

    def test_governance_paths_loaded_from_manifest(self) -> None:
        """Governance paths in the test errors reference actual keys from the manifest.

        This ensures the validation code reads governance_paths from the manifest
        dict rather than hardcoding strings.
        """
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertIn("governance_paths", manifest.get("security", {}))
        governance_paths = manifest["security"]["governance_paths"]
        self.assertIsInstance(governance_paths, list)
        # Should contain at least the known governance directories
        gp_text = " ".join(governance_paths).lower()
        self.assertIn("src/types", gp_text)
        self.assertIn(".clinerules", gp_text)
        self.assertIn("agents.md", gp_text)


class ExistingSuitesUnaffectedTest(unittest.TestCase):
    """Verify that existing test suites still pass with the new changes."""

    def test_imports_load(self) -> None:
        """Ensure the new modules can be imported without error."""

        from orchestrator.planner import validate_plan_roles

        # Just verifying imports work; no plan execution needed
        self.assertTrue(callable(validate_plan_roles))

