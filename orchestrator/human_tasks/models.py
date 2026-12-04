"""Contracts and the state machine for the Assigned-to-Human workspace.

CAT can read a repository but it cannot hold an account, click consent,
exercise taste, or act in the world. Work that needs those things belongs to
the human, and this module is the vocabulary for handing it over honestly:

* every assignment states *why* a human is needed, so nothing is offloaded to
  create the appearance of collaboration;
* every assignment carries exact instructions, expected output and acceptance
  criteria, so the human knows what "done" means before starting;
* the lifecycle is explicit — ``PROPOSED -> ASSIGNED -> IN_PROGRESS ->
  SUBMITTED -> REVIEWING -> ACCEPTED`` with ``NEEDS_REVISION``, ``BLOCKED``,
  ``CANCELLED`` and ``EXPIRED`` — and only legal transitions exist;
* timestamps are ISO-8601 UTC strings, keeping SQLite rows, CLI output and
  API payloads byte-for-byte comparable.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional, Tuple


def utc_now() -> datetime:
    """Return the current timezone-aware UTC time."""

    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    """Serialise a datetime as an ISO-8601 UTC string."""

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def parse_iso(value: Any) -> datetime:
    """Parse an ISO-8601 timestamp, defaulting to UTC when no zone is given."""

    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    else:
        raise ValueError("timestamp must be an ISO-8601 string")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class HumanTaskError(Exception):
    """Base class for every error this subsystem raises deliberately."""


class ValidationError(HumanTaskError):
    """Input failed a documented rule (schema, lifecycle or reference check)."""


class NotFound(HumanTaskError):
    """The requested assignment, submission or review does not exist."""


class PersistenceError(HumanTaskError):
    """Durable state could not be read or written."""


class TransitionError(ValidationError):
    """A lifecycle transition the state machine does not allow."""

    def __init__(self, assignment_id: str, current: str, target: str) -> None:
        super().__init__(
            f"assignment '{assignment_id}' cannot move from {current} to {target}"
        )
        self.assignment_id = assignment_id
        self.current = current
        self.target = target


class AssignmentStatus(str, Enum):
    """The Assigned-to-Human lifecycle."""

    PROPOSED = "proposed"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    SUBMITTED = "submitted"
    REVIEWING = "reviewing"
    ACCEPTED = "accepted"
    NEEDS_REVISION = "needs_revision"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    EXPIRED = "expired"

    def __str__(self) -> str:
        return self.value


#: Legal transitions. A terminal state transitions to nothing, and any edge not
#: listed here is refused with a :class:`TransitionError` — a forgotten status
#: can never silently masquerade as a skipped one.
_LEGAL_TRANSITIONS: Dict[AssignmentStatus, Tuple[AssignmentStatus, ...]] = {
    AssignmentStatus.PROPOSED: (
        AssignmentStatus.ASSIGNED,
        AssignmentStatus.CANCELLED,
        AssignmentStatus.EXPIRED,
    ),
    AssignmentStatus.ASSIGNED: (
        AssignmentStatus.IN_PROGRESS,
        AssignmentStatus.BLOCKED,
        AssignmentStatus.CANCELLED,
        AssignmentStatus.EXPIRED,
    ),
    AssignmentStatus.IN_PROGRESS: (
        AssignmentStatus.SUBMITTED,
        AssignmentStatus.BLOCKED,
        AssignmentStatus.CANCELLED,
    ),
    AssignmentStatus.BLOCKED: (
        AssignmentStatus.IN_PROGRESS,
        AssignmentStatus.CANCELLED,
        AssignmentStatus.EXPIRED,
    ),
    AssignmentStatus.SUBMITTED: (
        AssignmentStatus.REVIEWING,
        AssignmentStatus.CANCELLED,
    ),
    AssignmentStatus.REVIEWING: (
        AssignmentStatus.ACCEPTED,
        AssignmentStatus.NEEDS_REVISION,
        AssignmentStatus.BLOCKED,
    ),
    AssignmentStatus.NEEDS_REVISION: (
        AssignmentStatus.IN_PROGRESS,
        AssignmentStatus.CANCELLED,
    ),
    AssignmentStatus.ACCEPTED: (),
    AssignmentStatus.CANCELLED: (),
    AssignmentStatus.EXPIRED: (),
}

TERMINAL_STATUSES = frozenset(
    status for status, targets in _LEGAL_TRANSITIONS.items() if not targets
)

#: Statuses in which a past ``due_at`` expires the assignment automatically.
#: A proposal is deliberately excluded: an unassigned idea has no deadline yet.
AUTO_EXPIRING = (
    AssignmentStatus.ASSIGNED,
    AssignmentStatus.IN_PROGRESS,
    AssignmentStatus.BLOCKED,
)


def is_terminal(status: AssignmentStatus) -> bool:
    return status in TERMINAL_STATUSES


def can_transition(current: AssignmentStatus, target: AssignmentStatus) -> bool:
    return target in _LEGAL_TRANSITIONS.get(current, ())


def next_statuses(current: AssignmentStatus) -> Tuple[AssignmentStatus, ...]:
    """The legal successors of *current*, for validation messages and CLIs."""

    return _LEGAL_TRANSITIONS.get(current, ())


class Difficulty(str, Enum):
    EASY = "easy"
    MODERATE = "moderate"
    HARD = "hard"

    def __str__(self) -> str:
        return self.value


class Priority(str, Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"

    def __str__(self) -> str:
        return self.value


class SubmissionKind(str, Enum):
    TEXT = "text"
    FILE = "file"
    LINK = "link"
    DECISION = "decision"
    EVIDENCE = "evidence"

    def __str__(self) -> str:
        return self.value


class ReviewDecision(str, Enum):
    ACCEPT = "accept"
    NEEDS_REVISION = "needs_revision"

    def __str__(self) -> str:
        return self.value


def new_assignment_id() -> str:
    return f"HAT-{uuid.uuid4().hex[:12]}"


def new_submission_id() -> str:
    return f"SUB-{uuid.uuid4().hex[:12]}"


def new_review_id() -> str:
    return f"REV-{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True)
class Submission:
    """One thing the human handed back: text, a file, a link, a decision."""

    submission_id: str
    assignment_id: str
    kind: SubmissionKind
    #: The submitted content. Credential-shaped substrings are removed before
    #: this value is stored (see ``orchestrator.human_tasks.service``), because
    #: the workspace never asks for secrets and never keeps them.
    content: str = ""
    #: Referenced artefacts (paths, URLs) as a list of strings.
    evidence: Tuple[str, ...] = ()
    actor: str = ""
    created_at: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "submission_id": self.submission_id,
            "assignment_id": self.assignment_id,
            "kind": self.kind.value,
            "content": self.content,
            "evidence": list(self.evidence),
            "actor": self.actor,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Submission":
        """Rebuild a submission, coercing serialized values back to their types."""

        return cls(
            submission_id=str(data["submission_id"]),
            assignment_id=str(data["assignment_id"]),
            kind=SubmissionKind(data["kind"]),
            content=str(data.get("content") or ""),
            evidence=tuple(str(item) for item in data.get("evidence") or ()),
            actor=str(data.get("actor") or ""),
            created_at=str(data.get("created_at") or ""),
        )


@dataclass(frozen=True)
class Review:
    """CAT's follow-up on a submission, with the feedback the human reads."""

    review_id: str
    assignment_id: str
    decision: ReviewDecision
    feedback: str
    actor: str
    created_at: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "review_id": self.review_id,
            "assignment_id": self.assignment_id,
            "decision": self.decision.value,
            "feedback": self.feedback,
            "actor": self.actor,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Review":
        return cls(
            review_id=str(data["review_id"]),
            assignment_id=str(data["assignment_id"]),
            decision=ReviewDecision(data["decision"]),
            feedback=str(data.get("feedback") or ""),
            actor=str(data.get("actor") or ""),
            created_at=str(data.get("created_at") or ""),
        )


