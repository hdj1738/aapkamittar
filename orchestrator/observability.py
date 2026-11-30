"""Human-readable progress and structured event history.

Events are persisted in SQLite (see :mod:`orchestrator.store`) and mirrored to
stderr. Credential-shaped strings are redacted before either destination.

Observability must never break a run: persistence failures are counted on the
:class:`EventLog` (``failures`` / ``last_error``) and swallowed.
"""

from __future__ import annotations

import re
import sys
from typing import Any, Dict, List, Optional, TextIO

from .models import redact, _REDACT_PATTERNS
from .store import Store


#: Default truncation budget for a single string inside an event payload.
PAYLOAD_STRING_LIMIT = 4000
_MAX_DEPTH = 6
_MAX_ITEMS = 50

#: Keys whose values are never persisted, regardless of their shape. The
#: pattern is anchored on separators so token *counts* (``prompt_tokens``,
#: ``completion_tokens``) are not mistaken for credentials.
_SENSITIVE_KEY = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?key|secret|password|passwd|authorization"
    r"|credential|private[_-]?key|access[_-]?key|session[_-]?key"
    r"|(?:access|auth|bearer|refresh|session|api)[_-]?token)(?:$|[_-])"
)


def _is_sensitive_key(key: Any) -> bool:
    text = str(key).strip()
    if text.lower() in ("token", "apikey", "api-key"):
        return True
    return bool(_SENSITIVE_KEY.search(text))


