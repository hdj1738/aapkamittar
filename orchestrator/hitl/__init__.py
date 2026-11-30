"""Human-in-the-loop approval control plane.

The subsystem is intentionally self-contained:

* :mod:`orchestrator.hitl.models` - contracts and state machine
* :mod:`orchestrator.hitl.store` - durable, namespaced SQLite persistence
* :mod:`orchestrator.hitl.policies` - deterministic escalation policies
* :mod:`orchestrator.hitl.service` - lifecycle, authorization and idempotency
* :mod:`orchestrator.hitl.api` - HTTP approval queue
* :mod:`orchestrator.hitl.cli` - standalone CLI
* :mod:`orchestrator.hitl.adapter` - orchestrator pause/resume contract
* :mod:`orchestrator.hitl.events` - proposed event contract

It does not modify Phase 1 observability, the native orchestrator, the existing
dashboard, the permission manifest, LiteLLM routing or MCP governance.
"""

from __future__ import annotations

from .adapter import (
    AdapterError,
    ApprovalGate,
    CallbackAdapter,
    GateResult,
    OrchestratorControlAdapter,
    PauseHandle,
    RecordingAdapter,
    ResumeResult,
)
from .api import APIConfig, create_server
from .events import (
    ALL_EVENTS,
    APPROVAL_APPROVED,
    APPROVAL_CANCELLED,
    APPROVAL_EXPIRED,
    APPROVAL_REJECTED,
    APPROVAL_REQUESTED,
    EXECUTION_PAUSED,
    EXECUTION_RESUMED,
    ApprovalEvent,
    CallbackEventEmitter,
    StoreEventEmitter,
)
from .models import (
    ApprovalDecision,
    ApprovalRequest,
    ApprovalStatus,
    DecisionKind,
    Principal,
    RiskLevel,
)
from .policies import ActionContext, EscalationPolicyEngine
from .service import ApprovalService, CreateResult, DecisionResult
from .store import ApprovalStore, default_db_path

__version__ = "1.0.0"

__all__ = [
    "ALL_EVENTS",
    "APPROVAL_APPROVED",
    "APPROVAL_CANCELLED",
    "APPROVAL_EXPIRED",
    "APPROVAL_REJECTED",
    "APPROVAL_REQUESTED",
    "APIConfig",
    "ActionContext",
    "AdapterError",
    "ApprovalDecision",
    "ApprovalEvent",
    "ApprovalGate",
    "ApprovalRequest",
    "ApprovalService",
    "ApprovalStatus",
    "ApprovalStore",
    "CallbackAdapter",
    "CallbackEventEmitter",
    "CreateResult",
    "DecisionKind",
    "DecisionResult",
    "EscalationPolicyEngine",
    "EXECUTION_PAUSED",
    "EXECUTION_RESUMED",
    "GateResult",
    "OrchestratorControlAdapter",
    "PauseHandle",
    "Principal",
    "RecordingAdapter",
    "ResumeResult",
    "RiskLevel",
    "StoreEventEmitter",
    "__version__",
    "create_server",
    "default_db_path",
]