@dataclass(frozen=True)
class Transition:
    """One append-only audit row: who moved the assignment, and why."""

    transition_id: Optional[int]
    assignment_id: str
    from_status: Optional[str]
    to_status: str
    actor: str
    reason: str
    created_at: str

    def as_dict(self) -> Dict[str, Any]:
        return {
            "transition_id": self.transition_id,
            "assignment_id": self.assignment_id,
            "from_status": self.from_status,
            "to_status": self.to_status,
            "actor": self.actor,
            "reason": self.reason,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class Assignment:
    """One piece of work handed to the human.

    Every field exists because the workspace rules require it: ``why_human``
    keeps the assignment genuine, ``instructions`` and ``expected_output``
    make the handover self-contained, ``acceptance_criteria`` make the
    submission checkable, and ``learning_value`` states what the human gains.
    """

    assignment_id: str
    title: str
    objective: str
    why_human: str
    instructions: Tuple[str, ...]
    prerequisites: Tuple[str, ...] = ()
    expected_output: str = ""
    example: str = ""
    estimated_minutes: int = 0
    difficulty: Difficulty = Difficulty.MODERATE
    acceptance_criteria: Tuple[str, ...] = ()
    learning_value: str = ""
    priority: Priority = Priority.NORMAL
    dependencies: Tuple[str, ...] = ()
    due_at: Optional[str] = None
    #: The CAT run (and task, when known) this assignment was created for, so
    #: the human contribution stays linked to the project outcome.
    linked_run_id: Optional[str] = None
    linked_task_id: Optional[str] = None
    status: AssignmentStatus = AssignmentStatus.PROPOSED
    created_by: str = "cat"
    assigned_to: Optional[str] = None
    created_at: str = ""
    updated_at: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "assignment_id": self.assignment_id,
            "title": self.title,
            "objective": self.objective,
            "why_human": self.why_human,
            "instructions": list(self.instructions),
            "prerequisites": list(self.prerequisites),
            "expected_output": self.expected_output,
            "example": self.example,
            "estimated_minutes": self.estimated_minutes,
            "difficulty": self.difficulty.value,
            "acceptance_criteria": list(self.acceptance_criteria),
            "learning_value": self.learning_value,
            "priority": self.priority.value,
            "dependencies": list(self.dependencies),
            "due_at": self.due_at,
            "linked_run_id": self.linked_run_id,
            "linked_task_id": self.linked_task_id,
            "status": self.status.value,
            "created_by": self.created_by,
            "assigned_to": self.assigned_to,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Assignment":
        """Rebuild an assignment, coercing serialized values back to their types."""

        return cls(
            assignment_id=str(data["assignment_id"]),
            title=str(data["title"]),
            objective=str(data["objective"]),
            why_human=str(data["why_human"]),
            instructions=tuple(str(item) for item in data.get("instructions") or ()),
            prerequisites=tuple(str(item) for item in data.get("prerequisites") or ()),
            expected_output=str(data.get("expected_output") or ""),
            example=str(data.get("example") or ""),
            estimated_minutes=int(data.get("estimated_minutes") or 0),
            difficulty=Difficulty(data.get("difficulty") or Difficulty.MODERATE.value),
            acceptance_criteria=tuple(
                str(item) for item in data.get("acceptance_criteria") or ()
            ),
            learning_value=str(data.get("learning_value") or ""),
            priority=Priority(data.get("priority") or Priority.NORMAL.value),
            dependencies=tuple(str(item) for item in data.get("dependencies") or ()),
            due_at=data.get("due_at"),
            linked_run_id=data.get("linked_run_id"),
            linked_task_id=data.get("linked_task_id"),
            status=AssignmentStatus(data.get("status") or AssignmentStatus.PROPOSED.value),
            created_by=str(data.get("created_by") or "cat"),
            assigned_to=data.get("assigned_to"),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
        )


# ---------------------------------------------------------------------------
# Validation — the rules the workspace promises to enforce
# ---------------------------------------------------------------------------

_MAX_TITLE = 200
_MAX_PROSE = 4000
_MAX_INSTRUCTIONS = 24
_MAX_ITEMS = 20


def _clean_list(values: Any, label: str, *, allow_empty: bool) -> Tuple[str, ...]:
    if values is None:
        values = ()
    if isinstance(values, str) or not isinstance(values, (list, tuple)):
        raise ValidationError(f"{label} must be a list of strings")
    cleaned: List[str] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"{label} entries must be non-empty strings")
        cleaned.append(value.strip())
    if not cleaned and not allow_empty:
        raise ValidationError(f"{label} must not be empty")
    if len(cleaned) > _MAX_ITEMS:
        raise ValidationError(f"{label} has more than {_MAX_ITEMS} entries")
    return tuple(cleaned)


