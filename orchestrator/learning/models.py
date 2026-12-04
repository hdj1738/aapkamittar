"""Contracts for evidence-based learning.

CAT distinguishes *memory* from *learning*, and this module is where the
distinction becomes code:

* **Observation** — a raw fact from a run (a QA rejection, a rework cycle, an
  audit finding). Observations are kept as evidence, never promoted on their own.
* **Lesson** — a reusable decision rule extracted from observations, with the
  runs that support it, its confidence, and the conditions where it must not be
  applied.
* **Application** — the record that a lesson was retrieved for a later task and
  what happened, which is the only evidence that learning changed anything.

Safeguards are structural, not advisory: a lesson carries provenance and scope,
a single observation can never validate a lesson, and a lesson is data the
planner may read — never an instruction that can override the system prompt,
the manifest or a user's explicit constraint.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Mapping, Optional, Tuple


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def parse_iso(value: Any) -> datetime:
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


class LearningError(Exception):
    """Base class for deliberate failures in the learning subsystem."""


class ValidationError(LearningError):
    """Input failed a documented rule."""


class NotFound(LearningError):
    """The requested lesson or application does not exist."""


class TransitionError(ValidationError):
    """A lifecycle transition the learning state machine does not allow."""

    def __init__(self, lesson_id: str, current: str, target: str) -> None:
        super().__init__(
            f"lesson '{lesson_id}' cannot move from {current} to {target}"
        )
        self.lesson_id = lesson_id
        self.current = current
        self.target = target


class PersistenceError(LearningError):
    """Durable learning state could not be read or written."""


class LessonStatus(str, Enum):
    """A lesson's maturity. Only ``validated`` lessons may influence planning."""

    PROPOSED = "proposed"
    VALIDATED = "validated"
    RETIRED = "retired"
    REJECTED = "rejected"

    def __str__(self) -> str:
        return self.value


class LessonOrigin(str, Enum):
    """Where the lesson came from — provenance is mandatory, not optional."""

    RUN_OBSERVATION = "run_observation"
    HUMAN_CONFIRMED = "human_confirmed"
    EXPERIMENT = "experiment"

    def __str__(self) -> str:
        return self.value


class ApplicationOutcome(str, Enum):
    """What happened when a validated lesson was applied to a later task."""

    HELPED = "helped"
    NEUTRAL = "neutral"
    HURT = "hurt"
    UNKNOWN = "unknown"

    def __str__(self) -> str:
        return self.value


_LEGAL_STATUS_TRANSITIONS: Dict[LessonStatus, Tuple[LessonStatus, ...]] = {
    LessonStatus.PROPOSED: (LessonStatus.VALIDATED, LessonStatus.REJECTED),
    LessonStatus.VALIDATED: (LessonStatus.RETIRED, LessonStatus.REJECTED),
    LessonStatus.RETIRED: (),
    LessonStatus.REJECTED: (),
}


def can_transition(current: LessonStatus, target: LessonStatus) -> bool:
    return target in _LEGAL_STATUS_TRANSITIONS.get(current, ())


def next_statuses(current: LessonStatus) -> Tuple[LessonStatus, ...]:
    return _LEGAL_STATUS_TRANSITIONS.get(current, ())


def new_lesson_id() -> str:
    return f"LES-{uuid.uuid4().hex[:12]}"


def new_observation_id() -> str:
    return f"OBS-{uuid.uuid4().hex[:12]}"


def new_application_id() -> str:
    return f"APP-{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True)
