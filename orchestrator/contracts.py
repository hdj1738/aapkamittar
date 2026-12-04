"""Authoritative contracts for the orchestrator runtime.

* The 12-field handoff contract is taken verbatim from ``AGENTS.md`` and
  ``.clinerules/03-multi-agent-architecture.md``.
* Planner output is validated before any execution starts.
* Dependency graphs are validated for unknown references and cycles.
* File scopes are validated against the workspace and used for conflict
  detection between tasks that could run in parallel.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Roles (existing architecture — not redefined)
# ---------------------------------------------------------------------------

ORCHESTRATOR = "orchestrator"
PRODUCT_MANAGER = "product_manager"
SYSTEM_ARCHITECT = "system_architect"
TASK_PLANNER = "task_planner"
FRONTEND_ENGINEER = "frontend_engineer"
BACKEND_ENGINEER = "backend_engineer"
QA_ENGINEER = "qa_engineer"
CODE_AUDITOR = "code_auditor"

ROLES: Tuple[str, ...] = (
    ORCHESTRATOR,
    PRODUCT_MANAGER,
    SYSTEM_ARCHITECT,
    TASK_PLANNER,
    FRONTEND_ENGINEER,
    BACKEND_ENGINEER,
    QA_ENGINEER,
    CODE_AUDITOR,
)

#: Roles a plan may assign work to. QA and the auditor are runtime stages, and
#: the orchestrator is the runtime itself, so none of those are plan targets.
#: The task planner is excluded for the same reason: the plan is already the
#: planner's deliverable, so a planning task would only repeat it.
PLAN_ROLES: Tuple[str, ...] = (
    PRODUCT_MANAGER,
    SYSTEM_ARCHITECT,
    FRONTEND_ENGINEER,
    BACKEND_ENGINEER,
)

#: Roles that are expected to produce file changes.
IMPLEMENTATION_ROLES: Tuple[str, ...] = (FRONTEND_ENGINEER, BACKEND_ENGINEER)

# ---------------------------------------------------------------------------
# 12-field handoff contract
# ---------------------------------------------------------------------------

HANDOFF_FIELDS: Tuple[str, ...] = (
    "task_id",
    "assigned_agent",
    "objective",
    "input_artifacts",
    "allowed_directories",
    "forbidden_directories",
    "expected_output",
    "dependencies",
    "acceptance_criteria",
    "completion_status",
    "files_modified",
    "test_results",
)

HANDOFF_STATUSES: Tuple[str, ...] = ("pending", "in_progress", "completed", "blocked")

#: JSON type shown to the worker for each handoff field. Rendered verbatim into
#: the prompt's schema block: when the prompt printed only `"field": ...`, every
#: model emitted a bare string for the list fields, which failed validation and
#: burned a rework attempt on nearly every task.
HANDOFF_FIELD_TYPES: Dict[str, str] = {
    "task_id": "string",
    "assigned_agent": "string",
    "objective": "string",
    "input_artifacts": "list of strings",
    "allowed_directories": "list of strings",
    "forbidden_directories": "list of strings",
    "expected_output": "list of strings",
    "dependencies": "list of strings",
    "acceptance_criteria": "list of strings",
    "completion_status": "string: one of " + ", ".join(HANDOFF_STATUSES),
    "files_modified": "list of strings",
    "test_results": "list of strings",
}

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
#: Assigned-to-Human assignment ids, as produced by the human workspace.
_ASSIGNMENT_ID_RE = re.compile(r"^HAT-[0-9a-f]{6,32}$")


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _require_non_empty_str(payload: Dict[str, Any], key: str, errors: List[str]) -> None:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        errors.append(f"field '{key}' must be a non-empty string")


def _require_str_list(payload: Dict[str, Any], key: str, errors: List[str], *, non_empty: bool = False) -> None:
    value = payload.get(key)
    if not isinstance(value, list):
        errors.append(f"field '{key}' must be a list of strings")
        return
    if non_empty and not value:
        errors.append(f"field '{key}' must not be empty")
    if not all(isinstance(item, str) and item.strip() for item in value):
        errors.append(f"field '{key}' must contain only non-empty strings")


def normalize_handoff(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return a canonical copy of a handoff with list fields normalized.

    ``test_results`` accepts strings or objects (e.g. ``{"command": ...,
    "passed": ...}``); objects are flattened into readable strings so the
    stored contract remains list-of-strings.
    """

    normalized = dict(payload)
    for key in (
        "input_artifacts",
        "allowed_directories",
        "forbidden_directories",
        "expected_output",
        "dependencies",
        "acceptance_criteria",
        "files_modified",
    ):
        value = normalized.get(key)
        if isinstance(value, list):
            normalized[key] = [str(item) for item in value]
    results = normalized.get("test_results")
    if isinstance(results, str):
        normalized["test_results"] = [results]
    elif isinstance(results, list):
        flattened: List[str] = []
        for item in results:
            if isinstance(item, str):
                flattened.append(item)
            elif isinstance(item, dict):
                command = item.get("command") or item.get("name") or "test"
                passed = item.get("passed")
                code = item.get("exit_code")
                if isinstance(passed, bool):
                    status = "passed" if passed else "failed"
                elif isinstance(code, int):
                    status = f"exit_code={code}"
                else:
                    status = "unknown"
                flattened.append(f"{command}: {status}")
            else:
                flattened.append(str(item))
        normalized["test_results"] = flattened
    return normalized


