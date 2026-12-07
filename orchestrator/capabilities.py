"""Explicit capability model for role-based task assignment.

The permission manifest answers one question: *which paths* may a role write.
This module answers the other half: *what kind of work* may a role be assigned
at all. Both halves are checked before any worker starts, because a plan that
assigns implementation work to a role that cannot perform it burns every
rework attempt on a task that can never succeed.

Design rules kept deliberately small:

* Capabilities are declared once, in :data:`ROLE_CAPABILITIES`, from the role
  duties the project already defines (``AGENTS.md``,
  ``.clinerules/03-multi-agent-architecture.md`` and ``ROLE_DUTIES``).
* The manifest stays the only authority on *paths*. The table is checked
  against the manifest when the registry is built, so a capability the
  manifest cannot enforce is a configuration error instead of a rule that only
  documentation believes.
* Task capability requirements are derived from what a task *declares* — the
  scope it will write and the commands it will run. Free-text descriptions are
  never treated as evidence of intent, because the planner produces them and
  a planner that mislabels its own task would pass its own check.
"""

from __future__ import annotations

import dataclasses
import posixpath
from dataclasses import dataclass
from enum import Enum
from typing import (
    Any,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Optional,
    Protocol,
    Sequence,
    Tuple,
)

from .contracts import PLAN_ROLES, ROLES
from .errors import ConfigurationError


class _RoleSpecLike(Protocol):
    """What the capability model needs from a role spec.

    Declared structurally so this module does not import ``agents.py`` (which
    imports it for the drift check). Members are read-only because this module
    only ever reads the manifest facts.
    """

    @property
    def writable(self) -> Sequence[str]: ...
    @property
    def may_read(self) -> bool: ...
    @property
    def may_create(self) -> bool: ...
    @property
    def may_modify(self) -> bool: ...
    @property
    def may_test(self) -> bool: ...
    @property
    def may_execute_commands(self) -> bool: ...


class _RegistryLike(Protocol):
    def spec(self, role: str) -> _RoleSpecLike: ...


class Capability(str, Enum):
    """What a role may do, independent of *where* (the manifest's job)."""

    READ_PROJECT = "read_project_files"
    PROPOSE_PLAN = "propose_plan"
    #: May hand back new files as a deliverable. The manifest still decides the
    #: exact paths, which is what keeps a documentation-only role honest.
    DELIVER_ARTIFACT = "deliver_artifact_files"
    MODIFY_FILES = "modify_existing_files"
    #: May write product source code. A task whose scope lands in an
    #: implementation tree requires it, whatever its description claims.
    IMPLEMENT_SOURCE = "implement_source_code"
    #: May define or rewrite the shared contract. Writes to the contract tree
    #: additionally require human approval at runtime.
    DEFINE_CONTRACT = "define_shared_contract"
    EXECUTE_COMMANDS = "execute_commands"
    RUN_TESTS = "run_tests"
    REVIEW_CHANGES = "review_changes"
    APPROVE_WORK = "approve_reject_work"
    AUDIT_EVIDENCE = "audit_evidence"

    def __str__(self) -> str:
        return self.value


