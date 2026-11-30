"""Proposed event contract for HITL / orchestrator integration.

These event names are an integration contract.  They are deliberately not
wired into Phase 1's event persistence by default.  The optional
:class:`StoreEventEmitter` uses the existing public ``Store.record_event`` API
without changing its schema, which is the intended integration seam once both
branches are merged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence

from .models import ApprovalRequest, ApprovalStatus, to_iso, utc_now

APPROVAL_REQUESTED = "APPROVAL_REQUESTED"
APPROVAL_APPROVED = "APPROVAL_APPROVED"
APPROVAL_REJECTED = "APPROVAL_REJECTED"
APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
APPROVAL_CANCELLED = "APPROVAL_CANCELLED"
APPROVAL_CHANGES_REQUESTED = "APPROVAL_CHANGES_REQUESTED"
EXECUTION_PAUSED = "EXECUTION_PAUSED"
EXECUTION_RESUMED = "EXECUTION_RESUMED"
EXECUTION_RESUME_FAILED = "EXECUTION_RESUME_FAILED"
EXECUTION_ABORTED = "EXECUTION_ABORTED"

#: The seven events requested by the Phase 5 contract, plus three documented
#: extensions used for safe failure/abort reporting.
CONTRACT_EVENTS: tuple[str, ...] = (
    APPROVAL_REQUESTED,
    APPROVAL_APPROVED,
    APPROVAL_REJECTED,
    APPROVAL_EXPIRED,
    APPROVAL_CANCELLED,
    EXECUTION_PAUSED,
    EXECUTION_RESUMED,
)
EXTENSION_EVENTS: tuple[str, ...] = (
    APPROVAL_CHANGES_REQUESTED,
    EXECUTION_RESUME_FAILED,
    EXECUTION_ABORTED,
)
ALL_EVENTS: tuple[str, ...] = CONTRACT_EVENTS + EXTENSION_EVENTS

#: A machine-readable payload schema for integrators.  The values are JSON
#: types, not runtime validators.
EVENT_PAYLOAD_SCHEMA: Dict[str, Any] = {
    "contract_version": "1.0",
    "required": (
        "event_type",
        "approval_id",
        "run_id",
        "task_id",
        "status",
        "occurred_at",
        "data",
    ),
    "fields": {
        "event_type": "one of ALL_EVENTS",
        "approval_id": "string",
        "run_id": "string",
        "task_id": "string|null",
        "status": "PENDING|APPROVED|REJECTED|CANCELLED|EXPIRED",
        "actor": "string|null",
        "occurred_at": "ISO-8601 UTC string",
        "data": "object",
    },
}


@dataclass(frozen=True)
class ApprovalEvent:
    event_type: str
    approval_id: str
    run_id: str
    task_id: Optional[str]
    status: str
    occurred_at: str
    actor: Optional[str] = None
    data: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.event_type not in ALL_EVENTS:
            raise ValueError(f"unknown HITL event type '{self.event_type}'")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "contract_version": "1.0",
            "event_type": self.event_type,
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "status": self.status,
            "actor": self.actor,
            "occurred_at": self.occurred_at,
            "data": dict(self.data),
        }


class EventEmitter(Protocol):
    def emit(self, event: ApprovalEvent) -> None:
        ...


class NullEventEmitter:
    """Default emitter: events are already durable in the HITL audit table."""

    def emit(self, event: ApprovalEvent) -> None:  # pragma: no cover - trivial
        return None


class CallbackEventEmitter:
    """Collect events in memory; useful for tests and custom integrations."""

    def __init__(self) -> None:
        self.events: List[ApprovalEvent] = []

    def emit(self, event: ApprovalEvent) -> None:
        self.events.append(event)

    def of_type(self, event_type: str) -> List[ApprovalEvent]:
        return [event for event in self.events if event.event_type == event_type]


class CompositeEventEmitter:
    def __init__(self, emitters: Sequence[EventEmitter]) -> None:
        self.emitters = tuple(emitters)

    def emit(self, event: ApprovalEvent) -> None:
        for emitter in self.emitters:
            emitter.emit(event)


class StoreEventEmitter:
    """Optional bridge to the existing orchestrator event store.

    It uses the public ``Store.record_event`` method only.  It does not alter
    the events table, Phase 1 replay data, or the dashboard.
    """

    _LEVELS = {
        APPROVAL_REQUESTED: "INFO",
        APPROVAL_APPROVED: "INFO",
        APPROVAL_REJECTED: "WARN",
        APPROVAL_EXPIRED: "WARN",
        APPROVAL_CANCELLED: "WARN",
        APPROVAL_CHANGES_REQUESTED: "WARN",
        EXECUTION_PAUSED: "INFO",
        EXECUTION_RESUMED: "INFO",
        EXECUTION_RESUME_FAILED: "ERROR",
        EXECUTION_ABORTED: "WARN",
    }

    def __init__(self, store: Any) -> None:
        self.store = store

    def emit(self, event: ApprovalEvent) -> None:
        payload = event.to_dict()
        # Attribute the event to the actor who caused it (the requesting agent
        # for APPROVAL_REQUESTED, the approver for decisions), falling back to
        # the orchestrator. Replay and the dashboard group by ``agent_id``, so
        # this is what makes the approval trail readable per agent.
        agent_id = (
            event.actor
            or payload.get("data", {}).get("requesting_agent")
            or "orchestrator"
        )
        self.store.record_event(
            event.run_id,
            self._LEVELS.get(event.event_type, "INFO"),
            event.event_type.lower(),
            f"{event.event_type}: approval {event.approval_id} is {event.status}",
            role="orchestrator",
            agent_id=agent_id,
            task_id=event.task_id,
            data=payload,
        )


def build_event(
    event_type: str,
    request: ApprovalRequest,
    *,
    actor: Optional[str] = None,
    data: Optional[Dict[str, Any]] = None,
) -> ApprovalEvent:
    return ApprovalEvent(
        event_type=event_type,
        approval_id=request.approval_id,
        run_id=request.run_id,
        task_id=request.task_id,
        status=request.status.value,
        occurred_at=to_iso(utc_now()),
        actor=actor,
        data=dict(data or {}),
    )


def status_event(status: ApprovalStatus) -> str:
    return {
        ApprovalStatus.APPROVED: APPROVAL_APPROVED,
        ApprovalStatus.REJECTED: APPROVAL_REJECTED,
        ApprovalStatus.EXPIRED: APPROVAL_EXPIRED,
        ApprovalStatus.CANCELLED: APPROVAL_CANCELLED,
        ApprovalStatus.PENDING: APPROVAL_REQUESTED,
    }[status]


__all__ = [
    "ALL_EVENTS",
    "APPROVAL_APPROVED",
    "APPROVAL_CANCELLED",
    "APPROVAL_CHANGES_REQUESTED",
    "APPROVAL_EXPIRED",
    "APPROVAL_REJECTED",
    "APPROVAL_REQUESTED",
    "ApprovalEvent",
    "CallbackEventEmitter",
    "CompositeEventEmitter",
    "CONTRACT_EVENTS",
    "EVENT_PAYLOAD_SCHEMA",
    "EXECUTION_ABORTED",
    "EXECUTION_PAUSED",
    "EXECUTION_RESUME_FAILED",
    "EXECUTION_RESUMED",
    "EXTENSION_EVENTS",
    "EventEmitter",
    "NullEventEmitter",
    "StoreEventEmitter",
    "build_event",
    "status_event",
]
