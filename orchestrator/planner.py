"""Task analysis and plan generation.

Planning is a model call performed by the existing ``task_planner`` role.
Output is validated against the plan contract before anything executes, and a
rejected plan is returned to the planner with the exact validation errors,
within a bounded number of attempts.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

from .agents import AgentRegistry, Dispatcher
from .capabilities import (
    PlanViolation,
    reassign_plan,
)
from .contracts import (
    Plan,
    normalize_plan,
)
from .errors import ConfigurationError, ModelResponseError
from .models import ModelResponse, extract_json

_MAX_PLAN_TASKS = 12


@dataclass
class TaskAnalysis:
    complexity: str
    candidate_roles: List[str]
    requires_implementation: bool
    notes: List[str] = field(default_factory=list)


def _contains_any(text: str, words: Sequence[str]) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in words)


def analyze_task(task: str) -> TaskAnalysis:
    """Deterministic first-pass analysis of the request.

    This determines the review depth and a conservative set of roles. It never
    decides permissions; the manifest does that.
    """

    text = task.lower()
    notes: List[str] = []
    requires_implementation = _contains_any(
        text,
        (
            "implement",
            "build",
            "create",
            "add",
            "fix",
            "refactor",
            "component",
            "endpoint",
            "api",
            "feature",
            "page",
            "function",
            "bug",
        ),
    )
    architecture = _contains_any(
        text, ("architecture", "contract", "schema", "interface", "design", "migration")
    )
    planning = _contains_any(text, ("plan", "break down", "dependencies", "multi-step"))

    candidate_roles: List[str] = []
    if architecture:
        candidate_roles.append("system_architect")
    if requires_implementation:
        if _contains_any(text, ("frontend", "ui", "component", "page", "react", "css", "style")):
            candidate_roles.append("frontend_engineer")
        if _contains_any(text, ("backend", "api", "server", "endpoint", "database", "service")):
            candidate_roles.append("backend_engineer")
        if not candidate_roles:
            candidate_roles.append("frontend_engineer")
    if not candidate_roles:
        candidate_roles.append("task_planner")

    complexity = "complex" if architecture or planning or len(task) > 1200 else "moderate"
    notes.append(f"implementation requested: {requires_implementation}")
    notes.append(f"architecture work requested: {architecture}")
    notes.append(f"candidate roles: {', '.join(candidate_roles)}")

    return TaskAnalysis(
        complexity=complexity,
        candidate_roles=candidate_roles,
        requires_implementation=requires_implementation,
        notes=notes,
    )


def _normalize_scope_entry(entry: str) -> str:
    value = entry.replace("\\", "/").strip()
    value = value.rstrip("/")
    if value.endswith("/**"):
        value = value[:-3].rstrip("/")
    return posixpath.normpath(value) if value else ""


def scope_within_writable(scope: Sequence[str], writable: Sequence[str]) -> List[str]:
    """Return scope entries that are not covered by any writable path."""

    normalized_writable = [_normalize_scope_entry(item) for item in writable if item.strip()]
    problems: List[str] = []
    for entry in scope:
        cleaned = _normalize_scope_entry(entry)
        if not cleaned:
            problems.append(f"empty scope entry '{entry}'")
            continue
        if cleaned in (".", "*", "**"):
            problems.append(f"scope '{entry}' is too broad")
            continue
        if not any(
            cleaned == allowed or cleaned.startswith(allowed + "/")
            for allowed in normalized_writable
        ):
            problems.append(
                f"scope '{entry}' is outside the role's writable paths"
                f" ({', '.join(normalized_writable) or 'none'})"
            )
    return problems


def validate_plan_roles(
    plan: Plan, registry: AgentRegistry, test_commands: Sequence[str] = ()
) -> List[str]:
    """Every reason this plan must be rejected, as actionable strings.

    Two independent layers run for each task: the capability model decides
    whether the role may be assigned this kind of work at all, and the manifest
    decides whether the declared scope is inside the paths the role may write.
    """

    errors: List[str] = []
    for violation in validate_plan_assignments(plan, registry):
        errors.append(violation.message())
    for task in plan.tasks:
        try:
            registry.validate_plan_role(task.role)
        except ConfigurationError as exc:
            errors.append(f"task '{task.task_id}': {exc.message}")
            continue
        spec = registry.spec(task.role)
        # Every role that may write files has its scope checked against the
        # manifest, not just the implementation roles: a product manager scoped
        # to docs/ must not be able to plan a write outside it.
        if registry.may_deliver_files(task.role):
            if not task.scope:
                errors.append(
                    f"task '{task.task_id}': role '{task.role}' must declare a non-empty scope"
                )
                continue
            writable = spec.writable
            for problem in scope_within_writable(task.scope, writable):
                errors.append(f"task '{task.task_id}': {problem}")
            if not spec.may_create:
                errors.append(
                    f"task '{task.task_id}': role '{task.role}' cannot create files under"
                    " the current permission manifest"
                )
        if task.run_tests and not spec.may_test:
            errors.append(
                f"task '{task.task_id}': role '{task.role}' may not run tests under the"
                " current permission manifest"
            )
        if task.run_tests and task.test_command:
            from .tools import validate_test_command

            problem = validate_test_command(task.test_command, test_commands)
            if problem:
                errors.append(f"task '{task.task_id}': {problem}")
    return errors


def validate_plan_assignments(
    plan: Plan, registry: AgentRegistry
) -> List[PlanViolation]:
    """Structured capability violations for a whole plan, in task order."""

    model = registry.capability_model()
    violations: List[PlanViolation] = []
    for task in plan.tasks:
        violations.extend(model.validate_task(task))
    return violations


def rejections_for_planner(violations: Sequence[PlanViolation]) -> List[str]:
    """Render capability violations as the feedback the planner gets."""

    return [violation.message() for violation in violations]


@dataclass
class PlanningOutcome:
    plan: Plan
    response: ModelResponse
    attempts: int
    warnings: List[str] = field(default_factory=list)


class Planner:
    def __init__(
        self,
        dispatcher: Dispatcher,
        registry: AgentRegistry,
        workspace: str,
        test_commands: Sequence[str] = (),
    ) -> None:
        self.dispatcher = dispatcher
        self.registry = registry
        self.workspace = workspace
        self.test_commands = tuple(test_commands)

    def plan(
        self,
        task: str,
        context_render: str,
        *,
        max_attempts: int = 2,
        max_tasks: int = _MAX_PLAN_TASKS,
        lessons: str = "",
    ) -> PlanningOutcome:
        feedback: Optional[List[str]] = None
        last_errors: List[str] = []
        last_response: Optional[ModelResponse] = None
        registry_summary = self.registry.summary()

        for attempt in range(1, max_attempts + 1):
            response = self.dispatcher.planner(
                task,
                context_render,
                registry_summary,
                feedback=feedback,
                max_tasks=max_tasks,
                lessons=lessons,
            )
            last_response = response
            payload, parse_error = extract_json(response.text)
            if payload is None:
                last_errors = [parse_error or "planner output was not valid JSON"]
                feedback = last_errors
                continue

            plan, errors = normalize_plan(payload, workspace=self.workspace, max_tasks=max_tasks)
            if plan is not None:
                errors = validate_plan_roles(plan, self.registry, self.test_commands)
                if errors:
                    # Offer a concrete, recorded reassignment proposal alongside
                    # the rejection: the planner re-plans with it as feedback, so
                    # an eligible role is named instead of a bare "no".
                    decisions = reassign_plan(
                        plan, self.registry, self.registry.capability_model()
                    )[1]
                    errors.extend(f"reassignment proposal: {item}" for item in decisions)
                else:
                    return PlanningOutcome(
                        plan=plan,
                        response=response,
                        attempts=attempt,
                        warnings=[],
                    )
            last_errors = errors or ["plan validation failed"]
            feedback = last_errors

        raise ModelResponseError(
            f"planner failed to produce a valid plan after {max_attempts} attempt(s): "
            + "; ".join(last_errors[:6]),
            detail={
                "errors": last_errors,
                "role": "task_planner",
                "last_response_preview": (last_response.text[:400] if last_response else ""),
            },
        )
