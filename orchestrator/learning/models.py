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
        super().__init__(f"lesson '{lesson_id}' cannot move from {current} to {target}")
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
# Cognitive core — the episodic surface of the cognitive-learning plan.
#
# Episodes are what one run *was*; experiences are the granular facts inside
# it. Predictions, model versions, benchmarks and preference pairs are the
# evidence that improvement is real. All of it is advisory data: none of it
# can pass, or block, a verification check.
# ---------------------------------------------------------------------------


class MemoryKind(str, Enum):
    """The three memory types the cognitive core keeps apart on purpose."""

    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROCEDURAL = "procedural"

    def __str__(self) -> str:
        return self.value


class EpisodeOutcome(str, Enum):
    """How a run ended, mirroring the orchestrator's verdict vocabulary.

    ``verified_success``/``implemented_unverified``/``partial``/
    ``failed``/``blocked``/``cancelled`` (``orchestrator/reporting.py``)
    map onto SUCCESS/UNVERIFIED/PARTIAL/FAILED/BLOCKED/CANCELLED here.
    """

    SUCCESS = "success"
    UNVERIFIED = "unverified"
    PARTIAL = "partial"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"

    def __str__(self) -> str:
        return self.value


class ExperienceKind(str, Enum):
    """The granular facts one episode is made of."""

    SUCCESS = "success"
    FAILURE = "failure"
    CORRECTION = "correction"
    FEEDBACK = "feedback"
    EVIDENCE = "evidence"

    def __str__(self) -> str:
        return self.value


class FailureFamily(str, Enum):
    """A deterministic family for a failure, derived from evidence."""

    VERIFICATION_GAP = "verification_gap"
    PERMISSION_DENIED = "permission_denied"
    REWORK_LOOP = "rework_loop"
    UNKNOWN = "unknown"

    def __str__(self) -> str:
        return self.value


def new_episode_id() -> str:
    return f"EPI-{uuid.uuid4().hex[:12]}"


def new_experience_id() -> str:
    return f"EXP-{uuid.uuid4().hex[:12]}"


def new_prediction_id() -> str:
    return f"PRD-{uuid.uuid4().hex[:12]}"


def new_benchmark_id() -> str:
    return f"BEN-{uuid.uuid4().hex[:12]}"


def new_preference_id() -> str:
    return f"PREF-{uuid.uuid4().hex[:12]}"


def new_cognition_application_id() -> str:
    return f"CAP-{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True)
class Episode:
    """One attempt at one task — the unit the cognitive core learns from.

    ``(run_id, task_id, kind)`` identifies an episode: a re-capture of the
    same run updates that row instead of adding a duplicate.
    """

    episode_id: str
    run_id: str
    task_id: Optional[str]
    kind: str
    outcome: EpisodeOutcome
    signature: str
    summary: str
    role: str
    model_alias: str
    domain_pack: str
    request: str
    metrics: Mapping[str, Any] = field(default_factory=dict)
    context: Mapping[str, Any] = field(default_factory=dict)
    created_at: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "episode_id": self.episode_id,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "kind": self.kind,
            "outcome": self.outcome.value,
            "signature": self.signature,
            "summary": self.summary,
            "role": self.role,
            "model_alias": self.model_alias,
            "domain_pack": self.domain_pack,
            "request": self.request,
            "metrics": dict(self.metrics),
            "context": dict(self.context),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class Experience:
    """One granular fact inside an episode (a success, a failure, ...)."""

    experience_id: str
    episode_id: str
    kind: ExperienceKind
    source: str
    source_ref: str
    detail: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    created_at: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "experience_id": self.experience_id,
            "episode_id": self.episode_id,
            "kind": self.kind.value,
            "source": self.source,
            "source_ref": self.source_ref,
            "detail": self.detail,
            "payload": dict(self.payload),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class SemanticFact:
    """A validated fact derived from episodes — never a raw observation."""

    fact_id: str
    signature: str
    statement: str
    confidence: float
    sample_size: int
    #: Where the fact came from (lessons, signature statistics, ...).
    source: str = "episodes"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "fact_id": self.fact_id,
            "signature": self.signature,
            "statement": self.statement,
            "confidence": self.confidence,
            "sample_size": self.sample_size,
            "source": self.source,
        }


