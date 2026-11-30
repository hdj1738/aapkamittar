"""Read-only execution replay service.

The service reconstructs what happened during a recorded run from SQLite only.
It opens the database in ``mode=ro`` and never mutates orchestrator state, never
re-invokes a model and never re-executes a historical tool call.

Phase 1 deliberately separates three detail levels:

* ``metadata``  - event type, agent, timing and status only.
* ``redacted``  - sanitized prompt/tool payloads (credentials always removed).
* ``full``      - the same sanitized payloads; there is no way to read secrets
                  back out, because they were redacted before persistence.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import quote

from .eventtypes import CATEGORIES, categorize, is_failure, label_for, status_for
from .models import redact
from .observability import PAYLOAD_STRING_LIMIT, sanitize_payload
from .reporting import build_report, render_markdown
from .store import RunState

DETAIL_LEVELS = ("metadata", "redacted", "full")
DEFAULT_PAGE_SIZE = 200
MAX_PAGE_SIZE = 2000


# ---------------------------------------------------------------------------
# Connection and row helpers
# ---------------------------------------------------------------------------

def connect_readonly(db_path: str) -> sqlite3.Connection:
    """Open the state database read-only; never creates a missing file."""

    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"state database not found: {path}")
    uri = "file:" + quote(path.as_posix(), safe="/:") + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def _loads(value: Any, default: Any = None) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_ts(value: Any) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _ms_between(start: Any, end: Any) -> Optional[int]:
    first = _parse_ts(start)
    second = _parse_ts(end)
    if first is None or second is None:
        return None
    return max(0, int((second - first).total_seconds() * 1000))


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _page(limit: Any, offset: Any) -> Tuple[int, int]:
    size = _safe_int(limit, DEFAULT_PAGE_SIZE)
    if size < 1:
        size = DEFAULT_PAGE_SIZE
    size = min(size, MAX_PAGE_SIZE)
    start = max(0, _safe_int(offset, 0))
    return size, start


def _run_dict(row: sqlite3.Row) -> Dict[str, Any]:
    run = dict(row)
    run["cancel_requested"] = bool(run.get("cancel_requested"))
    run["analysis"] = _loads(run.pop("analysis_json", None), None)
    run["plan"] = _loads(run.pop("plan_json", None), None)
    run["context"] = _loads(run.pop("context_json", None), None)
    run["report"] = _loads(run.pop("final_report", None), None)
    run["error"] = _loads(run.pop("error_json", None), None)
    return run


def _subtask_dict(row: sqlite3.Row) -> Dict[str, Any]:
    task = dict(row)
    task["dependencies"] = _loads(task.pop("dependencies_json", None), [])
    task["scope"] = _loads(task.pop("scope_json", None), [])
    task["acceptance_criteria"] = _loads(task.pop("acceptance_json", None), [])
    task["expected_output"] = _loads(task.pop("expected_json", None), [])
    task["files_modified"] = _loads(task.pop("files_modified_json", None), [])
    task["handoff"] = _loads(task.pop("handoff_json", None), None)
    task["qa"] = _loads(task.pop("qa_json", None), None)
    task["audit"] = _loads(task.pop("audit_json", None), None)
    task["run_tests"] = bool(task.get("run_tests"))
    return task


def _row_value(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


def _event_dict(
    row: sqlite3.Row,
    *,
    include_payload: bool = False,
    payload_limit: int = PAYLOAD_STRING_LIMIT,
) -> Dict[str, Any]:
    event_name = _row_value(row, "event", "")
    payload = _loads(_row_value(row, "payload_json"), None)
    if payload is None:
        payload = _loads(_row_value(row, "data_json"), None)
    agent_id = _row_value(row, "agent_id") or _row_value(row, "role")
    sequence = _row_value(row, "sequence")
    event_id = _row_value(row, "event_id") or f"EVT-{_row_value(row, 'id')}"
    category = categorize(event_name, _row_value(row, "category"))
    status = status_for(
        event_name, _row_value(row, "level"), _row_value(row, "status")
    )
    result: Dict[str, Any] = {
        "id": _row_value(row, "id"),
        "event_id": event_id,
        "sequence": _safe_int(sequence, _safe_int(_row_value(row, "id"))),
        "ts": _row_value(row, "ts"),
        "level": _row_value(row, "level"),
        "event": event_name,
        "label": label_for(event_name),
        "category": category,
        "status": status,
        "duration_ms": _row_value(row, "duration_ms"),
        "agent_id": agent_id,
        "role": _row_value(row, "role") or agent_id,
        "task_id": _row_value(row, "task_id"),
        "correlation_id": _row_value(row, "correlation_id"),
        "message": _row_value(row, "message"),
        "has_payload": bool(payload),
        "payload_keys": sorted(payload.keys()) if isinstance(payload, dict) else [],
        "payload_size": len(json.dumps(payload)) if payload is not None else 0,
    }
    if include_payload and payload is not None:
        sanitized = sanitize_payload(payload, payload_limit)
        result["payload"] = sanitized
        result["data"] = sanitized
    else:
        result["payload"] = None
        result["data"] = None
    return result


def _event_filters(
    run_id: str,
    *,
    agent: Optional[str] = None,
    category: Optional[str] = None,
    event_type: Optional[str] = None,
    status: Optional[str] = None,
    errors_only: bool = False,
) -> Tuple[str, List[Any]]:
    clauses = ["run_id = ?"]
    params: List[Any] = [run_id]
    if agent:
        clauses.append("COALESCE(agent_id, role) = ?")
        params.append(agent)
    if category:
        clauses.append("COALESCE(category, 'other') = ?")
        params.append(category)
    if event_type:
        clauses.append("event = ?")
        params.append(event_type)
    if status:
        clauses.append("COALESCE(status, '') = ?")
        params.append(status)
    if errors_only:
        clauses.append(
            "(UPPER(level) = 'ERROR'"
            " OR COALESCE(status, '') IN ('failed', 'denied', 'error', 'blocked'))"
        )
    return " WHERE " + " AND ".join(clauses), params


def _event_matches(
    event: Dict[str, Any],
    *,
    agent: Optional[str] = None,
    category: Optional[str] = None,
    event_type: Optional[str] = None,
    status: Optional[str] = None,
    errors_only: bool = False,
) -> bool:
    if agent and (event.get("agent_id") or event.get("role")) != agent:
        return False
    if category and event.get("category") != category:
        return False
    if event_type and event.get("event") != event_type:
        return False
    if status and event.get("status") != status:
        return False
    if errors_only and not is_failure(event.get("event"), event.get("level")):
        if event.get("status") not in ("failed", "denied", "error", "blocked"):
            return False
    return True


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class ReplayService:
    """Historical, read-only view over one state database."""

    def __init__(self, db_path: str) -> None:
        self.db_path = str(db_path)
        self._connection: Optional[sqlite3.Connection] = None
        self._columns_cache: Dict[str, set] = {}

    # --------------------------------------------------------------- lifecycle
    def _connect(self) -> sqlite3.Connection:
        if self._connection is None:
            self._connection = connect_readonly(self.db_path)
        return self._connection

    def _columns(self, table: str) -> set:
        """Columns present in *table* (cached), for v1/v2 compatibility."""

        if table not in self._columns_cache:
            rows = self._connect().execute(
                f"PRAGMA table_info({table})"
            ).fetchall()
            self._columns_cache[table] = {str(row["name"]) for row in rows}
        return self._columns_cache[table]

    def _is_v2(self) -> bool:
        return "sequence" in self._columns("events")

    def _order_by(self) -> str:
        if self._is_v2():
            return "COALESCE(sequence, id) ASC, id ASC"
        return "id ASC"

    def _has_table(self, table: str) -> bool:
        row = self._connect().execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        return row is not None

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> "ReplayService":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # -------------------------------------------------------------------- runs
    def resolve_run(self, identifier: Optional[str]) -> Optional[Dict[str, Any]]:
        requested = (identifier or "latest").strip()
        connection = self._connect()
        if requested.lower() in ("", "latest"):
            row = connection.execute(
                "SELECT * FROM runs ORDER BY updated_at DESC, created_at DESC LIMIT 1"
            ).fetchone()
            return _run_dict(row) if row else None
        row = connection.execute(
            "SELECT * FROM runs WHERE run_id = ?", (requested,)
        ).fetchone()
        if row is not None:
            return _run_dict(row)
        rows = connection.execute(
            "SELECT * FROM runs WHERE UPPER(run_id) LIKE ? ORDER BY updated_at DESC",
            (f"%{requested.upper()}",),
        ).fetchall()
        if len(rows) == 1:
            return _run_dict(rows[0])
        return None

    def runs(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        state: Optional[str] = None,
        workspace: Optional[str] = None,
    ) -> Dict[str, Any]:
        size, start = _page(limit, offset)
        clauses: List[str] = []
        params: List[Any] = []
        if state:
            clauses.append("state = ?")
            params.append(state)
        if workspace:
            clauses.append("workspace = ?")
            params.append(workspace)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        connection = self._connect()
        total = connection.execute(
            f"SELECT COUNT(*) AS total FROM runs{where}", params
        ).fetchone()["total"]
        rows = connection.execute(
            f"SELECT * FROM runs{where}"
            " ORDER BY updated_at DESC, created_at DESC LIMIT ? OFFSET ?",
            params + [size, start],
        ).fetchall()
        return {
            "runs": [_run_dict(row) for row in rows],
            "total": int(total),
            "limit": size,
            "offset": start,
        }

    def run(self, identifier: str) -> Optional[Dict[str, Any]]:
        run = self.resolve_run(identifier)
        if run is None:
            return None
        connection = self._connect()
        run["subtasks"] = [
            _subtask_dict(row)
            for row in connection.execute(
                "SELECT * FROM subtasks WHERE run_id = ? ORDER BY task_id",
                (run["run_id"],),
            ).fetchall()
        ]
        run["transitions"] = [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM transitions WHERE run_id = ? ORDER BY id",
                (run["run_id"],),
            ).fetchall()
        ]
        run["stats"] = self.stats(run["run_id"])
        return run

    # ------------------------------------------------------------------ events
    def events(
        self,
        run_id: str,
        *,
        agent: Optional[str] = None,
        category: Optional[str] = None,
        event_type: Optional[str] = None,
        status: Optional[str] = None,
        errors_only: bool = False,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
        include_payload: bool = False,
        detail: Optional[str] = None,
    ) -> Dict[str, Any]:
        include_payload = self._resolve_detail(detail, include_payload)
        size, start = _page(limit, offset)
        connection = self._connect()
        if self._is_v2():
            where, params = _event_filters(
                run_id,
                agent=agent,
                category=category,
                event_type=event_type,
                status=status,
                errors_only=errors_only,
            )
            total = connection.execute(
                f"SELECT COUNT(*) AS total FROM events{where}", params
            ).fetchone()["total"]
            rows = connection.execute(
                f"SELECT * FROM events{where}"
                f" ORDER BY {self._order_by()} LIMIT ? OFFSET ?",
                params + [size, start],
            ).fetchall()
        else:
            # Pre-migration database: filter in Python so historical runs stay
            # readable before the runtime performs its additive upgrade.
            rows = connection.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()
            matching = [
                row
                for row in rows
                if _event_matches(
                    _event_dict(row, include_payload=False),
                    agent=agent,
                    category=category,
                    event_type=event_type,
                    status=status,
                    errors_only=errors_only,
                )
            ]
            total = len(matching)
            rows = matching[start : start + size]
        return {
            "run_id": run_id,
            "events": [
                _event_dict(row, include_payload=include_payload) for row in rows
            ],
            "total": int(total),
            "limit": size,
            "offset": start,
            "has_more": start + len(rows) < int(total),
        }

    def event(
        self,
        run_id: str,
        event_id: str,
        *,
        detail: Optional[str] = None,
        include_payload: bool = True,
    ) -> Optional[Dict[str, Any]]:
        include = self._resolve_detail(detail, include_payload)
        connection = self._connect()
        text = str(event_id)
        if self._is_v2():
            row = connection.execute(
                "SELECT * FROM events WHERE run_id = ? AND (event_id = ? OR id = ?)",
                (run_id, text, _safe_int(text, -1)),
            ).fetchone()
            if row is None and text.startswith("EVT-"):
                row = connection.execute(
                    "SELECT * FROM events WHERE run_id = ? AND id = ?",
                    (run_id, _safe_int(text[4:], -1)),
                ).fetchone()
        else:
            # Pre-migration databases have no event_id column; only the row id
            # is available, so accept ``EVT-<id>`` and plain numeric ids.
            numeric = text[4:] if text.startswith("EVT-") else text
            if not numeric.isdigit():
                return None
            row = connection.execute(
                "SELECT * FROM events WHERE run_id = ? AND id = ?",
                (run_id, int(numeric)),
            ).fetchone()
        if row is None:
            return None
        event = _event_dict(row, include_payload=include)
        event["run_id"] = run_id
        return event

    def timeline(
        self,
        identifier: str,
        *,
        agent: Optional[str] = None,
        category: Optional[str] = None,
        event_type: Optional[str] = None,
        errors_only: bool = False,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
        include_payload: bool = False,
    ) -> Optional[Dict[str, Any]]:
        run = self.resolve_run(identifier)
        if run is None:
            return None
        page = self.events(
            run["run_id"],
            agent=agent,
            category=category,
            event_type=event_type,
            errors_only=errors_only,
            limit=limit,
            offset=offset,
            include_payload=include_payload,
        )
        return {
            "run": self._run_header(run),
            "stats": self.stats(run["run_id"]),
            "events": page["events"],
            "pagination": {
                "total": page["total"],
                "limit": page["limit"],
                "offset": page["offset"],
                "has_more": page["has_more"],
            },
            "checkpoints": self.checkpoints(run["run_id"]),
            "filters": {
                "agent": agent,
                "category": category,
                "event_type": event_type,
                "errors_only": errors_only,
            },
        }

    # ------------------------------------------------------------- checkpoints
    def checkpoints(self, run_id: str) -> List[Dict[str, Any]]:
        if not self._has_table("checkpoints"):
            return []
        connection = self._connect()
        rows = connection.execute(
            "SELECT * FROM checkpoints WHERE run_id = ? ORDER BY sequence, checkpoint_id",
            (run_id,),
        ).fetchall()
        return [
            {
                "checkpoint_id": row["checkpoint_id"],
                "run_id": row["run_id"],
                "sequence": int(row["sequence"]),
                "state": row["state"],
                "agent_id": row["agent_id"],
                "task_id": row["task_id"],
                "label": row["label"],
                "metadata": _loads(row["metadata_json"], {}) or {},
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # -------------------------------------------------------------- aggregates
    def stats(self, run_id: str) -> Dict[str, Any]:
        connection = self._connect()
        rows = connection.execute(
            "SELECT * FROM events WHERE run_id = ?", (run_id,)
        ).fetchall()
        has_request_events = any(
            _row_value(row, "event")
            in ("model_request_completed", "model_request_failed")
            for row in rows
        )
        by_category: Dict[str, int] = {name: 0 for name in CATEGORIES}
        by_event: Dict[str, int] = {}
        failures = 0
        model_calls = 0
        tool_calls = 0
        agents: set = set()
        duration_total = 0
        for row in rows:
            event = _event_dict(row, include_payload=False)
            category = event["category"]
            by_category[category] = by_category.get(category, 0) + 1
            by_event[event["event"]] = by_event.get(event["event"], 0) + 1
            if event["status"] in ("failed", "denied", "error", "blocked"):
                failures += 1
            if event["event"] == "model_request_completed" or (
                event["event"] == "model_call" and not has_request_events
            ):
                model_calls += 1
            if event["event"] in ("tool_call_completed", "tool_call_started"):
                tool_calls += 1
            if event["duration_ms"]:
                duration_total += _safe_int(event["duration_ms"])
            if event["agent_id"]:
                agents.add(str(event["agent_id"]))
        run_row = connection.execute(
            "SELECT created_at, updated_at FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        return {
            "events": len(rows),
            "by_category": by_category,
            "by_event": by_event,
            "failures": failures,
            "model_calls": model_calls,
            "tool_calls": tool_calls,
            "agents": sorted(agents),
            "agent_count": len(agents),
            "duration_ms": _ms_between(
                run_row["created_at"] if run_row else None,
                run_row["updated_at"] if run_row else None,
            ),
            "sum_event_duration_ms": duration_total,
        }

    def agents(self, run_id: str) -> List[Dict[str, Any]]:
        connection = self._connect()
        rows = connection.execute(
            f"SELECT * FROM events WHERE run_id = ? ORDER BY {self._order_by()}",
            (run_id,),
        ).fetchall()
        has_request_events = any(
            _row_value(row, "event")
            in ("model_request_completed", "model_request_failed")
            for row in rows
        )
        agents: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            event = _event_dict(row, include_payload=False)
            agent = event["agent_id"] or "orchestrator"
            entry = agents.setdefault(
                agent,
                {
                    "agent_id": agent,
                    "events": 0,
                    "model_calls": 0,
                    "tool_calls": 0,
                    "failures": 0,
                    "tasks": set(),
                    "first_ts": event["ts"],
                    "last_ts": event["ts"],
                    "last_event": None,
                },
            )
            entry["events"] += 1
            if event["category"] == "model" and (
                event["event"] == "model_request_completed"
                or (event["event"] == "model_call" and not has_request_events)
            ):
                entry["model_calls"] += 1
            if event["category"] == "tool" and event["event"] == "tool_call_completed":
                entry["tool_calls"] += 1
            if event["status"] in ("failed", "denied", "error", "blocked"):
                entry["failures"] += 1
            if event["task_id"]:
                entry["tasks"].add(event["task_id"])
            entry["last_ts"] = event["ts"]
            entry["last_event"] = {
                "event": event["event"],
                "label": event["label"],
                "ts": event["ts"],
                "status": event["status"],
                "message": event["message"],
            }
        result: List[Dict[str, Any]] = []
        for entry in agents.values():
            entry["tasks"] = sorted(entry["tasks"])
            entry["duration_ms"] = _ms_between(entry["first_ts"], entry["last_ts"])
            result.append(entry)
        return sorted(result, key=lambda item: item["agent_id"])

    def models(
        self, run_id: str, *, include_payload: bool = True
    ) -> Dict[str, Any]:
        connection = self._connect()
        rows = connection.execute(
            f"SELECT * FROM events WHERE run_id = ? ORDER BY {self._order_by()}",
            (run_id,),
        ).fetchall()
        has_request_events = any(
            _row_value(row, "event")
            in ("model_request_completed", "model_request_failed")
            for row in rows
        )
        calls: List[Dict[str, Any]] = []
        summary: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        for row in rows:
            event = _event_dict(row, include_payload=True)
            if event["event"] not in (
                "model_call",
                "model_request_completed",
                "model_request_failed",
            ):
                continue
            if event["event"] == "model_call" and has_request_events:
                # The structured request events supersede the legacy aggregate.
                continue
            payload = event.get("payload") or {}
            usage = payload.get("usage") or {}
            alias = payload.get("model_alias") or payload.get("alias")
            provider = payload.get("provider")
            ok = event["event"] != "model_request_failed" and payload.get("ok", True)
            record = {
                "event_id": event["event_id"],
                "sequence": event["sequence"],
                "ts": event["ts"],
                "agent_id": event["agent_id"],
                "task_id": event["task_id"],
                "purpose": payload.get("purpose"),
                "model_alias": alias,
                "provider": provider,
                "status": event["status"],
                "ok": ok,
                "attempt": payload.get("attempt"),
                "duration_ms": payload.get("duration_ms", event["duration_ms"]),
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                "completion_tokens": int(usage.get("completion_tokens") or 0),
                "total_tokens": int(usage.get("total_tokens") or 0),
                "error": (
                    payload.get("error") or payload.get("error_message")
                )
                if include_payload
                else None,
            }
            calls.append(record)
            key = (
                str(record["agent_id"]),
                str(record["model_alias"]),
                str(record["provider"]),
            )
            bucket = summary.setdefault(
                key,
                {
                    "agent_id": key[0],
                    "model_alias": key[1],
                    "provider": key[2],
                    "calls": 0,
                    "failures": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "duration_ms": 0,
                },
            )
            bucket["calls"] += 1
            if not ok:
                bucket["failures"] += 1
            bucket["prompt_tokens"] += record["prompt_tokens"]
            bucket["completion_tokens"] += record["completion_tokens"]
            bucket["total_tokens"] += record["total_tokens"]
            bucket["duration_ms"] += _safe_int(record["duration_ms"])
        return {"run_id": run_id, "calls": calls, "summary": list(summary.values())}

    def tools(
        self, run_id: str, *, include_payload: bool = True
    ) -> Dict[str, Any]:
        connection = self._connect()
        rows = connection.execute(
            f"SELECT * FROM events WHERE run_id = ? ORDER BY {self._order_by()}",
            (run_id,),
        ).fetchall()
        calls: List[Dict[str, Any]] = []
        summary: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            event = _event_dict(row, include_payload=True)
            if (
                event["category"] != "tool"
                and not str(event["event"]).startswith("tool_")
                and event["event"] != "test_completed"
            ):
                continue
            payload = event.get("payload") or {}
            tool = payload.get("tool") or payload.get("method") or event["event"]
            record = {
                "event_id": event["event_id"],
                "sequence": event["sequence"],
                "ts": event["ts"],
                "event": event["event"],
                "agent_id": event["agent_id"],
                "task_id": event["task_id"],
                "tool": tool,
                "invocation_id": payload.get("invocation_id"),
                "decision": payload.get("decision"),
                "status": event["status"],
                "duration_ms": payload.get("duration_ms", event["duration_ms"]),
                "arguments": payload.get("arguments") if include_payload else None,
                "error": payload.get("error") if include_payload else None,
            }
            calls.append(record)
            bucket = summary.setdefault(
                str(tool),
                {
                    "tool": str(tool),
                    "calls": 0,
                    "completed": 0,
                    "failed": 0,
                    "denied": 0,
                    "duration_ms": 0,
                },
            )
            if event["event"] == "tool_call_started":
                bucket["calls"] += 1
            elif event["event"] == "tool_call_completed":
                bucket["completed"] += 1
            elif event["event"] == "tool_call_failed":
                bucket["failed"] += 1
            elif event["event"] in ("tool_permission_denied", "tool_denied"):
                bucket["denied"] += 1
            bucket["duration_ms"] += _safe_int(record["duration_ms"])
        return {"run_id": run_id, "calls": calls, "summary": list(summary.values())}

    def errors(
        self, run_id: str, *, include_payload: bool = True
    ) -> Dict[str, Any]:
        page = self.events(
            run_id,
            errors_only=True,
            include_payload=include_payload,
            limit=MAX_PAGE_SIZE,
        )
        return {
            "run_id": run_id,
            "errors": page["events"],
            "total": page["total"],
        }

    # ------------------------------------------------------------------ export
    def export_bundle(
        self,
        identifier: str,
        *,
        detail: str = "redacted",
        include_payloads: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Build a self-contained, sanitized bundle for external analysis."""

        include = self._resolve_detail(detail, include_payloads or False)
        run = self.run(identifier)
        if run is None:
            raise KeyError(identifier)
        run_id = run["run_id"]
        events_page = self.events(
            run_id, include_payload=include, limit=MAX_PAGE_SIZE
        )
        events = events_page["events"]
        connection = self._connect()
        subtasks = [
            _subtask_dict(row)
            for row in connection.execute(
                "SELECT * FROM subtasks WHERE run_id = ? ORDER BY task_id",
                (run_id,),
            ).fetchall()
        ]
        transitions = [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM transitions WHERE run_id = ? ORDER BY id",
                (run_id,),
            ).fetchall()
        ]
        report = run.get("report") or build_report(run, subtasks, events)
        bundle = {
            "bundle_version": "1.0",
            "generator": "aapkamittar-replay",
            "generated_at": _iso_now(),
            "redaction": {
                "credentials": "redacted-before-persistence",
                "payloads": "included" if include else "metadata-only",
                "detail_level": detail if include else "metadata",
                "string_truncation_chars": PAYLOAD_STRING_LIMIT,
            },
            "run": sanitize_payload(self._run_header(run)),
            "summary": self.stats(run_id),
            "agents": self.agents(run_id),
            "models": self.models(run_id, include_payload=include),
            "tools": self.tools(run_id, include_payload=include),
            "errors": self.errors(run_id, include_payload=include)["errors"],
            "checkpoints": self.checkpoints(run_id),
            "transitions": transitions,
            "tasks": sanitize_payload(subtasks),
            "events": events,
            "report": sanitize_payload(report),
        }
        return bundle

    def export_markdown(
        self,
        identifier: str,
        *,
        detail: str = "redacted",
    ) -> str:
        bundle = self.export_bundle(identifier, detail=detail)
        run = bundle["run"]
        summary = bundle["summary"]
        lines: List[str] = [
            render_markdown(bundle["report"]),
            "",
            "## Execution timeline",
            "",
            f"- Events recorded: {summary.get('events', 0)}",
            f"- Agents: {', '.join(summary.get('agents') or []) or 'none'}",
            f"- Model calls: {summary.get('model_calls', 0)}",
            f"- Tool calls: {summary.get('tool_calls', 0)}",
            f"- Failures/denials: {summary.get('failures', 0)}",
            "",
            "| seq | time | category | event | agent | task | status | ms | message |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        base = _parse_ts(run.get("created_at"))
        for event in bundle["events"]:
            parsed = _parse_ts(event.get("ts"))
            relative = (
                f"+{(parsed - base).total_seconds():.3f}s"
                if parsed is not None and base is not None
                else ""
            )
            message = redact(event.get("message") or "", 300).replace("|", "\\|")
            lines.append(
                f"| {event.get('sequence')} | {relative} | {event.get('category')} |"
                f" `{event.get('event')}` | {event.get('agent_id') or '-'} |"
                f" {event.get('task_id') or '-'} | {event.get('status')} |"
                f" {event.get('duration_ms') if event.get('duration_ms') is not None else ''} |"
                f" {message} |"
            )
        lines.extend(["", "## Checkpoints", ""])
        if bundle["checkpoints"]:
            for checkpoint in bundle["checkpoints"]:
                lines.append(
                    f"- `{checkpoint['checkpoint_id']}` seq={checkpoint['sequence']}"
                    f" state={checkpoint['state']} label={checkpoint['label']}"
                    f" at {checkpoint['created_at']}"
                )
        else:
            lines.append("- none")
        lines.extend(["", "## Errors and denials", ""])
        if bundle["errors"]:
            for error in bundle["errors"]:
                lines.append(
                    f"- `{error['event']}` ({error['status']}) at {error['ts']}"
                    f" [{error.get('agent_id') or '-'}"
                    f"{'/' + error['task_id'] if error.get('task_id') else ''}]:"
                    f" {redact(error.get('message') or '', 300)}"
                )
        else:
            lines.append("- none")
        lines.append("")
        return "\n".join(lines)

    def export_to_file(
        self,
        identifier: str,
        path: str,
        *,
        fmt: str = "json",
        detail: str = "redacted",
    ) -> str:
        fmt = (fmt or "json").lower()
        if fmt in ("md", "markdown"):
            content = self.export_markdown(identifier, detail=detail)
        elif fmt == "json":
            content = json.dumps(
                self.export_bundle(identifier, detail=detail),
                indent=2,
                ensure_ascii=False,
                default=str,
            )
        else:
            raise ValueError(f"unsupported export format '{fmt}'")
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return str(target)

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _resolve_detail(detail: Optional[str], include_payload: bool) -> bool:
        if detail in ("redacted", "full"):
            return True
        if detail == "metadata":
            return False
        return bool(include_payload)

    @staticmethod
    def _run_header(run: Dict[str, Any]) -> Dict[str, Any]:
        keys = (
            "run_id",
            "task",
            "workspace",
            "manifest_path",
            "model_backend",
            "state",
            "created_at",
            "updated_at",
            "cancel_requested",
            "round",
            "error",
        )
        header = {key: run.get(key) for key in keys}
        header["is_terminal"] = run.get("state") in RunState.TERMINAL
        return header


def export_filename(run_id: str, fmt: str = "json") -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    extension = "md" if str(fmt).lower() in ("md", "markdown") else "json"
    safe_id = "".join(char for char in run_id if char.isalnum() or char in "-_")
    return f"aapkamittar-{safe_id}-{stamp}.{extension}"


def replay_snapshot(
    db_path: str,
    run_id: str = "latest",
    *,
    agent: Optional[str] = None,
    category: Optional[str] = None,
    errors_only: bool = False,
    include_payloads: bool = False,
    limit: int = DEFAULT_PAGE_SIZE,
) -> Dict[str, Any]:
    """Convenience wrapper used by the Tkinter dashboard and tests."""

    if not os.path.exists(db_path):
        return {"error": f"state database not found: {db_path}", "timeline": None}
    try:
        with ReplayService(db_path) as service:
            timeline = service.timeline(
                run_id,
                agent=agent,
                category=category,
                errors_only=errors_only,
                limit=limit,
                include_payload=include_payloads,
            )
            if timeline is None:
                return {
                    "error": f"no matching run found for '{run_id}'",
                    "timeline": None,
                }
            timeline["agents"] = service.agents(timeline["run"]["run_id"])
            return {"error": None, "timeline": timeline}
    except (FileNotFoundError, sqlite3.Error) as exc:
        return {"error": str(exc), "timeline": None}


__all__: Sequence[str] = (
    "ReplayService",
    "connect_readonly",
    "export_filename",
    "replay_snapshot",
    "DETAIL_LEVELS",
)