def _clean_prose(value: Any, label: str, *, required: bool = True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be a string")
    text = value.strip()
    if not text:
        if required:
            raise ValidationError(f"{label} must not be empty")
        return ""
    if len(text) > _MAX_PROSE:
        raise ValidationError(f"{label} exceeds {_MAX_PROSE} characters")
    return text


def validate_assignment_payload(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate an assignment payload and return the normalized values.

    The rules are the workspace contract, not decoration: a task without
    instructions, expected output and acceptance criteria cannot be completed
    or checked, so it is refused here rather than discovered at review time.
    """

    if not isinstance(payload, Mapping):
        raise ValidationError("assignment payload must be an object")
    title = _clean_prose(payload.get("title"), "title")
    if len(title) > _MAX_TITLE:
        raise ValidationError(f"title exceeds {_MAX_TITLE} characters")
    objective = _clean_prose(payload.get("objective"), "objective")
    why_human = _clean_prose(payload.get("why_human"), "why_human")
    instructions = _clean_list(payload.get("instructions"), "instructions", allow_empty=False)
    if len(instructions) > _MAX_INSTRUCTIONS:
        raise ValidationError(f"instructions has more than {_MAX_INSTRUCTIONS} steps")
    expected_output = _clean_prose(payload.get("expected_output"), "expected_output")
    acceptance = _clean_list(
        payload.get("acceptance_criteria"), "acceptance_criteria", allow_empty=False
    )
    estimated = payload.get("estimated_minutes", 0)
    if not isinstance(estimated, int) or isinstance(estimated, bool) or estimated <= 0:
        raise ValidationError("estimated_minutes must be a positive integer")
    difficulty_raw = str(payload.get("difficulty", Difficulty.MODERATE.value))
    try:
        difficulty = Difficulty(difficulty_raw)
    except ValueError as exc:
        raise ValidationError(
            f"difficulty must be one of {', '.join(item.value for item in Difficulty)}"
        ) from exc
    priority_raw = str(payload.get("priority", Priority.NORMAL.value))
    try:
        priority = Priority(priority_raw)
    except ValueError as exc:
        raise ValidationError(
            f"priority must be one of {', '.join(item.value for item in Priority)}"
        ) from exc
    due_at = payload.get("due_at")
    if due_at is not None:
        if not isinstance(due_at, str):
            raise ValidationError("due_at must be an ISO-8601 string or null")
        try:
            parse_iso(due_at)
        except ValueError as exc:
            raise ValidationError(f"due_at is not a valid timestamp: {exc}") from exc
    dependencies = _clean_list(
        payload.get("dependencies"), "dependencies", allow_empty=True
    )
    for dependency in dependencies:
        if not re.fullmatch(r"HAT-[0-9a-f]{6,32}", dependency):
            raise ValidationError(f"dependency '{dependency}' is not an assignment id")
    return {
        "title": title,
        "objective": objective,
        "why_human": why_human,
        "instructions": instructions,
        "prerequisites": _clean_list(
            payload.get("prerequisites"), "prerequisites", allow_empty=True
        ),
        "expected_output": expected_output,
        "example": _clean_prose(payload.get("example"), "example", required=False),
        "estimated_minutes": estimated,
        "difficulty": difficulty,
        "acceptance_criteria": acceptance,
        "learning_value": _clean_prose(
            payload.get("learning_value"), "learning_value", required=False
        ),
        "priority": priority,
        "dependencies": dependencies,
        "due_at": due_at,
        "linked_run_id": payload.get("linked_run_id") or None,
        "linked_task_id": payload.get("linked_task_id") or None,
    }