def validate_handoff(
    payload: Any,
    *,
    expected_task_id: Optional[str] = None,
    expected_role: Optional[str] = None,
    require_file_changes: bool = False,
) -> List[str]:
    """Validate a worker handoff against the 12-field contract.

    Returns a list of human-readable errors; an empty list means valid.
    """

    errors: List[str] = []
    if not isinstance(payload, dict):
        return ["handoff must be a JSON object"]

    for field_name in HANDOFF_FIELDS:
        if field_name not in payload:
            errors.append(f"missing required field '{field_name}'")
    if errors:
        return errors

    _require_non_empty_str(payload, "task_id", errors)
    _require_non_empty_str(payload, "objective", errors)

    task_id = payload.get("task_id")
    if isinstance(task_id, str) and task_id and not _TASK_ID_RE.match(task_id):
        errors.append("field 'task_id' has an invalid format")

    agent = payload.get("assigned_agent")
    if not isinstance(agent, str) or agent not in ROLES:
        errors.append(f"field 'assigned_agent' must be one of {', '.join(ROLES)}")
    elif expected_role is not None and agent != expected_role:
        errors.append(
            f"field 'assigned_agent' is '{agent}' but the assigned role is '{expected_role}'"
            " (role escalation is not permitted)"
        )

    if expected_task_id is not None and task_id != expected_task_id:
        errors.append(
            f"field 'task_id' is '{task_id}' but this handoff was requested for '{expected_task_id}'"
        )

    _require_str_list(payload, "input_artifacts", errors)
    _require_str_list(payload, "allowed_directories", errors)
    _require_str_list(payload, "forbidden_directories", errors)
    _require_str_list(payload, "expected_output", errors, non_empty=True)
    _require_str_list(payload, "dependencies", errors)
    _require_str_list(payload, "acceptance_criteria", errors, non_empty=True)
    _require_str_list(payload, "files_modified", errors)

    status = payload.get("completion_status")
    if status not in HANDOFF_STATUSES:
        errors.append(
            f"field 'completion_status' must be one of {', '.join(HANDOFF_STATUSES)}"
        )

    results = payload.get("test_results")
    if isinstance(results, str):
        pass
    elif isinstance(results, list):
        for item in results:
            if not isinstance(item, (str, dict)):
                errors.append("field 'test_results' must contain only strings or objects")
                break
    else:
        errors.append("field 'test_results' must be a list or string")

    if require_file_changes and status == "completed":
        changes = payload.get("file_changes")
        if not isinstance(changes, list) or not changes:
            errors.append(
                "an implementation handoff with completion_status 'completed' must include"
                " at least one entry in 'file_changes'"
            )
        else:
            for index, change in enumerate(changes):
                if not isinstance(change, dict):
                    errors.append(f"file_changes[{index}] must be an object")
                    continue
                if not isinstance(change.get("path"), str) or not change["path"].strip():
                    errors.append(f"file_changes[{index}].path must be a non-empty string")
                if not isinstance(change.get("content"), str):
                    errors.append(f"file_changes[{index}].content must be a string")

    return errors


# ---------------------------------------------------------------------------
# Plan contract
# ---------------------------------------------------------------------------

PLAN_TASKS = "tasks"
_MAX_PLAN_TASKS = 12


