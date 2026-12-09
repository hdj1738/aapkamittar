"""Tests for the planner fallback plan constructor.

When the planner exhausts its attempts, a deterministic single-task plan
is constructed from the request text instead of raising ModelResponseError.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, List, cast

from orchestrator.agents import AgentRegistry, Dispatcher
from orchestrator.config import RuntimeConfig
from orchestrator.contracts import PLAN_ROLES
from orchestrator.errors import ModelResponseError
from orchestrator.models import ModelRequest, ModelRouter
from orchestrator.planner import (
    Planner,
    _fallback_plan,
    _infer_scope_from_request,
    _normalize_scope_entry,
    validate_plan_roles,
)

MANIFEST = Path(__file__).resolve().parents[1] / "mcp_governance" / "manifest.json"


def _task(
    task_id: str,
    role: str,
    scope: list,
    *,
    run_tests: bool = False,
    test_command: object = None,
) -> dict:
    return {
        "task_id": task_id,
        "description": f"work for {task_id}",
        "role": role,
        "dependencies": [],
        "scope": scope,
        "acceptance_criteria": [f"{task_id} is done"],
        "expected_output": ["a deliverable"],
        "run_tests": run_tests,
        "test_command": test_command,
        "verification": "inspect the result",
    }


class _MockResponse:
    """Minimal mock model response with .text attribute."""

    def __init__(self, text: str) -> None:
        self.text = text


class FallbackInferenceTest(unittest.TestCase):
    """Scope inference from request text."""

    def test_infer_scope_from_request_with_path_tokens(self):
        request = "Create src/components/games/simon/index.html"
        scope = _infer_scope_from_request(request)
        self.assertIn("src/components/games/simon", scope)

    def test_infer_scope_from_request_with_src_pattern(self):
        request = "Implement a component under src/components"
        scope = _infer_scope_from_request(request)
        self.assertIn("src/components", scope)

    def test_infer_scope_fallback_when_no_paths(self):
        request = "Do something vague"
        scope = _infer_scope_from_request(request)
        self.assertIsInstance(scope, str)
        self.assertTrue(len(scope) > 0)


class FallbackPlanConstructionTest(unittest.TestCase):
    """Fallback plan construction against the real manifest."""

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

    def test_fallback_plan_constructs_for_src_components_path(self):
        """Request naming src/components/games/simon/index.html → fallback plan
        with role frontend_engineer (writable covers src/components)."""
        request = "Create src/components/games/simon/index.html"
        plan = _fallback_plan(request, self.registry)
        self.assertIsNotNone(plan)
        self.assertEqual(plan.tasks[0].role, "frontend_engineer")
        # The inferred scope should be covered by frontend_engineer's writable
        self.assertIn("src/components", plan.tasks[0].scope[0])
        # validate_plan_roles should pass
        errors = validate_plan_roles(plan, self.registry)
        self.assertEqual(errors, [], f"Expected no validation errors, got: {errors}")

    def test_fallback_plan_uses_real_manifest_no_hardcoded_roles(self):
        """The fallback must use the registry's real manifest, not hardcoded roles."""
        request = "Create src/components/games/simon/index.html"
        plan = _fallback_plan(request, self.registry)
        # The role must come from PLAN_ROLES, not hardcoded
        self.assertIn(plan.tasks[0].role, PLAN_ROLES)
        # The scope must be checkable against the manifest writable paths
        spec = self.registry.spec(plan.tasks[0].role)
        # Normalize writable paths (strip '**' wildcards) as the fallback does
        writable = [_normalize_scope_entry(item) for item in spec.writable if item.strip()]
        # The inferred scope must be within the role's writable paths
        cleaned = plan.tasks[0].scope[0].replace("\\", "/").strip().rstrip("/")
        self.assertTrue(
            any(
                cleaned == allowed or cleaned.startswith(allowed + "/")
                for allowed in writable
            ),
            f"Scope {cleaned} must be within {spec.role}'s writable paths {writable}",
        )

    def test_fallback_plan_for_out_of_envelope_path_raises(self):
        """Request for /etc/hosts → fallback NOT constructed; ModelResponseError raised."""
        request = "/etc/hosts"
        with self.assertRaises(ModelResponseError):
            _fallback_plan(request, self.registry)

    def test_fallback_plan_for_too_broad_scope_raises(self):
        """Request with overly broad scope → ModelResponseError."""
        request = "Create everything under /"
        with self.assertRaises(ModelResponseError):
            _fallback_plan(request, self.registry)

    def test_fallback_plan_derives_criteria_from_request(self):
        """Fallback plan acceptance criteria should reflect the request content."""
        # Request mentioning component and index.html
        request = "Create a React component at src/components/games/simon/index.html"
        plan = _fallback_plan(request, self.registry)
        criteria = plan.tasks[0].acceptance_criteria
        # Should have criteria about component and/or HTML
        has_component = any("component" in c.lower() for c in criteria)
        has_html = any("html" in c.lower() for c in criteria)
        self.assertTrue(
            has_component or has_html,
            f"Expected criteria about component or HTML, got: {criteria}",
        )