#: Capabilities granted per role. A task may only be assigned to a role whose
#: set covers everything the task declares it needs.
#:
#: ``product_manager`` holds ``DELIVER_ARTIFACT`` because the manifest grants
#: it ``docs/**`` and ``.agent_tasks/**`` (that is the PRD flow the runtime
#: deliberately kept: file delivery is manifest-gated, not role-hard-coded).
#: Denying it outright made every documentation task unplannable — live runs
#: on 2026-12-07 dead-ended exactly there, because no *schedulable* role can
#: write ``docs/**``. The assignment rule that still matters is enforced one
#: layer down: product_manager holds no ``IMPLEMENT_SOURCE`` and no
#: ``DEFINE_CONTRACT``, so it can never be assigned implementation or
#: contract work, whatever the manifest technically allows.
#:
#: ``qa_engineer`` holds a narrowly scoped file capability (test files under
#: ``tests/**``) that the existing architecture already relies on; the manifest
#: is what actually confines it to that tree.
ROLE_CAPABILITIES: Dict[str, FrozenSet[Capability]] = {
    "orchestrator": frozenset(
        {
            Capability.READ_PROJECT,
            Capability.PROPOSE_PLAN,
            Capability.REVIEW_CHANGES,
            Capability.APPROVE_WORK,
            Capability.AUDIT_EVIDENCE,
        }
    ),
    "product_manager": frozenset(
        {
            Capability.READ_PROJECT,
            Capability.PROPOSE_PLAN,
            Capability.DELIVER_ARTIFACT,
            Capability.REVIEW_CHANGES,
        }
    ),
    "system_architect": frozenset(
        {
            Capability.READ_PROJECT,
            Capability.PROPOSE_PLAN,
            Capability.DELIVER_ARTIFACT,
            Capability.DEFINE_CONTRACT,
            Capability.REVIEW_CHANGES,
        }
    ),
    "task_planner": frozenset(
        {
            Capability.READ_PROJECT,
            Capability.PROPOSE_PLAN,
            Capability.DELIVER_ARTIFACT,
            Capability.REVIEW_CHANGES,
        }
    ),
    "frontend_engineer": frozenset(
        {
            Capability.READ_PROJECT,
            Capability.DELIVER_ARTIFACT,
            Capability.MODIFY_FILES,
            Capability.IMPLEMENT_SOURCE,
            Capability.EXECUTE_COMMANDS,
            Capability.RUN_TESTS,
            Capability.REVIEW_CHANGES,
        }
    ),
    "backend_engineer": frozenset(
        {
            Capability.READ_PROJECT,
            Capability.DELIVER_ARTIFACT,
            Capability.MODIFY_FILES,
            Capability.IMPLEMENT_SOURCE,
            Capability.EXECUTE_COMMANDS,
            Capability.RUN_TESTS,
            Capability.REVIEW_CHANGES,
        }
    ),
    "qa_engineer": frozenset(
        {
            Capability.READ_PROJECT,
            Capability.DELIVER_ARTIFACT,
            Capability.EXECUTE_COMMANDS,
            Capability.RUN_TESTS,
            Capability.REVIEW_CHANGES,
            Capability.AUDIT_EVIDENCE,
        }
    ),
    "code_auditor": frozenset(
        {
            Capability.READ_PROJECT,
            Capability.REVIEW_CHANGES,
            Capability.AUDIT_EVIDENCE,
            Capability.APPROVE_WORK,
        }
    ),
}

#: Capabilities that must be backed by the permission manifest: if the table
#: grants one of these and the manifest denies it, the runtime refuses to
#: start rather than trust a rule it cannot enforce.
#:
#: The check is one-directional on purpose. The manifest is intentionally a
#: superset in places (it still lets ``product_manager`` create files under
#: ``docs/``), because the interceptor enforces paths at write time and must
#: stay the last line of defence. This table is the *assignment* rule; the
#: manifest is the *write* rule.
_MANIFEST_BACKED: Tuple[Tuple[Capability, str], ...] = (
    (Capability.READ_PROJECT, "may_read"),
    (Capability.DELIVER_ARTIFACT, "may_create_or_modify"),
    (Capability.MODIFY_FILES, "may_modify"),
    (Capability.IMPLEMENT_SOURCE, "may_create_or_modify"),
    (Capability.DEFINE_CONTRACT, "may_create_or_modify"),
    (Capability.EXECUTE_COMMANDS, "may_execute_commands"),
    (Capability.RUN_TESTS, "may_test"),
)

#: A scope entry at or below these normalized values declares no real target.
_WILDCARD_SCOPES = (".", "*", "**", "")


@dataclass(frozen=True)
class PlanViolation:
    """A structured, actionable rejection of one planned assignment."""

    task_id: str
    role: str
    capability: Optional[Capability]
    reason: str
    #: Roles that could perform this task, so a replan is actionable instead
    #: of a bare refusal.
    eligible_roles: Tuple[str, ...] = ()

    def message(self) -> str:
        label = f"task '{self.task_id}'" if self.task_id else "plan"
        required = self.capability.value if self.capability else "assignment"
        text = f"{label}: role '{self.role or '(missing)'}' lacks capability '{required}': {self.reason}"
        if self.eligible_roles:
            text += f" (eligible roles: {', '.join(self.eligible_roles)})"
        return text


def normalize_scope_entry(entry: object) -> str:
    """Normalize one scope entry to a workspace-relative posix path."""

    if not isinstance(entry, str):
        return ""
    value = entry.replace("\\", "/").strip().rstrip("/")
    if value.endswith("/**"):
        value = value[:-3].rstrip("/")
    if not value:
        return ""
    return posixpath.normpath(value)


def _is_within(path: str, tree: str) -> bool:
    return path == tree or path.startswith(tree + "/")


def roles_with(capability: Capability) -> Tuple[str, ...]:
    """Every role granted *capability*, in the project's canonical order."""

    return tuple(
        role for role in ROLES if capability in ROLE_CAPABILITIES.get(role, frozenset())
    )


def capabilities_of(role: str) -> FrozenSet[Capability]:
    """Capabilities granted to *role*; empty for an unknown or missing role."""

    return ROLE_CAPABILITIES.get(role, frozenset())