@dataclass(frozen=True)
class PlannedTask:
    task_id: str
    description: str
    role: str
    dependencies: Tuple[str, ...] = ()
    scope: Tuple[str, ...] = ()
    acceptance_criteria: Tuple[str, ...] = ()
    expected_output: Tuple[str, ...] = ()
    run_tests: bool = False
    test_command: Optional[str] = None
    verification: str = ""
    #: A pre-created Assigned-to-Human assignment (``HAT-...``) this task waits
    #: for. The supervisor will not dispatch the task until that assignment is
    #: ACCEPTED.
    requires_human_assignment: Optional[str] = None
    #: Why this task cannot proceed without a human decision. The supervisor
    #: proposes and assigns an Assigned-to-Human task for it, then pauses.
    requires_human_decision: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "description": self.description,
            "role": self.role,
            "dependencies": list(self.dependencies),
            "scope": list(self.scope),
            "acceptance_criteria": list(self.acceptance_criteria),
            "expected_output": list(self.expected_output),
            "run_tests": self.run_tests,
            "test_command": self.test_command,
            "verification": self.verification,
            "requires_human_assignment": self.requires_human_assignment,
            "requires_human_decision": self.requires_human_decision,
        }


@dataclass(frozen=True)
class Plan:
    tasks: Tuple[PlannedTask, ...]
    notes: str = ""

    def by_id(self) -> Dict[str, PlannedTask]:
        return {task.task_id: task for task in self.tasks}

    def as_dict(self) -> Dict[str, Any]:
        return {"tasks": [task.as_dict() for task in self.tasks], "notes": self.notes}


def _normalize_scope_entry(raw: str) -> str:
    value = raw.replace("\\", "/").strip()
    return posixpath.normpath(value) if value else ""


def validate_scope(scope: Sequence[str], workspace: Optional[str]) -> List[str]:
    """Validate declared task scope paths.

    Scope entries are workspace-relative paths. Absolute paths are rejected
    unless they live inside *workspace*; ``..`` is always rejected.
    """

    errors: List[str] = []
    if not isinstance(scope, (list, tuple)):
        return ["scope must be a list of paths"]
    for entry in scope:
        if not isinstance(entry, str) or not entry.strip():
            errors.append("scope entries must be non-empty strings")
            continue
        raw = entry.replace("\\", "/").strip()
        if ".." in raw.split("/"):
            errors.append(f"scope '{entry}' must not contain '..'")
            continue
        if raw.startswith("/"):
            if not workspace:
                errors.append(f"absolute scope '{entry}' is not allowed without a workspace")
                continue
            try:
                import os

                root = os.path.realpath(workspace)
                candidate = os.path.realpath(raw)
                if os.path.commonpath([root, candidate]) != root:
                    errors.append(f"scope '{entry}' escapes the workspace")
            except (ValueError, OSError):
                errors.append(f"scope '{entry}' is invalid")
    return errors


def scopes_conflict(left: Iterable[str], right: Iterable[str]) -> bool:
    """Return True when two task scopes could touch the same paths.

    An empty or wildcard scope is treated as conflicting with everything,
    because ownership is unknown.
    """

    a = [_normalize_scope_entry(item) for item in left if isinstance(item, str) and item.strip()]
    b = [_normalize_scope_entry(item) for item in right if isinstance(item, str) and item.strip()]
    if not a or not b:
        return True
    for first in a:
        for second in b:
            if first in ("*", "**") or second in ("*", "**"):
                return True
            if first == second:
                return True
            if first.startswith(second + "/") or second.startswith(first + "/"):
                return True
    return False


def _detect_cycle(graph: Dict[str, Tuple[str, ...]]) -> Optional[List[str]]:
    visiting: set = set()
    visited: set = set()
    stack: List[str] = []

    def visit(node: str) -> Optional[List[str]]:
        if node in visited:
            return None
        if node in visiting:
            # Record the cycle portion of the current stack.
            if node in stack:
                return stack[stack.index(node):] + [node]
            return [node]
        visiting.add(node)
        stack.append(node)
        for dependency in graph.get(node, ()):  # pragma: no branch - small graphs
            cycle = visit(dependency)
            if cycle is not None:
                return cycle
        stack.pop()
        visiting.discard(node)
        visited.add(node)
        return None

    for node in graph:
        cycle = visit(node)
        if cycle is not None:
            return cycle
    return None


