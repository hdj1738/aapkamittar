"""Event taxonomy shared by persistence, replay and the dashboard.

The runtime already emitted lowercase snake_case event names before Phase 1.
Those names are the compatibility contract (reporting, dashboard labels and
tests read them), so this module *classifies* them instead of renaming them.
New Phase 1 events use the same convention and are added to the same tables.
"""

from __future__ import annotations

from typing import Optional

LIFECYCLE = "lifecycle"
MODEL = "model"
TOOL = "tool"
GOVERNANCE = "governance"
OTHER = "other"

CATEGORIES = (LIFECYCLE, MODEL, TOOL, GOVERNANCE, OTHER)

#: Event name -> category. Unknown names fall back to ``OTHER`` so a new event
#: is never dropped just because this table was not updated.
_EVENT_CATEGORY = {
    # lifecycle
    "run_created": LIFECYCLE,
    "run_started": LIFECYCLE,
    "state_transition": LIFECYCLE,
    "analysis_complete": LIFECYCLE,
    "context_loaded": LIFECYCLE,
    "context_truncated": LIFECYCLE,
    "context_warning": LIFECYCLE,
    "plan_ready": LIFECYCLE,
    "plan_invalid": LIFECYCLE,
    "agent_started": LIFECYCLE,
    "agent_completed": LIFECYCLE,
    "agent_failed": LIFECYCLE,
    "agent_blocked": LIFECYCLE,
    "worker_handoff": LIFECYCLE,
    "worker_blocked": LIFECYCLE,
    "worker_failed": LIFECYCLE,
    "review_decision": LIFECYCLE,
    "qa_decision": LIFECYCLE,
    "audit_decision": LIFECYCLE,
    "rework_started": LIFECYCLE,
    "rework_stalled": LIFECYCLE,
    "rework_limit": LIFECYCLE,
    "handoff_invalid": LIFECYCLE,
    "handoff_received": LIFECYCLE,
    "file_changes_dropped": LIFECYCLE,
    "dependency_blocked": LIFECYCLE,
    "no_eligible_tasks": LIFECYCLE,
    "subtask_blocked_after_interruption": LIFECYCLE,
    "checkpoint": LIFECYCLE,
    "resume": LIFECYCLE,
    "cancel_requested": LIFECYCLE,
    "cancelled": LIFECYCLE,
    "already_terminal": LIFECYCLE,
    "final_report": LIFECYCLE,
    "report_write_failed": LIFECYCLE,
    "run_completed": LIFECYCLE,
    "run_failed": LIFECYCLE,
    "run_cancelled": LIFECYCLE,
    "run_error": LIFECYCLE,
    "test_command_missing": LIFECYCLE,
    "test_execution_error": LIFECYCLE,
    # model
    "model_call": MODEL,
    "model_request_started": MODEL,
    "model_request_completed": MODEL,
    "model_request_failed": MODEL,
    "model_retry": MODEL,
    "model_fallback": MODEL,
    # tool
    "tool_call_started": TOOL,
    "tool_call_completed": TOOL,
    "tool_call_failed": TOOL,
    # governed write path repaired a double-escaped JSON delivery before write
    "tool_call_normalised": TOOL,
    "tool_denied": TOOL,
    "test_completed": TOOL,
    # governance
    "permission_check": GOVERNANCE,
    # capability intelligence — which registered capability was selected for a
    # task, why, and what permission state the selection reached.
    "capability_selected": GOVERNANCE,
    # evidence-based learning — validated lessons retrieved for planning, the
    # observations captured after a run, and a capture that failed safely.
    "lessons_retrieved": GOVERNANCE,
    "learning_captured": GOVERNANCE,
    "learning_capture_failed": GOVERNANCE,
    "learning_outcomes_recorded": GOVERNANCE,
    # multi-domain intelligence — which domain pack was selected for planning.
    "domain_pack_selected": GOVERNANCE,
    "access_granted": GOVERNANCE,
    "access_denied": GOVERNANCE,
    "tool_permission_denied": GOVERNANCE,
    "workspace_validation": GOVERNANCE,
    "file_conflict_detected": GOVERNANCE,
    "approval_required": GOVERNANCE,
    "scope_violation": GOVERNANCE,
    # governance — human-in-the-loop approval control plane (orchestrator/hitl).
    # Names match the HITL event contract lower-cased by StoreEventEmitter.
    "approval_requested": GOVERNANCE,
    "approval_approved": GOVERNANCE,
    "approval_rejected": GOVERNANCE,
    "approval_expired": GOVERNANCE,
    "approval_cancelled": GOVERNANCE,
    "approval_changes_requested": GOVERNANCE,
    # lifecycle — HITL pause/resume bookkeeping
    "execution_paused": LIFECYCLE,
    "execution_resumed": LIFECYCLE,
    "execution_resume_failed": LIFECYCLE,
    "execution_aborted": LIFECYCLE,
    # lifecycle — the Assigned-to-Human execution gate. A task waits for a
    # human assignment; CAT proposes one when the plan declares a decision.
    "human_assignment_proposed": GOVERNANCE,
    "human_assignment_unknown": GOVERNANCE,
    "human_assignment_unusable": GOVERNANCE,
    "human_gate_waiting": LIFECYCLE,
}


def categorize(event: Optional[str], category: Optional[str] = None) -> str:
    """Return the canonical category for an event name."""

    if category in CATEGORIES:
        return category
    if not event:
        return OTHER
    return _EVENT_CATEGORY.get(str(event), OTHER)


