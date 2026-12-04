"""Error taxonomy for the orchestrator runtime.

Every failure surfaced by the runtime is classified so that the supervisor can
decide whether it is retryable, whether the task is blocked or failed, and so
that the final report can distinguish failure modes.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Optional


class ErrorCategory(str, Enum):
    """Stable error categories used across the runtime."""

    PERMISSION_DENIED = "permission_denied"
    INVALID_IDENTITY = "invalid_identity"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    RATE_LIMITED = "rate_limited"
    AGENT_CRASH = "agent_crash"
    TASK_TIMEOUT = "task_timeout"
    TEST_FAILURE = "test_failure"
    CONFIGURATION_ERROR = "configuration_error"
    HUMAN_APPROVAL_REQUIRED = "human_approval_required"
    INVALID_MODEL_RESPONSE = "invalid_model_response"
    INVALID_HANDOFF = "invalid_handoff"
    PLAN_REJECTED = "plan_rejected"
    TOOL_DENIED = "tool_denied"
    TOOL_UNAVAILABLE = "tool_unavailable"
    DEPENDENCY_FAILURE = "dependency_failure"
    PERSISTENCE_FAILURE = "persistence_failure"
    CANCELLED = "cancelled"
    INTERNAL_ERROR = "internal_error"


class OrchestratorError(Exception):
    """Base runtime error carrying a category and retryability."""

    def __init__(
        self,
        category: ErrorCategory,
        message: str,
        *,
        retryable: bool = False,
        detail: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.message = message
        self.retryable = retryable
        self.detail = detail or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "category": self.category.value,
            "message": self.message,
            "retryable": self.retryable,
            "detail": self.detail,
        }

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return f"{self.category.value}: {self.message}"


class ConfigurationError(OrchestratorError):
    def __init__(self, message: str, **kwargs: Any) -> None:
        super().__init__(ErrorCategory.CONFIGURATION_ERROR, message, **kwargs)


class ToolDenied(OrchestratorError):
    """A governed tool call was rejected by the permission interceptor."""

    def __init__(self, message: str, *, detail: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCategory.TOOL_DENIED, message, detail=detail)


class ModelResponseError(OrchestratorError):
    """A model returned output that could not be validated."""

    def __init__(self, message: str, *, detail: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(ErrorCategory.INVALID_MODEL_RESPONSE, message, detail=detail)


class HandoffError(OrchestratorError):
    """An agent handoff did not satisfy the 12-field contract."""

    def __init__(self, errors: list[str], *, detail: Optional[Dict[str, Any]] = None) -> None:
        message = "invalid handoff: " + "; ".join(errors) if errors else "invalid handoff"
        super().__init__(ErrorCategory.INVALID_HANDOFF, message, detail=detail or {"errors": errors})
        self.errors = list(errors)
