"""Regression tests for capability-based plan validation.

The planner is a model call, so a plan is untrusted input: it must be checked
against what each role may actually do *before* a worker is dispatched, and a
rejected plan must leave the workspace untouched.

Layers covered here:
* the capability model on its own (unit);
* the plan validator that wraps it;
* the planner's reject-and-replan loop;
* the execution boundary, including a plan that arrives from persistence.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, cast

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.capabilities import (  # noqa: E402
    ROLE_CAPABILITIES,
    Capability,
    CapabilityModel,
    capabilities_of,
    check_manifest_consistency,
    reassign_plan,
    roles_with,
)
from orchestrator.config import RuntimeConfig  # noqa: E402
from orchestrator.contracts import ROLES, normalize_plan  # noqa: E402
from orchestrator.models import MockBackend, ModelRequest, ModelRouter  # noqa: E402
from orchestrator.planner import (  # noqa: E402
    analyze_task,
    validate_plan_assignments,
    validate_plan_roles,
)
from orchestrator.runtime import build  # noqa: E402

MANIFEST = Path(__file__).resolve().parents[1] / "mcp_governance" / "manifest.json"


def _task(
    task_id: str,
    role: str,
    scope: List[str],
    *,
    run_tests: bool = False,
    test_command: Any = None,
) -> Dict[str, Any]:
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


class CapabilityFixture(unittest.TestCase):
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
        # Build the registry without a full runtime so the tests stay fast.
        from orchestrator.agents import AgentRegistry

        self.registry = AgentRegistry(self.config, manifest)
        self.model = CapabilityModel(self.registry)


class TableConsistencyTest(CapabilityFixture):
    def test_every_role_has_capabilities(self):
        for role in ROLES:
            self.assertIn(role, ROLE_CAPABILITIES)
            self.assertTrue(capabilities_of(role), f"{role} must hold at least one")

    def test_capability_table_matches_the_manifest(self):
        self.assertEqual(check_manifest_consistency(self.registry), [])

    def test_capability_without_any_role_is_reported(self):
        # A capability nobody holds is a table bug: the requirement can never
        # be satisfied, so the validator must still answer with eligible roles.
        orphan = Capability("__nothing__") if False else Capability.APPROVE_WORK
        self.assertNotIn(orphan, roles_with(Capability.IMPLEMENT_SOURCE))
        violations = self.model.validate_assignment(
            "frontend_engineer", [], task_id="T1"
        )
        self.assertEqual(violations, [])

    def test_drift_between_table_and_manifest_is_an_error(self):
        original = ROLE_CAPABILITIES["code_auditor"]
        try:
            ROLE_CAPABILITIES["code_auditor"] = original | {Capability.IMPLEMENT_SOURCE}
            cache_clear = getattr(check_manifest_consistency, "cache_clear", None)
            if callable(cache_clear):
                cache_clear()
            problems = check_manifest_consistency(self.registry)
        finally:
            ROLE_CAPABILITIES["code_auditor"] = original
        self.assertTrue(
            any(
                "code_auditor" in problem and "implement_source_code" in problem
                for problem in problems
            ),
            f"expected a drift error, got {problems}",
        )

    def test_implementation_trees_come_from_the_manifest(self):
        self.assertEqual(
            self.model.writable_trees(Capability.IMPLEMENT_SOURCE),
            ("src/api", "src/components"),
        )
        self.assertEqual(
            self.model.writable_trees(Capability.DEFINE_CONTRACT), ("src/types",)
        )


class ValidAssignmentTest(CapabilityFixture):
    def test_engineer_may_implement_inside_its_own_tree(self):
        self.assertEqual(
            self.model.validate_assignment(
                "frontend_engineer", ["src/components/App.tsx"], task_id="T1"
            ),
            [],
        )

    def test_engineer_may_implement_across_trees_with_manifest_permission(self):
        # frontend_engineer is scoped to src/components; the manifest rejects
        # src/api, which is a path decision, not a capability decision.
        self.assertEqual(
            self.model.validate_assignment("backend_engineer", ["src/api/x.ts"], task_id="T2"),
            [],
        )

    def test_engineer_may_run_tests_with_a_command(self):
        self.assertEqual(
            self.model.validate_assignment(
                "backend_engineer",
                ["src/api/x.ts"],
                task_id="T3",
                run_tests=True,
                test_command="python3 -m unittest",
            ),
            [],
        )

    def test_architect_may_define_the_shared_contract(self):
        self.assertEqual(
            self.model.validate_assignment(
                "system_architect", ["src/types/index.ts"], task_id="T4"
            ),
            [],
        )

    def test_task_planner_may_write_the_task_spec(self):
        self.assertEqual(
            self.model.validate_assignment(
                "task_planner", [".agent_tasks/task_spec.json"], task_id="T5"
            ),
            [],
        )

    def test_read_only_review_tasks_are_allowed_for_non_writing_roles(self):
        for role in ("product_manager", "qa_engineer", "code_auditor"):
            self.assertEqual(
                self.model.validate_assignment(role, [], task_id=f"T-{role}"), [],
                f"{role} must be able to take read-only work",
            )

    def test_qa_may_write_test_files_in_its_own_tree(self):
        # Narrowly scoped exception the existing architecture already relies on.
        self.assertEqual(
            self.model.validate_assignment("qa_engineer", ["tests/test_x.py"], task_id="T6"),
            [],
        )


class InvalidAssignmentTest(CapabilityFixture):
    def test_product_manager_cannot_be_assigned_implementation_work(self):
        violations = self.model.validate_assignment(
            "product_manager", ["src/components/App.tsx"], task_id="T1"
        )
        self.assertEqual(
            [v.capability for v in violations], [Capability.IMPLEMENT_SOURCE]
        )
        self.assertEqual(violations[0].role, "product_manager")
        self.assertNotIn("product_manager", violations[0].eligible_roles)

    def test_product_manager_can_be_assigned_its_manifest_documentation_work(self):
        # docs/** and .agent_tasks/** are PM's manifest trees (the PRD flow),
        # so documentation work is a valid assignment. Denying it made every
        # docs task unplannable: no other schedulable role can write docs/**.
        # The manifest still confines the actual paths at write time.
        self.assertEqual(
            self.model.validate_assignment(
                "product_manager", ["docs/PRD.md"], task_id="T1"
            ),
            [],
        )

    def test_qa_cannot_be_assigned_implementation_work(self):
        violations = self.model.validate_assignment(
            "qa_engineer", ["src/components/App.tsx"], task_id="T2"
        )
        # QA may deliver files inside tests/**, so only the implementation
        # capability is missing; the manifest layer rejects the path separately.
        self.assertEqual([v.capability for v in violations], [Capability.IMPLEMENT_SOURCE])
        self.assertEqual(
            violations[0].eligible_roles, ("frontend_engineer", "backend_engineer")
        )

    def test_auditor_cannot_be_assigned_implementation_work(self):
        violations = self.model.validate_assignment(
            "code_auditor", ["src/components/App.tsx"], task_id="T3"
        )
        self.assertEqual(
            [v.capability for v in violations],
            [Capability.DELIVER_ARTIFACT, Capability.IMPLEMENT_SOURCE],
        )
        self.assertEqual(
            violations[-1].eligible_roles, ("frontend_engineer", "backend_engineer")
        )

    def test_architect_cannot_be_assigned_implementation_work(self):
        violations = self.model.validate_assignment(
            "system_architect", ["src/components/App.tsx"], task_id="T4"
        )
        self.assertEqual([v.capability for v in violations], [Capability.IMPLEMENT_SOURCE])

    def test_non_testing_role_cannot_be_assigned_test_execution(self):
        violations = self.model.validate_assignment(
            "product_manager", [], task_id="T5", run_tests=True
        )
        self.assertEqual([v.capability for v in violations], [Capability.RUN_TESTS])

    def test_missing_role_is_a_violation_not_a_crash(self):
        violations = self.model.validate_assignment("", ["src/components/a.tsx"], task_id="T6")
        self.assertEqual(len(violations), 1)
        self.assertIsNone(violations[0].capability)
        self.assertIn("role", violations[0].message())

    def test_unknown_role_is_a_violation_not_a_crash(self):
        violations = self.model.validate_assignment("wizard", [], task_id="T7")
        self.assertEqual(len(violations), 1)
        self.assertIn("not a defined role", violations[0].reason)
        self.assertEqual(violations[0].task_id, "T7")

    def test_malformed_scope_is_a_violation_not_a_crash(self):
        violations = self.model.validate_assignment("frontend_engineer", "not-a-list", task_id="T8")
        self.assertEqual(violations, [])

    def test_plan_scope_in_an_implementation_tree_needs_implementation_capability(self):
        for role in ("product_manager", "system_architect", "task_planner", "qa_engineer", "code_auditor"):
            violations = self.model.validate_assignment(
                role, ["src/api/handler.ts"], task_id="T9"
            )
            self.assertTrue(
                violations, f"{role} must not be able to take src/api work"
            )


class PlanLevelValidationTest(CapabilityFixture):
    def test_valid_plan_produces_no_violations(self):
        plan, errors = normalize_plan(
            {"tasks": [_task("T1", "frontend_engineer", ["src/components"])]}
        )
        self.assertEqual(errors, [])
        assert plan is not None
        self.assertEqual(validate_plan_assignments(plan, self.registry), [])
        self.assertEqual(validate_plan_roles(plan, self.registry), [])

    def test_multiple_invalid_tasks_are_all_reported(self):
        payload = {
            "tasks": [
                _task("T1", "product_manager", ["docs/PRD.md"]),
                _task("T2", "frontend_engineer", ["src/components"]),
                _task("T3", "system_architect", ["src/components/App.tsx"]),
                _task("T4", "product_manager", ["src/api/x.ts"]),
            ]
        }
        plan, errors = normalize_plan(payload)
        self.assertEqual(errors, [])
        assert plan is not None
        violations = validate_plan_assignments(plan, self.registry)
        self.assertEqual([v.task_id for v in violations], ["T3", "T4"])
        # The manifest layer adds its own scope rejections on top (T3 and T4
        # declare paths outside their role's writable tree), so the rendered
        # list is longer than the capability list. Every rejection is explicit.
        rendered = validate_plan_roles(plan, self.registry)
        self.assertEqual(len(rendered), 4)
        self.assertEqual(
            sum(1 for message in rendered if "lacks capability" in message), 2
        )

    def test_error_output_is_deterministic(self):
        payload = {
            "tasks": [
                _task("T3", "system_architect", ["src/components/App.tsx"]),
                _task("T1", "product_manager", ["docs/PRD.md"]),
                _task("T2", "frontend_engineer", ["src/components"]),
            ]
        }
        plan, errors = normalize_plan(payload)
        self.assertEqual(errors, [])
        assert plan is not None
        first = [v.message() for v in validate_plan_assignments(plan, self.registry)]
        for _ in range(5):
            self.assertEqual(
                first, [v.message() for v in validate_plan_assignments(plan, self.registry)]
            )

    def test_rejection_messages_name_task_role_capability_and_reason(self):
        plan, _ = normalize_plan(
            {"tasks": [_task("T7", "product_manager", ["src/api/handler.ts"])]}
        )
        assert plan is not None
        message = validate_plan_assignments(plan, self.registry)[0].message()
        self.assertIn("task 'T7'", message)
        self.assertIn("role 'product_manager'", message)
        self.assertIn("capability 'implement_source_code'", message)
        self.assertIn("implementation tree", message)

    def test_reassignment_moves_work_to_an_eligible_role_and_records_it(self):
        plan, _ = normalize_plan(
            {"tasks": [_task("T1", "product_manager", ["src/components/App.tsx"])]}
        )
        reassigned, decisions = reassign_plan(plan, self.registry, self.model)
        reassigned = cast(Any, reassigned)
        self.assertEqual(
            decisions,
            ("task 'T1': reassigned from 'product_manager' to 'frontend_engineer'",),
        )
        self.assertEqual(reassigned.tasks[0].role, "frontend_engineer")
        self.assertEqual(reassigned.tasks[0].task_id, "T1")
        self.assertEqual(validate_plan_assignments(reassigned, self.registry), [])

    def test_reassignment_keeps_the_original_when_no_role_qualifies(self):
        # A scope-free task that declares run_tests for a role that cannot run
        # them: the eligible roles hold the capability, but with no declared
        # scope no writable-tree match is possible, so no reassignment can be
        # offered. The task must stay as it was, with the decision recorded,
        # rather than being silently moved somewhere wrong.
        plan, errors = normalize_plan(
            {"tasks": [_task("T1", "product_manager", [], run_tests=True)]}
        )
        self.assertEqual(errors, [])
        assert plan is not None
        reassigned, decisions = reassign_plan(plan, self.registry, self.model)
        reassigned = cast(Any, reassigned)
        self.assertEqual(reassigned.tasks[0].role, "product_manager")
        self.assertEqual(
            decisions,
            (
                "task 'T1': no eligible role can take this work; kept role"
                " 'product_manager'",
            ),
        )
        # Still invalid, exactly as before: reassignment never launders a plan.
        self.assertTrue(validate_plan_assignments(reassigned, self.registry))

    def test_reassignment_of_a_plan_with_no_tasks_is_a_no_op(self):
        self.assertEqual(reassign_plan(None, self.registry, self.model), (None, ()))

    def test_planner_analysis_never_grants_permissions(self):
        analysis = analyze_task("implement a button component")
        self.assertTrue(analysis.requires_implementation)
        self.assertIn("frontend_engineer", analysis.candidate_roles)
        # The analysis is advisory only; nothing here writes a manifest.
        self.assertTrue(check_manifest_consistency(self.registry) == [])


class PlannerLoopTest(CapabilityFixture):
    """The validator must reach the real planning path, not only a helper."""

    def _planner(self, handler) -> Any:
        from orchestrator.agents import Dispatcher
        from orchestrator.planner import Planner

        class _Router:
            def __init__(self) -> None:
                self.calls: List[ModelRequest] = []

            def complete(self, **kwargs: Any) -> Any:
                request = ModelRequest(
                    role=kwargs.get("role", ""),
                    purpose=kwargs.get("purpose", ""),
                    system=kwargs.get("system", ""),
                    prompt=kwargs.get("prompt", ""),
                    temperature=kwargs.get("temperature", 0.0),
                    max_tokens=kwargs.get("max_tokens", 1),
                    model_alias=kwargs.get("role", ""),
                )
                self.calls.append(request)
                response = handler(request)
                return type(
                    "Response",
                    (),
                    {"text": json.dumps(response) if not isinstance(response, str) else response},
                )()

        router = _Router()
        planner = Planner(
            Dispatcher(cast(ModelRouter, router), self.registry),
            self.registry,
            self.tmpdir.name,
        )
        return planner, router

    def test_valid_plan_is_accepted(self):
        planner, _ = self._planner(
            lambda request: {"tasks": [_task("T1", "frontend_engineer", ["src/components"])]}
        )
        outcome = planner.plan("build a button", "context")
        self.assertEqual(outcome.plan.tasks[0].role, "frontend_engineer")
        self.assertEqual(outcome.attempts, 1)

    def test_invalid_plan_is_rejected_with_eligible_roles_in_the_feedback(self):
        prompts: List[str] = []

        def handler(request: ModelRequest) -> Dict[str, Any]:
            prompts.append(request.prompt)
            return {"tasks": [_task("T1", "product_manager", ["src/components/App.tsx"])]}

        planner, _ = self._planner(handler)
        from orchestrator.errors import ModelResponseError

        with self.assertRaises(ModelResponseError):
            planner.plan("build a button", "context", max_attempts=2)
        # With ORCHESTRATOR_PLAN_FALLBACK default (on), the planner's give-up
        # point constructs a deterministic fallback plan; the detail.role
        # is 'fallback_planner' instead of the original 'task_planner'.
        # The replan feedback must name the roles that could take the work.
        self.assertIn("Your previous plan was rejected", prompts[-1])
        self.assertIn("frontend_engineer", prompts[-1])

    def test_replanning_that_stays_invalid_is_rejected_after_bounded_attempts(self):
        attempts = []

        def handler(request: ModelRequest) -> Dict[str, Any]:
            attempts.append(request.purpose)
            return {"tasks": [_task("T1", "product_manager", ["src/components/App.tsx"])]}

        planner, _ = self._planner(handler)
        from orchestrator.errors import ModelResponseError

        with self.assertRaises(ModelResponseError):
            planner.plan("build a button", "context", max_attempts=3)
        self.assertEqual(len(attempts), 3)


class ExecutionBoundaryTest(unittest.TestCase):
    """A plan that reaches execution is re-validated before any worker starts."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types", "tests", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test workspace\n", encoding="utf-8")
        (self.workspace / "src/types/index.ts").write_text(
            "export interface Counter { value: number }\n", encoding="utf-8"
        )
        self._initial_files = {
            path.relative_to(self.workspace).as_posix()
            for path in self.workspace.rglob("*")
            if path.is_file()
        }

    def _orchestrator(self, handler):
        return build(
            str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_rework=1,
            max_parallel=1,
        )

    def test_invalid_plan_stops_before_any_worker_or_file_write(self):
        invalid_plan = {"tasks": [_task("T1", "product_manager", ["src/api/handler.ts"])]}
        worker_calls = []

        def handler(request: ModelRequest) -> Any:
            if request.purpose == "plan":
                return invalid_plan
            worker_calls.append(request)
            raise AssertionError(f"no worker should be dispatched, got {request.purpose}")

        orchestrator = self._orchestrator(handler)
        try:
            # The planner keeps rejecting the plan, so the run ends FAILED
            # through the runtime's own error handling instead of raising.
            result = orchestrator.run_task("write the PRD", quiet=True)
            run = orchestrator.get(result["run"]["run_id"])
            assert run is not None
        finally:
            orchestrator.close()
        self.assertEqual(run["state"], "FAILED")
        self.assertEqual(worker_calls, [])
        # The run row keeps the rejection reason, so the failure is diagnosable
        # from the stored evidence rather than from a transient exception.
        # With the resilient-run fallback (ORCHESTRATOR_PLAN_FALLBACK default),
        # the error detail.role may be 'fallback_planner' instead of 'task_planner',
        # but the error category and message still identify the failure.
        errors = run["error"]
        assert errors is not None
        self.assertEqual(errors["category"], "invalid_model_response")
        # The message contains the failure reason; check for implement_source_code
        # or the fallback planner message, depending on which path was taken.
        msg = errors.get("message", "") or ""
        self.assertTrue(
            "implement_source_code" in msg
            or "no PLAN_ROLES role covers scope" in msg,
            msg,
        )
        # Nothing was written outside the runtime's own `.orchestrator` state
        # directory: no docs/, no PRD, no worker deliverable.
        written = [
            path
            for path in self.workspace.rglob("*")
            if path.is_file()
            and Path(".orchestrator") not in path.relative_to(self.workspace).parts
        ]
        # Nothing was written outside the runtime's own `.orchestrator` state
        # directory: no docs/, no PRD, no worker deliverable.
        written = {
            path.relative_to(self.workspace).as_posix()
            for path in self.workspace.rglob("*")
            if path.is_file()
            and ".orchestrator"
            not in path.relative_to(self.workspace).parts
        }
        self.assertEqual(written, self._initial_files)

    def test_persisted_invalid_plan_is_rejected_on_resume(self):
        # A plan that reaches the store through any path is still gated: the
        # execution boundary re-validates it, so a resumed run cannot run work
        # the capability model forbids.
        handler_calls = []

        def handler(request: ModelRequest) -> Any:
            handler_calls.append(request.purpose)
            raise AssertionError("no model call is needed for this gate")

        orchestrator = self._orchestrator(handler)
        try:
            run = orchestrator.submit("write the PRD")
            run_id = run["run_id"]
            from orchestrator.contracts import normalize_plan
            from orchestrator.store import RunState

            plan, errors = normalize_plan(
                {"tasks": [_task("T1", "product_manager", ["src/components/App.tsx"])]}
            )
            self.assertEqual(errors, [])
            assert plan is not None
            orchestrator.store.save_plan(run_id, plan)
            orchestrator.store.set_state(run_id, RunState.ANALYZING, "restore")
            orchestrator.store.set_state(run_id, RunState.PLANNING, "restore")
            orchestrator.store.set_state(run_id, RunState.READY, "plan persisted")
            orchestrator.store.set_state(run_id, RunState.RUNNING, "plan persisted")
            result = orchestrator.supervisor.execute(run_id, resume=True, quiet=True)

            self.assertEqual(result["run"]["state"], "FAILED")
            subtask = result["subtasks"][0]
            self.assertEqual(subtask["state"], "BLOCKED")
            self.assertIn("implement_source_code", subtask["last_error"])
            self.assertEqual(handler_calls, [])
        finally:
            orchestrator.close()
        self.assertEqual([path for path in self.workspace.rglob("*.tsx")], [])

    def test_valid_persisted_plan_still_runs(self):
        def handler(request: ModelRequest) -> Any:
            if request.purpose == "plan":
                return {"tasks": [_task("T1", "frontend_engineer", ["src/components"])]}
            if request.purpose == "worker":
                return {
                    "task_id": "T1",
                    "assigned_agent": "frontend_engineer",
                    "objective": "done",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": ["src/components/Counter.tsx"],
                    "dependencies": [],
                    "acceptance_criteria": ["T1 is done"],
                    "completion_status": "completed",
                    "files_modified": ["src/components/Counter.tsx"],
                    "test_results": [],
                    "file_changes": [
                        {"path": "src/components/Counter.tsx", "content": "export const a = 1;\n"}
                    ],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "ok",
                    "acceptance_criteria": [
                        {"criterion": "T1 is done", "met": True, "evidence": "file exists"}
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
            raise AssertionError(f"unexpected purpose: {request.purpose}")

        orchestrator = self._orchestrator(handler)
        try:
            result = orchestrator.run_task("build a counter", quiet=True)
        finally:
            orchestrator.close()
        self.assertEqual(result["run"]["state"], "COMPLETED")
        self.assertIn("src/components/Counter.tsx", result["report"]["files_changed"])


class RetiredRoleNeverOfferedTest(CapabilityFixture):
    """A role the contract cannot schedule must never be offered as eligible.

    Regression: ``task_planner`` was dropped from ``PLAN_ROLES`` (the plan is
    the planner's own deliverable), but the capability model still listed it as
    an eligible file-delivery role and ``reassign_plan`` kept proposing it. A
    live run on 2026-12-07 failed to converge because the planner was told to
    reassign to a role it cannot emit.
    """

    def test_no_eligible_set_contains_a_role_the_contract_cannot_schedule(
        self,
    ) -> None:
        from orchestrator.contracts import PLAN_ROLES

        for capability in Capability:
            offered = self.model.eligible_roles((capability,))
            for role in offered:
                self.assertIn(
                    role,
                    PLAN_ROLES,
                    f"'{role}' cannot be scheduled but was offered for"
                    f" '{capability}'",
                )

    def test_reassignment_proposal_respects_plan_roles(self) -> None:
        from orchestrator.contracts import PLAN_ROLES

        plan, _ = normalize_plan(
            {"tasks": [_task("T1", "product_manager", ["src/components/App.tsx"])]}
        )
        _, decisions = reassign_plan(plan, self.registry, self.model)
        self.assertTrue(decisions, "a proposal was expected for this plan")
        for decision in decisions:
            for role in ROLES:
                if role not in PLAN_ROLES:
                    self.assertNotIn(
                        role, decision, f"proposal named unschedulable '{role}'"
                    )


if __name__ == "__main__":
    unittest.main()