def status_for(
    event: Optional[str],
    level: Optional[str] = None,
    status: Optional[str] = None,
) -> str:
    """Return the canonical status for an event.

    An explicit status always wins. Otherwise the event name and log level are
    used, which keeps legacy rows meaningful after the Phase 1 migration.
    """

    if status:
        return str(status)
    name = str(event or "")
    if name in _DENIED_EVENTS:
        return "denied"
    if name in _FAILURE_EVENTS:
        return "failed"
    if name in _WARN_EVENTS:
        return "warning"
    level = str(level or "INFO").upper()
    if level == "ERROR":
        return "failed"
    if level == "WARN":
        return "warning"
    if level == "DEBUG":
        return "debug"
    return "completed"


#: Human-readable labels for the dashboard and CLI. Unknown names fall back to
#: the event name with underscores replaced, so a new event is never blank.
EVENT_LABELS = {
    "run_created": "run created",
    "run_started": "run started",
    "run_completed": "run completed",
    "run_failed": "run failed",
    "run_cancelled": "run cancelled",
    "state_transition": "state change",
    "analysis_complete": "analysis finished",
    "context_loaded": "context loaded",
    "context_truncated": "context truncated",
    "context_warning": "context warning",
    "model_call": "model call",
    "model_request_started": "model request started",
    "model_request_completed": "model request completed",
    "model_request_failed": "model request failed",
    "model_retry": "model retry",
    "model_fallback": "model fallback",
    "plan_ready": "plan ready",
    "plan_invalid": "plan rejected",
    "agent_started": "agent started",
    "agent_completed": "agent completed",
    "agent_failed": "agent failed",
    "agent_blocked": "agent blocked",
    "handoff_invalid": "handoff rejected",
    "handoff_received": "handoff received",
    "worker_handoff": "worker handoff",
    "review_decision": "review decision",
    "rework_started": "rework started",
    "rework_stalled": "rework stalled",
    "rework_limit": "rework limit reached",
    "worker_blocked": "worker blocked",
    "worker_error": "worker error",
    "worker_failed": "worker failed",
    "dependency_blocked": "dependency blocked",
    "no_eligible_tasks": "no eligible tasks",
    "tool_call_started": "tool call started",
    "tool_call_completed": "tool call completed",
    "tool_call_failed": "tool call failed",
    "tool_denied": "tool denied",
    "tool_permission_denied": "permission denied",
    "permission_check": "permission check",
    "access_granted": "access granted",
    "access_denied": "access denied",
    "workspace_validation": "workspace validation",
    "file_conflict_detected": "file conflict",
    "approval_required": "approval required",
    "scope_violation": "scope violation",
    "approval_requested": "approval requested",
    "approval_approved": "approval granted",
    "approval_rejected": "approval rejected",
    "approval_expired": "approval expired",
    "approval_cancelled": "approval cancelled",
    "approval_changes_requested": "changes requested",
    "execution_paused": "execution paused",
    "execution_resumed": "execution resumed",
    "execution_resume_failed": "resume failed",
    "execution_aborted": "execution aborted",
    "file_changes_dropped": "file changes dropped",
    "qa_decision": "QA decision",
    "audit_decision": "audit decision",
    "test_completed": "test completed",
    "test_command_missing": "test command missing",
    "test_execution_error": "test execution error",
    "checkpoint": "checkpoint",
    "final_report": "final report",
    "run_error": "run error",
    "cancelled": "cancelled",
    "cancel_requested": "cancellation requested",
    "resume": "resumed",
    "already_terminal": "already terminal",
    "report_write_failed": "report write failed",
    "subtask_blocked_after_interruption": "subtask blocked after interruption",
}


def label_for(event: Optional[str]) -> str:
    name = str(event or "")
    return EVENT_LABELS.get(name, name.replace("_", " "))


#: Events whose status defaults to ``failed`` when no explicit status is
#: supplied and the level is not ERROR/WARN/DEBUG, or whose name appears here
#: is always classified as a failure.
_FAILURE_EVENTS = {
    "agent_failed",
    "agent_blocked",
    "run_failed",
    "run_error",
    "worker_failed",
    "worker_blocked",
    "rework_limit",
    "rework_stalled",
    "handoff_invalid",
    "plan_invalid",
    "dependency_blocked",
    "no_eligible_tasks",
    "scope_violation",
    "tool_denied",
    "tool_call_failed",
    "tool_permission_denied",
    "access_denied",
    "approval_required",
    "file_conflict_detected",
    "approval_rejected",
    "approval_expired",
    "execution_resume_failed",
    "model_request_failed",
    "test_execution_error",
    "report_write_failed",
    "cancelled",
    "subtask_blocked_after_interruption",
}

_DENIED_EVENTS = {"tool_denied", "tool_permission_denied", "access_denied"}
_WARN_EVENTS = {
    "context_truncated",
    "context_warning",
    "file_changes_dropped",
    "cancel_requested",
    "model_retry",
    "model_fallback",
    "approval_cancelled",
    "approval_changes_requested",
    "execution_aborted",
}


def is_failure(event: Optional[str], level: Optional[str] = None) -> bool:
    if str(level or "").upper() == "ERROR":
        return True
    return str(event or "") in _FAILURE_EVENTS


#: The canonical category for an event that has no category set.
OTHER = "other"

