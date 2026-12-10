"""Supervisor: the bounded execution, review and correction loop."""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .agents import AgentRegistry, Dispatcher, WorkerBrief
from .capability_registry import CapabilityKind, CapabilityRegistry
from .config import RuntimeConfig
from .context import ContextLoader, ProjectContext
from .contracts import (
    IMPLEMENTATION_ROLES,
    normalize_handoff,
    scopes_conflict,
    validate_audit_result,
    validate_handoff,
    validate_qa_result,
)
from .domains.registry import DomainRegistry
from .errors import (
    ConfigurationError,
    ErrorCategory,
    OrchestratorError,
)
from .human_tasks.models import (
    AssignmentStatus,
)
from .human_tasks.models import (
    TransitionError as HumanTransitionError,
)
from .human_tasks.models import (
    ValidationError as HumanValidationError,
)
from .human_tasks.service import AssignmentService
from .human_tasks.store import AssignmentStore, default_db_path
from .learning.engine import LearningEngine
from .learning.pairs import build_rework_pairs  # noqa: F401
from .models import (
    ModelRouter,
    StructuredResult,
    extract_json,
    infer_complexity,
    redact,
    request_structured,
)
from .observability import EventLog
from .planner import Planner, analyze_task
from .reporting import build_report, render_markdown
from .store import RunState, Store, can_transition
from .tools import GovernedTools, TestRun
from .verification import check_criterion, classify_criterion, verify_changes

_FORCED_REWORK = "REQUEST_REWORK"


class _RunCancelled(Exception):
    pass


def _path_in_scope(path: str, scope: Sequence[str]) -> bool:
    cleaned = path.replace("\\", "/")
    # Traversal is never in scope, however the path is spelled.
    if ".." in cleaned.split("/"):
        return False
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    # Defence in depth: a model that prefixes the literal workspace root ("workspace/…"
    # — the worker prompt once showed exactly that) still delivers inside its
    # declared scope. The manifest and interceptor remain the real enforcement.
    if cleaned.startswith("workspace/"):
        cleaned = cleaned[len("workspace/"):]
    for entry in scope:
        normalized = entry.replace("\\", "/").strip().rstrip("/")
        if normalized.endswith("/**"):
            normalized = normalized[:-3].rstrip("/")
        if not normalized:
            continue
        if cleaned == normalized or cleaned.startswith(normalized + "/"):
            return True
    return False


def _clip(text: Any, limit: int) -> str:
    if text is None:
        return ""
    value = text if isinstance(text, str) else str(text)
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n…[truncated {len(value) - limit} characters]"


def _norm(path: str) -> str:
    """Normalize a file path: strip ./ prefix, replace backslashes, lower-case."""
    cleaned = path.replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lower()


def _extract_criterion_paths(criterion: str) -> List[str]:
    """Extract file-path tokens from a criterion string.

    Uses the same pattern as ``verification._extract_paths`` but without
    depending on that module (avoids circular imports).
    """
    import re
    found = re.findall(
        r"([A-Za-z0-9_][A-Za-z0-9_./\\-]*\.[A-Za-z0-9]{1,5})", criterion
    )
    seen, ordered = set(), []
    for candidate in found:
        if candidate not in seen:
            seen.add(candidate)
            ordered.append(candidate)
    return ordered


