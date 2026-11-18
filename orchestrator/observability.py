"""Human-readable progress and structured event history.

Events are persisted in SQLite (see :mod:`orchestrator.store`) and mirrored to
stderr. Credential-shaped strings are redacted before either destination.
"""

from __future__ import annotations

import sys
from typing import Any, Dict, Optional, TextIO

from .models import redact
from .store import Store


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

    def _emit(
        self,
        level: str,
        event: str,
        message: str,
        *,
        role: Optional[str] = None,
        task_id: Optional[str] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> None:
        safe_message = redact(message, 4000)
        safe_data: Optional[Dict[str, Any]] = None
        if data:
            safe_data = {
                key: redact(value, 1000) if isinstance(value, (str, bytes)) else value
                for key, value in data.items()
            }
        self.store.record_event(
            self.run_id,
            level,
            event,
            safe_message,
            role=role,
            task_id=task_id,
            data=safe_data,
        )
        if self.quiet:
            return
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

    def info(self, event: str, message: str, **kwargs: Any) -> None:
        self._emit("INFO", event, message, **kwargs)

    def warn(self, event: str, message: str, **kwargs: Any) -> None:
        self._emit("WARN", event, message, **kwargs)

    def error(self, event: str, message: str, **kwargs: Any) -> None:
        self._emit("ERROR", event, message, **kwargs)

    def debug(self, event: str, message: str, **kwargs: Any) -> None:
        self._emit("DEBUG", event, message, **kwargs)