def sanitize_payload(
    value: Any,
    limit: int = PAYLOAD_STRING_LIMIT,
    _depth: int = 0,
) -> Any:
    """Recursively redact credential-shaped data from a payload.

    Sensitive key names are replaced outright (their value may be any shape),
    string values are scrubbed with the shared redaction patterns, and depth,
    item count and string length are bounded so one event cannot exhaust the
    state database.

    Args:
        value: The payload value to sanitize.
        limit: Maximum characters kept per string.
        _depth: Internal recursion depth counter.

    Returns:
        A sanitized copy of the value with credential-shaped data replaced.
    """

    if _depth > _MAX_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, str):
        for pattern in _REDACT_PATTERNS:
            value = pattern.sub("[REDACTED]", value)
        if len(value) > limit:
            return value[:limit] + "[TRUNCATED]"
        return value
    if isinstance(value, dict):
        result: Dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _MAX_ITEMS:
                result["[...]"] = "[TRUNCATED]"
                break
            if _is_sensitive_key(key):
                result[key] = "[REDACTED]"
            else:
                result[key] = sanitize_payload(item, limit, _depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        result_list: List[Any] = []
        for index, item in enumerate(value):
            if index >= _MAX_ITEMS:
                result_list.append("[...]")
                break
            result_list.append(sanitize_payload(item, limit, _depth + 1))
        return result_list
    return value


# ---------------------------------------------------------------------------
# EventLog — persists structured events to the orchestrator state database
# ---------------------------------------------------------------------------


class EventLog:
    def __init__(
        self,
        store: Store,
        run_id: str,
        *,
        stream: Optional[TextIO] = None,
        quiet: bool = False,
    ) -> None:
        self.store = store
        self.run_id = run_id
        self.stream = stream if stream is not None else sys.stderr
        self.quiet = quiet
        self.failures = 0
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------ persistence
    def _persist(self, method: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return method(*args, **kwargs)
        except Exception as exc:  # observability must never break a run
            self.failures += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

    def record(
        self,
        event: str,
        message: str = "",
        *,
        level: str = "INFO",
        role: Optional[str] = None,
        task_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
        data: Optional[Dict[str, Any]] = None,
        category: Optional[str] = None,
        status: Optional[str] = None,
        duration_ms: Optional[int] = None,
        correlation_id: Optional[str] = None,
        agent_id: Optional[str] = None,
    ) -> Optional[str]:
        """Persist one structured event. Returns the event id, or ``None``.

        Never raises: a persistence failure is counted in ``self.failures``.
        """

        raw_payload = payload if payload is not None else data
        safe_payload = (
            sanitize_payload(raw_payload) if raw_payload is not None else None
        )
        safe_message = redact(message, 4000)
        identifier = self._persist(
            self.store.record_event,
            self.run_id,
            level,
            event,
            safe_message,
            role=role,
            task_id=task_id,
            data=safe_payload,
            payload=safe_payload,
            duration_ms=duration_ms,
            category=category,
            status=status,
            correlation_id=correlation_id,
            agent_id=agent_id,
        )
        if not self.quiet:
            suffix = ""
            if task_id:
                suffix += f" [{task_id}]"
            if role:
                suffix += f" <{role}>"
            print(
                f"[{self.run_id}] {level:<5} {event}{suffix}: {safe_message}",
                file=self.stream,
                flush=True,
            )
        return identifier

    def checkpoint(
        self,
        name: str,
        *,
        state: str = "RUNNING",
        agent_id: Optional[str] = None,
        task_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        label: Optional[str] = None,
    ) -> Optional[str]:
        """Persist a checkpoint. Never raises; failures are counted."""

        safe_metadata = (
            sanitize_payload(metadata) if metadata is not None else None
        )
        return self._persist(
            self.store.record_checkpoint,
            self.run_id,
            label or name,
            state,
            agent_id=agent_id,
            task_id=task_id,
            metadata=safe_metadata,
        )

    # ---------------------------------------------------------------- helpers
    def info(self, event: str, message: str, **kwargs: Any) -> Optional[str]:
        return self.record(event, message, level="INFO", **kwargs)

    def warn(self, event: str, message: str, **kwargs: Any) -> Optional[str]:
        return self.record(event, message, level="WARN", **kwargs)

    def error(self, event: str, message: str, **kwargs: Any) -> Optional[str]:
        return self.record(event, message, level="ERROR", **kwargs)

    def debug(self, event: str, message: str, **kwargs: Any) -> Optional[str]:
        return self.record(event, message, level="DEBUG", **kwargs)

    def capture_model(
        self,
        *,
        provider: str,
        model_alias: str,
        purpose: Optional[str] = None,
        prompt: Optional[str] = None,
        system: Optional[str] = None,
        response: Optional[str] = None,
        usage: Optional[Dict[str, Any]] = None,
        attempt: int = 1,
        role: Optional[str] = None,
        task_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
        ok: Optional[bool] = None,
    ) -> None:
        """Record a model lifecycle (started -> completed/failed) as events."""

        succeeded = (response is not None) if ok is None else bool(ok)
        common = {
            "provider": provider,
            "model_alias": model_alias,
            "purpose": purpose,
            "attempt": attempt,
            "usage": usage,
        }
        self.record(
            "model_request_started",
            f"model request started: {model_alias}",
            role=role or purpose,
            task_id=task_id,
            payload={**common, "phase": "started"},
            category="model",
            status="started",
            duration_ms=duration_ms,
        )
        if succeeded:
            self.record(
                "model_request_completed",
                response or f"{model_alias} completed",
                role=role or purpose,
                task_id=task_id,
                payload={**common, "phase": "completed", "ok": True},
                category="model",
                status="completed",
                duration_ms=duration_ms,
            )
        else:
            self.record(
                "model_request_failed",
                f"{model_alias} failed",
                level="ERROR",
                role=role or purpose,
                task_id=task_id,
                payload={**common, "phase": "failed", "ok": False},
                category="model",
                status="failed",
                duration_ms=duration_ms,
            )

    def capture_tool(
        self,
        *,
        tool: str,
        invocation_id: Optional[str] = None,
        arguments: Optional[Dict[str, Any]] = None,
        decision: Optional[str] = None,
        status: str = "completed",
        error: Optional[str] = None,
        role: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> None:
        """Record a tool call lifecycle (started -> completed/failed/denied)."""

        common = {
            "tool": tool,
            "invocation_id": invocation_id,
            "arguments": arguments,
            "decision": decision,
            "error": error,
        }
        self.record(
            "tool_call_started",
            f"tool call started: {tool}",
            role=role,
            task_id=task_id,
            payload={**common, "phase": "started"},
            category="tool",
            status="started",
        )
        level = (
            "INFO"
            if status in ("completed",)
            else "ERROR"
            if status in ("failed",)
            else "WARN"
        )
        self.record(
            f"tool_call_{status}",
            f"tool call {status}: {tool}",
            level=level,
            role=role,
            task_id=task_id,
            payload={**common, "phase": status},
            category="tool",
            status=status,
        )