def normalize_plan(
    payload: Any,
    *,
    workspace: Optional[str] = None,
    max_tasks: int = _MAX_PLAN_TASKS,
) -> Tuple[Optional[Plan], List[str]]:
    """Validate and normalize planner output.

    Returns ``(plan, errors)``. ``plan`` is ``None`` when validation fails.
    """

    errors: List[str] = []
    if not isinstance(payload, dict):
        return None, ["plan must be a JSON object"]

    raw_tasks = payload.get(PLAN_TASKS)
    if not isinstance(raw_tasks, list):
        return None, ["plan must contain a 'tasks' list"]
    if not raw_tasks:
        return None, ["plan must contain at least one task"]
    if len(raw_tasks) > max_tasks:
        return None, [f"plan contains {len(raw_tasks)} tasks; the maximum is {max_tasks}"]

    tasks: List[PlannedTask] = []
    seen_ids: set = set()

    for index, raw in enumerate(raw_tasks):
        label = f"tasks[{index}]"
        if not isinstance(raw, dict):
            errors.append(f"{label} must be an object")
            continue

        task_id = raw.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            errors.append(f"{label}.task_id must be a non-empty string")
            continue
        task_id = task_id.strip()
        if not _TASK_ID_RE.match(task_id):
            errors.append(f"{label}.task_id '{task_id}' has an invalid format")
        if task_id in seen_ids:
            errors.append(f"duplicate task_id '{task_id}'")
        seen_ids.add(task_id)

        description = raw.get("description")
        if not isinstance(description, str) or not description.strip():
            errors.append(f"{label}.description must be a non-empty string")

        role = raw.get("role")
        if not isinstance(role, str) or role not in PLAN_ROLES:
            errors.append(
                f"{label}.role must be one of {', '.join(PLAN_ROLES)}"
            )

        dependencies = raw.get("dependencies", [])
        if not _is_str_list(dependencies):
            errors.append(f"{label}.dependencies must be a list of task ids")
            dependencies = []

        scope = raw.get("scope", [])
        if not _is_str_list(scope):
            errors.append(f"{label}.scope must be a list of paths")
            scope = []
        errors.extend(f"{label}.{err}" for err in validate_scope(scope, workspace))

        criteria = raw.get("acceptance_criteria")
        if not _is_str_list(criteria) or not criteria:
            errors.append(f"{label}.acceptance_criteria must be a non-empty list of strings")
            criteria = []

        expected = raw.get("expected_output", [])
        if not _is_str_list(expected):
            errors.append(f"{label}.expected_output must be a list of strings")
            expected = []

        run_tests = raw.get("run_tests")
        if run_tests is None:
            run_tests = role in IMPLEMENTATION_ROLES
        elif not isinstance(run_tests, bool):
            errors.append(f"{label}.run_tests must be a boolean")
            run_tests = False

        test_command = raw.get("test_command")
        if test_command is not None and not isinstance(test_command, str):
            errors.append(f"{label}.test_command must be a string or null")
            test_command = None

        verification = raw.get("verification", "")
        if not isinstance(verification, str):
            errors.append(f"{label}.verification must be a string")
            verification = ""

        requires_assignment = raw.get("requires_human_assignment")
        if requires_assignment is not None:
            if not isinstance(requires_assignment, str) or not _ASSIGNMENT_ID_RE.match(
                requires_assignment.strip()
            ):
                errors.append(
                    f"{label}.requires_human_assignment must be an assignment id"
                    " like 'HAT-abc123'"
                )
                requires_assignment = None
            else:
                requires_assignment = requires_assignment.strip()

        requires_decision = raw.get("requires_human_decision")
        if requires_decision is not None:
            if not isinstance(requires_decision, str) or not requires_decision.strip():
                errors.append(
                    f"{label}.requires_human_decision must be a non-empty string"
                )
                requires_decision = None
            else:
                requires_decision = requires_decision.strip()
        if requires_assignment and requires_decision:
            errors.append(
                f"{label} cannot declare both requires_human_assignment and"
                " requires_human_decision; name one assignment or one reason"
            )

        tasks.append(
            PlannedTask(
                task_id=task_id,
                description=description.strip() if isinstance(description, str) else "",
                role=role if isinstance(role, str) else "",
                dependencies=tuple(dependencies),
                scope=tuple(scope),
                acceptance_criteria=tuple(criteria),
                expected_output=tuple(expected),
                run_tests=bool(run_tests),
                test_command=test_command,
                verification=verification,
                requires_human_assignment=requires_assignment,
                requires_human_decision=requires_decision,
            )
        )

    if errors:
        return None, errors

    known = {task.task_id for task in tasks}
    for task in tasks:
        for dependency in task.dependencies:
            if dependency not in known:
                errors.append(f"task '{task.task_id}' depends on unknown task '{dependency}'")
            if dependency == task.task_id:
                errors.append(f"task '{task.task_id}' cannot depend on itself")

    if errors:
        return None, errors

    graph = {task.task_id: task.dependencies for task in tasks}
    cycle = _detect_cycle(graph)
    if cycle is not None:
        return None, ["dependency cycle detected: " + " -> ".join(cycle)]

    notes = payload.get("notes", "")
    if not isinstance(notes, str):
        notes = ""
    return Plan(tasks=tuple(tasks), notes=notes), []


