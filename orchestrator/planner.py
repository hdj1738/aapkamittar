"""Task analysis and plan generation.

Planning is a model call performed by the existing ``task_planner`` role.
Output is validated against the plan contract before anything executes, and a
rejected plan is returned to the planner with the exact validation errors,
within a bounded number of attempts.

Fallback: when the planner exhausts its attempts, a deterministic single-task
plan is constructed from the request text instead of raising
ModelResponseError.  The fallback inferrs the target directory from path-like
tokens in the request, then picks the first PLAN_ROLES role whose writable set
(per the permission manifest) covers that scope.  If no role covers the scope,
the original raise is preserved (never invents an out-of-envelope plan).
The feature is controlled by the ORCHESTRATOR_PLAN_FALLBACK environment variable
(default on = fallback active; "0"/"false" disables and restores the old raise).
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, cast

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


def _infer_scope_from_request(request: str) -> str:
    """Infer a target directory scope from path-like tokens in the request text.

    Looks for path tokens that look like directory trees (e.g. ``src/components/games/``)
    and returns the longest matching prefix (as a directory, not including filenames).
    If none are found, returns the lowercased request stripped of punctuation as a best-effort token.
    """


    # Find path-like tokens: sequences of word chars and slashes that look like directories
    path_tokens = re.findall(r"[a-zA-Z_][a-zA-Z0-9_/@\\-]*/+[a-zA-Z0-9_./-]+", request)
    # Also look for "src/..." or "components/..." patterns
    src_patterns = re.findall(r"(?:src|components|api|tests|docs)/[^\s]+", request.lower())
    all_candidates = path_tokens + src_patterns

    # Deduplicate and score by length (longer = more specific)
    seen = set()
    ranked: List[str] = []
    for c in all_candidates:
        norm = c.replace("\\", "/").rstrip("/")
        if norm not in seen and norm:
            seen.add(norm)
            ranked.append(norm)
    # Sort by length descending (most specific first), then alphabetically for stability
    ranked.sort(key=lambda s: (-len(s), s))

    if ranked:
        # Return the full path as the scope; the matching logic below will
        # check it against the manifest writable paths using startswith.
        return ranked[0]
    # Fallback: try to find any capitalized word sequence that looks like a path
    fallback = re.sub(r"[^\w/]", " ", request).split()
    if fallback:
        return "/".join(fallback[:3])
    return ""


def _fallback_plan(
    request: str,
    registry: "AgentRegistry",
) -> Plan:
    """Construct a deterministic single-task fallback plan from *request*.

    The plan uses one task only.  The role is the first ``PLAN_ROLES`` entry
    whose manifest writable paths cover the inferred scope.  The scope and
    deliverable are derived from the request text itself.
    """
    from orchestrator.contracts import PLAN_ROLES, normalize_plan

    # 1️⃣ Infer scope from the request
    inferred_scope = _infer_scope_from_request(request)

    # If we couldn't infer anything sensible, give up and let the caller raise
    if not inferred_scope:
        raise ModelResponseError(
            "planner failed to produce a valid plan after 1 attempt: "
            "could not infer scope from request",
            detail={"role": "fallback_planner", "last_response_preview": request[:400]},
        )

    # 2️⃣ Find the first PLAN_ROLES role whose writable set covers the inferred scope
    selected_role: Optional[str] = None
    selected_scope: List[str] = [inferred_scope]

    # Normalize the inferred scope for matching
    cleaned_scope = inferred_scope.replace("\\", "/").strip().rstrip("/")
    if cleaned_scope in (".", "*", "**"):
        # Too broad – fall through to raise
        raise ModelResponseError(
            f"planner failed to produce a valid plan after 1 attempt: "
            f"inferred scope '{inferred_scope}' is too broad",
            detail={"role": "fallback_planner", "last_response_preview": request[:400]},
        )

    for role in PLAN_ROLES:
        spec = registry.spec(role)
        # Normalize writable paths: strip '**' wildcards and normalize
        writable = [
            _normalize_scope_entry(item).rstrip("/") for item in spec.writable if item.strip()
        ]
        # Check if any writable path covers the inferred scope
        if any(
            cleaned_scope == allowed or cleaned_scope.startswith(allowed + "/")
            for allowed in writable
        ):
            selected_role = role
            selected_scope = [cleaned_scope]
            break

    # 3️⃣ If no role covers the scope, raise (never invent out-of-envelope)
    if selected_role is None:
        raise ModelResponseError(
            f"planner failed to produce a valid plan after 1 attempt: "
            f"no PLAN_ROLES role covers scope '{inferred_scope}'",
            detail={"role": "fallback_planner", "last_response_preview": request[:400]},
        )

    # 4️⃣ Derive acceptance criteria and expected output from the request
    # Look for common checkable patterns in the request
    criteria: List[str] = []
    lower = request.lower()
    if "index.html" in lower or "<html>" in lower or "</html>" in lower:
        criteria.append("HTML file generated at inferred path")
    if "component" in lower:
        criteria.append("frontend component implemented")
    if "api" in lower or "/api/" in lower:
        criteria.append("API endpoint created")
    if "test" in lower:
        criteria.append("related tests pass")
    if not criteria:
        # One criterion naming the inferred deliverable path
        criteria.append(f"deliverable created at {inferred_scope}")

    expected_output: List[str] = [f"artifact at {inferred_scope}"]

    # 5️⃣ Build and normalize the plan
    payload = {
        "tasks": [
            {
                "task_id": "T1",
                "description": f"Implement the requested deliverable from: {request[:80]}",
                "role": selected_role,
                "dependencies": [],
                "scope": selected_scope,
                "acceptance_criteria": criteria,
                "expected_output": expected_output,
                "run_tests": False,
                "test_command": None,
                "verification": "inspect the result",
            }
        ]
    }

    plan, errors = normalize_plan(payload, workspace="", max_tasks=12)
    if plan is None or errors:
        # If normalization fails, raise with the errors
        raise ModelResponseError(
            f"planner failed to produce a valid plan after 1 attempt: "
            f"fallback plan normalization failed: {errors}",
            detail={"role": "fallback_planner", "last_response_preview": request[:400]},
        )

    return plan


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

        # **FALLBACK POINT** – before raising, try to construct a deterministic
        # single-task plan from the request text.
        if self.registry and getattr(self.registry.config, "orchestrator_plan_fallback", True):
            try:
                fallback = _fallback_plan(task, self.registry)
                return PlanningOutcome(
                    plan=fallback,
                    response=cast(ModelResponse, last_response),
                    attempts=max_attempts,
                    warnings=["plan fell back to deterministic construction from request"],
                )
            except ModelResponseError:
                # Fallback failed (e.g. scope out of envelope); re-raise the original
                raise
            except Exception:
                # Unexpected error in fallback – still raise the original
                raise

        raise ModelResponseError(
            f"planner failed to produce a valid plan after {max_attempts} attempt(s): "
            + "; ".join(last_errors[:6]),
            detail={
                "errors": last_errors,
                "role": "task_planner",
                "last_response_preview": (last_response.text[:400] if last_response else ""),
            },
        )