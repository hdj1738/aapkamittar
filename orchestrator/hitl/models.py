"""Contracts and the approval state machine for the HITL subsystem.

This module is intentionally independent of the Phase 1 observability work and
of the native orchestrator.  It defines only the data shapes, validation rules
and legal transitions that every transport (service, API, CLI, adapter) shares.

Design notes
------------
* Timestamps are ISO-8601 strings in UTC.  Strings keep the SQLite rows and
  HTTP payloads byte-for-byte comparable and avoid timezone ambiguity.
* Decisions are immutable records.  A request has at most one final decision;
  the store enforces that with a unique index.
* The only legal state changes are ``PENDING -> APPROVED | REJECTED |
  CANCELLED | EXPIRED``.  Terminal states never transition again.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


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
    return parsed.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"

    @classmethod
    def parse(cls, value: Any) -> "ApprovalStatus":
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().upper())
        except (ValueError, AttributeError) as exc:
            raise ValidationError(
                f"unknown approval status '{value}'; expected one of "
                + ", ".join(item.value for item in cls)
            ) from exc


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @classmethod
    def parse(cls, value: Any) -> "RiskLevel":
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except (ValueError, AttributeError) as exc:
            raise ValidationError(
                f"unknown risk level '{value}'; expected one of "
                + ", ".join(item.value for item in cls)
            ) from exc


RISK_ORDER: Dict[RiskLevel, int] = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
    RiskLevel.CRITICAL: 3,
}


def highest_risk(*levels: RiskLevel) -> RiskLevel:
    """Return the highest risk level from the supplied values."""

    if not levels:
        return RiskLevel.MEDIUM
    return max(levels, key=lambda level: RISK_ORDER[level])


class DecisionKind(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"

    @classmethod
    def parse(cls, value: Any) -> "DecisionKind":
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().upper())
        except (ValueError, AttributeError) as exc:
            raise ValidationError(
                f"unknown decision '{value}'; expected one of "
                + ", ".join(item.value for item in cls)
            ) from exc


#: Terminal states.  No decision may be applied to these states again.
TERMINAL_STATUSES = (
    ApprovalStatus.APPROVED,
    ApprovalStatus.REJECTED,
    ApprovalStatus.CANCELLED,
    ApprovalStatus.EXPIRED,
)

#: Legal state transitions.  A state may always "transition" to itself in the
#: idempotent sense, but the store handles that explicitly rather than treating
#: it as a state change.
APPROVAL_TRANSITIONS: Dict[ApprovalStatus, Tuple[ApprovalStatus, ...]] = {
    ApprovalStatus.PENDING: TERMINAL_STATUSES,
    ApprovalStatus.APPROVED: (),
    ApprovalStatus.REJECTED: (),
    ApprovalStatus.CANCELLED: (),
    ApprovalStatus.EXPIRED: (),
}


def can_transition(current: ApprovalStatus, target: ApprovalStatus) -> bool:
    if current == target:
        return True
    return target in APPROVAL_TRANSITIONS.get(current, ())


def require_transition(current: ApprovalStatus, target: ApprovalStatus) -> None:
    if not can_transition(current, target):
        raise InvalidTransition(
            f"invalid approval transition {current.value} -> {target.value}"
        )


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class HITLError(Exception):
    """Base error for the HITL subsystem.

    ``http_status`` lets the HTTP transport map failures without inspecting
    exception types, and ``code`` is a stable machine-readable identifier.
    """

    code = "hitl_error"
    http_status = 400

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        details: Optional[Mapping[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.details: Dict[str, Any] = dict(details or {})

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ValidationError(HITLError):
    code = "validation_error"
    http_status = 400


class AuthenticationError(HITLError):
    code = "authentication_required"
    http_status = 401


class Unauthorized(HITLError):
    code = "unauthorized"
    http_status = 403


class NotFound(HITLError):
    code = "not_found"
    http_status = 404


class Conflict(HITLError):
    code = "conflict"
    http_status = 409


class InvalidTransition(Conflict):
    code = "invalid_transition"


class Expired(HITLError):
    code = "approval_expired"
    http_status = 410


class PersistenceError(HITLError):
    code = "persistence_failure"
    http_status = 500


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------

APPROVER_ROLES = frozenset({"approver", "supervisor", "admin", "orchestrator_admin"})
ORCHESTRATOR_ROLES = frozenset({"orchestrator", "admin", "orchestrator_admin"})
READER_ROLES = frozenset({"approver", "supervisor", "admin", "orchestrator_admin", "viewer", "agent"})

_ACTOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")


@dataclass(frozen=True)
class Principal:
    """A verified caller identity.

    ``authenticated`` is set by the transport boundary (HTTP token validation
    or the local CLI operator) and must never be inferred from request payloads.
    """

    actor: str
    role: str = "agent"
    authenticated: bool = False
    source: str = "unknown"

    def require_authenticated(self) -> None:
        if not self.authenticated:
            raise AuthenticationError("a verified caller identity is required")
        if not isinstance(self.actor, str) or not _ACTOR_RE.match(self.actor.strip()):
            raise AuthenticationError("a valid actor identity is required")

    @property
    def is_approver(self) -> bool:
        return self.role in APPROVER_ROLES

    @property
    def is_orchestrator(self) -> bool:
        return self.role in ORCHESTRATOR_ROLES

    def as_dict(self) -> Dict[str, Any]:
        return {
            "actor": self.actor,
            "role": self.role,
            "authenticated": self.authenticated,
            "source": self.source,
        }


# ---------------------------------------------------------------------------
# Decision and request records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ApprovalDecision:
    decision_id: str
    approval_id: str
    decision: DecisionKind
    actor: str
    actor_role: str
    reason: str
    decided_at: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "approval_id": self.approval_id,
            "decision": self.decision.value,
            "actor": self.actor,
            "actor_role": self.actor_role,
            "reason": self.reason,
            "decided_at": self.decided_at,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ApprovalRequest:
    approval_id: str
    run_id: str
    task_id: Optional[str]
    requesting_agent: str
    approval_type: str
    description: str
    requested_action: Dict[str, Any]
    risk_level: RiskLevel
    status: ApprovalStatus
    created_at: str
    expires_at: str
    policy_key: Optional[str] = None
    context: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    dedupe_key: Optional[str] = None
    decision: Optional[ApprovalDecision] = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    @property
    def is_pending(self) -> bool:
        return self.status == ApprovalStatus.PENDING

    def is_expired_at(self, now: datetime) -> bool:
        return now >= parse_iso(self.expires_at)

    def as_dict(self, *, include_decision: bool = True) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "requesting_agent": self.requesting_agent,
            "approval_type": self.approval_type,
            "description": self.description,
            "requested_action": dict(self.requested_action),
            "risk_level": self.risk_level.value,
            "status": self.status.value,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "policy_key": self.policy_key,
            "context": dict(self.context),
            "metadata": dict(self.metadata),
            "dedupe_key": self.dedupe_key,
        }
        if include_decision:
            payload["decision"] = self.decision.as_dict() if self.decision else None
        return payload


# ---------------------------------------------------------------------------
# Validation / normalisation
# ---------------------------------------------------------------------------

APPROVAL_ID_RE = re.compile(r"^APR-[A-Z0-9][A-Z0-9-]{6,80}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
_ACTION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/ -]{0,255}$")

MAX_DESCRIPTION = 4000
MAX_ACTION_BYTES = 32_768
MAX_CONTEXT_BYTES = 16_384
MAX_METADATA_BYTES = 16_384
DEFAULT_TTL_SECONDS = 1800
MIN_TTL_SECONDS = 1
MAX_TTL_SECONDS = 30 * 24 * 60 * 60


def new_approval_id(now: Optional[datetime] = None) -> str:
    stamp = (now or utc_now()).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"APR-{stamp}-{uuid.uuid4().hex[:10].upper()}"


def new_decision_id() -> str:
    return f"DEC-{uuid.uuid4().hex[:16].upper()}"


def _json_size(value: Any, limit: int, label: str) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{label} must be JSON serialisable") from exc
    if len(encoded.encode("utf-8")) > limit:
        raise ValidationError(f"{label} exceeds the {limit}-byte limit")
    return encoded


def _require_text(value: Any, label: str, *, max_length: int = 256) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{label} must be a non-empty string")
    text = value.strip()
    if len(text) > max_length:
        raise ValidationError(f"{label} exceeds the {max_length}-character limit")
    return text


def _optional_text(value: Any, label: str, *, max_length: int = 256) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be a string or null")
    text = value.strip()
    if not text:
        return None
    if len(text) > max_length:
        raise ValidationError(f"{label} exceeds the {max_length}-character limit")
    return text


def _require_mapping(value: Any, label: str) -> Dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValidationError(f"{label} must be a JSON object")
    return dict(value)


def validate_approval_id(value: Any) -> str:
    text = _require_text(value, "approval_id", max_length=96)
    if not APPROVAL_ID_RE.match(text):
        raise ValidationError("approval_id has an invalid format")
    return text


def compute_dedupe_key(
    *,
    run_id: str,
    task_id: Optional[str],
    requesting_agent: str,
    approval_type: str,
    requested_action: Mapping[str, Any],
) -> str:
    canonical = {
        "run_id": run_id,
        "task_id": task_id,
        "requesting_agent": requesting_agent,
        "approval_type": approval_type,
        "action": requested_action.get("action"),
        "category": requested_action.get("category"),
        "target": requested_action.get("target"),
    }
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class NormalizedCreate:
    run_id: str
    task_id: Optional[str]
    requesting_agent: str
    approval_type: str
    description: str
    requested_action: Dict[str, Any]
    risk_level: RiskLevel
    created_at: str
    expires_at: str
    policy_key: Optional[str]
    context: Dict[str, Any]
    metadata: Dict[str, Any]
    dedupe_key: str


def normalize_create_payload(
    payload: Mapping[str, Any],
    *,
    now: Optional[datetime] = None,
    default_ttl: int = DEFAULT_TTL_SECONDS,
    max_ttl: int = MAX_TTL_SECONDS,
) -> NormalizedCreate:
    """Validate an inbound approval request and normalise every field."""

    if not isinstance(payload, Mapping):
        raise ValidationError("approval request must be a JSON object")

    current = now or utc_now()
    run_id = _require_text(payload.get("run_id"), "run_id", max_length=128)
    if not _RUN_ID_RE.match(run_id):
        raise ValidationError("run_id has an invalid format")

    task_id = _optional_text(payload.get("task_id"), "task_id", max_length=128)
    if task_id and not _RUN_ID_RE.match(task_id):
        raise ValidationError("task_id has an invalid format")

    requesting_agent = _require_text(
        payload.get("requesting_agent"), "requesting_agent", max_length=128
    )
    if not _RUN_ID_RE.match(requesting_agent):
        raise ValidationError("requesting_agent has an invalid format")

    approval_type = _require_text(
        payload.get("approval_type"), "approval_type", max_length=64
    ).lower()
    if not _TYPE_RE.match(approval_type):
        raise ValidationError("approval_type has an invalid format")

    description = _require_text(
        payload.get("description"), "description", max_length=MAX_DESCRIPTION
    )

    requested_action = _require_mapping(payload.get("requested_action"), "requested_action")
    if not requested_action:
        raise ValidationError("requested_action must not be empty")
    _json_size(requested_action, MAX_ACTION_BYTES, "requested_action")
    action_name = requested_action.get("action")
    if action_name is not None:
        if not isinstance(action_name, str) or not _ACTION_RE.match(action_name.strip()):
            raise ValidationError("requested_action.action has an invalid format")
        requested_action["action"] = action_name.strip()
    target = requested_action.get("target")
    if target is not None and not isinstance(target, str):
        raise ValidationError("requested_action.target must be a string")
    category = requested_action.get("category")
    if category is not None and not isinstance(category, str):
        raise ValidationError("requested_action.category must be a string")

    risk_level = RiskLevel.parse(payload.get("risk_level") or RiskLevel.MEDIUM.value)

    context = _require_mapping(payload.get("context"), "context")
    _json_size(context, MAX_CONTEXT_BYTES, "context")
    metadata = _require_mapping(payload.get("metadata"), "metadata")
    _json_size(metadata, MAX_METADATA_BYTES, "metadata")

    policy_key = _optional_text(payload.get("policy_key"), "policy_key", max_length=128)

    ttl_raw = payload.get("expires_in", default_ttl)
    if isinstance(ttl_raw, bool) or not isinstance(ttl_raw, (int, float)):
        raise ValidationError("expires_in must be a number of seconds")
    ttl = int(ttl_raw)
    if ttl < MIN_TTL_SECONDS or ttl > max_ttl:
        raise ValidationError(
            f"expires_in must be between {MIN_TTL_SECONDS} and {max_ttl} seconds"
        )

    expires_at_value = payload.get("expires_at")
    if expires_at_value is not None:
        try:
            expires = parse_iso(expires_at_value)
        except (TypeError, ValueError) as exc:
            raise ValidationError("expires_at must be an ISO-8601 timestamp") from exc
        if expires <= current:
            raise ValidationError("expires_at must be in the future")
        if (expires - current).total_seconds() > max_ttl:
            raise ValidationError(f"expires_at must be within {max_ttl} seconds")
    else:
        expires = current + timedelta(seconds=ttl)

    dedupe_key = _optional_text(payload.get("dedupe_key"), "dedupe_key", max_length=128)
    if not dedupe_key:
        dedupe_key = compute_dedupe_key(
            run_id=run_id,
            task_id=task_id,
            requesting_agent=requesting_agent,
            approval_type=approval_type,
            requested_action=requested_action,
        )

    return NormalizedCreate(
        run_id=run_id,
        task_id=task_id,
        requesting_agent=requesting_agent,
        approval_type=approval_type,
        description=description,
        requested_action=requested_action,
        risk_level=risk_level,
        created_at=to_iso(current),
        expires_at=to_iso(expires),
        policy_key=policy_key,
        context=context,
        metadata=metadata,
        dedupe_key=dedupe_key,
    )


__all__ = [
    "APPROVAL_TRANSITIONS",
    "APPROVER_ROLES",
    "ApprovalDecision",
    "ApprovalRequest",
    "ApprovalStatus",
    "AuthenticationError",
    "Conflict",
    "DEFAULT_TTL_SECONDS",
    "DecisionKind",
    "Expired",
    "HITLError",
    "InvalidTransition",
    "MAX_TTL_SECONDS",
    "NormalizedCreate",
    "NotFound",
    "ORCHESTRATOR_ROLES",
    "PersistenceError",
    "Principal",
    "RISK_ORDER",
    "READER_ROLES",
    "RiskLevel",
    "TERMINAL_STATUSES",
    "Unauthorized",
    "ValidationError",
    "can_transition",
    "compute_dedupe_key",
    "highest_risk",
    "new_approval_id",
    "new_decision_id",
    "normalize_create_payload",
    "parse_iso",
    "require_transition",
    "to_iso",
    "utc_now",
    "validate_approval_id",
]