class CapabilityModel:
    """Answers 'may this role be assigned this task?' for one manifest."""

    def __init__(self, registry: _RegistryLike) -> None:
        # *registry* is typed loosely on purpose: agents.py imports this module
        # for its consistency check, so depending on it here would be circular.
        self._registry = registry

    # ---------------------------------------------------------------- queries
    def may(self, role: str, capability: Capability) -> bool:
        return capability in capabilities_of(role)

    def writable_trees(self, capability: Capability) -> Tuple[str, ...]:
        """Workspace-relative trees that roles holding *capability* may write.

        Derived from the manifest so the trees stay correct when scopes change
        instead of becoming a second hard-coded list that drifts.
        """

        trees: List[str] = []
        for role in roles_with(capability):
            for path in self._registry.spec(role).writable:
                cleaned = normalize_scope_entry(path)
                if cleaned and cleaned not in _WILDCARD_SCOPES and cleaned not in trees:
                    trees.append(cleaned)
        return tuple(sorted(trees))

    def eligible_roles(self, required: Iterable[Capability]) -> Tuple[str, ...]:
        """Roles that hold every capability in *required* (any role if empty).

        Restricted to ``PLAN_ROLES``: a role the contract can no longer
        schedule (``task_planner`` was dropped from plan roles) must never be
        offered as an eligible assignment or a reassignment target — a live
        run failed to converge on 2026-12-07 because the rejection feedback
        kept proposing a role the planner cannot emit.
        """

        needed = set(required)
        return tuple(
            role
            for role in ROLES
            if role in PLAN_ROLES and needed.issubset(capabilities_of(role))
        )

    # ----------------------------------------------------------- requirements
    def required_capabilities(
        self,
        role: str,
        scope: Sequence[object],
        run_tests: object = False,
        test_command: object = None,
    ) -> List[Tuple[Capability, str]]:
        """Capabilities a task declares it needs, with the evidence for each.

        Returned in a fixed (sorted) order so error output is deterministic.
        """

        entries = list(scope or ())
        normalized = [normalize_scope_entry(entry) for entry in entries]
        normalized = [entry for entry in normalized if entry and entry not in _WILDCARD_SCOPES]
        declared = [
            entry for entry in entries if isinstance(entry, str) and entry.strip()
        ]
        required: List[Tuple[Capability, str]] = []

        # A declared scope means the task intends to produce files: the plan
        # contract defines scope as "the paths this task will write".
        if declared:
            required.append(
                (
                    Capability.DELIVER_ARTIFACT,
                    "the task declares scope ("
                    + ", ".join(repr(entry.strip()) for entry in declared)
                    + "), so it must be able to deliver files",
                )
            )

        has_command = isinstance(test_command, str) and bool(test_command.strip())
        for entry in normalized:
            matched = False
            for capability, label in (
                (Capability.IMPLEMENT_SOURCE, "implementation tree"),
                (Capability.DEFINE_CONTRACT, "shared contract tree"),
            ):
                for tree in self.writable_trees(capability):
                    if _is_within(entry, tree):
                        required.append(
                            (
                                capability,
                                f"scope '{entry}' is inside the {label} '{tree}'",
                            )
                        )
                        matched = True
                        break
                if matched:
                    break

        if run_tests is True or has_command:
            required.append(
                (
                    Capability.RUN_TESTS,
                    "the task declares run_tests or a test_command, so it must be"
                    " allowed to run tests",
                )
            )
        if has_command:
            required.append(
                (
                    Capability.EXECUTE_COMMANDS,
                    f"the task declares a test command '{str(test_command)[:60]}'",
                )
            )

        # Deduplicate by capability, keeping the first (most specific) reason.
        seen: Dict[Capability, Tuple[Capability, str]] = {}
        for item in required:
            seen.setdefault(item[0], item)
        return [seen[cap] for cap in sorted(seen, key=lambda item: item.value)]

    # ------------------------------------------------------------- validation
    def validate_assignment(
        self,
        role: str,
        scope: Sequence[object],
        *,
        task_id: str = "",
        run_tests: object = False,
        test_command: object = None,
    ) -> List[PlanViolation]:
        """Capability violations for assigning this task to this role.

        Never raises on malformed input: a malformed task is reported as a
        violation so the caller can reject the plan, not crash on it.
        """

        if not isinstance(role, str) or not role.strip():
            return [
                PlanViolation(
                    task_id=task_id,
                    role=role if isinstance(role, str) else "",
                    capability=None,
                    reason="the task declares no role, so it cannot be assigned",
                    eligible_roles=self.eligible_roles(
                        (Capability.DELIVER_ARTIFACT,)
                    ),
                )
            ]

        if role not in ROLES:
            return [
                PlanViolation(
                    task_id=task_id,
                    role=role,
                    capability=None,
                    reason=f"'{role}' is not a defined role in this project",
                    eligible_roles=self.eligible_roles(
                        (Capability.DELIVER_ARTIFACT,)
                    ),
                )
            ]

        if not isinstance(scope, (list, tuple)):
            scope = ()

        violations: List[PlanViolation] = []
        for capability, why in self.required_capabilities(
            role, scope, run_tests, test_command
        ):
            if not self.may(role, capability):
                violations.append(
                    PlanViolation(
                        task_id=task_id,
                        role=role,
                        capability=capability,
                        reason=why,
                        eligible_roles=self.eligible_roles((capability,)),
                    )
                )
        return violations

    def validate_task(self, task: object) -> List[PlanViolation]:
        """Capability violations for one planned task object."""

        if not hasattr(task, "role") or not hasattr(task, "scope"):
            return [
                PlanViolation(
                    task_id=str(getattr(task, "task_id", "") or ""),
                    role="",
                    capability=None,
                    reason="the task is not a planned task object",
                )
            ]
        return self.validate_assignment(
            getattr(task, "role", ""),
            getattr(task, "scope", ()) or (),
            task_id=str(getattr(task, "task_id", "") or ""),
            run_tests=getattr(task, "run_tests", False),
            test_command=getattr(task, "test_command", None),
        )

    def is_valid(
        self,
        role: str,
        scope: Sequence[object],
        *,
        task_id: str = "",
        run_tests: object = False,
        test_command: object = None,
    ) -> bool:
        return not self.validate_assignment(
            role, scope, task_id=task_id, run_tests=run_tests, test_command=test_command
        )