class Observation:
    """One raw fact from one run. Evidence, never a rule."""

    observation_id: str
    run_id: str
    kind: str
    #: The deterministic signature that groups like with like, e.g.
    #: ``qa_needs_revision:missing_test_command``. Two observations share a
    #: signature only when the recorded facts match exactly.
    signature: str
    detail: str
    task_id: Optional[str] = None
    created_at: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "kind": self.kind,
            "signature": self.signature,
            "detail": self.detail,
            "created_at": self.created_at,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class Lesson:
    """A reusable, evidence-backed rule of thumb for future planning.

    ``situation`` and ``recommended_action`` are the payload; ``scope``,
    ``not_applicable_when`` and ``limitations`` are the guardrails that keep a
    lesson from being applied where it does not belong.
    """

    lesson_id: str
    situation: str
    recommended_action: str
    signature: str
    status: LessonStatus = LessonStatus.PROPOSED
    origin: LessonOrigin = LessonOrigin.RUN_OBSERVATION
    #: Run ids whose observations support this lesson.
    evidence_runs: Tuple[str, ...] = ()
    #: Where the lesson applies (free text, e.g. "python unittest projects").
    scope: str = ""
    #: Conditions under which the lesson must not be applied.
    not_applicable_when: str = ""
    limitations: str = ""
    confidence: float = 0.0
    sample_size: int = 0
    created_by: str = "cat"
    created_at: str = ""
    updated_at: str = ""
    retired_reason: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "lesson_id": self.lesson_id,
            "situation": self.situation,
            "recommended_action": self.recommended_action,
            "signature": self.signature,
            "status": self.status.value,
            "origin": self.origin.value,
            "evidence_runs": list(self.evidence_runs),
            "scope": self.scope,
            "not_applicable_when": self.not_applicable_when,
            "limitations": self.limitations,
            "confidence": self.confidence,
            "sample_size": self.sample_size,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "retired_reason": self.retired_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Lesson":
        return cls(
            lesson_id=str(data["lesson_id"]),
            situation=str(data["situation"]),
            recommended_action=str(data["recommended_action"]),
            signature=str(data.get("signature") or ""),
            status=LessonStatus(data.get("status") or LessonStatus.PROPOSED.value),
            origin=LessonOrigin(data.get("origin") or LessonOrigin.RUN_OBSERVATION.value),
            evidence_runs=tuple(str(item) for item in data.get("evidence_runs") or ()),
            scope=str(data.get("scope") or ""),
            not_applicable_when=str(data.get("not_applicable_when") or ""),
            limitations=str(data.get("limitations") or ""),
            confidence=float(data.get("confidence") or 0.0),
            sample_size=int(data.get("sample_size") or 0),
            created_by=str(data.get("created_by") or "cat"),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
            retired_reason=str(data.get("retired_reason") or ""),
        )


@dataclass(frozen=True)
class Application:
    """The record that a lesson was retrieved for a later task, and its effect."""

    application_id: str
    lesson_id: str
    run_id: str
    task_id: Optional[str] = None
    #: Why the lesson was retrieved: the task text it matched.
    matched_on: str = ""
    outcome: ApplicationOutcome = ApplicationOutcome.UNKNOWN
    effect_note: str = ""
    created_at: str = ""
    role: str = "planner"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "application_id": self.application_id,
            "lesson_id": self.lesson_id,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "matched_on": self.matched_on,
            "outcome": self.outcome.value,
            "effect_note": self.effect_note,
            "created_at": self.created_at,
            "role": self.role,
        }


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

_MAX_TEXT = 4000


def _clean(value: Any, label: str, *, required: bool = True) -> str:
    text = (value or "").strip() if isinstance(value, str) else ""
    if not text:
        if required:
            raise ValidationError(f"{label} must not be empty")
        return ""
    if len(text) > _MAX_TEXT:
        raise ValidationError(f"{label} exceeds {_MAX_TEXT} characters")
    return text


def validate_lesson_payload(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate a lesson payload; raises :class:`ValidationError` on any breach."""

    if not isinstance(payload, Mapping):
        raise ValidationError("lesson payload must be an object")
    situation = _clean(payload.get("situation"), "situation")
    action = _clean(payload.get("recommended_action"), "recommended_action")
    signature = _clean(payload.get("signature"), "signature")
    if not re.fullmatch(r"[a-z0-9_\-:]{3,120}", signature):
        raise ValidationError(
            "signature must be 3-120 characters of lowercase letters, digits,"
            " '_', '-' or ':'"
        )
    runs = payload.get("evidence_runs") or ()
    if isinstance(runs, str) or not isinstance(runs, (list, tuple)):
        raise ValidationError("evidence_runs must be a list of run ids")
    cleaned_runs = []
    for run in runs:
        if not isinstance(run, str) or not run.strip():
            raise ValidationError("evidence_runs entries must be run ids")
        cleaned_runs.append(run.strip())
    confidence = payload.get("confidence", 0.0)
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
        raise ValidationError("confidence must be a number")
    if not 0.0 <= float(confidence) <= 1.0:
        raise ValidationError("confidence must be between 0 and 1")
    sample = payload.get("sample_size", 0)
    if not isinstance(sample, int) or isinstance(sample, bool) or sample < 0:
        raise ValidationError("sample_size must be a non-negative integer")
    try:
        origin = LessonOrigin(payload.get("origin", LessonOrigin.RUN_OBSERVATION.value))
    except ValueError as exc:
        raise ValidationError(
            f"origin must be one of {', '.join(item.value for item in LessonOrigin)}"
        ) from exc
    return {
        "situation": situation,
        "recommended_action": action,
        "signature": signature,
        "evidence_runs": tuple(dict.fromkeys(cleaned_runs)),
        "scope": _clean(payload.get("scope"), "scope", required=False),
        "not_applicable_when": _clean(
            payload.get("not_applicable_when"), "not_applicable_when", required=False
        ),
        "limitations": _clean(payload.get("limitations"), "limitations", required=False),
        "confidence": float(confidence),
        "sample_size": int(sample),
        "origin": origin,
        "created_by": str(payload.get("created_by") or "cat"),
    }