class FallbackE2EPlannerTest(unittest.TestCase):
    """End-to-end planner loop that always returns invalid plans,
    verifying the fallback path delivers a valid plan."""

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

    def _make_planner(self, handler) -> Any:
        """Create a Planner that uses the given handler for model calls."""

        class _Router:
            def __init__(self) -> None:
                self.calls: List[ModelRequest] = []

            def complete(self, **kwargs: Any) -> _MockResponse:
                request = ModelRequest(
                    role=kwargs.get("role", ""),
                    purpose=kwargs.get("purpose", ""),
                    system=kwargs.get("system", ""),
                    prompt=kwargs.get("prompt", ""),
                    temperature=kwargs.get("temperature", 0.1),
                    max_tokens=kwargs.get("max_tokens", 1),
                    model_alias=kwargs.get("role", ""),
                )
                self.calls.append(request)
                return _MockResponse(
                    json.dumps(handler(request))
                    if not isinstance(handler(request), _MockResponse)
                    else handler(request).text
                )

        router = _Router()
        planner = Planner(
            dispatcher=Dispatcher(cast(ModelRouter, router), self.registry),
            registry=self.registry,
            workspace=self.tmpdir.name,
            test_commands=("python3 -m unittest",),
        )
        return planner, router

    def test_planner_always_invalid_fallback_delivers_plan(self):
        """Planner returns invalid plans twice, fallback constructs a valid one.

        Request: "Create src/components/games/simon/index.html"
        Expected: fallback plan with frontend_engineer role, scope covers src/components,
        validate_plan_roles passes.
        """
        def handler(_: ModelRequest) -> dict:  # noqa: U101
            return {"tasks": [_task("T1", "product_manager", ["src/components/App.tsx"])]}

        planner, router = self._make_planner(handler)
        # max_attempts=3 ensures the planner exhausts attempts and hits the fallback
        outcome = planner.plan(
            "Create src/components/games/simon/index.html",
            "context",
            max_attempts=3,
        )
        self.assertIsNotNone(outcome.plan)
        self.assertEqual(outcome.plan.tasks[0].role, "frontend_engineer")
        # The scope should be the inferred one
        self.assertIn("src/components", outcome.plan.tasks[0].scope[0])
        # validate_plan_roles must pass
        errors = validate_plan_roles(outcome.plan, self.registry)
        self.assertEqual(errors, [], f"Expected no validation errors, got: {errors}")
        # Should have a warning about fallback
        self.assertTrue(
            any("fell back" in w for w in outcome.warnings),
            f"Expected fallback warning in {outcome.warnings}",
        )

    def test_fallback_disabled_raises_original_behavior(self):
        """ORCHESTRATOR_PLAN_FALLBACK=0 → old behavior: ModelResponseError raised."""

        original = self.config.orchestrator_plan_fallback
        self.config.orchestrator_plan_fallback = False
        try:
            def handler(_: ModelRequest) -> dict:  # noqa: U101
                return {"tasks": [_task("T1", "product_manager", ["src/components/App.tsx"])]}

            planner, router = self._make_planner(handler)
            with self.assertRaises(ModelResponseError) as ctx:
                planner.plan(
                    "Create src/components/games/simon/index.html",
                    "context",
                    max_attempts=3,
                )
            # Should have raised ModelResponseError, not fallback plan
            self.assertIn("planner failed to produce a valid plan", str(ctx.exception))
        finally:
            self.config.orchestrator_plan_fallback = original


if __name__ == "__main__":
    unittest.main()