def check_manifest_consistency(registry: _RegistryLike) -> List[str]:
    """Drift between the capability table and the permission manifest.

    A granted capability the manifest cannot enforce is a configuration error:
    one of the two would be documenting a rule that is not real. Roles the
    manifest permits but the table does not grant are allowed, because the
    manifest is intentionally the wider write-time rule.
    """

    problems: List[str] = []
    for role in ROLES:
        if role not in ROLE_CAPABILITIES:
            problems.append(f"role '{role}' has no entry in ROLE_CAPABILITIES")
            continue
        try:
            spec = registry.spec(role)
        except ConfigurationError as exc:
            problems.append(str(exc))
            continue
        granted = ROLE_CAPABILITIES[role]
        for capability, check in _MANIFEST_BACKED:
            allowed = {
                "may_read": spec.may_read,
                "may_create_or_modify": spec.may_create or spec.may_modify,
                "may_modify": spec.may_modify,
                "may_test": spec.may_test,
                "may_execute_commands": spec.may_execute_commands,
            }[check]
            if capability in granted and not allowed:
                problems.append(
                    f"capability table grants '{capability.value}' to '{role}' but the"
                    " permission manifest does not allow that action"
                )
    return problems


def reassign_plan(
    plan: Any, registry: _RegistryLike, model: CapabilityModel
) -> Tuple[object, Tuple[str, ...]]:
    """Reassign tasks to an eligible role, recording every decision.

    Offers a concrete proposal instead of a bare error list when a plan is
    rejected. Nothing is changed silently: every reassignment is reported, and
    a task with no eligible role that already covers its scope is left exactly
    as it was.
    """

    decisions: List[str] = []
    rebuilt: List[object] = []
    tasks = getattr(plan, "tasks", None)
    if plan is None or tasks is None:
        # Nothing to reassign (or not a plan at all); callers get the same
        # object back rather than a crash.
        return plan, ()
    for task in tasks:
        violations = model.validate_task(task)
        if not violations:
            rebuilt.append(task)
            continue
        task_id = str(getattr(task, "task_id", "?") or "?")
        needed = [v.capability for v in violations if v.capability is not None]
        scopes = [normalize_scope_entry(entry) for entry in getattr(task, "scope", ())]
        scopes = [entry for entry in scopes if entry]
        replacement = None
        for candidate in model.eligible_roles(needed):
            writable = [
                normalize_scope_entry(path)
                for path in registry.spec(candidate).writable
            ]
            if scopes and all(
                any(entry == path or entry.startswith(path + "/") for path in writable)
                for entry in scopes
            ):
                replacement = candidate
                break
        if replacement is None:
            decisions.append(
                f"task '{task_id}': no eligible role can take this work; kept role"
                f" '{getattr(task, 'role', '')}'"
            )
            rebuilt.append(task)
            continue
        old_role = str(getattr(task, "role", ""))
        candidate_task = dataclasses.replace(task, role=replacement)
        if model.validate_task(candidate_task):
            decisions.append(
                f"task '{task_id}': reassigning to '{replacement}' would still be"
                f" invalid; kept role '{old_role}'"
            )
            rebuilt.append(task)
            continue
        decisions.append(
            f"task '{task_id}': reassigned from '{old_role}' to '{replacement}'"
        )
        rebuilt.append(candidate_task)

    return dataclasses.replace(plan, tasks=tuple(rebuilt)), tuple(decisions)  # type: ignore[arg-type,return-value]