"""Approval service: lifecycle, authorization, expiry and idempotency.

The service is transport-agnostic.  The HTTP API, the CLI and the orchestrator
adapter all call the same methods, so the same authorization and validation
rules apply everywhere.

No method in this module executes the operation being approved.  A successful
decision only changes durable approval state and emits an event; the native
orchestrator remains responsible for execution.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .events import (
    APPROVAL_CHANGES_REQUESTED,
    APPROVAL_EXPIRED,
    APPROVAL_REQUESTED,
    CallbackEventEmitter,
    EventEmitter,
    NullEventEmitter,
    build_event,
    status_event,
)
from .models import (
    APPROVER_ROLES,
    ApprovalRequest,
    ApprovalStatus,
    AuthenticationError,
    Conflict,
    DecisionKind,
    Expired,
    HITLError,
    NotFound,
    Principal,
    RiskLevel,
    Unauthorized,
    ValidationError,
    highest_risk,
    new_approval_id,
    normalize_create_payload,
    parse_iso,
    utc_now,
    validate_approval_id,
)
from .policies import (
    ActionContext,
    EscalationPolicyEngine,
    ExecutionAuthorization,
    PolicyDecision,
)
from .store import ApprovalStore


@dataclass(frozen=True)
class CreateResult:
    approval: ApprovalRequest
    deduplicated: bool = False
    policy: Optional[PolicyDecision] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "approval": self.approval.as_dict(),
            "deduplicated": self.deduplicated,
            "policy": self.policy.as_dict() if self.policy else None,
        }


@dataclass(frozen=True)
class DecisionResult:
    approval: ApprovalRequest
    decision: Optional[Any]
    idempotent: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "approval": self.approval.as_dict(),
            "decision": self.decision.as_dict() if self.decision else None,
            "idempotent": self.idempotent,
        }


class ApprovalService:
    def __init__(
        self,
        store: ApprovalStore,
        *,
        policies: Optional[Any] = None,
        emitter: Optional[EventEmitter] = None,
        clock: Callable[[], datetime] = utc_now,
        default_ttl: int = 1800,
        max_ttl: int = 30 * 24 * 60 * 60,
        approver_allowlist: Iterable[str] = (),
        workspace: str = "",
    ) -> None:
        self.store = store
        if isinstance(policies, EscalationPolicyEngine):
            self.policies = policies
        else:
            self.policies = EscalationPolicyEngine(
                policies=policies,
                workspace=workspace,
            )
        self.emitter: EventEmitter = emitter or NullEventEmitter()
        self.clock = clock
        self.default_ttl = int(default_ttl)
        self.max_ttl = int(max_ttl)
        self.approver_allowlist = frozenset(
            actor for actor in approver_allowlist if actor
        )
        self.workspace = workspace

    # ------------------------------------------------------------- event bridge
    def _emit(
        self,
        event_type: str,
        request: ApprovalRequest,
        *,
        actor: Optional[str] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            self.emitter.emit(build_event(event_type, request, actor=actor, data=data))
        except Exception:
            # Event delivery must not roll back a durable decision.  The audit
            # table already contains the authoritative record.
            return

    # -------------------------------------------------------------- create
    def create_request(
        self, payload: Mapping[str, Any], principal: Principal
    ) -> CreateResult:
        principal.require_authenticated()
        normalized = normalize_create_payload(
            payload,
            now=self.clock(),
            default_ttl=self.default_ttl,
            max_ttl=self.max_ttl,
        )

        if (
            not principal.is_orchestrator
            and principal.actor != normalized.requesting_agent
        ):
            raise Unauthorized(
                "the authenticated actor may only request approvals for itself"
            )

        context = ActionContext.from_requested_action(
            normalized.requested_action,
            agent=normalized.requesting_agent,
            run_id=normalized.run_id,
            task_id=normalized.task_id or "",
            workspace=self.workspace,
            metadata={**normalized.metadata, **normalized.context},
        )
        policy = self.policies.evaluate(context)

        risk = normalized.risk_level
        policy_key = normalized.policy_key
        enriched_context = dict(normalized.context)
        if policy.required:
            risk = highest_risk(risk, policy.risk_level)
            policy_key = policy_key or policy.policy_key
            enriched_context.setdefault("escalation", policy.as_dict())
        else:
            policy_key = policy_key or "explicit_human_approval"

        if payload.get("dedupe", True) is not False:
            existing = self.store.find_pending_by_dedupe(
                normalized.dedupe_key, now=self.clock()
            )
            if existing is not None:
                return CreateResult(
                    approval=existing, deduplicated=True, policy=policy
                )

        request = ApprovalRequest(
            approval_id=new_approval_id(self.clock()),
            run_id=normalized.run_id,
            task_id=normalized.task_id,
            requesting_agent=normalized.requesting_agent,
            approval_type=normalized.approval_type,
            description=normalized.description,
            requested_action=normalized.requested_action,
            risk_level=risk,
            status=ApprovalStatus.PENDING,
            created_at=normalized.created_at,
            expires_at=normalized.expires_at,
            policy_key=policy_key,
            context=enriched_context,
            metadata=normalized.metadata,
            dedupe_key=normalized.dedupe_key,
        )
        stored = self.store.create(request)
        self._emit(
            APPROVAL_REQUESTED,
            stored,
            actor=principal.actor,
            data={
                "policy": policy.as_dict(),
                "approval_type": stored.approval_type,
                "risk_level": stored.risk_level.value,
                "requesting_agent": stored.requesting_agent,
            },
        )
        return CreateResult(approval=stored, deduplicated=False, policy=policy)

    # --------------------------------------------------------------- reads
    def _prepare(self) -> None:
        self.expire_due()

    def get(self, approval_id: str, principal: Principal) -> ApprovalRequest:
        principal.require_authenticated()
        self._prepare()
        return self.store.require(validate_approval_id(approval_id))

    def list(
        self,
        principal: Principal,
        *,
        status: Optional[Any] = None,
        run_id: Optional[str] = None,
        agent: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        order: str = "desc",
    ) -> Tuple[List[ApprovalRequest], int]:
        principal.require_authenticated()
        self._prepare()
        return self.store.list(
            status=status,
            run_id=run_id,
            agent=agent,
            limit=limit,
            offset=offset,
            order=order,
        )

    def pending(
        self, principal: Principal, *, limit: int = 50, offset: int = 0
    ) -> Tuple[List[ApprovalRequest], int]:
        principal.require_authenticated()
        self._prepare()
        return self.store.pending(limit=limit, offset=offset)

    def history(
        self, principal: Principal, *, limit: int = 50, offset: int = 0
    ) -> Tuple[List[ApprovalRequest], int]:
        principal.require_authenticated()
        self._prepare()
        return self.store.history(limit=limit, offset=offset)

    def for_run(
        self, run_id: str, principal: Principal, *, limit: int = 100, offset: int = 0
    ) -> Tuple[List[ApprovalRequest], int]:
        principal.require_authenticated()
        self._prepare()
        return self.store.for_run(run_id, limit=limit, offset=offset)

    def audit(
        self, approval_id: str, principal: Principal, *, limit: int = 500
    ) -> List[Dict[str, Any]]:
        principal.require_authenticated()
        self._prepare()
        return self.store.audit_trail(validate_approval_id(approval_id), limit=limit)

    # ------------------------------------------------------------ decisions
    def approve(
        self,
        approval_id: str,
        principal: Principal,
        *,
        reason: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DecisionResult:
        return self._decide(
            approval_id,
            principal,
            DecisionKind.APPROVED,
            reason=reason,
            metadata=metadata,
        )

    def reject(
        self,
        approval_id: str,
        principal: Principal,
        *,
        reason: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DecisionResult:
        return self._decide(
            approval_id,
            principal,
            DecisionKind.REJECTED,
            reason=reason,
            metadata=metadata,
        )

    def cancel(
        self,
        approval_id: str,
        principal: Principal,
        *,
        reason: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DecisionResult:
        return self._decide(
            approval_id,
            principal,
            DecisionKind.CANCELLED,
            reason=reason,
            metadata=metadata,
        )

    def _decide(
        self,
        approval_id: str,
        principal: Principal,
        kind: DecisionKind,
        *,
        reason: str,
        metadata: Optional[Dict[str, Any]],
    ) -> DecisionResult:
        principal.require_authenticated()
        self.expire_due()
        request = self.store.require(validate_approval_id(approval_id))

        if kind == DecisionKind.CANCELLED:
            if not (
                principal.is_approver
                or principal.is_orchestrator
                or principal.actor == request.requesting_agent
            ):
                raise Unauthorized(
                    "only the requester, an approver or the orchestrator may cancel"
                )
        else:
            self._require_approver(principal, request)

        if request.status == ApprovalStatus.EXPIRED and kind != DecisionKind.EXPIRED:
            raise Expired(
                f"approval '{approval_id}' expired at {request.expires_at}"
            )

        try:
            stored, idempotent = self.store.record_decision(
                approval_id,
                kind,
                actor=principal.actor,
                actor_role=principal.role,
                reason=reason,
                metadata=metadata,
                now=self.clock(),
            )
        except Expired:
            latest = self.store.get(approval_id)
            if latest is not None:
                self._emit(
                    APPROVAL_EXPIRED,
                    latest,
                    actor="system:expiry",
                    data={"reason": "request expired before decision"},
                )
            raise

        if not idempotent:
            self._emit(
                status_event(stored.status),
                stored,
                actor=principal.actor,
                data={"reason": reason, "actor_role": principal.role},
            )
        return DecisionResult(
            approval=stored,
            decision=stored.decision,
            idempotent=idempotent,
        )

    def _require_approver(self, principal: Principal, request: ApprovalRequest) -> None:
        if not principal.is_approver:
            raise Unauthorized(
                "the caller is not authorized to decide approvals"
            )
        if self.approver_allowlist and principal.actor not in self.approver_allowlist:
            raise Unauthorized("the caller is not in the approver allowlist")
        if principal.actor == request.requesting_agent:
            raise Unauthorized("an agent cannot approve or reject its own request")

    # ------------------------------------------------------- clarification
    def request_changes(
        self,
        approval_id: str,
        principal: Principal,
        *,
        message: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ApprovalRequest:
        principal.require_authenticated()
        self.expire_due()
        request = self.store.require(validate_approval_id(approval_id))
        self._require_approver(principal, request)
        if request.status != ApprovalStatus.PENDING:
            raise Conflict(
                f"approval '{approval_id}' is {request.status.value};"
                " clarification can only be requested while it is pending"
            )
        if not isinstance(message, str) or not message.strip():
            raise ValidationError("a clarification message is required")
        self.store.add_audit(
            approval_id,
            APPROVAL_CHANGES_REQUESTED,
            principal.actor,
            message.strip()[:4000],
            {"actor_role": principal.role, **(metadata or {})},
        )
        latest = self.store.require(approval_id)
        self._emit(
            APPROVAL_CHANGES_REQUESTED,
            latest,
            actor=principal.actor,
            data={"message": message.strip()[:4000], **(metadata or {})},
        )
        return latest

    # ------------------------------------------------------------- expiry
    def expire_due(self) -> List[ApprovalRequest]:
        ids = self.store.expire_due(now=self.clock())
        expired: List[ApprovalRequest] = []
        for approval_id in ids:
            request = self.store.get(approval_id)
            if request is None:
                continue
            expired.append(request)
            self._emit(
                APPROVAL_EXPIRED,
                request,
                actor="system:expiry",
                data={"reason": "request expired without a human decision"},
            )
        return expired

    # ------------------------------------------------------------ waiting
    def wait_for_decision(
        self,
        approval_id: str,
        *,
        timeout: float = 300.0,
        poll_interval: float = 0.25,
    ) -> ApprovalRequest:
        """Block until the request is terminal or the timeout elapses.

        The returned request may still be PENDING on timeout.  Callers must
        treat that as "not authorized" and must not resume execution.
        """

        if timeout < 0:
            raise ValidationError("timeout must be >= 0")
        poll = max(0.01, float(poll_interval))
        deadline = time.monotonic() + float(timeout)
        while True:
            self.expire_due()
            request = self.store.require(approval_id)
            if request.is_terminal:
                return request
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return request
            time.sleep(min(poll, remaining))

    # --------------------------------------------------------- policy checks
    def policy_check(
        self,
        payload: Mapping[str, Any],
        *,
        agent: str = "",
        run_id: str = "",
        task_id: str = "",
    ) -> PolicyDecision:
        requested_action = payload.get("requested_action", payload)
        if not isinstance(requested_action, Mapping):
            raise ValidationError("requested_action must be a JSON object")
        context = ActionContext.from_requested_action(
            requested_action,
            agent=agent,
            run_id=run_id,
            task_id=task_id,
            workspace=self.workspace,
            metadata=dict(payload.get("metadata") or {}),
        )
        return self.policies.evaluate(context)

    def authorize_execution(
        self,
        *,
        approval_id: Optional[str],
        action: str,
        target: str = "",
        category: str = "",
        agent: str = "",
        run_id: str = "",
        task_id: str = "",
        declared_action: str = "",
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> ExecutionAuthorization:
        """Validate a HITL approval for one operation.

        This is a read-only check.  It never executes the operation and never
        grants governance permissions.
        """

        context = ActionContext(
            action=action,
            target=target,
            category=category,
            agent=agent,
            run_id=run_id,
            task_id=task_id,
            declared_action=declared_action,
            workspace=self.workspace,
            metadata=dict(metadata or {}),
        )
        approval = None
        if approval_id:
            approval = self.store.get(approval_id)
        return self.policies.authorize_execution(
            context, approval, now=self.clock()
        )

    # ------------------------------------------------------ execution audit
    def record_execution_event(
        self,
        approval_id: str,
        event_type: str,
        *,
        actor: str,
        message: str,
        data: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Record a pause/resume outcome in the HITL audit trail and emitter."""

        request = self.store.require(approval_id)
        self.store.add_audit(approval_id, event_type, actor, message, data)
        self._emit(event_type, request, actor=actor, data=data)


__all__ = [
    "ApprovalService",
    "CreateResult",
    "DecisionResult",
]