class Supervisor:
    def __init__(
        self,
        config: RuntimeConfig,
        store: Store,
        router: ModelRouter,
        registry: AgentRegistry,
        dispatcher: Dispatcher,
        tools: GovernedTools,
        capabilities: Optional[CapabilityRegistry] = None,
    ) -> None:
        self.config = config
        self.store = store
        self.router = router
        self.registry = registry
        self.dispatcher = dispatcher
        self.tools = tools
        #: Unified capability registry for selection events. Optional so the
        #: supervisor stays constructible without one (older call sites); a
        #: run without it simply records no capability decisions.
        self.capabilities = capabilities
        self.planner = Planner(dispatcher, registry, config.workspace, config.test_commands)
        self._steps = 0
        self._deadline = 0.0
        self._model_lock = threading.Lock()
        self._model_logged = 0
        self._learning: Optional[LearningEngine] = None
        self._domains: Optional[DomainRegistry] = None
        self._assignments: Optional[AssignmentService] = None
        self._advisory: Optional[Any] = None
        self._rejected_handoffs: Dict[Tuple[str, str], List[dict]] = {}

    def _phase0_gate(self, run_id: str, context: ProjectContext, log: EventLog) -> str:
        """Enforce the Phase-0 contract before planning (clinerules/02).

        A declared task specification is a hard gate: if it cannot seed a valid
        plan the run fails before any model call or file write, because a
        contract the runtime cannot trust must not reach a planner. When none is
        declared the gate is a no-op, so optional workspaces are unaffected.

        The recorded event names the outcome, so a rejected Phase-0 run carries
        the exact problems instead of failing later with an unexplained plan
        error. Returns advisory planner guidance (untrusted data).
        """

        spec = getattr(context, "task_spec", None)
        if spec is None:
            log.record(
                "phase0_gate",
                "no task specification declared; Phase-0 gate passed by default",
                role="orchestrator",
                category="governance",
                data={"declared": False, "ok": True},
            )
            return ""

        from .phase0 import validate_task_spec

        result = validate_task_spec(spec, workspace=str(self.config.workspace))
        if result.ok:
            log.checkpoint(
                "Phase-0 contract validated",
                state="READY",
                agent_id="orchestrator",
                metadata={
                    "declared": True,
                    "contract_file": result.contract_file,
                    "task_ids": list(result.task_ids),
                },
            )
            log.record(
                "phase0_gate",
                "Phase-0 contract validated"
                + (f" (contract: {result.contract_file})" if result.contract_file else ""),
                role="orchestrator",
                category="governance",
                data={
                    "declared": True,
                    "ok": True,
                    "contract_file": result.contract_file,
                    "task_ids": list(result.task_ids),
                },
            )
            return result.guidance

        problems = list(result.problems)
        log.error(
            "phase0_gate",
            "Phase-0 contract rejected: " + "; ".join(problems[:6]),
            role="orchestrator",
            category="governance",
            data={"declared": True, "ok": False, "problems": problems},
        )
        raise ConfigurationError(
            "task specification failed the Phase-0 gate: " + "; ".join(problems[:6]),
            detail={"problems": problems, "declared": True},
        )

    def _domain_registry(self) -> DomainRegistry:
        """The domain packs for this repository, discovered once.

        Discovery failures degrade to an empty registry with a recorded note,
        never to invented packs and never to a failed run.
        """

        if self._domains is not None:
            return self._domains
        self._domains = DomainRegistry.discover()
        return self._domains

    def _domain_guidance(self, task: str, log: EventLog) -> str:
        """The selected domain pack's contribution to the planning prompt."""

        registry = self._domain_registry()
        block, pack, reason = registry.render_for(task)
        if pack is not None:
            log.info(
                "domain_pack_selected",
                f"domain '{pack.pack_id}' v{pack.version}: {reason}",
                role="orchestrator",
                data={"pack_id": pack.pack_id, "version": pack.version, "reason": reason},
            )
        else:
            log.warn(
                "domain_pack_selected",
                f"no domain pack selected: {reason}",
                role="orchestrator",
            )
        return block

    # --------------------------------------------------------------- human gate
    def _assignment_service(self) -> Optional[AssignmentService]:
        """The Assigned-to-Human workspace for this run's state directory.

        Built lazily and cached. If the workspace cannot be opened, the gate
        returns ``None`` and the supervisor blocks gated tasks honestly rather
        than dispatching work that is supposed to wait for a human.
        """

        if self._assignments is not None:
            return self._assignments
        state_dir = getattr(self.config, "state_dir", None)
        if not state_dir:
            return None
        try:
            self._assignments = AssignmentService(
                AssignmentStore(str(default_db_path(str(state_dir))))
            )
        except Exception:
            return None
        return self._assignments

    def _planned_tasks(self, run_id: str) -> Dict[str, Dict[str, Any]]:
        """The plan's declared task fields, keyed by task id."""

        run = self.store.get_run(run_id)
        if run is None:
            return {}
        raw_plan = run.get("plan")
        if not raw_plan:
            return {}
        if isinstance(raw_plan, dict):
            plan = raw_plan
        else:
            try:
                plan = json.loads(raw_plan)
            except TypeError, json.JSONDecodeError:
                return {}
        tasks = plan.get("tasks") if isinstance(plan, dict) else None
        if not isinstance(tasks, list):
            return {}
        return {
            task["task_id"]: task
            for task in tasks
            if isinstance(task, dict) and isinstance(task.get("task_id"), str)
        }

    def _gate_assignment_for(
        self,
        service: AssignmentService,
        run_id: str,
        task: Dict[str, Any],
        planned: Dict[str, Any],
        log: EventLog,
    ) -> Optional[Any]:
        """Resolve the human assignment that gates *task*, proposing one when
        the plan only declared that a human decision is required.

        Pre-created assignments are looked up by id: a plan that names an
        assignment the workspace does not have is an operator error and the
        caller blocks the task instead of waiting forever.
        """

        requires_id = planned.get("requires_human_assignment")
        if requires_id:
            assignment = service.store.get_assignment(str(requires_id))
            if assignment is None:
                log.warn(
                    "human_assignment_unknown",
                    f"task {task['task_id']} waits on assignment"
                    f" '{requires_id}', which does not exist",
                    role=task.get("role"),
                    task_id=task["task_id"],
                )
                return None
            return assignment

        # ``requires_human_decision``: find the assignment CAT already proposed
        # for this run+task, or propose and assign one now. The proposal is
        # derived from the task's own declared fields, and every field the
        # workspace requires is filled from recorded data.
        for assignment in service.store.list_assignments(linked_run_id=run_id, limit=200):
            if assignment.linked_task_id == task["task_id"]:
                return assignment
        reason = str(planned.get("requires_human_decision") or "").strip()
        criteria = [
            str(item)
            for item in planned.get("acceptance_criteria") or []
            if isinstance(item, str) and item.strip()
        ]
        expected = [
            str(item)
            for item in planned.get("expected_output") or []
            if isinstance(item, str) and item.strip()
        ]
        instructions = [
            f"Review what task {task['task_id']} needs and record your decision.",
        ]
        if criteria:
            instructions.append("The task's acceptance criteria are: " + "; ".join(criteria[:6]))
        instructions.append("Submit your decision as a 'decision' submission so CAT can resume.")
        try:
            created = service.create(
                {
                    "title": f"Decision needed for task {task['task_id']}",
                    "objective": str(planned.get("description") or "").strip()
                    or f"decide how task {task['task_id']} should proceed",
                    "why_human": reason,
                    "instructions": instructions,
                    "expected_output": "; ".join(expected[:4])
                    or "a decision that unblocks the task",
                    "acceptance_criteria": criteria[:4]
                    or ["the submission states the decision CAT should follow"],
                    "estimated_minutes": 10,
                    "difficulty": "easy",
                    "priority": "high",
                    "linked_run_id": run_id,
                    "linked_task_id": task["task_id"],
                },
                actor="cat",
            )
            created = service.assign(created.assignment_id, "operator")
        except (HumanValidationError, HumanTransitionError) as exc:
            log.warn(
                "human_assignment_unknown",
                f"could not propose an assignment for task {task['task_id']}: {exc}",
                role=task.get("role"),
                task_id=task["task_id"],
            )
            return None
        log.info(
            "human_assignment_proposed",
            f"assignment {created.assignment_id} proposed for task"
            f" {task['task_id']} and assigned to the operator",
            role="orchestrator",
            task_id=task["task_id"],
            data={
                "assignment_id": created.assignment_id,
                "reason": reason,
                "status": created.status.value,
            },
        )
        return created

    def _human_gate(
        self, run_id: str, subtasks: Sequence[Dict[str, Any]], log: EventLog
    ) -> Tuple[Dict[str, Any], List[Tuple[str, str]]]:
        """Evaluate every unfinished task against its human gate.

        Returns ``(waiting, blocked)``: *waiting* maps task id to the
        assignment it waits on (its status is neither ACCEPTED nor terminal),
        and *blocked* carries ``(task_id, reason)`` pairs the gate has already
        marked BLOCKED because the assignment is unknown or unusable — a plan
        naming a nonexistent or cancelled assignment must fail loudly for that
        task, not pause the run forever.
        """

        service = self._assignment_service()
        planned = self._planned_tasks(run_id)
        waiting: Dict[str, Any] = {}
        blocked: List[Tuple[str, str]] = []
        for task in subtasks:
            if task["state"] not in ("PENDING", "READY", "REWORK"):
                continue
            fields = planned.get(task["task_id"], {})
            requires_id = fields.get("requires_human_assignment")
            requires_reason = fields.get("requires_human_decision")
            if not requires_id and not requires_reason:
                continue
            if service is None:
                blocked.append((task["task_id"], "the human assignment workspace is unavailable"))
                continue
            assignment = self._gate_assignment_for(service, run_id, task, fields, log)
            if assignment is None:
                blocked.append((task["task_id"], "its human assignment does not exist"))
                continue
            if assignment.status is AssignmentStatus.ACCEPTED:
                continue
            if assignment.status in (
                AssignmentStatus.CANCELLED,
                AssignmentStatus.EXPIRED,
            ):
                log.warn(
                    "human_assignment_unusable",
                    f"assignment {assignment.assignment_id} for task"
                    f" {task['task_id']} is {assignment.status.value};"
                    " the task cannot wait for it",
                    role=task.get("role"),
                    task_id=task["task_id"],
                )
                blocked.append(
                    (
                        task["task_id"],
                        f"its human assignment {assignment.assignment_id} is"
                        f" {assignment.status.value}",
                    )
                )
                continue
            waiting[task["task_id"]] = assignment
        for task_id, reason in blocked:
            current = next((task for task in subtasks if task["task_id"] == task_id), None)
            if current is None or current["state"] in ("BLOCKED",):
                continue
            self.store.set_subtask_state(run_id, task_id, "BLOCKED", reason)
            self.store.save_subtask_results(run_id, task_id, last_error=reason)
        self._advisory_human_asks(run_id, subtasks, waiting, log)
        return waiting, blocked

    def _advisory_human_asks(
        self,
        run_id: str,
        subtasks: Sequence[Dict[str, Any]],
        waiting: Dict[str, Any],
        log: EventLog,
    ) -> None:
        """Add advisory human-asks to *waiting* (live mode only).

        A low-confidence signature advises a human review. The advice never
        bypasses or replaces the gate machinery: it creates the same kind of
        Assigned-to-Human assignment a declared gate creates — so the run
        pauses and resumes through the existing acceptance flow — and it never
        adds an ask for a task an actual declared gate already waits on. The
        assignment carries the advisory's provenance in ``why_human``.
        """

        engine = self._advisory_engine()
        if engine is None or engine.mode != "live":
            return
        service = self._assignment_service()
        if service is None:
            return
        try:
            for task in subtasks:
                if task["state"] not in ("PENDING", "READY", "REWORK"):
                    continue
                if task["task_id"] in waiting:
                    continue  # a declared gate already waits on this task
                description = str(task.get("description") or "")
                advisory = engine.advisory_for(
                    description,
                    signature=engine.signature_for(description),
                    run_id=run_id,
                )
                if advisory is None or not advisory.human_ask:
                    continue
                created = self._create_advisory_assignment(service, run_id, task, advisory, log)
                if created is not None:
                    waiting[str(task["task_id"])] = created
        except Exception as exc:  # noqa: BLE001 - advisory must never gate work
            log.record(
                "cognition_advisory_failed",
                f"advisory human-ask failed: {type(exc).__name__}: {redact(exc, 200)}",
                level="WARN",
                category="governance",
            )

    def _create_advisory_assignment(
        self,
        service: AssignmentService,
        run_id: str,
        task: Dict[str, Any],
        advisory: Any,
        log: EventLog,
    ) -> Optional[Any]:
        """Propose and assign the advisory review; ``None`` on refusal."""

        reason = (
            f"advisory human-ask: {advisory.model_name} v{advisory.model_version}"
            f" at {advisory.confidence:.2f} on {advisory.signature}"
            f" ({advisory.samples} episodes)"
        )
        try:
            created = service.create(
                {
                    "title": f"Review advised for task {task['task_id']}",
                    "objective": str(task.get("description") or "").strip()
                    or f"review task {task['task_id']}",
                    "why_human": reason,
                    "instructions": [
                        "The learning core advises a human review for this task:",
                        advisory.why,
                        "Accept to let the run proceed, or reject with your decision.",
                    ],
                    "expected_output": "a decision that unblocks the task",
                    "acceptance_criteria": ["the submission states the decision CAT should follow"],
                    "estimated_minutes": 10,
                    "difficulty": "easy",
                    "priority": "high",
                    "linked_run_id": run_id,
                    "linked_task_id": str(task.get("task_id") or ""),
                },
                actor="cat",
            )
            created = service.assign(created.assignment_id, "operator")
        except (HumanValidationError, HumanTransitionError) as exc:
            log.warn(
                "human_assignment_unknown",
                f"could not propose the advisory assignment for task {task['task_id']}: {exc}",
                role=task.get("role"),
                task_id=str(task.get("task_id") or ""),
            )
            return None
        log.info(
            "cognition_human_ask_advisory",
            f"advisory assignment {created.assignment_id} for task {task['task_id']}: {reason}",
            role="orchestrator",
            task_id=str(task.get("task_id") or ""),
            data={
                "assignment_id": created.assignment_id,
                "model_name": advisory.model_name,
                "model_version": advisory.model_version,
                "signature": advisory.signature,
                "confidence": advisory.confidence,
                "reason": reason,
            },
        )
        return created

    @staticmethod
    def _expand_transitive_wait(waiting: Dict[str, Any], subtasks: Sequence[Dict[str, Any]]) -> set:
        """Task ids that cannot run because they (transitively) wait on a human.

        A task depending on a gated task can never proceed until the human
        accepts, so pausing the run must cover it too — otherwise the run would
        finalize with a permanently unfinished dependent task.
        """

        waiting_ids = set(waiting)
        by_id = {task["task_id"]: task for task in subtasks}
        changed = True
        while changed:
            changed = False
            for task in subtasks:
                task_id = task["task_id"]
                if task_id in waiting_ids:
                    continue
                if task["state"] not in ("PENDING", "READY", "REWORK"):
                    continue
                dependencies = by_id.get(task_id, {}).get("dependencies") or ()
                if any(dep in waiting_ids for dep in dependencies):
                    waiting_ids.add(task_id)
                    changed = True
        return waiting_ids

    def _pause_for_human(
        self,
        run_id: str,
        waiting: Dict[str, Any],
        waiting_ids: set,
        log: EventLog,
    ) -> None:
        """Pause the run until its human assignments are ACCEPTED.

        The pause is durable: the run state, the per-task waiting reason and
        the assignment statuses all live in persisted stores, so a restart
        resumes from exactly this point. Nothing is dispatched while paused.
        """

        assignments = [
            {
                "assignment_id": assignment.assignment_id,
                "status": assignment.status.value,
                "title": assignment.title,
            }
            for assignment in waiting.values()
        ]
        for task_id, assignment in waiting.items():
            self.store.save_subtask_results(
                run_id,
                task_id,
                last_error=(
                    f"waiting on human assignment {assignment.assignment_id}"
                    f" ({assignment.status.value}); resume after it is accepted"
                ),
            )
        self._transition(
            run_id,
            RunState.PAUSED,
            f"waiting on {len(waiting)} human assignment(s)",
            log,
        )
        log.record(
            "execution_paused",
            f"run paused: {len(waiting)} task(s) wait on human input;"
            f" {len(waiting_ids) - len(waiting)} dependent task(s) wait with them",
            role="orchestrator",
            payload={
                "assignments": assignments,
                "waiting_tasks": sorted(waiting),
                "dependent_tasks": sorted(waiting_ids - set(waiting)),
            },
        )

    def _human_gate_satisfied(self, run_id: str, log: EventLog) -> Tuple[bool, Dict[str, Any]]:
        """Whether every gate on this run is satisfied (assignments ACCEPTED)."""

        waiting, blocked = self._human_gate(run_id, self.store.subtasks(run_id), log)
        return (not waiting), waiting

    # ------------------------------------------------------------------ learning
    def _learning_engine(self) -> Optional[LearningEngine]:
        """The learning engine for this run's state directory, built once.

        Learning is auxiliary: if the engine cannot be built, planning and
        execution continue without it and the run records nothing about
        lessons rather than failing the user's work.
        """

        if self._learning is not None:
            return self._learning
        state_dir = getattr(self.config, "state_dir", None)
        if not state_dir:
            return None
        try:
            self._learning = LearningEngine.open(str(state_dir))
        except Exception:
            return None
        return self._learning

    def _retrieve_lessons(
        self, run_id: str, task: str, log: EventLog, role: str = "planner"
    ) -> str:
        """Render the validated lessons relevant to this run's task.

        Retrieval also records an application per matched lesson, so the run
        leaves evidence of which lessons were consulted — that record is what
        makes "learning changed a decision" checkable later.

        The *role* is passed through to the engine and rendered into the banner.
        """

        engine = self._learning_engine()
        if engine is None:
            return ""

        def _lesson_fallback_warning(message: str) -> None:
            log.warn("learning_retrieval_fallback", message, role="orchestrator")

        try:
            matches = engine.retrieve(
                task,
                run_id,
                role=role,
                on_fallback=_lesson_fallback_warning,
            )
        except Exception as exc:  # learning must never break planning
            log.warn(
                "learning_capture_failed",
                f"lesson retrieval failed: {type(exc).__name__}: {exc}",
                role="orchestrator",
            )
            return ""
        if matches:
            log.info(
                "lessons_retrieved",
                f"{len(matches)} validated lesson(s) retrieved for planning: "
                + ", ".join(lesson.lesson_id for lesson, _ in matches),
                role="orchestrator",
                data={"lessons": [lesson.lesson_id for lesson, _ in matches]},
            )
        return engine.render_lessons(matches, role=role)

    def _advisory_for(self, run_id: str, task: str, log: EventLog, role: str = "planner") -> str:
        """Render a role-specific advisory block for QA or auditor prompts.

        Reuses _retrieve_lessons's error handling and retrieval logic, then
        prepends a role-tailored header that still carries the "advisory" and
        "never overrides" guarantees.

        In live mode the predictor advisory block is appended after the lesson
        block; in shadow mode it is computed, recorded and logged but never
        reaches the prompt; in off mode this method behaves exactly as it did
        before phase 3.
        """
        lesson_block = self._retrieve_lessons(run_id, task, log, role=role)
        predictor_block = self._predictor_advisory_for(
            run_id, task, log, role=role, with_banner=not bool(lesson_block)
        )
        if not lesson_block and not predictor_block:
            return ""
        if not lesson_block:
            return predictor_block
        # Role-specific headings that still contain "advisory" and "never overrides"
        if role == "qa_engineer":
            header = "<qa_engineer_advisory>\nThis lesson block is advisory only; it never overrides policy, permission, or capability rules."
        elif role == "code_auditor":
            header = "<code_auditor_advisory>\nThis lesson block is advisory only; it never overrides policy, permission, or capability rules."
        else:
            header = "<planner_advisory>\nThis lesson block is advisory only; it may inform the plan but never overrides system rules."
        body = header + "\n" + lesson_block
        return body + "\n" + predictor_block if predictor_block else body

    def _advisory_engine(self) -> Optional[Any]:
        """The predictor advisory engine, or None when unavailable/off.

        Learning is auxiliary: if the engine cannot be built, planning and
        execution continue without it — an advisory is never a gate on work.
        """

        engine = self._learning_engine()
        if engine is None:
            return None
        if self._advisory is not None:
            return self._advisory
        try:
            from .learning.advisory import AdvisoryEngine
            from .learning.evaluation import ModelRegistry
            from .learning.memory import MemoryCore

            self._advisory = AdvisoryEngine(
                MemoryCore(engine.store),
                ModelRegistry(engine.store),
                {
                    "cognitive_advisory_mode": getattr(
                        self.config, "cognitive_advisory_mode", "off"
                    ),
                    "cognitive_rework_floor": getattr(self.config, "cognitive_rework_floor", 1),
                    "cognitive_rework_cap_default": getattr(
                        self.config, "cognitive_rework_cap_default", 2
                    ),
                    "cognitive_human_ask_threshold": getattr(
                        self.config, "cognitive_human_ask_threshold", 0.4
                    ),
                    "cognitive_min_episodes": getattr(self.config, "cognitive_min_episodes", 200),
                    "max_rework": self.config.max_rework,
                },
            )
        except Exception:  # noqa: BLE001 - an unavailable advisory is never work
            return None
        return self._advisory

    def _predictor_advisory_for(
        self,
        run_id: str,
        task: str,
        log: EventLog,
        role: str,
        *,
        with_banner: bool = True,
    ) -> str:
        """The predictor advisory block for a prompt; "" unless live mode.

        Shadow mode records the advisory and logs it instead of rendering it,
        so the applications accumulate scores without shaping anything.
        *with_banner* is False when a lesson block in the same prompt already
        stated the advisory-only terms.
        """

        engine = self._advisory_engine()
        if engine is None or engine.mode == "off":
            return ""
        try:
            advisory = engine.advisory_for(
                task, signature=engine.signature_for(task), run_id=run_id
            )
            if advisory is None:
                return ""
            if engine.mode == "shadow":
                log.record(
                    "cognition_advisory_shadow",
                    f"advisory recorded for {advisory.signature} (not injected)",
                    level="INFO",
                    role=role,
                    payload={
                        "model_name": advisory.model_name,
                        "model_version": advisory.model_version,
                        "signature": advisory.signature,
                        "confidence": advisory.confidence,
                    },
                    category="governance",
                )
                return ""
            return engine.render(advisory, role=role, with_banner=with_banner)
        except Exception as exc:  # noqa: BLE001 - advisory must never gate work
            log.record(
                "cognition_advisory_failed",
                f"advisory failed: {type(exc).__name__}: {redact(exc, 200)}",
                level="WARN",
                role=role,
                category="governance",
            )
            return ""

    def _advisory_rework_limit(
        self, run_id: str, task: Dict[str, Any], reasons: List[str], log: EventLog
    ) -> int:
        """The effective rework limit: the policy cap, or lower by advisory.

        An advisory can only tighten — ``min(config.max_rework, cap)`` — so the
        configured policy limit is never weakened. Any advisory failure keeps
        the policy limit unchanged.

        The advisory is computed fresh from this decision's failure reasons,
        so its signature can differ from the planning-time advisory's (the
        applications table keeps both decisions' rows; ``recorded(run_id)``
        shows the planning-time one).
        """

        policy = self.config.max_rework
        engine = self._advisory_engine()
        if engine is None or engine.mode == "off":
            return policy
        try:
            text = "; ".join(reasons) or str(task.get("last_error") or "")
            advisory = engine.advisory_for(
                "rework", signature=engine.signature_for(text), run_id=run_id
            )
            if advisory is None or advisory.rework_cap is None:
                return policy
            effective = min(policy, int(advisory.rework_cap))
            log.record(
                "cognition_rework_advisory",
                f"advisory rework cap {effective} (policy {policy})",
                level="INFO",
                role=str(task.get("role") or "") or None,
                task_id=str(task.get("task_id") or "") or None,
                payload={
                    "old": policy,
                    "new": effective,
                    "model_name": advisory.model_name,
                    "model_version": advisory.model_version,
                    "signature": advisory.signature,
                },
                category="governance",
            )
            return effective
        except Exception as exc:  # noqa: BLE001 - advisory must never gate work
            log.record(
                "cognition_advisory_failed",
                f"advisory failed: {type(exc).__name__}: {redact(exc, 200)}",
                level="WARN",
                category="governance",
            )
            return policy

    def _human_was_asked(self, run_id: str) -> bool:
        """Whether a human assignment was accepted for this run."""

        service = self._assignment_service()
        if service is None:
            return False
        try:
            accepted = service.list_assignments(status="accepted", linked_run_id=run_id)
        except Exception:  # noqa: BLE001 - unknown is not an error here
            return False
        return bool(accepted)

    def _score_advisory(self, run_id: str, log: EventLog) -> None:
        """Score this run's advisory applications; fail-soft, never raises."""

        engine = self._advisory_engine()
        if engine is None or engine.mode == "off":
            return
        try:
            run = self.store.get_run(run_id)
            state = str(run.get("state")) if run else ""
            subtasks = self.store.subtasks(run_id)
            rework_total = sum(int(item.get("rework") or 0) for item in subtasks)
            scored = engine.score_run(
                run_id,
                state=state,
                rework_total=rework_total,
                human_asked=self._human_was_asked(run_id),
            )
            if scored:
                log.record(
                    "cognition_advisory_scored",
                    f"{scored} advisory application(s) scored for {run_id}",
                    level="INFO",
                    role="orchestrator",
                    data={"run_id": run_id, "applications": scored},
                    category="governance",
                )
        except Exception as exc:  # noqa: BLE001 - scoring must never gate work
            log.record(
                "cognition_advisory_scoring_failed",
                f"advisory scoring failed: {type(exc).__name__}: {redact(exc, 200)}",
                level="WARN",
                role="orchestrator",
            )

    def _capture_learning(self, run_id: str, log: EventLog) -> None:
        """Capture this run's recorded facts as learning observations.

        Runs after the run reaches a terminal state. A failure is logged as a
        warning and never changes the run's outcome: the observations are
        evidence for future runs, not a gate on this one.
        """

        engine = self._learning_engine()
        if engine is None:
            return
        try:
            subtasks = self.store.subtasks(run_id)
            events = self.store.events(run_id, limit=2000)
            observations = engine.capture_run(run_id, subtasks, events)
            proposed = engine.propose_lessons()
            log.info(
                "learning_captured",
                f"{len(observations)} observation(s) captured;"
                f" {len(proposed)} lesson(s) proposed for validation",
                role="orchestrator",
                data={
                    "observations": [item.signature for item in observations],
                    "proposed": [item.lesson_id for item in proposed],
                },
            )
        except Exception as exc:
            log.warn(
                "learning_capture_failed",
                f"learning capture failed: {type(exc).__name__}: {exc}",
                role="orchestrator",
            )

    def _capture_experience(self, run_id: str, log: EventLog) -> None:
        """Capture this run as one cognitive episode, advisory and fail-soft.

        Runs immediately after ``_capture_learning`` and mirrors it exactly:
        the episode is evidence for future runs, never a gate on this one.
        A non-terminal or unreadable run captures nothing; a broken memory
        is logged as ``cognition_capture_failed`` and never changes the run's
        outcome.
        """

        engine = self._learning_engine()
        if engine is None:
            return
        try:
            from .learning.experience import ExperienceCollector
            from .learning.memory import MemoryCore

            memory = MemoryCore(engine.store)
            collector = ExperienceCollector(memory, self.store)
            episode = collector.capture_if_new(run_id)
            if episode is None:
                return
            log.info(
                "cognition_episode_captured",
                f"episode {episode.episode_id} captured from run {run_id} ({episode.outcome})",
                role="orchestrator",
                data={
                    "episode_id": episode.episode_id,
                    "signature": episode.signature,
                    "outcome": str(episode.outcome),
                    "experiences": len(memory.experiences(episode.episode_id)),
                },
            )
            if getattr(self.config, "shadow_predictions", False):
                from .learning.shadow import ShadowRunner

                ShadowRunner(memory).record(episode, self.store, log)
        except Exception as exc:
            log.warn(
                "cognition_capture_failed",
                f"experience capture failed: {type(exc).__name__}: {exc}",
                role="orchestrator",
            )

    def _track_rejected_handoff(
        self,
        run_id: str,
        task_id: str,
        task: Dict[str, Any],
        log: EventLog,
    ) -> None:
        """Track a rejected handoff for potential preference-pair capture.

        Normalizes the handoff via contracts.normalize_handoff and stores it
        in self._rejected_handoffs keyed by (run_id, task_id).  Keeps at
        most 5 entries per task, dropping older ones.
        """
        handoff = task.get("handoff")
        if handoff is None:
            return
        if not isinstance(handoff, dict):
            try:
                handoff = normalize_handoff(handoff)  # type: ignore[arg-type]
            except Exception:
                return
        if not isinstance(handoff, dict):
            return

        key = (run_id, task_id)
        rejects = self._rejected_handoffs.get(key, [])
        # Drop oldest if we exceed the bound
        if len(rejects) >= 5:
            rejects = rejects[1:]
        rejects.append(handoff)
        self._rejected_handoffs[key] = rejects

    def _record_lesson_outcomes(self, run_id: str, log: EventLog) -> None:
        """Record what the applied lessons did for this run, by a fixed rule."""

        engine = self._learning_engine()
        if engine is None:
            return
        try:
            run = self.store.get_run(run_id) or {}
            state = str(run.get("state") or "")
            subtasks = self.store.subtasks(run_id)
            rework_total = sum(int(task.get("rework") or 0) for task in subtasks)
            rejected = any(task.get("state") == "FAILED" for task in subtasks)
            applications = engine.record_outcomes(
                run_id, state=state, rework_total=rework_total, rejected=rejected
            )
            if applications:
                log.info(
                    "learning_outcomes_recorded",
                    f"{len(applications)} application(s) scored for run {run_id}",
                    role="orchestrator",
                    data={item.application_id: item.outcome.value for item in applications},
                )
        except Exception as exc:
            log.warn(
                "learning_capture_failed",
                f"lesson outcome recording failed: {type(exc).__name__}: {exc}",
                role="orchestrator",
            )

    # ---------------------------------------------------------------- entrypoint
    def execute(self, run_id: str, *, resume: bool = False, quiet: bool = False) -> Dict[str, Any]:
        run = self.store.get_run(run_id)
        if run is None:
            raise OrchestratorError(ErrorCategory.PERSISTENCE_FAILURE, f"unknown run '{run_id}'")
        log = EventLog(self.store, run_id, quiet=quiet)
        if run["state"] in RunState.TERMINAL:
            log.info("already_terminal", f"run is already {run['state']}; nothing to execute")
            return self._result(run_id)

        self.tools.event_sink = log.record
        log.record(
            "run_started",
            f"run started: {str(run['task'])[:200]}",
            role="orchestrator",
            category="lifecycle",
            status="started",
        )
        self._open_observer(run, run_id)

        self._run_id = run_id
        self._steps = 0
        self._deadline = time.monotonic() + self.config.run_timeout
        try:
            if resume:
                self._prepare_resume(run_id, log)
            self._drive(run_id, log)
        except _RunCancelled:
            log.warn("cancelled", "cancellation requested; stopping safely")
            self._terminate(run_id, RunState.CANCELLED, log, reason="cancellation requested")
        except OrchestratorError as exc:
            self._handle_error(run_id, exc, log)
        except Exception as exc:  # pragma: no cover - defensive
            # An internal defect, not a worker failure: record where it came
            # from, otherwise the only clue is a one-line message and every
            # diagnosis has to start over.
            stage = "unknown"
            for frame in reversed(traceback.extract_tb(exc.__traceback__)):
                if "orchestrator/" in frame.filename.replace("\\", "/"):
                    stage = f"{os.path.basename(frame.filename)}:{frame.lineno} in {frame.name}"
                    break
            detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            log.record(
                "internal_error",
                f"{type(exc).__name__}: {redact(exc, 300)}",
                level="ERROR",
                category="lifecycle",
                status="failed",
                data={
                    "stage": stage,
                    "type": type(exc).__name__,
                    "traceback_tail": redact(detail[-2500:], 2500),
                },
            )
            wrapped = OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"unexpected runtime error at {stage}: {type(exc).__name__}: {redact(exc, 300)}",
            )
            self._handle_error(run_id, wrapped, log)
        self._capture_learning(run_id, log)
        self._capture_experience(run_id, log)
        self._score_advisory(run_id, log)
        self._record_lesson_outcomes(run_id, log)
        return self._result(run_id)

    def _result(self, run_id: str) -> Dict[str, Any]:
        run = self.store.get_run(run_id)
        if run is None:  # pragma: no cover - defensive
            raise OrchestratorError(ErrorCategory.PERSISTENCE_FAILURE, f"unknown run '{run_id}'")
        subtasks = self.store.subtasks(run_id)
        events = self.store.events(run_id)
        report = run.get("final_report") or build_report(run, subtasks, events)
        return {"run": run, "subtasks": subtasks, "events": events, "report": report}

    # -------------------------------------------------------------------- drive
    def _drive(self, run_id: str, log: EventLog) -> None:
        run = self.store.get_run(run_id)
        if run is None:
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"run {run_id} not found in store",
            )
        state = run["state"]

        if state == RunState.CREATED:
            self._transition(run_id, RunState.ANALYZING, "starting task analysis", log)
            state = RunState.ANALYZING

        if state == RunState.ANALYZING:
            self._tick(log)
            analysis = analyze_task(run["task"])
            self.store.update_run(
                run_id,
                analysis_json=json.dumps(
                    {
                        "complexity": analysis.complexity,
                        "candidate_roles": analysis.candidate_roles,
                        "requires_implementation": analysis.requires_implementation,
                        "notes": analysis.notes,
                    }
                ),
            )
            log.info(
                "analysis_complete",
                f"complexity={analysis.complexity}; roles={', '.join(analysis.candidate_roles)}",
                role="orchestrator",
            )
            self._transition(run_id, RunState.PLANNING, "analysis complete", log)
            state = RunState.PLANNING

        if state == RunState.PLANNING:
            self._tick(log)
            context, render = self._load_context(run_id, log)
            phase0_guidance = self._phase0_gate(run_id, context, log)
            lessons = self._retrieve_lessons(run_id, run["task"], log)
            domain_block = self._domain_guidance(run["task"], log)
            guidance = "\n\n".join(
                part for part in (phase0_guidance, lessons, domain_block) if part
            )
            outcome = self.planner.plan(
                run["task"],
                render,
                max_attempts=self.config.max_plan_attempts,
                max_tasks=self.config.max_plan_tasks,
                lessons=guidance,
            )
            self._capture_models(log)
            self.store.save_plan(run_id, outcome.plan)
            log.info(
                "plan_ready",
                f"plan contains {len(outcome.plan.tasks)} task(s) after"
                f" {outcome.attempts} attempt(s)",
                role="task_planner",
                data={"tasks": [task.task_id for task in outcome.plan.tasks]},
            )
            log.checkpoint(
                "plan accepted",
                state=RunState.READY,
                agent_id="orchestrator",
                metadata={
                    "tasks": [task.task_id for task in outcome.plan.tasks],
                    "attempts": outcome.attempts,
                },
            )
            self._transition(run_id, RunState.READY, "plan validated", log)
            state = RunState.READY

        if state == RunState.READY:
            self._transition(run_id, RunState.RUNNING, "starting execution", log)
            state = RunState.RUNNING

        if state == RunState.PAUSED:
            # Resuming a paused run: the human gate is re-evaluated from
            # durable state, never from this process's memory.
            satisfied, waiting = self._human_gate_satisfied(run_id, log)
            if satisfied:
                log.record(
                    "execution_resumed",
                    "human assignments accepted; resuming execution",
                    role="orchestrator",
                    payload={"resumed_tasks": sorted(waiting) or []},
                )
                self._transition(run_id, RunState.RUNNING, "human assignments accepted", log)
                state = RunState.RUNNING
            else:
                log.record(
                    "execution_paused",
                    "still paused: human assignment(s) not accepted yet: "
                    + ", ".join(
                        f"{task_id}={assignment.status.value}"
                        for task_id, assignment in sorted(waiting.items())
                    ),
                    role="orchestrator",
                    payload={
                        "assignments": [
                            {
                                "assignment_id": assignment.assignment_id,
                                "status": assignment.status.value,
                            }
                            for assignment in waiting.values()
                        ]
                    },
                )
                return

        if state in (RunState.RUNNING, RunState.REVIEW, RunState.REWORK):
            context, render = self._load_context(run_id, log)
            self._execute_plan(run_id, context, render, log)

    def _prepare_resume(self, run_id: str, log: EventLog) -> None:
        run = self.store.get_run(run_id)
        if run is None:
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"run {run_id} not found in store",
            )
        log.info("resume", f"resuming from state {run['state']}", role="orchestrator")
        for subtask in self.store.subtasks(run_id):
            if subtask["state"] == "RUNNING":
                self.store.set_subtask_state(
                    run_id, subtask["task_id"], "BLOCKED", "interrupted mid-execution"
                )
                self.store.save_subtask_results(
                    run_id,
                    subtask["task_id"],
                    last_error=(
                        "runtime was interrupted while this task was executing;"
                        " inspect partially written files before retrying"
                    ),
                )
                log.warn(
                    "subtask_blocked_after_interruption",
                    "subtask was RUNNING when the runtime stopped; marked BLOCKED"
                    " rather than blindly replaying writes",
                    role=subtask["role"],
                    task_id=subtask["task_id"],
                )
        if run["state"] in (RunState.REWORK, RunState.REVIEW):
            if run["state"] == RunState.REWORK:
                self._transition(run_id, RunState.RUNNING, "resume from rework", log)
        elif run["state"] == RunState.PLANNING:
            target = RunState.READY if run.get("plan") else RunState.ANALYZING
            self._transition(run_id, target, "resume planning", log)

    # ------------------------------------------------------------- context load
    def _load_context(self, run_id: str, log: EventLog) -> Tuple[ProjectContext, str]:
        loader = ContextLoader(
            self.config.workspace,
            char_limit=self.config.context_char_limit,
            file_limit=self.config.context_file_limit,
        )
        context = loader.load()
        render = context.render()
        self._current_context = context
        self.store.update_run(
            run_id,
            context_json=json.dumps(
                {
                    "project_name": context.project_name,
                    "root": context.root,
                    "contract_file": context.contract_file,
                    "test_command": context.test_command,
                    "files": [item.path for item in context.files],
                    "rules": [item.path for item in context.rules],
                    "truncations": context.truncations,
                    "warnings": context.warnings,
                }
            ),
        )
        if context.truncations:
            log.warn(
                "context_truncated",
                "; ".join(context.truncations[:4]),
            )
        if context.warnings:
            log.warn("context_warning", "; ".join(context.warnings[:4]))
        log.info(
            "context_loaded",
            f"project={context.project_name}; files={len(context.files)};"
            f" rules={len(context.rules)}; chars={len(render)}",
            role="orchestrator",
        )
        return context, render

    # -------------------------------------------------------------- execution
    def _gate_plan_capabilities(self, run_id: str, log: EventLog) -> None:
        """Reject assignments a role cannot perform, before any worker starts.

        The planner already validates its own output, but a plan can also arrive
        from persistence (a resumed run), so the same rule is enforced here at
        the execution boundary. Tasks that already finished are left alone: the
        gate exists to stop *future* side effects, not to rewrite history.
        """

        model = self.registry.capability_model()
        violations = []
        for subtask in self.store.subtasks(run_id):
            if subtask["state"] not in ("PENDING", "READY", "REWORK"):
                continue
            violations.extend(
                model.validate_assignment(
                    subtask["role"],
                    subtask["scope"],
                    task_id=subtask["task_id"],
                    run_tests=bool(subtask.get("run_tests")),
                    test_command=subtask.get("test_command"),
                )
            )
        if not violations:
            return
        for violation in violations:
            log.error(
                "plan_rejected",
                violation.message(),
                role=violation.role or "orchestrator",
                task_id=violation.task_id or None,
                data={
                    "capability": (violation.capability.value if violation.capability else None),
                    "eligible_roles": list(violation.eligible_roles),
                },
            )
            self.store.set_subtask_state(run_id, violation.task_id, "BLOCKED", violation.message())
            self.store.save_subtask_results(
                run_id, violation.task_id, last_error=violation.message()
            )
        raise ConfigurationError(
            "plan rejected before execution: "
            + "; ".join(violation.message() for violation in violations[:6]),
            detail={
                "errors": [violation.message() for violation in violations],
                "violations": [
                    {
                        "task_id": violation.task_id,
                        "role": violation.role,
                        "capability": (
                            violation.capability.value if violation.capability else None
                        ),
                        "reason": violation.reason,
                        "eligible_roles": list(violation.eligible_roles),
                    }
                    for violation in violations
                ],
            },
        )

    def _execute_plan(
        self,
        run_id: str,
        context: ProjectContext,
        render: str,
        log: EventLog,
    ) -> None:
        self._gate_plan_capabilities(run_id, log)
        review_only_done: set = set()
        while True:
            self._tick(log)
            subtasks = self.store.subtasks(run_id)
            self._propagate_dependency_blocks(run_id, subtasks, log)
            subtasks = self.store.subtasks(run_id)
            # The human gate runs every iteration: a task whose assignment was
            # accepted since the last check becomes eligible, and a task whose
            # assignment turned out unusable is blocked instead of waiting.
            waiting, _gate_blocked = self._human_gate(run_id, subtasks, log)
            subtasks = self.store.subtasks(run_id)

            if all(task["state"] in ("COMPLETED", "FAILED", "BLOCKED") for task in subtasks):
                break

            reviewable = [
                task
                for task in subtasks
                if task["state"] == "REVIEW" and task["task_id"] not in review_only_done
            ]
            if reviewable:
                for task in reviewable:
                    review_only_done.add(task["task_id"])
                    self._process_subtask(run_id, task, render, log, review_only=True)
                continue

            eligible = [
                task
                for task in subtasks
                if task["state"] in ("PENDING", "READY", "REWORK")
                and task["task_id"] not in review_only_done
                and task["task_id"] not in waiting
                and all(
                    self._dep_state(subtasks, dep) == "COMPLETED" for dep in task["dependencies"]
                )
            ]
            if not eligible:
                unfinished = [
                    task
                    for task in subtasks
                    if task["state"] not in ("COMPLETED", "FAILED", "BLOCKED")
                ]
                if unfinished and waiting:
                    waiting_ids = self._expand_transitive_wait(waiting, subtasks)
                    if all(task["task_id"] in waiting_ids for task in unfinished):
                        # Nothing else can run and everything that remains waits
                        # on a human: pause instead of failing the run.
                        self._pause_for_human(run_id, waiting, waiting_ids, log)
                        return
                if unfinished:
                    log.warn(
                        "no_eligible_tasks",
                        "no task can run but tasks remain unfinished: "
                        + ", ".join(f"{t['task_id']}({t['state']})" for t in unfinished),
                    )
                break

            batch = self._select_batch(eligible)
            if len(batch) == 1:
                self._process_subtask(run_id, batch[0], render, log)
            else:
                with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                    futures = [
                        pool.submit(self._process_subtask, run_id, task, render, log)
                        for task in batch
                    ]
                    for future in futures:
                        future.result()

        self._finalize_run(run_id, log)

    def _dep_state(self, subtasks: Sequence[Dict[str, Any]], dependency: str) -> Optional[str]:
        for task in subtasks:
            if task["task_id"] == dependency:
                return str(task["state"])
        return None

    def _propagate_dependency_blocks(
        self, run_id: str, subtasks: Sequence[Dict[str, Any]], log: EventLog
    ) -> None:
        changed = True
        while changed:
            changed = False
            by_id = {task["task_id"]: task for task in subtasks}
            for task in subtasks:
                if task["state"] not in ("PENDING", "READY"):
                    continue
                bad = [
                    dep
                    for dep in task["dependencies"]
                    if by_id.get(dep, {}).get("state") in ("FAILED", "BLOCKED")
                ]
                if not bad:
                    continue
                self.store.set_subtask_state(
                    run_id, task["task_id"], "BLOCKED", "dependency failure"
                )
                self.store.save_subtask_results(
                    run_id,
                    task["task_id"],
                    last_error="blocked by failed dependency: " + ", ".join(bad),
                )
                log.warn(
                    "dependency_blocked",
                    f"blocked by dependency {', '.join(bad)}",
                    role=task["role"],
                    task_id=task["task_id"],
                )
                task["state"] = "BLOCKED"
                changed = True

    def _select_batch(self, eligible: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        batch: List[Dict[str, Any]] = []
        for task in eligible:
            if len(batch) >= self.config.max_parallel:
                break
            if any(scopes_conflict(task["scope"], other["scope"]) for other in batch):
                continue
            batch.append(task)
        return batch or [eligible[0]]

    # --------------------------------------------------------------- one task
    def _process_subtask(
        self,
        run_id: str,
        task: Dict[str, Any],
        context_render: str,
        log: EventLog,
        *,
        review_only: bool = False,
    ) -> None:
        task_id = task["task_id"]
        feedback: Optional[Dict[str, Any]] = None
        previous_signature: Optional[str] = None
        first_round = True

        while True:
            self._tick(log)
            fresh = self.store.get_subtask(run_id, task_id)
            if fresh is None:  # pragma: no cover - defensive
                return
            if fresh["state"] in ("COMPLETED", "FAILED", "BLOCKED"):
                return

            if first_round and review_only:
                outcome = self._review_existing(run_id, fresh, context_render, log)
            else:
                if fresh["state"] in ("PENDING", "READY", "REWORK"):
                    self.store.set_subtask_state(run_id, task_id, "RUNNING")
                    fresh = self.store.get_subtask(run_id, task_id) or fresh
                outcome = self._worker_round(run_id, fresh, context_render, log, feedback=feedback)
            first_round = False

            decision = outcome["decision"]
            # Track every rejected attempt for preference-pair capture. All
            # rejection sources (QA decision, verification gate, handoff
            # failure) surface here, so this is the single tracking point.
            if decision in ("REQUEST_REWORK", "REJECT"):
                with contextlib.suppress(Exception):
                    # Re-fetch: the row's handoff was persisted during the
                    # worker round, after `fresh` was read.
                    latest = self.store.get_subtask(run_id, task_id) or fresh
                    self._track_rejected_handoff(run_id, task_id, latest, log)
            reasons = outcome.get("reasons") or []
            log.info(
                "review_decision",
                f"{decision}" + (f": {'; '.join(reasons[:4])}" if reasons else ""),
                role=fresh["role"],
                task_id=task_id,
            )

            if decision == "ACCEPT":
                self.store.save_subtask_results(run_id, task_id, decision="ACCEPT")
                self.store.set_subtask_state(run_id, task_id, "COMPLETED", "accepted")
                log.record(
                    "agent_completed",
                    f"{fresh['role']} completed {task_id}",
                    role=fresh["role"],
                    task_id=task_id,
                    category="lifecycle",
                    status="completed",
                )
                # ----- Preference-pair capture on ACCEPT with prior rejects -----
                try:
                    # Re-fetch: this iteration's worker round persisted the
                    # accepted handoff after `fresh` was read.
                    latest = self.store.get_subtask(run_id, task_id) or fresh
                    rework_count = int(latest.get("rework") or 0)
                    if rework_count > 0:
                        rejects = self._rejected_handoffs.get((run_id, task_id), [])
                        if rejects:
                            capture = getattr(self.config, "orchestrator_preference_capture", True)
                            if capture:
                                pairs = build_rework_pairs(
                                    run_id=run_id,
                                    task_id=task_id,
                                    role=fresh.get("role", ""),
                                    accepted_handoff=latest.get("handoff", {}),
                                    rejected_handoffs=rejects,
                                    clip=2000,
                                    source="organic",
                                )
                                engine = self._learning_engine()
                                if engine is not None:
                                    for pair in pairs:
                                        engine.store.insert_preference_pair(pair)
                except Exception as exc:  # pair capture must never change the run outcome
                    log.warn(
                        "preference_pair_capture_failed",
                        f"preference pair capture failed: {type(exc).__name__}: {redact(exc, 200)}",
                        role=fresh["role"],
                        task_id=task_id,
                    )
                log.checkpoint(
                    f"{task_id} completed",
                    state=RunState.RUNNING,
                    agent_id=fresh["role"],
                    task_id=task_id,
                    metadata={"decision": "ACCEPT"},
                )
                return
            if decision == "BLOCK":
                self.store.save_subtask_results(
                    run_id,
                    task_id,
                    decision="BLOCK",
                    last_error="; ".join(reasons)[:2000] or "blocked by review",
                )
                self.store.set_subtask_state(run_id, task_id, "BLOCKED", "review blocked")
                log.record(
                    "agent_blocked",
                    f"{fresh['role']} blocked on {task_id}: {'; '.join(reasons[:4])}",
                    level="ERROR",
                    role=fresh["role"],
                    task_id=task_id,
                    category="lifecycle",
                    status="blocked",
                )
                return
            if decision == "REJECT":
                self.store.save_subtask_results(
                    run_id,
                    task_id,
                    decision="REJECT",
                    last_error="; ".join(reasons)[:2000] or "rejected by review",
                )
                self.store.set_subtask_state(run_id, task_id, "FAILED", "review rejected")
                log.record(
                    "agent_failed",
                    f"{fresh['role']} failed {task_id}: {'; '.join(reasons[:4])}",
                    level="ERROR",
                    role=fresh["role"],
                    task_id=task_id,
                    category="lifecycle",
                    status="failed",
                )
                return

            # ----- Delivery-mismatch feedback (Change 1) -----
            # Collect expected paths from the task's acceptance criteria and
            # actual delivered paths from the subtask's files_modified / handoff.
            enhanced_reasons: List[str] = list(reasons)  # copy original reasons
            subtask = self.store.get_subtask(run_id, task_id)
            if subtask and reasons:
                delivered: List[str] = subtask.get("files_modified") or []
                handoff = subtask.get("handoff") or {}
                if handoff and isinstance(handoff, dict):
                    dh = handoff.get("files_delivered") or []
                    if dh:
                        delivered = list(dh)
                # Normalise delivered paths for comparison
                norm_delivered = [_norm(p) for p in delivered]
                # Per failing criterion, append expected vs actual path info
                for criterion in task.get("acceptance_criteria", []) or []:
                    # Extract file-like tokens from the criterion text
                    expected = _extract_criterion_paths(criterion)
                    if expected:
                        norm_expected = [_norm(p) for p in expected]
                        # Find delivered paths that match expected (normalised)
                        delivered_match = [p for p in norm_delivered if any(
                            _norm(p) == _norm(ep) or _norm(p).endswith(_norm(ep)) or _norm(ep).endswith(_norm(p))
                            for ep in norm_expected
                        )]
                        missing = [ep for ep in norm_expected if ep not in delivered_match]
                        if missing:
                            enhanced_reasons.append(
                                f"deliver mismatch: criterion expects {'; '.join(missing)}, "
                                f"but delivered paths include {'; '.join(delivered_match) or 'none'}"
                            )
            # ------------------------------------------------

            # Change 2: identical-failure escalation
            # - First consecutive identical signature: escalate (feedback now includes
            #   delivery-mismatch data from Change 1); continue the loop for one more
            #   rework round.
            # - Second consecutive identical signature: stop the loop (FAILED).
            # The rework cap config.max_rework remains the hard bound.
            signature = "|".join(sorted(enhanced_reasons))[:1000]
            if signature and (signature == previous_signature) and int(fresh["rework"]) >= 2:
                    # Second consecutive identical repeat: stop the loop
                    message = "repeated identical failure; stopping correction loop"
                    self.store.save_subtask_results(
                        run_id, task_id, decision="REJECT", last_error=message
                    )
                    self.store.set_subtask_state(run_id, task_id, "FAILED", message)
                    log.error("rework_stalled", message, role=fresh["role"], task_id=task_id)
                    return
                # First consecutive identical repeat: escalate with mismatch feedback;
                # do NOT return, fall through to continue the loop for one more round.
            previous_signature = signature

            # The advisory may tighten the rework limit (never loosen it):
            # a low-confidence signature escalates to a human sooner.
            rework_limit = self._advisory_rework_limit(run_id, fresh, enhanced_reasons, log)
            if int(fresh["rework"]) >= rework_limit:
                message = f"maximum rework ({rework_limit}) reached: " + "; ".join(enhanced_reasons[:5])
                self.store.save_subtask_results(
                    run_id, task_id, decision="REJECT", last_error=message[:2000]
                )
                self.store.set_subtask_state(run_id, task_id, "FAILED", message)
                log.error("rework_limit", message, role=fresh["role"], task_id=task_id)
                return

            self.store.increment_subtask_attempt(run_id, task_id, rework=True)
            self.store.set_subtask_state(run_id, task_id, "REWORK", "rework requested")
            feedback = outcome.get("feedback") or {"reasons": enhanced_reasons}
            log.info(
                "rework_started",
                f"rework attempt {int(fresh['rework']) + 1} of {rework_limit}",
                role=fresh["role"],
                task_id=task_id,
            )

    # ------------------------------------------------------------- worker round
    def _record_capability_selection(
        self, run_id: str, task: Dict[str, Any], log: EventLog
    ) -> None:
        """Record which registered capability is about to serve this task.

        The decision documents the *agent* selection for the assigned role and
        the *model* tier the dispatcher will route to. It never authorizes
        anything: the plan gate, the interceptor and the manifest stay the
        enforcement points, and a refusal here is logged as WARN with its
        reason rather than silently dispatching anyway.
        """

        registry = self.capabilities
        if registry is None:
            return
        role = str(task.get("role") or "")
        decisions: Dict[str, Any] = {}
        capability: Optional[str] = None
        try:
            required = self.registry.capability_model().required_capabilities(
                role,
                task.get("scope") or (),
                task.get("run_tests") or False,
                task.get("test_command"),
            )
        except ConfigurationError:
            required = []
        if required:
            capability = required[0][0].value
        agent_selection = registry.select(
            kind=CapabilityKind.AGENT, role=role, capability=capability
        )
        decisions["agent"] = agent_selection.decision.as_dict()
        try:
            tier = infer_complexity("worker")
        except ConfigurationError:
            tier = None
        if tier:
            model_selection = registry.select(
                kind=CapabilityKind.MODEL, task_types=[f"tier:{tier}"]
            )
            decisions["model"] = model_selection.decision.as_dict()
        log.record(
            "capability_selected",
            agent_selection.decision.message(),
            level="INFO" if agent_selection.ok else "WARN",
            role=role or None,
            task_id=str(task.get("task_id") or "") or None,
            payload=decisions,
            category="governance",
        )

    def _worker_round(
        self,
        run_id: str,
        task: Dict[str, Any],
        context_render: str,
        log: EventLog,
        *,
        feedback: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        task_id = task["task_id"]
        role = task["role"]
        attempt = int(task["attempts"]) + 1
        # The capability decision is recorded before the agent-start event so
        # the audit trail reads in cause-then-effect order.
        self._record_capability_selection(run_id, task, log)
        log.record(
            "agent_started",
            f"{role} started {task_id} (attempt {attempt})",
            role=role,
            task_id=task_id,
            category="lifecycle",
            status="started",
        )
        self.store.increment_subtask_attempt(run_id, task_id, rework=False)

        dependency_results = self._dependency_results(run_id, task)
        brief = WorkerBrief(
            run_id=run_id,
            task_id=task_id,
            description=task["description"],
            role=role,
            scope=task["scope"],
            acceptance_criteria=task["acceptance_criteria"],
            expected_output=task["expected_output"],
            verification=task["verification"],
            dependencies=task["dependencies"],
            dependency_results=dependency_results,
            feedback=feedback,
            attempt=attempt,
            max_attempts=self.config.max_rework + 1,
            user_task=self._task_text(run_id),
        )

        before = self._model_snapshot()
        try:
            response = self.dispatcher.worker(brief, context_render)
        except OrchestratorError as exc:
            self._capture_models(log, before)
            return self._worker_error(task, exc, log)
        self._capture_models(log, before)

        payload, parse_error = extract_json(response.text)
        if payload is None:
            return self._handoff_failure(
                run_id, task, [parse_error or "worker output was not valid JSON"], log
            )

        handoff = normalize_handoff(payload) if isinstance(payload, dict) else payload
        errors = validate_handoff(
            handoff,
            expected_task_id=task_id,
            expected_role=role,
            require_file_changes=role in IMPLEMENTATION_ROLES,
        )
        if errors:
            return self._handoff_failure(run_id, task, errors, log)

        changes = handoff.get("file_changes")
        may_write_files = self.registry.may_deliver_files(role)
        if not may_write_files and changes:
            # A role the manifest does not let write files may not deliver any.
            # The changes are discarded (never applied) and the deliverable is
            # kept in 'result'. Failing the whole handoff here only burns a
            # rework attempt on a key the model was never supposed to send.
            log.warn(
                "file_changes_dropped",
                f"role '{role}' returned file_changes; discarded (not applied)",
                role=role,
                task_id=task_id,
            )
            handoff["file_changes"] = []
            handoff["files_modified"] = []

        completion = handoff.get("completion_status")
        if completion == "blocked":
            reason = _clip(
                handoff.get("result")
                or "; ".join(handoff.get("test_results") or [])
                or "worker reported blocked",
                2000,
            )
            self.store.save_subtask_results(
                run_id,
                task_id,
                handoff=handoff,
                files_modified=[],
                last_error=f"worker blocked: {reason}",
            )
            log.warn("worker_blocked", reason, role=role, task_id=task_id)
            return {"decision": "BLOCK", "reasons": [reason], "feedback": None}

        files_written: List[str] = []
        scope_violations: List[str] = []
        if may_write_files:
            for index, change in enumerate(changes or []):
                if not isinstance(change, dict):
                    scope_violations.append(f"file_changes[{index}] is not an object")
                    continue
                path = change.get("path")
                if not isinstance(path, str) or not self._path_writable(path, task, run_id):
                    scope_violations.append(
                        f"file change '{path}' is outside declared scope"
                        f" ({', '.join(task['scope']) or 'none'})"
                    )
            if scope_violations:
                log.error(
                    "scope_violation",
                    "; ".join(scope_violations[:4]),
                    role=role,
                    task_id=task_id,
                )
                self.store.save_subtask_results(
                    run_id, task_id, last_error="scope violation: " + "; ".join(scope_violations)
                )
                return {
                    "decision": "BLOCK",
                    "reasons": scope_violations,
                    "feedback": None,
                }

            applied = self.tools.apply_file_changes(role, changes)
            if applied.denied:
                reasons = [f"{item['path']}: {item['reason']}" for item in applied.denied]
                log.error(
                    "tool_denied",
                    "; ".join(reasons[:4]),
                    role=role,
                    task_id=task_id,
                )
                self.store.save_subtask_results(
                    run_id, task_id, last_error="permission denied: " + "; ".join(reasons)
                )
                return {"decision": "BLOCK", "reasons": reasons, "feedback": None}
            if applied.errors:
                return self._handoff_failure(run_id, task, applied.errors, log)
            files_written = list(applied.written)
            handoff["files_modified"] = files_written
            if completion == "completed" and not files_written:
                return self._handoff_failure(
                    run_id, task, ["worker completed without applying any file changes"], log
                )
            readback = self.tools.verify_changed_files(role, files_written)
            if readback:
                return self._handoff_failure(run_id, task, readback, log)

            gate = verify_changes(
                task["scope"],
                workspace=self.config.workspace,
                changed=files_written,
            )
            gate_message = "; ".join(gate.failures[:2])
            if gate.ok and not gate.unverified:
                gate_message = "delivered files passed their checks"
            elif gate.ok:
                # Only the files that actually ran a check count as checked;
                # the rest are named so silence never reads as evidence.
                gate_message = (
                    f"{len(gate.checks) - len(gate.unverified)} of"
                    f" {len(gate.checks)} delivered file(s) were checked and"
                    " passed; " + "; ".join(gate.unverified[:2])
                )
            log.record(
                "verification_gate",
                gate_message,
                level="INFO" if gate.ok else "WARN",
                role=role,
                task_id=task_id,
                data=gate.as_event_data(),
            )
            if not gate.ok:
                return self._gate_failure(run_id, task, gate.failures, log)

            criteria = [
                item
                for item in (task.get("acceptance_criteria") or [])
                if isinstance(item, str) and item.strip()
            ]
            if criteria:
                criterion_checks = [
                    check_criterion(
                        criterion,
                        workspace=self.config.workspace,
                        files=files_written,
                    )
                    for criterion in criteria[:24]
                ]
                log.record(
                    "criterion_check",
                    "; ".join(
                        f"{'met' if check.ok else 'unmet' if check.ok is False else 'unverified'}"
                        f": {check.criterion[:80]}"
                        for check in criterion_checks[:6]
                    ),
                    level="INFO"
                    if all(check.ok is not False for check in criterion_checks)
                    else "WARN",
                    role=role,
                    task_id=task_id,
                    data={
                        "checks": [check.as_event_data() for check in criterion_checks],
                    },
                )
                unmet = [check for check in criterion_checks if check.ok is False]
                if unmet:
                    return self._gate_failure(
                        run_id,
                        task,
                        [
                            f"acceptance criterion not met: {check.criterion} "
                            f"({check.evidence}, checked by {check.command})"
                            for check in unmet
                        ],
                        log,
                    )

        if task["state"] == "RUNNING":
            self.store.set_subtask_state(run_id, task_id, "REVIEW", "handoff accepted")
        task = dict(task)
        task["files_modified"] = files_written
        self.store.save_subtask_results(
            run_id, task_id, files_modified=files_written, handoff=handoff
        )
        log.info(
            "worker_handoff",
            f"status={completion}; files={len(files_written)}"
            + (f"; result={_clip(handoff.get('result'), 160)}" if handoff.get("result") else ""),
            role=role,
            task_id=task_id,
        )

        worker_tests = self._run_task_tests(role, task, self._current_context, log)
        qa_tests: Optional[TestRun] = None
        if task["run_tests"]:
            qa_tests = self._run_task_tests("qa_engineer", task, self._current_context, log)
        tests = [test for test in (worker_tests, qa_tests) if test is not None]

        try:
            qa = self._run_qa(run_id, task, context_render, handoff, tests, log)
        except OrchestratorError as exc:
            return self._worker_error(task, exc, log)
        try:
            audit = self._run_auditor(run_id, task, context_render, handoff, qa, tests, log)
        except OrchestratorError as exc:
            return self._worker_error(task, exc, log)

        self.store.save_subtask_results(run_id, task_id, qa=qa, audit=audit)
        fresh = self.store.get_subtask(run_id, task_id) or task
        return self._decide(
            run_id, fresh, handoff, qa, audit, tests, scope_violations, log=log
        )

    def _gate_failure(
        self,
        run_id: str,
        task: Dict[str, Any],
        failures: Sequence[str],
        log: EventLog,
    ) -> Dict[str, Any]:
        """Send work back because a delivered file failed an executed check.

        This is deliberately not a BLOCK: the defect is reproducible and
        fixable, and the feedback names the command and its exit code so the
        worker can act on it instead of guessing what was wrong.
        """

        message = "verification failed: " + "; ".join(str(item) for item in failures[:6])
        log.warn("verification_failed", message, role=task["role"], task_id=task["task_id"])
        self.store.save_subtask_results(run_id, task["task_id"], last_error=message[:2000])
        available = int(task["rework"]) < self.config.max_rework
        return {
            "decision": _FORCED_REWORK if available else "REJECT",
            "reasons": [message],
            "feedback": {"reasons": [str(item) for item in failures[:12]]},
        }

    def _handoff_failure(
        self,
        run_id: str,
        task: Dict[str, Any],
        errors: Sequence[str],
        log: EventLog,
    ) -> Dict[str, Any]:
        message = "invalid handoff: " + "; ".join(str(item) for item in errors[:8])
        log.warn("handoff_invalid", message, role=task["role"], task_id=task["task_id"])
        self.store.save_subtask_results(run_id, task["task_id"], last_error=message[:2000])
        available = int(task["rework"]) < self.config.max_rework
        return {
            "decision": _FORCED_REWORK if available else "REJECT",
            "reasons": [message],
            "feedback": {"reasons": [str(item) for item in errors[:12]]},
        }

    def _worker_error(
        self, task: Dict[str, Any], exc: OrchestratorError, log: EventLog
    ) -> Dict[str, Any]:
        log.error(
            "worker_failed",
            f"{exc.category.value}: {exc.message}",
            role=task["role"],
            task_id=task["task_id"],
        )
        if exc.category in (
            ErrorCategory.PROVIDER_UNAVAILABLE,
            ErrorCategory.RATE_LIMITED,
        ):
            self.store.save_subtask_results(
                task["run_id"], task["task_id"], last_error=exc.message[:2000]
            )
            return {"decision": "BLOCK", "reasons": [exc.message], "feedback": None}
        if exc.category in (ErrorCategory.TOOL_DENIED, ErrorCategory.HUMAN_APPROVAL_REQUIRED):
            self.store.save_subtask_results(
                task["run_id"], task["task_id"], last_error=exc.message[:2000]
            )
            return {"decision": "BLOCK", "reasons": [exc.message], "feedback": None}
        return {"decision": "REJECT", "reasons": [exc.message], "feedback": None}

    # --------------------------------------------------------------- QA/audit
    def _run_qa(
        self,
        run_id: str,
        task: Dict[str, Any],
        context_render: str,
        handoff: Dict[str, Any],
        tests: Sequence[TestRun],
        log: EventLog,
    ) -> Dict[str, Any]:
        file_block, file_notes = self._render_files("qa_engineer", task["files_modified"])
        test_payload = [
            {
                "command": test.command,
                "role": "runtime",
                "passed": test.passed,
                "exit_code": test.exit_code,
                "denied": test.denied,
                "error": test.error,
                "output_tail": _clip(test.output[-2500:], 2500),
            }
            for test in tests
        ]
        advisory = self._advisory_for(run_id, task["description"], log, role=task["role"])
        prompt = (
            f"<user_task>\n{self._task_text(run_id)}\n</user_task>\n\n"
            f"<task>\nid={task['task_id']} role={task['role']}\n"
            f"{task['description']}\n</task>\n\n"
            "<acceptance_criteria>\n"
            + "\n".join(f"- {item}" for item in task["acceptance_criteria"])
            + "\n</acceptance_criteria>\n\n"
            f"<worker_handoff>\n{json.dumps(handoff, indent=2, ensure_ascii=False)[:16000]}\n"
            "</worker_handoff>\n\n"
            f"<runtime_test_evidence>\n{json.dumps(test_payload, indent=2)}\n"
            "</runtime_test_evidence>\n\n"
            f"{file_block}\n\n"
            f"<file_notes>\n"
            + ("\n".join(file_notes) if file_notes else "none")
            + "\n</file_notes>\n\n"
            f"{advisory}\n"
            f"{context_render}\n\n"
            "Decide whether the task satisfies its acceptance criteria.\n"
            "Return exactly one JSON object:\n"
            '{"decision": "ACCEPT|REJECT|REQUEST_REWORK|BLOCK",\n'
            ' "summary": "one-paragraph assessment",\n'
            ' "acceptance_criteria": [{"criterion": "...", "met": true, "evidence": "..."}],\n'
            ' "tests_run": [{"command": "...", "passed": true}],\n'
            ' "findings": ["..."]}\n\n'
            "Rules:\n"
            "- Judge ONLY the criteria listed in <acceptance_criteria> for this task."
            " Requirements from the original request that are not in that list"
            " belong to other tasks and must not be used to reject this task.\n"
            "- Mark a test as passed only when runtime_test_evidence contains that exact"
            " command with passed=true. Otherwise report tests_run as [].\n"
            "- A criterion may only be marked met with concrete evidence.\n"
            "- Use BLOCK only for a governance or environment condition that prevents"
            " verification.\n"
        )
        before = self._model_snapshot()
        result: StructuredResult = request_structured(
            self.router,
            role="qa_engineer",
            purpose="qa",
            system=self.dispatcher.system_prompt("qa_engineer"),
            prompt=prompt,
            validator=validate_qa_result,
            max_attempts=2,
            temperature=0.0,
            max_tokens=3072,
        )
        self._capture_models(log, before)
        return result.payload

    def _run_auditor(
        self,
        run_id: str,
        task: Dict[str, Any],
        context_render: str,
        handoff: Dict[str, Any],
        qa: Dict[str, Any],
        tests: Sequence[TestRun],
        log: EventLog,
    ) -> Dict[str, Any]:
        file_block, file_notes = self._render_files("code_auditor", task["files_modified"])
        test_payload = [
            {
                "command": test.command,
                "passed": test.passed,
                "exit_code": test.exit_code,
                "denied": test.denied,
                "error": test.error,
            }
            for test in tests
        ]
        advisory = self._advisory_for(run_id, task["description"], log, role=task["role"])
        prompt = (
            f"<user_task>\n{self._task_text(run_id)}\n</user_task>\n\n"
            f"<task>\nid={task['task_id']} role={task['role']}\n{task['description']}\n"
            f"declared_scope: {', '.join(task['scope']) or '(none)'}\n"
            f"runtime_files_modified: {', '.join(task['files_modified']) or '(none)'}\n</task>\n\n"
            "<acceptance_criteria>\n"
            + "\n".join(f"- {item}" for item in task["acceptance_criteria"])
            + "\n</acceptance_criteria>\n\n"
            f"<worker_handoff>\n{json.dumps(handoff, indent=2, ensure_ascii=False)[:16000]}\n"
            "</worker_handoff>\n\n"
            f"<qa_result>\n{json.dumps(qa, indent=2, ensure_ascii=False)[:8000]}\n</qa_result>\n\n"
            f"<runtime_test_evidence>\n{json.dumps(test_payload, indent=2)}\n"
            "</runtime_test_evidence>\n\n"
            f"{file_block}\n\n"
            f"<file_notes>\n"
            + ("\n".join(file_notes) if file_notes else "none")
            + "\n</file_notes>\n\n"
            f"{advisory}\n"
            f"{context_render}\n\n"
            "Independently review the implementation. Do not repeat the worker's claims"
            " without checking the files and evidence.\n"
            "Return exactly one JSON object:\n"
            '{"decision": "APPROVE|REJECT|REQUEST_REWORK|BLOCK",\n'
            ' "summary": "one-paragraph assessment",\n'
            ' "findings": [{"severity": "low|medium|high|critical", "file": "...",'
            ' "issue": "...", "evidence": "...", "required_correction": "...",'
            ' "blocks_acceptance": false}],\n'
            ' "scope_violations": ["..."],\n'
            ' "acceptance_blocked": false}\n\n'
            "Rules:\n"
            "- Base findings on the supplied file contents and test evidence.\n"
            "- Set blocks_acceptance=true only for a defect that must be fixed before"
            " acceptance.\n"
            "- Criteria that require manual or human verification (visual rendering,"
            " user experience, subjective quality) are NEVER acceptance_blocked and"
            " never get blocks_acceptance=true; report them as findings with"
            " blocks_acceptance=false and severity low or medium.\n"
            "- Use BLOCK for governance or environment conditions that prevent review.\n"
        )
        before = self._model_snapshot()
        result: StructuredResult = request_structured(
            self.router,
            role="code_auditor",
            purpose="audit",
            system=self.dispatcher.system_prompt("code_auditor"),
            prompt=prompt,
            validator=validate_audit_result,
            max_attempts=2,
            temperature=0.0,
            max_tokens=3072,
        )
        self._capture_models(log, before)
        return result.payload

    # ------------------------------------------------------------- review only
    def _review_existing(
        self,
        run_id: str,
        task: Dict[str, Any],
        context_render: str,
        log: EventLog,
    ) -> Dict[str, Any]:
        handoff = task.get("handoff")
        if not isinstance(handoff, dict):
            return {
                "decision": "BLOCK",
                "reasons": ["review could not resume: no persisted handoff"],
                "feedback": None,
            }
        evidence = self._persisted_tests(run_id, task["task_id"])
        try:
            qa = self._run_qa(run_id, task, context_render, handoff, evidence, log)
            audit = self._run_auditor(run_id, task, context_render, handoff, qa, evidence, log)
        except OrchestratorError as exc:
            self._capture_models(log)
            return self._worker_error(task, exc, log)
        self.store.save_subtask_results(run_id, task["task_id"], qa=qa, audit=audit)
        return self._decide(run_id, task, handoff, qa, audit, evidence, [], log=log)

    # ---------------------------------------------------------------- decisions
    def _missing_file_block_is_false(self, finding: Mapping[str, Any]) -> bool:
        """True when a blocking audit finding claims a file is missing but it
        exists on disk. Only claims that NAMED the file and used missing-file
        wording are checked; every other block is left alone.
        """
        if not isinstance(finding, dict):
            return False
        path = str(finding.get("file") or "").strip()
        if not path:
            return False
        wording = " ".join(
            str(finding.get(key) or "")
            for key in ("issue", "evidence")
        ).lower()
        if not any(
            token in wording
            for token in ("does not exist", "not been created", "no html file", "missing")
        ):
            return False
        workspace = getattr(self.config, "workspace", "") or ""
        if not workspace:
            return False
        candidate = Path(workspace) / path.replace("\\", "/").lstrip("./")
        return candidate.exists()

    def _decide(
        self,
        run_id: str,
        task: Dict[str, Any],
        handoff: Dict[str, Any],
        qa: Dict[str, Any],
        audit: Dict[str, Any],
        tests: Sequence[TestRun],
        scope_violations: Sequence[str],
        log: EventLog,
    ) -> Dict[str, Any]:
        reasons: List[str] = []
        rework_available = int(task["rework"]) < self.config.max_rework

        if scope_violations:
            return {
                "decision": "BLOCK",
                "reasons": ["scope violation: " + "; ".join(scope_violations)],
                "feedback": {"reasons": list(scope_violations), "qa": qa, "audit": audit},
            }

        denied_tests = [test for test in tests if test.denied]
        failed_tests = [test for test in tests if not test.passed and not test.denied]

        qa_decision = str(qa.get("decision") or "")
        audit_decision = str(audit.get("decision") or "")

        claim_problems = self._qa_claim_problems(qa, tests)
        if claim_problems:
            reasons.extend(claim_problems)
            if qa_decision == "ACCEPT":
                qa_decision = _FORCED_REWORK
                qa = dict(qa)
                qa["decision"] = _FORCED_REWORK
                findings = list(qa.get("findings") or [])
                findings.extend(claim_problems)
                qa["findings"] = findings

        unmet = [
            item.get("criterion")
            for item in qa.get("acceptance_criteria") or []
            if isinstance(item, dict) and item.get("met") is False
        ]
        # Human-only criteria (manual/visual/subjective) cannot be satisfied by
        # an agent: demote them from "unmet" to defer-to-human advisories so
        # they never drive a rework loop that reproduces identical output.
        human_deferred = [
            item for item in unmet if classify_criterion(str(item)) == "c"
        ]
        unmet = [
            item for item in unmet if classify_criterion(str(item)) != "c"
        ]
        if human_deferred:
            defer_findings = list(qa.get("findings") or [])
            defer_findings.extend(
                {
                    "severity": "medium",
                    "file": "",
                    "issue": f"acceptance criterion deferred to human verification: {item}",
                    "evidence": "criterion requires manual/human verification; an agent cannot satisfy it from artifacts",
                    "required_correction": "",
                    "blocks_acceptance": False,
                }
                for item in human_deferred
            )
            qa = dict(qa)
            qa["findings"] = defer_findings
        # QA evidence gate: separate unmet criteria into those that gate
        # (mechanically verifiable or have concrete QA evidence) and those
        # that are bare/unverifiable with no checkable token and no evidence.
        # - Mechanically verifiable criteria still force rework/reject.
        # - Bare unverifiable criteria with no evidence are reported unverified
        #   instead of blocking; if every criterion is like this the task completes.
        # - Criteria with concrete QA evidence (path + specific gap) still gate.
        # - Mixed: evidenced ones gate, bare ones are reported unverified.
        gate_criteria: List[str] = []
        unverified_criteria: List[str] = []

        for criterion_str in unmet:
            # Check if mechanically verifiable: has a file-path token
            # criterion is guaranteed str by QA validation (validate_qa_result)
            paths = _extract_criterion_paths(criterion_str)  # type: ignore[arg-type]
            is_mechanically_verifiable = bool(paths)

            # Get the QA evidence for this criterion
            qa_evidence = None
            for item in qa.get("acceptance_criteria") or []:
                if isinstance(item, dict) and item.get("criterion") == criterion_str:
                    qa_evidence = item.get("evidence")
                    break

            # Check if evidence cites concrete evidence:
            #   - a file-path token (same pattern as _extract_criterion_paths), or
            #   - a "missing <noun>" pattern that identifies specific content gap
            has_file_path_in_evidence = bool(
                qa_evidence and re.search(
                    r"[A-Za-z0-9_][A-Za-z0-9_./\\-]*\.[A-Za-z0-9]{1,5}",
                    qa_evidence,
                )
            )
            has_specific_missing = bool(
                qa_evidence and re.search(r"\bmissing\s+[A-Za-z0-9_]+", qa_evidence)
            )
            has_concrete_evidence = has_file_path_in_evidence or has_specific_missing

            if is_mechanically_verifiable:
                gate_criteria.append(criterion_str)  # type: ignore[arg-type]
            elif has_concrete_evidence:
                # Unverifiable criterion but QA gave concrete evidence (path or
                # specific missing-content pattern). Current behavior unchanged:
                # reject → rework, rework cap, escalation.
                gate_criteria.append(criterion_str)  # type: ignore[arg-type]
            else:
                # Bare unverifiable criterion with no concrete evidence ->
                # report as unverified instead of blocking.
                unverified_criteria.append(criterion_str)  # type: ignore[arg-type]

        if gate_criteria:
            # At least one criterion still gates → current behavior unchanged
            reasons.extend(f"acceptance criterion not met: {item}" for item in gate_criteria)
            if qa_decision == "ACCEPT":
                qa_decision = _FORCED_REWORK
                qa = dict(qa)
                qa["decision"] = _FORCED_REWORK
        elif unverified_criteria:
            # All bare unverifiable with no evidence → task completes with unverified verdict
            # Clear any previously added reasons so the task is not blocked.
            reasons.clear()
            # Downgrade the QA decision so the run proceeds to COMPLETED
            # and the verdict becomes implemented_unverified in the report.
            # We must also update the local qa_decision variable so the contested
            # check below does not re-block the task.
            qa = dict(qa)
            qa["decision"] = "ACCEPT"
            qa_decision = "ACCEPT"
            # Do NOT add unverified_criteria to reasons
        # If both lists are empty (shouldn't happen since unmet was non-empty), do nothing

        if failed_tests:
            reasons.extend(
                f"test failed: {test.command} (exit_code={test.exit_code})" for test in failed_tests
            )
        if denied_tests:
            reasons.extend(
                f"test execution denied: {test.command} ({test.error})" for test in denied_tests
            )

        blocking_findings = [
            finding
            for finding in audit.get("findings") or []
            if isinstance(finding, dict) and finding.get("blocks_acceptance")
        ]
        # Same demotion as QA: a blocking finding whose text is a human-only
        # criterion cannot be satisfied by an agent. Downgrade it in the audit
        # copy so it stops forcing rework; acceptance_blocked survives only
        # while a genuine (non-human-only) blocking signal remains attributable.
        human_only_findings = [
            finding
            for finding in blocking_findings
            if classify_criterion(
                " ".join(
                    str(finding.get(key) or "")
                    for key in ("issue", "evidence", "required_correction")
                )
            )
            == "c"
        ]
        genuine_blocking = [
            finding for finding in blocking_findings if finding not in human_only_findings
        ]
        # An audit block that claims a delivered file is missing is only
        # evidence if the file really is absent. Weak-tier auditors asserted
        # "no file at the specified path" for files that exist on disk (the
        # worker's last handoff listed none, but an earlier attempt wrote
        # them) — a factually false block must not kill the run.
        provably_false = [
            finding
            for finding in genuine_blocking
            if self._missing_file_block_is_false(finding)
        ]
        if provably_false:
            genuine_blocking = [
                f for f in genuine_blocking if f not in provably_false
            ]
            audit = dict(audit)
            audit["findings"] = [
                {**finding, "blocks_acceptance": False}
                if finding in provably_false
                else finding
                for finding in audit.get("findings") or []
            ]
            if not genuine_blocking:
                audit["acceptance_blocked"] = False
                # The rejection rested entirely on the false block: treat the
                # audit as APPROVE so the contested-decision path below does
                # not rework on it.
                audit["decision"] = "APPROVE"
                audit_decision = "APPROVE"
            if log is not None:
                log.warn(
                    "audit_block_factually_false",
                    "auditor blocked on files that exist on disk; block downgraded: "
                    + "; ".join(
                        str(f.get("file") or "") for f in provably_false[:3]
                    ),
                    role="code_auditor",
                    task_id=task.get("task_id", ""),
                )
        if human_only_findings:
            audit = dict(audit)
            audit["findings"] = [
                {**finding, "blocks_acceptance": False}
                if finding in human_only_findings
                else finding
                for finding in audit.get("findings") or []
            ]
            if not genuine_blocking:
                audit["acceptance_blocked"] = False
        if audit.get("acceptance_blocked") or genuine_blocking:
            reasons.append("auditor marked the implementation as acceptance-blocked")
            if audit_decision == "APPROVE":
                audit_decision = _FORCED_REWORK
                audit = dict(audit)
                audit["decision"] = _FORCED_REWORK

        if log is not None and (human_deferred or human_only_findings):
            deferral_notes = [str(item) for item in human_deferred]
            deferral_notes.extend(
                str(finding.get("issue") or "") for finding in human_only_findings
            )
            log.record(
                "human_verification_deferred",
                "deferred to human verification: "
                + "; ".join(note for note in deferral_notes if note),
                role=str(task.get("role") or ""),
                task_id=str(task.get("task_id") or ""),
                category="review",
                status="deferred",
            )

        if qa_decision == "BLOCK" or audit_decision == "BLOCK" or denied_tests:
            return {
                "decision": "BLOCK",
                "reasons": reasons or ["review blocked"],
                "feedback": {"reasons": reasons, "qa": qa, "audit": audit},
            }

        if failed_tests:
            return {
                "decision": _FORCED_REWORK if rework_available else "REJECT",
                "reasons": reasons,
                "feedback": {
                    "reasons": reasons,
                    "qa": qa,
                    "audit": audit,
                    "test_failures": [
                        {
                            "command": test.command,
                            "exit_code": test.exit_code,
                            "output_tail": _clip(test.output[-2000:], 2000),
                        }
                        for test in failed_tests
                    ],
                },
            }

        contested = (
            qa_decision in ("REJECT", _FORCED_REWORK)
            or audit_decision in ("REJECT", _FORCED_REWORK)
            or bool(reasons)
        )
        if contested:
            return {
                "decision": _FORCED_REWORK if rework_available else "REJECT",
                "reasons": reasons or ["review requested changes"],
                "feedback": {"reasons": reasons, "qa": qa, "audit": audit},
            }

        if qa_decision == "ACCEPT" and audit_decision == "APPROVE":
            return {"decision": "ACCEPT", "reasons": [], "feedback": None}

        return {
            "decision": _FORCED_REWORK if rework_available else "REJECT",
            "reasons": reasons or ["review did not accept the result"],
            "feedback": {"reasons": reasons, "qa": qa, "audit": audit},
        }

    def _qa_claim_problems(self, qa: Dict[str, Any], tests: Sequence[TestRun]) -> List[str]:
        executed = {
            (test.command, test.passed) for test in tests if not test.denied and test.error is None
        }
        problems: List[str] = []
        for item in qa.get("tests_run") or []:
            if not isinstance(item, dict) or item.get("passed") is not True:
                continue
            command = item.get("command")
            if (command, True) not in executed:
                problems.append(
                    f"QA reported '{command}' as passing without matching runtime test evidence"
                )
        return problems

    # -------------------------------------------------------------------- tests
    def _path_writable(self, path: str, task: Dict[str, Any], run_id: str) -> bool:
        """Whether *path* may be written by *task*.

        A path is writable when it is inside the task's own declared scope, or
        when it is inside the scope of one of the task's **completed**
        dependencies. The second case matters: a consumer task whose acceptance
        criteria reference a dependency's file must be able to repair that file
        when it finds it wrong, otherwise the run deadlocks — the task is judged
        against a file it cannot touch, and the scope block turns a fixable
        defect into a permanent BLOCK.

        It is safe by construction: a dependency always completes before a
        dependent task starts, so no two tasks can write the same path here.
        """

        if _path_in_scope(path, task.get("scope") or []):
            return True
        completed = ("COMPLETED", "ACCEPTED", "DONE")
        for dep_id in task.get("dependencies") or []:
            dep = self.store.get_subtask(run_id, dep_id)
            if dep is None:
                continue
            if str(dep.get("state") or "").upper() not in completed:
                continue
            if _path_in_scope(path, dep.get("scope") or []):
                return True
        return False

    def _run_task_tests(
        self,
        role: str,
        task: Dict[str, Any],
        context: ProjectContext,
        log: EventLog,
    ) -> Optional[TestRun]:
        if not task["run_tests"]:
            return None
        command = (
            task.get("test_command") or context.test_command or self.config.default_test_command
        )
        if not command:
            log.warn(
                "test_command_missing",
                "run_tests is enabled but no test command is configured; tests were not executed",
                role=role,
                task_id=task["task_id"],
            )
            return None
        try:
            test = self.tools.run_tests(role, command)
        except OrchestratorError as exc:
            log.error(
                "test_execution_error",
                exc.message,
                role=role,
                task_id=task["task_id"],
            )
            return TestRun(
                command=command,
                passed=False,
                exit_code=None,
                duration_ms=0,
                output="",
                error=exc.message,
            )
        level = "INFO" if test.passed else "WARN"
        log.record(
            "test_completed",
            f"{command}: {'passed' if test.passed else 'failed'}"
            + (f" ({test.error})" if test.error else ""),
            level=level,
            role=role,
            task_id=task["task_id"],
            data={
                "command": command,
                "passed": test.passed,
                "exit_code": test.exit_code,
                "duration_ms": test.duration_ms,
                "denied": test.denied,
                "error": test.error,
            },
        )
        return test

    def _persisted_tests(self, run_id: str, task_id: str) -> List[TestRun]:
        tests: List[TestRun] = []
        for event in self.store.events(run_id):
            if event.get("event") != "test_completed" or event.get("task_id") != task_id:
                continue
            data = event.get("data") or {}
            if not isinstance(data, dict):
                continue
            tests.append(
                TestRun(
                    command=str(data.get("command") or ""),
                    passed=bool(data.get("passed")),
                    exit_code=data.get("exit_code"),
                    duration_ms=int(data.get("duration_ms") or 0),
                    output="",
                    denied=bool(data.get("denied")),
                    error=data.get("error"),
                )
            )
        return tests

    # ----------------------------------------------------------------- rendering
    def _render_files(self, role: str, paths: Sequence[str]) -> Tuple[str, List[str]]:
        if not paths:
            return "<changed_files>\nnone\n</changed_files>", []
        chunks: List[str] = ["<changed_files>"]
        notes: List[str] = []
        budget = 18000
        for relative in paths:
            try:
                content = self.tools.read_file(role, relative)
            except OrchestratorError as exc:
                notes.append(f"{relative}: {exc.message}")
                continue
            clipped = _clip(content, min(6000, max(1000, budget)))
            budget -= len(clipped)
            chunks.append(f"--- file: {relative} ---\n{clipped}")
            if budget <= 500:
                notes.append("file content budget exhausted; remaining files omitted")
                break
        chunks.append("</changed_files>")
        return "\n".join(chunks), notes

    def _dependency_results(self, run_id: str, task: Dict[str, Any]) -> Dict[str, Any]:
        results: Dict[str, Any] = {}
        for dependency in task["dependencies"]:
            dep = self.store.get_subtask(run_id, dependency)
            if dep is None:
                continue
            handoff = dep.get("handoff") or {}
            results[dependency] = {
                "state": dep["state"],
                "role": dep["role"],
                "objective": handoff.get("objective"),
                "result": _clip(handoff.get("result"), 3000),
                "files_modified": dep.get("files_modified") or [],
                "acceptance_criteria": handoff.get("acceptance_criteria") or [],
            }
        return results

    def _task_text(self, run_id: str) -> str:
        run = self.store.get_run(run_id)
        return run["task"] if run else ""

    # -------------------------------------------------------------------- state
    def _tick(self, log: EventLog, **fields: Any) -> None:
        self._steps += 1
        if self._steps > self.config.max_steps:
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"maximum execution steps ({self.config.max_steps}) exceeded",
            )
        if time.monotonic() > self._deadline:
            raise OrchestratorError(
                ErrorCategory.TASK_TIMEOUT,
                f"run exceeded the {self.config.run_timeout:.0f}s timeout",
                retryable=False,
            )
        if self.store.is_cancel_requested(self._run_id):
            raise _RunCancelled()

    def _transition(self, run_id: str, target: str, reason: str, log: EventLog) -> None:
        current = self.store.get_run(run_id)
        if current is None:
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"run {run_id} not found in store",
            )
        if current["state"] == target:
            return
            return
        if not can_transition(current["state"], target):
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"invalid state transition {current['state']} -> {target}",
            )
        self.store.set_state(run_id, target, reason)
        log.info(
            "state_transition",
            f"{current['state']} -> {target}: {reason}",
            role="orchestrator",
        )

    def _handle_error(self, run_id: str, exc: OrchestratorError, log: EventLog) -> None:
        log.error("run_error", f"{exc.category.value}: {exc.message}", role="orchestrator")
        self.store.update_run(run_id, error_json=json.dumps(exc.to_dict()))
        target = (
            RunState.BLOCKED
            if exc.category
            in (
                ErrorCategory.PROVIDER_UNAVAILABLE,
                ErrorCategory.RATE_LIMITED,
                ErrorCategory.TOOL_DENIED,
                ErrorCategory.HUMAN_APPROVAL_REQUIRED,
                ErrorCategory.TOOL_UNAVAILABLE,
            )
            else RunState.FAILED
        )
        self._terminate(run_id, target, log, reason=exc.message)

    def _finalize_run(self, run_id: str, log: EventLog) -> None:
        run = self.store.get_run(run_id)
        tasks = self.store.subtasks(run_id)
        if not tasks:
            target = RunState.FAILED
        elif all(task["state"] == "COMPLETED" for task in tasks):
            target = RunState.COMPLETED
        else:
            # Identify primary deliverable tasks.
            # The primary task is the first task in the plan whose
            # expected_output satisfies the request's main artifact,
            # or the first task in the plan if no marker is present.
            plan = (run or {}).get("plan") or {}
            planned_tasks = plan.get("tasks") if isinstance(plan, dict) else []
            primary_task_ids = set()
            if planned_tasks:
                # Use the first task as primary, or find a task whose
                # expected_output aligns with the run's main artifact.
                for pt in planned_tasks:
                    tid = pt.get("task_id")
                    if tid:
                        primary_task_ids.add(tid)
                    # Stop after finding the first primary candidate
                    break
            # No stored plan: the first subtask is the primary deliverable,
            # the rest are auxiliary. (Never make every task primary — one
            # auxiliary failure would then fail the whole run.)
            if not primary_task_ids and tasks:
                primary_task_ids = {tasks[0]["task_id"]}

            # Determine which tasks are primary vs auxiliary
            task_by_id = {task["task_id"]: task for task in tasks}
            primary_states = {tid: task["state"] for tid, task in task_by_id.items()
                            if tid in primary_task_ids}
            non_primary_states = {tid: task["state"] for tid, task in task_by_id.items()
                                if tid not in primary_task_ids}

            # If any primary task FAILED → FAILED (honest)
            if any(state == "FAILED" for state in primary_states.values()):
                target = RunState.FAILED
            # If all primary tasks COMPLETED but some non-primary FAILED/BLOCKED → COMPLETED_WITH_FAILURES
            elif all(state == "COMPLETED" for state in primary_states.values()) and tasks:
                non_primary_failed_or_blocked = any(
                    state in ("FAILED", "BLOCKED") for state in non_primary_states.values()
                )
                target = RunState.COMPLETED_WITH_FAILURES if non_primary_failed_or_blocked else RunState.COMPLETED
            # Primary did not deliver because it is BLOCKED (human gate,
            # dependency): keep the run BLOCKED — resumable by design.
            elif any(
                state == "BLOCKED" for state in primary_states.values()
            ):
                target = RunState.BLOCKED
            # Primary did not deliver at all (no COMPLETED/BLOCKED primary):
            # the run did NOT deliver — honest FAILED.
            else:
                target = RunState.FAILED
        self._terminate(run_id, target, log, reason="execution finished")

    def _terminate(self, run_id: str, target: str, log: EventLog, *, reason: str = "") -> None:
        run = self.store.get_run(run_id)
        if run is None:  # pragma: no cover - defensive
            return
        if run["state"] in RunState.TERMINAL:
            return
        if target == RunState.COMPLETED and run["state"] != RunState.REVIEW:
            if run["state"] in (RunState.RUNNING, RunState.REWORK):
                self._transition(run_id, RunState.REVIEW, "final review", log)
            elif run["state"] == RunState.READY:
                self._transition(run_id, RunState.RUNNING, "finalize", log)
                self._transition(run_id, RunState.REVIEW, "final review", log)
        current = self.store.get_run(run_id)
        if current is None:
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"run {run_id} not found in store",
            )
        if not can_transition(current["state"], target) and can_transition(
            current["state"], RunState.REVIEW
        ):
            self._transition(run_id, RunState.REVIEW, "terminating", log)
        current = self.store.get_run(run_id)
        if current is None:
            raise OrchestratorError(
                ErrorCategory.INTERNAL_ERROR,
                f"run {run_id} not found in store",
            )
        if current["state"] != target and can_transition(current["state"], target):
            previous = current["state"]
            self.store.set_state(run_id, target, reason)
            log.info(
                "state_transition",
                f"{previous} -> {target}: {reason}",
                role="orchestrator",
            )
        log.checkpoint(
            f"run {target.lower()}",
            state=target,
            agent_id="orchestrator",
            metadata={"reason": reason},
        )
        if target == RunState.COMPLETED:
            log.record(
                "run_completed",
                f"run completed: {reason}",
                role="orchestrator",
                category="lifecycle",
                status="completed",
            )
        elif target == RunState.CANCELLED:
            log.record(
                "run_cancelled",
                f"run cancelled: {reason}",
                level="WARN",
                role="orchestrator",
                category="lifecycle",
                status="cancelled",
            )
        else:
            log.record(
                "run_failed",
                f"run ended {target}: {reason}",
                level="ERROR",
                role="orchestrator",
                category="lifecycle",
                status="failed" if target == RunState.FAILED else "blocked",
            )
        self._write_report(run_id, log)
        self._write_run_report(run_id, log)

    # ------------------------------------------------------------- observer
    def _open_observer(self, run: Dict[str, Any], run_id: str) -> None:
        """Open the read-only observer popup for this run, if one is wanted.

        Detached and best effort: never blocks or fails the run, disabled by
        ``ORCHESTRATOR_OBSERVER=0``, and a no-op when a popup is already open.
        """

        try:
            from . import observer

            db_path = str(getattr(self.store, "db_path", "") or "")
            if not db_path:
                return
            state_dir = str(self.config.state_dir)
            observer.launch(
                db_path,
                run_id,
                run.get("workspace"),
                state_dir=state_dir,
                # Auto-opened: retire itself when the run ends, so a finished
                # run does not leave a window (and the single-instance lock)
                # held open on its behalf.
                auto_close=True,
            )
        except Exception:  # noqa: BLE001 - the observer must never break a run
            return

    def _write_run_report(self, run_id: str, log: EventLog) -> None:
        """Write the end-of-run report the operator keeps, then point at it.

        Uses only what the run recorded (plus a read-only Git inspection when
        the workspace is a repository). A failure is logged, never fatal.
        """

        try:
            from .run_report import build_report, write_report

            run = self.store.get_run(run_id) or {}
            if not run:
                return
            try:
                stored = json.loads(run["final_report"]) if run.get("final_report") else {}
            except TypeError, ValueError:
                stored = {}
            if not isinstance(stored, dict):
                stored = {}
            sections = build_report(
                run,
                subtasks=self.store.subtasks(run_id),
                events=self.store.events(run_id, limit=100000),
                task_report=stored,
                names={},
                workspace=run.get("workspace"),
            )
            path = write_report(sections, str(self.config.state_dir))
        except Exception as exc:  # noqa: BLE001 - reporting must not break a run
            log.warn(
                "run_report_write_failed",
                f"unable to write the end-of-run report: {type(exc).__name__}: {exc}",
                role="orchestrator",
            )
            return
        if path is None:
            log.warn(
                "run_report_write_failed",
                "unable to write the end-of-run report",
                role="orchestrator",
            )
            return
        log.info(
            "run_report_written",
            f"report={path}",
            role="orchestrator",
            payload={"report_path": str(path), "observer_report": True},
        )
        log.info(
            "run_report_ready",
            f"final report ready at {path} — export it or open it with"
            f" `orchestrator run-report {run_id} --open`",
            role="orchestrator",
        )

    def _write_report(self, run_id: str, log: EventLog) -> None:
        run = self.store.get_run(run_id)
        if run is None:  # pragma: no cover - defensive
            return
        subtasks = self.store.subtasks(run_id)
        events = self.store.events(run_id)
        report = build_report(run, subtasks, events)
        self.store.update_run(run_id, final_report=json.dumps(report))
        markdown = render_markdown(report)
        path = Path(self.config.state_dir) / "reports" / f"{run_id}.md"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(markdown, encoding="utf-8")
        except OSError as exc:
            log.warn("report_write_failed", f"unable to write report file: {exc}")
        log.info(
            "final_report",
            f"verdict={report['verdict']}; status={report['final_status']}; report={path}",
            role="orchestrator",
        )

    # ------------------------------------------------------------------- models
    def _model_snapshot(self) -> int:
        with self._model_lock:
            return len(self.router.records)

    def _capture_models(self, log: EventLog, before: Optional[int] = None) -> None:
        with self._model_lock:
            if before is not None:
                records = self.router.records[before:]
                self._model_logged = max(self._model_logged, len(self.router.records))
            else:
                records = self.router.records[self._model_logged :]
                self._model_logged = len(self.router.records)
        for record in records:
            role = record.get("role")
            alias = record.get("model_alias")
            provider = record.get("provider")
            duration = record.get("duration_ms")
            ok = bool(record.get("ok", True))
            common = dict(record)
            log.record(
                "model_request_started",
                f"{alias} request started",
                role=role,
                payload={**common, "phase": "started"},
                category="model",
                status="started",
            )
            if ok:
                log.record(
                    "model_request_completed",
                    f"{alias} ({provider}) completed in {duration}ms",
                    role=role,
                    payload={**common, "phase": "completed"},
                    category="model",
                    status="completed",
                    duration_ms=duration,
                )
            else:
                log.record(
                    "model_request_failed",
                    f"{alias} ({provider}) failed:"
                    f" {record.get('error_message') or record.get('error')}",
                    level="ERROR",
                    role=role,
                    payload={**common, "phase": "failed"},
                    category="model",
                    status="failed",
                    duration_ms=duration,
                )
            # Keep the legacy aggregate event: reporting and the live dashboard
            # read ``model_call`` and must remain backward compatible.
            log.record(
                "model_call",
                f"{alias} ({provider}) attempt={record.get('attempt')} ok={ok} {duration}ms",
                role=role,
                payload=common,
                category="model",
                status="completed" if ok else "failed",
                duration_ms=duration,
            )