# ---------------------------------------------------------------------------
# Review result contracts (QA / auditor)
# ---------------------------------------------------------------------------

QA_DECISIONS: Tuple[str, ...] = ("ACCEPT", "REJECT", "REQUEST_REWORK", "BLOCK")
AUDIT_DECISIONS: Tuple[str, ...] = ("APPROVE", "REJECT", "REQUEST_REWORK", "BLOCK")
SEVERITIES: Tuple[str, ...] = ("low", "medium", "high", "critical")


def validate_qa_result(payload: Any) -> List[str]:
    errors: List[str] = []
    if not isinstance(payload, dict):
        return ["QA result must be a JSON object"]
    decision = payload.get("decision")
    if decision not in QA_DECISIONS:
        errors.append(f"QA 'decision' must be one of {', '.join(QA_DECISIONS)}")
    if not isinstance(payload.get("summary"), str) or not payload.get("summary", "").strip():
        errors.append("QA 'summary' must be a non-empty string")
    criteria = payload.get("acceptance_criteria", [])
    if not isinstance(criteria, list):
        errors.append("QA 'acceptance_criteria' must be a list")
    else:
        for index, item in enumerate(criteria):
            if not isinstance(item, dict):
                errors.append(f"QA acceptance_criteria[{index}] must be an object")
                continue
            if not isinstance(item.get("criterion"), str):
                errors.append(f"QA acceptance_criteria[{index}].criterion must be a string")
            if not isinstance(item.get("met"), bool):
                errors.append(f"QA acceptance_criteria[{index}].met must be a boolean")
            if not isinstance(item.get("evidence"), str):
                errors.append(f"QA acceptance_criteria[{index}].evidence must be a string")
    tests = payload.get("tests_run", [])
    if not isinstance(tests, list):
        errors.append("QA 'tests_run' must be a list")
    else:
        for index, item in enumerate(tests):
            if not isinstance(item, dict):
                errors.append(f"QA tests_run[{index}] must be an object")
                continue
            if not isinstance(item.get("command"), str):
                errors.append(f"QA tests_run[{index}].command must be a string")
            if not isinstance(item.get("passed"), bool):
                errors.append(f"QA tests_run[{index}].passed must be a boolean")
    findings = payload.get("findings", [])
    if not isinstance(findings, list) or not all(isinstance(item, str) for item in findings):
        errors.append("QA 'findings' must be a list of strings")
    return errors


def validate_audit_result(payload: Any) -> List[str]:
    errors: List[str] = []
    if not isinstance(payload, dict):
        return ["audit result must be a JSON object"]
    decision = payload.get("decision")
    if decision not in AUDIT_DECISIONS:
        errors.append(f"audit 'decision' must be one of {', '.join(AUDIT_DECISIONS)}")
    if not isinstance(payload.get("summary"), str) or not payload.get("summary", "").strip():
        errors.append("audit 'summary' must be a non-empty string")
    findings = payload.get("findings", [])
    if not isinstance(findings, list):
        errors.append("audit 'findings' must be a list")
    else:
        for index, item in enumerate(findings):
            if not isinstance(item, dict):
                errors.append(f"audit findings[{index}] must be an object")
                continue
            if item.get("severity") not in SEVERITIES:
                errors.append(
                    f"audit findings[{index}].severity must be one of {', '.join(SEVERITIES)}"
                )
            for key in ("file", "issue", "evidence", "required_correction"):
                if not isinstance(item.get(key), str):
                    errors.append(f"audit findings[{index}].{key} must be a string")
            if not isinstance(item.get("blocks_acceptance"), bool):
                errors.append(f"audit findings[{index}].blocks_acceptance must be a boolean")
    violations = payload.get("scope_violations", [])
    if not isinstance(violations, list) or not all(isinstance(item, str) for item in violations):
        errors.append("audit 'scope_violations' must be a list of strings")
    if not isinstance(payload.get("acceptance_blocked"), bool):
        errors.append("audit 'acceptance_blocked' must be a boolean")
    return errors
