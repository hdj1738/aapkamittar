"""Phase 0: the contract-driven gate the runtime enforces before planning.

``.clinerules/02-phase-zero-contract.md`` and AGENTS.md §2 describe a mandatory
pre-implementation contract step: the shared contract must be saved, the task
specification must be valid JSON, and workers must own non-overlapping
directories. The runtime previously *loaded* ``.agent_tasks/task_spec.json`` as
context but never *enforced* it, so a task spec the runtime could not trust
could still seed a plan.

This module turns that into a hard gate:

* the declared shared contract file must exist and be non-empty;
* every task must declare a target directory;
* task ids must be unique;
* task target directories must not overlap (worker isolation).

A structurally invalid Phase-0 definition fails the run before a model is
called: a contract the runtime cannot trust must not seed a plan or write any
file. When no task specification is declared the gate is a no-op, so optional
workspaces keep working unchanged.

Everything here reads only the task specification the operator authored; it does
not grant permissions and does not consult the permission manifest, which stays
the authority on which paths each role may write.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Sequence, Tuple


def _normalise_dir(value: Any) -> str:
    """Normalise one declared directory to a workspace-relative posix path."""

    if not isinstance(value, str):
        return ""
    cleaned = value.replace("\\", "/").strip().rstrip("/")
    if not cleaned:
        return ""
    normalized = posixpath.normpath(cleaned)
    return "" if normalized in (".",) else normalized


def _dirs_of(task: Any) -> List[str]:
    """The declared target directory/directories for one task-entry."""

    if not isinstance(task, dict):
        return []
    raw = task.get("target_directory", task.get("target_directories"))
    if isinstance(raw, str):
        entries: Sequence[Any] = [raw]
    elif isinstance(raw, list):
        entries = raw
    else:
        entries = []
    result: List[str] = []
    for entry in entries:
        cleaned = _normalise_dir(entry)
        if cleaned:
            result.append(cleaned)
    return result


def _overlaps(a: str, b: str) -> bool:
    """Whether two normalised directories overlap (one houses the other)."""

    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


@dataclass(frozen=True)
class Phase0Result:
    """The verdict of validating a task specification, plus planner guidance."""

    ok: bool
    #: The declared shared contract file (workspace-relative), when declared.
    contract_file: str = ""
    #: Declared task ids, in declaration order.
    task_ids: Tuple[str, ...] = ()
    #: Every reason the specification cannot seed a plan; empty when ok.
    problems: Tuple[str, ...] = field(default_factory=tuple)
    #: Advisory constraints rendered for the planner prompt (untrusted data).
    guidance: str = ""


def validate_task_spec(spec: Any, *, workspace: str) -> Phase0Result:
    """Validate a loaded task specification against Phase-0 rules.

    Returns a :class:`Phase0Result`. Problems make ``ok`` False; the caller fails
    the run on them rather than letting an untrusted contract reach a planner.
    """

    if not isinstance(spec, dict):
        return Phase0Result(ok=False, problems=("task specification must be a JSON object",))

    problems: List[str] = []

    root = Path(workspace).resolve()

    contract_file = spec.get("contract_file")
    contract_rel = ""
    if isinstance(contract_file, str) and contract_file.strip():
        contract_rel = contract_file.strip()
        candidate = (root / contract_rel).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            problems.append(
                f"declared shared contract '{contract_rel}' escapes the workspace"
            )
        else:
            if not candidate.is_file():
                problems.append(
                    f"declared shared contract '{contract_rel}' does not exist;"
                    " Phase 0 is not complete until it is saved"
                )
            elif not candidate.read_text(encoding="utf-8", errors="replace").strip():
                problems.append(
                    f"declared shared contract '{contract_rel}' is empty;"
                    " Phase 0 is not complete until it is saved"
                )

    raw_tasks = spec.get("tasks")
    declared_dirs: List[Tuple[str, str]] = []  # (task_id, dir)
    declared_ids: List[str] = []
    if not isinstance(raw_tasks, list) or not raw_tasks:
        problems.append("task specification must contain a non-empty 'tasks' list")
    else:
        for index, task in enumerate(raw_tasks):
            if not isinstance(task, dict):
                problems.append(f"tasks[{index}] must be an object")
                continue
            task_id = task.get("task_id")
            if not isinstance(task_id, str) or not task_id.strip():
                problems.append(f"tasks[{index}].task_id must be a non-empty string")
                task_id = f"tasks[{index}]"
            else:
                task_id = task_id.strip()
                if task_id in declared_ids:
                    problems.append(f"duplicate task_id '{task_id}'")
                declared_ids.append(task_id)

            dirs = _dirs_of(task)
            if not dirs:
                problems.append(
                    f"task '{task_id}' must declare a non-empty target_directory"
                    " (worker ownership is required)"
                )
            for directory in dirs:
                declared_dirs.append((task_id, directory))

    # Worker isolation: no two declared ownership trees may overlap.
    for i in range(len(declared_dirs)):
        owner_a, dir_a = declared_dirs[i]
        for j in range(i + 1, len(declared_dirs)):
            owner_b, dir_b = declared_dirs[j]
            if owner_a == owner_b:
                continue
            if _overlaps(dir_a, dir_b):
                problems.append(
                    f"tasks '{owner_a}' and '{owner_b}' declare overlapping directories"
                    f" ('{dir_a}' vs '{dir_b}'); worker directory ownership must not"
                    " overlap"
                )

    ok = not problems
    return Phase0Result(
        ok=ok,
        contract_file=contract_rel,
        task_ids=tuple(declared_ids),
        problems=tuple(problems),
        guidance=task_spec_guidance(spec, contract_rel=contract_rel, ok=ok),
    )


def task_spec_guidance(
    spec: Any, *, contract_rel: str = "", ok: bool = True
) -> str:
    """Render the declared specification as advisory planner constraints.

    The result is explicitly untrusted: it guides planning toward the operator's
    declared structure but can never grant a permission the manifest denies.
    """

    if not isinstance(spec, dict):
        return ""
    lines = ["<phase0_contract untrusted=\"true\">"]
    if contract_rel:
        lines.append(
            f"The operator declared this shared contract: {contract_rel}."
            " Prefer a plan that uses it instead of rewriting it."
        )
    raw_tasks = spec.get("tasks") if isinstance(spec.get("tasks"), list) else []
    owned: List[str] = []
    for task in raw_tasks or []:
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("task_id", "")).strip() or "(unnamed)"
        role = str(task.get("role", "")).strip() or "(unassigned)"
        dirs = ", ".join(_dirs_of(task)) or "(none)"
        owned.append(f"  - declared {task_id} -> role {role}; owns {dirs}")
    if owned:
        lines.append("Declared Phase-0 task ownership:")
        lines.extend(owned)
        lines.append("Worker directory ownership must not overlap.")
    if not ok:
        lines.append("NOTE: this specification failed validation; do not treat it as valid.")
    lines.append("</phase0_contract>")
    return "\n".join(lines)


__all__ = [
    "Phase0Result",
    "task_spec_guidance",
    "validate_task_spec",
]