@dataclass(frozen=True)
class ProceduralStrategy:
    """A how-to-when trace from successful episodes — advisory, never policy."""

    strategy_id: str
    signature: str
    trigger: str
    steps: Tuple[str, ...] = ()
    evidence_runs: Tuple[str, ...] = ()
    confidence: float = 0.0
    sample_size: int = 0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "signature": self.signature,
            "trigger": self.trigger,
            "steps": list(self.steps),
            "evidence_runs": list(self.evidence_runs),
            "confidence": self.confidence,
            "sample_size": self.sample_size,
        }


@dataclass(frozen=True)
class RetrievalResult:
    """What ``MemoryCore.retrieve`` returned, and by which path.

    ``source`` is ``"embedding"`` or ``"token"``; ``fallback`` is True when
    the embedding path was unavailable and token matching answered instead.
    """

    query: str
    source: str
    items: Tuple[Any, ...] = ()
    fallback: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "query": self.query,
            "source": self.source,
            "items": list(self.items),
            "fallback": self.fallback,
        }


@dataclass(frozen=True)
class PredictionRecord:
    """What a model predicted for an episode; ``actual`` is scored later."""

    prediction_id: str
    episode_id: str
    model_name: str
    version: str
    target: str
    subject: str
    predicted: float
    actual: Optional[float] = None
    created_at: str = ""
    #: Shadow rows are evidence only and can never feed a runtime decision.
    shadow: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "prediction_id": self.prediction_id,
            "episode_id": self.episode_id,
            "model_name": self.model_name,
            "version": self.version,
            "target": self.target,
            "subject": self.subject,
            "predicted": self.predicted,
            "actual": self.actual,
            "created_at": self.created_at,
            "shadow": self.shadow,
        }


@dataclass(frozen=True)
class ModelVersion:
    """One immutable model artefact. Promotion and rollback are status rows."""

    model_name: str
    version: str
    status: str = "registered"
    implementation: str = ""
    artifact: Mapping[str, Any] = field(default_factory=dict)
    metrics: Mapping[str, Any] = field(default_factory=dict)
    created_at: str = ""
    promoted_at: Optional[str] = None
    promoted_by: Optional[str] = None
    retired_reason: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "model_name": self.model_name,
            "version": self.version,
            "status": self.status,
            "implementation": self.implementation,
            "artifact": dict(self.artifact),
            "metrics": dict(self.metrics),
            "created_at": self.created_at,
            "promoted_at": self.promoted_at,
            "promoted_by": self.promoted_by,
            "retired_reason": self.retired_reason,
        }


@dataclass(frozen=True)
class BenchmarkResult:
    """One scored run of one model version against held-out cases.

    ``dataset`` pins the reproducibility record (seed, dataset hash, code
    version) so "better" is always a claim about the same evidence.
    """

    benchmark_id: str
    model_name: str
    version: str
    dataset: Mapping[str, Any] = field(default_factory=dict)
    metrics: Mapping[str, Any] = field(default_factory=dict)
    created_by: str = "cat"
    created_at: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "benchmark_id": self.benchmark_id,
            "model_name": self.model_name,
            "version": self.version,
            "dataset": dict(self.dataset),
            "metrics": dict(self.metrics),
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class PreferencePair:
    """One ``chosen``/``rejected`` pair for preference learning."""

    pair_id: str
    episode_id: str
    target: str
    chosen: str
    rejected: str
    context: Mapping[str, Any] = field(default_factory=dict)
    evidence: Tuple[str, ...] = ()
    weight: float = 1.0
    created_at: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "pair_id": self.pair_id,
            "episode_id": self.episode_id,
            "target": self.target,
            "context": dict(self.context),
            "chosen": self.chosen,
            "rejected": self.rejected,
            "evidence": list(self.evidence),
            "weight": self.weight,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class EvalCase:
    """One held-out case for :class:`BenchmarkResult`."""

    case_id: str
    episode_id: str
    target: str
    subject: str
    context: Mapping[str, Any] = field(default_factory=dict)
    expected: float = 0.0
    created_at: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "episode_id": self.episode_id,
            "target": self.target,
            "subject": self.subject,
            "context": dict(self.context),
            "expected": self.expected,
            "created_at": self.created_at,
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
            "signature must be 3-120 characters of lowercase letters, digits, '_', '-' or ':'"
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
