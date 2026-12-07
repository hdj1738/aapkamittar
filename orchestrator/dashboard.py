"""Read-only dashboard for the orchestration runtime.

The dashboard deliberately reads the SQLite state database directly instead of
going through the orchestrator. It never writes, cancels, resumes, or otherwise
changes a run, so it is safe to leave open while work is in progress.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import quote

from . import dashboard_report
from .approvals import pending_approvals, render_pending
from .config import RuntimeConfig
from .contracts import ROLES

#: Shown as a caution rather than a live provider quota. Provider-side rate
#: limits are not exposed by the state database and must not be invented.
QUOTA_NOTE = (
    "Provider quota is not tracked live here. The values below are configured "
    "runtime limits and usage recorded in SQLite. Check the LiteLLM/provider "
    "dashboard for remaining provider quota."
)

_ACTIVE_SUBTASK_STATES = {"READY", "RUNNING", "REVIEW", "REWORK"}
_IMPLEMENTATION_ROLES = {"frontend_engineer", "backend_engineer"}

#: How many live messages the dashboard keeps in the feed.
LIVE_MESSAGE_LIMIT = 400

#: Human-readable summaries for the runtime events, so the live feed explains
#: what an agent is doing instead of showing an opaque event name.
_EVENT_LABELS = {
    "state_transition": "state change",
    "analysis_complete": "analysis finished",
    "context_loaded": "context loaded",
    "context_truncated": "context truncated",
    "context_warning": "context warning",
    "model_call": "model call",
    "plan_ready": "plan ready",
    "plan_invalid": "plan rejected",
    "handoff_invalid": "handoff rejected",
    "handoff_received": "handoff received",
    "review_decision": "review decision",
    "rework_started": "rework started",
    "rework_stalled": "rework stalled",
    "rework_limit": "rework limit reached",
    "worker_blocked": "worker blocked",
    "worker_error": "worker error",
    "dependency_blocked": "dependency blocked",
    "tool_denied": "tool denied",
    "scope_violation": "scope violation",
    "file_changes_dropped": "file changes dropped",
    "qa_decision": "QA decision",
    "audit_decision": "audit decision",
    "final_report": "final report",
    "run_error": "run error",
    "cancelled": "cancelled",
    "cancel_requested": "cancellation requested",
    "resume": "resumed",
    "already_terminal": "already terminal",
    "report_write_failed": "report write failed",
}


def _event_label(event: str) -> str:
    return _EVENT_LABELS.get(event, event.replace("_", " "))


def _parse_ts(value: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp written by the runtime."""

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


def _age_seconds(value: Any, now: Optional[datetime] = None) -> Optional[float]:
    parsed = _parse_ts(value)
    if parsed is None:
        return None
    reference = now or datetime.now(timezone.utc)
    return max(0.0, (reference - parsed).total_seconds())


def _human_age(seconds: Optional[float]) -> str:
    if seconds is None:
        return "-"
    if seconds < 1:
        return "just now"
    if seconds < 60:
        return f"{int(seconds)}s ago"
    if seconds < 3600:
        return f"{int(seconds // 60)}m {int(seconds % 60)}s ago"
    return f"{int(seconds // 3600)}h {int((seconds % 3600) // 60)}m ago"


def _loads(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _connect_readonly(db_path: str) -> sqlite3.Connection:
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"state database not found: {path}")
    uri = "file:" + quote(path.as_posix(), safe="/:") + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def _run_dict(row: sqlite3.Row) -> Dict[str, Any]:
    run = dict(row)
    run["cancel_requested"] = bool(run.get("cancel_requested"))
    run["analysis"] = _loads(run.pop("analysis_json", None), None)
    run["plan"] = _loads(run.pop("plan_json", None), None)
    run["report"] = _loads(run.pop("final_report", None), None)
    run["error"] = _loads(run.pop("error_json", None), None)
    run.pop("context_json", None)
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
    return task


def _event_dict(row: sqlite3.Row) -> Dict[str, Any]:
    event = dict(row)
    event["data"] = _loads(event.pop("data_json", None), {})
    return event


def _select_run(
    connection: sqlite3.Connection, requested: Optional[str]
) -> Optional[Dict[str, Any]]:
    requested = (requested or "latest").strip()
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


def _scope_overlaps(tasks: Sequence[Dict[str, Any]]) -> Dict[str, List[str]]:
    overlaps: Dict[str, List[str]] = {}
    for index, task in enumerate(tasks):
        scope = [entry.rstrip("/") for entry in task.get("scope", []) if entry]
        if not scope:
            continue
        for other in tasks[index + 1 :]:
            other_scope = [
                entry.rstrip("/") for entry in other.get("scope", []) if entry
            ]
            if not other_scope:
                continue
            if any(
                left == right
                or left.startswith(right + "/")
                or right.startswith(left + "/")
                for left in scope
                for right in other_scope
            ):
                overlaps.setdefault(task["task_id"], []).append(other["task_id"])
                overlaps.setdefault(other["task_id"], []).append(task["task_id"])
    return overlaps


def _task_warnings(
    task: Dict[str, Any],
    tasks: Sequence[Dict[str, Any]],
    completed: set[str],
    overlaps: Dict[str, List[str]],
) -> List[str]:
    warnings: List[str] = []
    role = task.get("role", "")
    if role not in ROLES:
        warnings.append(f"unknown role: {role}")
    if role in _IMPLEMENTATION_ROLES and not task.get("scope"):
        warnings.append("implementation task has no declared scope")
    if task.get("state") in _ACTIVE_SUBTASK_STATES:
        missing = [
            dependency
            for dependency in task.get("dependencies", [])
            if dependency not in completed
        ]
        if missing:
            warnings.append("waiting on dependency: " + ", ".join(missing))
    if task["task_id"] in overlaps:
        warnings.append("scope overlaps: " + ", ".join(overlaps[task["task_id"]]))
    if task.get("last_error"):
        warnings.append(str(task["last_error"]))
    qa = task.get("qa") or {}
    if qa.get("decision") in ("REQUEST_REWORK", "REJECT"):
        warnings.append(f"QA decision: {qa.get('decision')}")
    audit = task.get("audit") or {}
    if audit.get("decision") in ("REJECT", "REQUEST_REWORK"):
        warnings.append(f"audit decision: {audit.get('decision')}")
    for violation in audit.get("scope_violations", []) if isinstance(audit, dict) else []:
        warnings.append(f"scope violation: {violation}")
    return warnings


def _role_usage(
    role: str, events: Sequence[Dict[str, Any]]
) -> Dict[str, Any]:
    calls = 0
    failures = 0
    prompt_tokens = 0
    completion_tokens = 0
    duration_ms = 0.0
    aliases: set[str] = set()
    for event in events:
        if event.get("role") != role or event.get("event") != "model_call":
            continue
        calls += 1
        data = event.get("data") or {}
        if not data.get("ok", True):
            failures += 1
        usage = data.get("usage") or {}
        prompt_tokens += int(usage.get("prompt_tokens") or 0)
        completion_tokens += int(usage.get("completion_tokens") or 0)
        duration_ms += _safe_float(data.get("duration_ms"))
        if data.get("model_alias"):
            aliases.add(str(data["model_alias"]))
    return {
        "calls": calls,
        "failures": failures,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "duration_ms": duration_ms,
        "aliases": ", ".join(sorted(aliases)),
    }


def _activity_for(
    role: str,
    state: str,
    current_task: Optional[Dict[str, Any]],
    role_events: Sequence[Dict[str, Any]],
    now: Optional[datetime],
) -> str:
    """Describe, in one line, what an agent is doing right now."""

    last = role_events[-1] if role_events else None
    if state in ("RUNNING", "REVIEW", "REWORK") and current_task:
        task_id = current_task.get("task_id", "?")
        description = (current_task.get("description") or "").strip()
        prefix = {
            "RUNNING": "working on",
            "REVIEW": "under review",
            "REWORK": "reworking",
            "READY": "ready for",
        }.get(state, "on")
        if description:
            return f"{prefix} {task_id}: {description[:120]}"
        return f"{prefix} {task_id}"

    if last is None:
        return "idle - no activity recorded"

    event = str(last.get("event") or "")
    data = last.get("data") or {}
    if event == "model_call":
        alias = data.get("model_alias") or "model"
        duration = _safe_float(data.get("duration_ms"))
        status = "ok" if data.get("ok", True) else "FAILED"
        return f"{status} model call {alias} ({duration:.0f} ms)"
    if event == "review_decision":
        return f"review decision: {last.get('message', '')[:100]}"
    if event == "state_transition":
        return f"state change: {last.get('message', '')[:100]}"
    if event == "plan_ready":
        return "plan produced"
    return _event_label(event)


def _live_messages(
    events: Sequence[Dict[str, Any]], now: Optional[datetime]
) -> List[Dict[str, Any]]:
    """Newest-first feed of runtime events for the live message panel."""

    feed: List[Dict[str, Any]] = []
    for event in events[-LIVE_MESSAGE_LIMIT:]:
        ts = str(event.get("ts") or "")
        parsed = _parse_ts(ts)
        feed.append(
            {
                "ts": ts,
                "time": parsed.strftime("%H:%M:%S") if parsed else ts,
                "level": event.get("level") or "INFO",
                "role": event.get("role") or "-",
                "task_id": event.get("task_id") or "-",
                "event": event.get("event") or "",
                "label": _event_label(str(event.get("event") or "")),
                "message": event.get("message") or "",
                "age_s": _age_seconds(ts, now),
            }
        )
    feed.reverse()
    return feed


def read_snapshot(
    db_path: str,
    run_id: Optional[str] = None,
    limits: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Read a complete dashboard snapshot without modifying the database."""

    limits = dict(limits or {})
    max_rework = int(limits.get("max_rework") or 0)
    try:
        connection = _connect_readonly(db_path)
    except (FileNotFoundError, sqlite3.Error) as exc:
        return {"error": str(exc), "runs": [], "run": None}

    try:
        run_rows = connection.execute(
            "SELECT * FROM runs ORDER BY updated_at DESC, created_at DESC LIMIT 100"
        ).fetchall()
        runs = [_run_dict(row) for row in run_rows]
        run = _select_run(connection, run_id)
        if run is None:
            return {
                "error": "no matching run found",
                "runs": runs,
                "run": None,
                "limits": limits,
            }

        subtasks = [
            _subtask_dict(row)
            for row in connection.execute(
                "SELECT * FROM subtasks WHERE run_id = ? ORDER BY task_id",
                (run["run_id"],),
            ).fetchall()
        ]
        events = [
            _event_dict(row)
            for row in connection.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY id",
                (run["run_id"],),
            ).fetchall()
        ]
    except sqlite3.Error as exc:
        return {"error": f"unable to read state: {exc}", "runs": [], "run": None}
    finally:
        connection.close()

    completed = {
        task["task_id"] for task in subtasks if task.get("state") == "COMPLETED"
    }
    overlaps = _scope_overlaps(subtasks)

    task_rows: List[Dict[str, Any]] = []
    for task in subtasks:
        warnings = _task_warnings(task, subtasks, completed, overlaps)
        task_rows.append(
            {
                **task,
                "warnings": warnings,
                "rework_left": (
                    max(0, max_rework - int(task.get("rework") or 0))
                    if max_rework
                    else None
                ),
            }
        )

    roles = list(ROLES)
    for role in sorted(
        {
            task["role"]
            for task in task_rows
            if task.get("role") is not None and task["role"] not in roles
        }
    ):
        roles.append(role)

    agent_rows: List[Dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    for role in roles:
        role_tasks = [task for task in task_rows if task.get("role") == role]
        role_events = [event for event in events if event.get("role") == role]
        active = [
            task
            for task in role_tasks
            if task.get("state") in _ACTIVE_SUBTASK_STATES
        ]
        current_task = (
            active[0]
            if active
            else (role_tasks[-1] if role_tasks else None)
        )
        if active:
            state = active[0].get("state", "RUNNING")
        elif any(task.get("state") == "FAILED" for task in role_tasks):
            state = "FAILED"
        elif any(task.get("state") == "BLOCKED" for task in role_tasks):
            state = "BLOCKED"
        elif role_tasks:
            state = "IDLE"
        else:
            state = "IDLE"

        last_event = role_events[-1] if role_events else None
        usage = _role_usage(role, events)
        reworks = [int(task.get("rework") or 0) for task in role_tasks]
        agent_rows.append(
            {
                "role": role,
                "state": state,
                "current_task": current_task,
                "tasks": len(role_tasks),
                "done": sum(
                    1 for task in role_tasks if task.get("state") == "COMPLETED"
                ),
                "max_attempts": max(
                    (int(task.get("attempts") or 0) for task in role_tasks),
                    default=0,
                ),
                "max_rework": max(reworks, default=0),
                "rework_left": (
                    max(0, max_rework - max(reworks, default=0))
                    if max_rework
                    else None
                ),
                "last_event": last_event,
                "last_event_age_s": (
                    _age_seconds(last_event.get("ts"), now)
                    if last_event
                    else None
                ),
                "activity": _activity_for(
                    role, state, current_task, role_events, now
                ),
                "usage": usage,
            }
        )

    model_calls = failures = prompt_tokens = completion_tokens = 0
    duration_ms = 0.0
    for event in events:
        if event.get("event") != "model_call":
            continue
        data = event.get("data") or {}
        model_calls += 1
        if not data.get("ok", True):
            failures += 1
        usage = data.get("usage") or {}
        prompt_tokens += int(usage.get("prompt_tokens") or 0)
        completion_tokens += int(usage.get("completion_tokens") or 0)
        duration_ms += _safe_float(data.get("duration_ms"))

    rework_used = max(
        (int(task.get("rework") or 0) for task in task_rows), default=0
    )
    attempts_total = sum(int(task.get("attempts") or 0) for task in task_rows)
    warning_events = [
        event
        for event in events
        if event.get("level") == "ERROR"
        or event.get("event")
        in (
            "tool_denied",
            "scope_violation",
            "handoff_invalid",
            "rework_stalled",
            "dependency_blocked",
            "run_error",
        )
    ]
    task_warnings = [
        f"{task['task_id']}: {warning}"
        for task in task_rows
        for warning in task.get("warnings", [])
    ]
    warnings = [
        f"{event.get('event')}: {event.get('message', '')}"
        for event in warning_events[-30:]
    ]
    warnings.extend(task_warnings)

    usage = {
        "model_calls": model_calls,
        "failures": failures,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "duration_ms": duration_ms,
        "rework_used": rework_used,
        "rework_left": (
            max(0, max_rework - rework_used) if max_rework else None
        ),
        "attempts_total": attempts_total,
        "tasks_total": len(task_rows),
        "tasks_completed": len(completed),
        "tasks_failed": sum(
            1 for task in task_rows if task.get("state") == "FAILED"
        ),
        "tasks_blocked": sum(
            1 for task in task_rows if task.get("state") == "BLOCKED"
        ),
        "events_observed": len(events),
    }

    # ----------------------------------------------------------------- pending approvals
    # Read the audit log (append-only, interceptor-generated) without re-parsing.
    # Reuse the same path resolution as the interceptor: MCP_AUDIT_LOG env var,
    # otherwise fallback to mcp_audit.log alongside the state DB.
    # Missing/empty/malformed → clean "none", never crash the popup.
    try:
        log_path = os.environ.get("MCP_AUDIT_LOG") or str(
            Path(db_path).parent.resolve() / "mcp_audit.log"
        )
        _pending = pending_approvals(log_path)
        approvals_text = render_pending(_pending)
    except Exception:  # broad: never crash the popup for malformed/log issues
        approvals_text = "No pending run-loop approvals."
    # ----------------------------------------------------------------- elapsed
    elapsed_s = _age_seconds(run.get("created_at"), now)

    return {
        "error": None,
        "runs": runs,
        "run": run,
        "tasks": task_rows,
        "agents": agent_rows,
        "events": events,
        "messages": _live_messages(events, now),
        "warnings": warnings,
        "usage": usage,
        "limits": limits,
        "quota_note": QUOTA_NOTE,
        "approvals": approvals_text,
        "elapsed_s": elapsed_s,
    }


def _glance_lines(snapshot: Dict[str, Any]) -> List[str]:
    """A compact digest of the run: state, progress, and who is doing what."""

    run = snapshot.get("run") or {}
    usage = snapshot.get("usage") or {}
    limits = snapshot.get("limits") or {}
    agents = snapshot.get("agents") or []
    warnings = snapshot.get("warnings") or []

    lines = [
        f"Run: {run.get('run_id', 'unknown')}  [{run.get('state', '?')}]  "
        f"{str(run.get('task') or '')[:100]}",
        f"Elapsed: {_human_age(snapshot.get('elapsed_s'))}   "
        f"Updated: {str(run.get('updated_at') or '-')[:19]}   "
        f"Backend: {run.get('model_backend', '-')}",
        f"Tasks: {usage.get('tasks_completed', 0)}/{usage.get('tasks_total', 0)}"
        f" completed, {usage.get('tasks_failed', 0)} failed,"
        f" {usage.get('tasks_blocked', 0)} blocked"
        f"   Attempts: {usage.get('attempts_total', 0)}"
        f"   Rework: {usage.get('rework_used', 0)}"
        f"/{limits.get('max_rework', 'not set')}",
        f"Models: {usage.get('model_calls', 0)} call(s),"
        f" {usage.get('failures', 0)} failed,"
        f" {usage.get('total_tokens', 0)} tokens,"
        f" {snapshot.get('usage', {}).get('duration_ms', 0):.0f} ms observed"
        f"   Events observed: {usage.get('events_observed', 0)}",
    ]

    doing = [
        agent for agent in agents
        if agent.get("state") in ("RUNNING", "REVIEW", "REWORK", "BLOCKED", "FAILED")
    ]
    if doing:
        lines.append("Doing now:")
        for agent in doing:
            detail = agent.get("activity") or "…"
            task = (agent.get("current_task") or {}).get("task_id")
            lines.append(
                f"  · {agent['role']:<18} {agent['state']:<9}"
                f" task={task or '-':<8} {str(detail)[:120]}"
            )
    else:
        lines.append("Doing now: everything idle — the last recorded work is finished.")

    if warnings:
        lines.append("")
        lines.append(f"Warnings ({len(warnings)}):")
        lines.extend(f"  ! {warning}" for warning in warnings[-6:])
    return lines


def _limit_lines(snapshot: Dict[str, Any]) -> List[str]:
    limits = snapshot.get("limits") or {}
    usage = snapshot.get("usage") or {}
    run = snapshot.get("run") or {}
    lines = [
        f"Run: {run.get('run_id', '-')}",
        f"Task: {run.get('task', '-')}",
        f"State: {run.get('state', '-')}   Backend: {run.get('model_backend', '-')}",
        f"Workspace: {run.get('workspace', '-')}",
        f"Elapsed: {_human_age(snapshot.get('elapsed_s'))}",
        "",
        f"Tasks: {usage.get('tasks_completed', 0)}/{usage.get('tasks_total', 0)} completed, "
        f"{usage.get('tasks_failed', 0)} failed, {usage.get('tasks_blocked', 0)} blocked",
        f"Attempts recorded: {usage.get('attempts_total', 0)}",
        f"Model calls: {usage.get('model_calls', 0)} "
        f"({usage.get('failures', 0)} failed)   "
        f"Tokens: {usage.get('prompt_tokens', 0)} prompt + "
        f"{usage.get('completion_tokens', 0)} completion = {usage.get('total_tokens', 0)}",
        f"Observed model time: {usage.get('duration_ms', 0):.0f} ms",
        "",
        "Configured run limits:",
        f"  rework: {usage.get('rework_used', 0)} used / "
        f"{limits.get('max_rework', 'not set')} max"
        + (
            f"  ({usage.get('rework_left')} left)"
            if usage.get("rework_left") is not None
            else ""
        ),
        f"  parallel tasks: {limits.get('max_parallel', 'not set')}",
        f"  steps: {limits.get('max_steps', 'not set')} max; "
        f"{usage.get('events_observed', 0)} events observed",
        f"  plan tasks: {limits.get('max_plan_tasks', 'not set')} max",
        f"  request timeout: {limits.get('request_timeout', 'not set')} s",
        f"  run timeout: {limits.get('run_timeout', 'not set')} s",
        "",
        str(snapshot.get("quota_note") or QUOTA_NOTE),
    ]
    return lines


def run_dashboard(
    db_path: str,
    run_id: str = "latest",
    refresh: float = 1.5,
    limits: Optional[Dict[str, Any]] = None,
) -> int:
    """Open the read-only Tkinter dashboard. Blocks until the window closes."""

    try:
        import tkinter as tk
        from tkinter import ttk
    except ImportError as exc:  # pragma: no cover - platform dependent
        print(f"error: tkinter is not available: {exc}", file=sys.stderr)
        return 2

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"error: unable to open a window: {exc}", file=sys.stderr)
        return 2

    root.title("Multi-Agent Orchestrator — Read-only Dashboard")
    root.geometry("1180x760")
    root.minsize(900, 600)

    from .dashboard_ui import (
        apply_pink_theme,
        brand_header,
        build_replay_tab,
        theme_text,
    )

    apply_pink_theme(root)
    brand_header(
        root,
        "AapkaMittar",
        "Multi-agent orchestrator · read-only",
        right_text="read-only · no controls",
    )

    selected_run = tk.StringVar(value=run_id or "latest")
    status = tk.StringVar(value="loading…")
    auto_refresh = tk.BooleanVar(value=True)
    after_id: List[Optional[str]] = [None]
    closed = [False]

    notebook = ttk.Notebook(root)
    live_frame = ttk.Frame(notebook)
    replay_frame = ttk.Frame(notebook)
    hitl_frame = ttk.Frame(notebook)
    flow_frame = ttk.Frame(notebook)
    files_frame = ttk.Frame(notebook)
    notebook.add(live_frame, text="Live")
    notebook.add(replay_frame, text="Replay / Timeline")
    notebook.add(hitl_frame, text="Human in the loop")
    notebook.add(flow_frame, text="Agent flow")
    notebook.add(files_frame, text="File activity")
    notebook.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

    top = ttk.Frame(live_frame, padding=(8, 8, 8, 4))
    top.pack(fill=tk.X)
    ttk.Label(top, text="Run:").pack(side=tk.LEFT)
    run_combo = ttk.Combobox(top, textvariable=selected_run, width=48)
    run_combo.pack(side=tk.LEFT, padx=(4, 8))
    ttk.Button(
        top,
        text="Refresh",
        command=lambda: refresh_view(),
    ).pack(side=tk.LEFT)
    ttk.Checkbutton(
        top, text="Auto-refresh", variable=auto_refresh
    ).pack(side=tk.LEFT, padx=(12, 0))
    ttk.Label(top, textvariable=status).pack(side=tk.RIGHT)

    glance_frame = ttk.LabelFrame(live_frame, text="At a glance — who is doing what, right now")
    glance_frame.pack(fill=tk.X, padx=8, pady=(0, 4))
    glance_text = tk.Text(
        glance_frame, height=6, wrap=tk.WORD, state=tk.DISABLED
    )
    theme_text(glance_text, mono=True)
    glance_text.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

    panes = ttk.PanedWindow(live_frame, orient=tk.HORIZONTAL)
    panes.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

    agents_frame = ttk.LabelFrame(panes, text="Agents")
    tasks_frame = ttk.LabelFrame(panes, text="Task allocation")
    panes.add(agents_frame, weight=1)
    panes.add(tasks_frame, weight=2)

    agent_columns = (
        "role",
        "state",
        "task",
        "activity",
        "tasks",
        "done",
        "attempts",
        "rework",
        "rework_left",
        "calls",
        "tokens",
        "last",
    )
    agent_tree = ttk.Treeview(
        agents_frame, columns=agent_columns, show="headings", height=14
    )
    for column, label, width in (
        ("role", "Role", 135),
        ("state", "State", 88),
        ("task", "Task", 55),
        ("activity", "Doing now", 330),
        ("tasks", "Tasks", 48),
        ("done", "Done", 48),
        ("attempts", "Att.", 42),
        ("rework", "RW", 38),
        ("rework_left", "RW left", 58),
        ("calls", "Calls", 48),
        ("tokens", "Tokens", 65),
        ("last", "Last message", 340),
    ):
        agent_tree.heading(column, text=label)
        agent_tree.column(
            column,
            width=width,
            anchor=tk.W,
            stretch=column in ("activity", "last"),
        )
    agent_scroll = ttk.Scrollbar(
        agents_frame, orient=tk.VERTICAL, command=agent_tree.yview
    )
    agent_tree.configure(yscrollcommand=agent_scroll.set)
    agent_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    agent_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    task_columns = (
        "task_id",
        "role",
        "state",
        "attempts",
        "rework",
        "left",
        "scope",
        "deps",
        "warning",
    )
    task_tree = ttk.Treeview(
        tasks_frame, columns=task_columns, show="headings", height=14
    )
    for column, label, width in (
        ("task_id", "ID", 70),
        ("role", "Assigned role", 145),
        ("state", "State", 95),
        ("attempts", "Attempts", 65),
        ("rework", "Rework", 60),
        ("left", "Rework left", 80),
        ("scope", "Scope", 170),
        ("deps", "Dependencies", 100),
        ("warning", "Allocation warning", 380),
    ):
        task_tree.heading(column, text=label)
        task_tree.column(column, width=width, anchor=tk.W, stretch=column == "warning")
    task_scroll = ttk.Scrollbar(
        tasks_frame, orient=tk.VERTICAL, command=task_tree.yview
    )
    task_tree.configure(yscrollcommand=task_scroll.set)
    task_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    task_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    bottom = ttk.PanedWindow(live_frame, orient=tk.HORIZONTAL)
    bottom.pack(fill=tk.BOTH, expand=True, padx=8, pady=(4, 8))
    messages_frame = ttk.LabelFrame(bottom, text="Live messages (newest first)")
    side_frame = ttk.Frame(bottom)
    bottom.add(messages_frame, weight=3)
    bottom.add(side_frame, weight=1)

    message_columns = ("time", "role", "task", "event", "message")
    message_tree = ttk.Treeview(
        messages_frame, columns=message_columns, show="headings", height=16
    )
    for column, label, width in (
        ("time", "Time", 70),
        ("role", "Agent", 135),
        ("task", "Task", 55),
        ("event", "Activity", 130),
        ("message", "Message", 780),
    ):
        message_tree.heading(column, text=label)
        message_tree.column(
            column, width=width, anchor=tk.W, stretch=column == "message"
        )
    message_scroll = ttk.Scrollbar(
        messages_frame, orient=tk.VERTICAL, command=message_tree.yview
    )
    message_tree.configure(yscrollcommand=message_scroll.set)
    message_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    message_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    side_panes = ttk.PanedWindow(side_frame, orient=tk.VERTICAL)
    side_panes.pack(fill=tk.BOTH, expand=True)
    limits_frame = ttk.LabelFrame(side_panes, text="Limits and recorded usage")
    warnings_frame = ttk.LabelFrame(side_panes, text="Warnings")
    side_panes.add(limits_frame, weight=1)
    side_panes.add(warnings_frame, weight=1)

    limits_text = tk.Text(limits_frame, height=13, wrap=tk.WORD, state=tk.DISABLED)
    theme_text(limits_text, mono=True)
    limits_text.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
    warnings_text = tk.Text(
        warnings_frame, height=9, wrap=tk.WORD, state=tk.DISABLED
    )
    theme_text(warnings_text, mono=True)
    warnings_text.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

    theme = dashboard_report.PINK_THEME
    for tree in (agent_tree, task_tree, message_tree):
        tree.tag_configure("RUNNING", foreground=theme["working"])
        tree.tag_configure("REVIEW", foreground=theme["reviewing"])
        tree.tag_configure("REWORK", foreground=theme["waiting"])
        tree.tag_configure("FAILED", foreground=theme["failed"])
        tree.tag_configure("BLOCKED", foreground=theme["failed"])
        tree.tag_configure("COMPLETED", foreground=theme["completed"])
        tree.tag_configure("IDLE", foreground=theme["idle"])
        tree.tag_configure(
            "WARNING",
            background=theme["accent_soft"],
            foreground=theme["text"],
        )
    message_tree.tag_configure("WARN", foreground=theme["warning"])
    message_tree.tag_configure("ERROR", foreground=theme["failed"])
    message_tree.tag_configure("DEBUG", foreground=theme["muted"])
    message_tree.tag_configure("orchestrator", foreground=theme["model"])

    def set_text(widget: "tk.Text", text: str) -> None:
        widget.configure(state=tk.NORMAL)
        widget.delete("1.0", tk.END)
        widget.insert(tk.END, text)
        widget.configure(state=tk.DISABLED)

    def refresh_view() -> None:
        if closed[0]:
            return
        snapshot = read_snapshot(
            db_path, selected_run.get(), limits=limits
        )
        run_combo["values"] = [run["run_id"] for run in snapshot.get("runs", [])]
        if snapshot.get("error"):
            status.set(f"ERROR: {snapshot['error']}")
            for tree in (agent_tree, task_tree, message_tree):
                for item in tree.get_children():
                    tree.delete(item)
            set_text(limits_text, snapshot["error"])
            set_text(glance_text, "No run data available.")
            set_text(warnings_text, "No snapshot available.")
        else:
            run = snapshot["run"]
            status.set(
                f"{run.get('state', '-')}  |  {len(snapshot['tasks'])} tasks  |  "
                f"updated {run.get('updated_at', '-')}"
            )
            for tree in (agent_tree, task_tree, message_tree):
                for item in tree.get_children():
                    tree.delete(item)

            for agent in snapshot["agents"]:
                current = agent.get("current_task") or {}
                last = agent.get("last_event") or {}
                tags = (agent["state"],) if agent["state"] in {
                    "RUNNING",
                    "REVIEW",
                    "REWORK",
                    "FAILED",
                    "BLOCKED",
                    "COMPLETED",
                    "IDLE",
                } else ()
                usage = agent.get("usage") or {}
                tokens = int(usage.get("prompt_tokens") or 0) + int(
                    usage.get("completion_tokens") or 0
                )
                agent_tree.insert(
                    "",
                    tk.END,
                    values=(
                        agent["role"],
                        agent["state"],
                        current.get("task_id", "-"),
                        agent.get("activity") or "-",
                        agent["tasks"],
                        agent["done"],
                        agent["max_attempts"],
                        agent["max_rework"],
                        agent["rework_left"] if agent["rework_left"] is not None else "-",
                        usage.get("calls", 0),
                        tokens,
                        (last.get("message") or "-")[:180],
                    ),
                    tags=tags,
                )

            for task in snapshot["tasks"]:
                tags = (task["state"],) if task["state"] in {
                    "RUNNING",
                    "REVIEW",
                    "REWORK",
                    "FAILED",
                    "BLOCKED",
                    "COMPLETED",
                } else ()
                if task["warnings"]:
                    tags = tags + ("WARNING",)
                task_tree.insert(
                    "",
                    tk.END,
                    values=(
                        task["task_id"],
                        task.get("role", "-"),
                        task.get("state", "-"),
                        task.get("attempts", 0),
                        task.get("rework", 0),
                        task["rework_left"] if task["rework_left"] is not None else "-",
                        ", ".join(task.get("scope", [])) or "-",
                        ", ".join(task.get("dependencies", [])) or "-",
                        "; ".join(task["warnings"]) or "-",
                    ),
                    tags=tags,
                )

            for message in snapshot.get("messages", []):
                level = message.get("level", "INFO")
                tags = (level,) if level in ("WARN", "ERROR", "DEBUG") else ()
                role = message.get("role") or "-"
                if role == "orchestrator":
                    tags = tags + ("orchestrator",)
                message_tree.insert(
                    "",
                    tk.END,
                    values=(
                        message.get("time", ""),
                        role,
                        message.get("task_id", "-"),
                        message.get("label", ""),
                        message.get("message", "")[:600],
                    ),
                    tags=tags,
                )

            set_text(limits_text, "\n".join(_limit_lines(snapshot)))
            set_text(glance_text, "\n".join(_glance_lines(snapshot)))
            set_text(
                warnings_text,
                "\n".join(snapshot["warnings"])
                if snapshot["warnings"]
                else "No warnings detected.",
            )

        if auto_refresh.get() and not closed[0]:
            after_id[0] = root.after(
                max(250, int(refresh * 1000)), refresh_view
            )

    def on_run_selected(_event: Any = None) -> None:
        if after_id[0] is not None:
            root.after_cancel(after_id[0])
            after_id[0] = None
        refresh_view()

    def on_close() -> None:
        closed[0] = True
        if after_id[0] is not None:
            root.after_cancel(after_id[0])
        root.destroy()

    run_combo.bind("<<ComboboxSelected>>", on_run_selected)
    root.protocol("WM_DELETE_WINDOW", on_close)

    # ------------------------------------------------------- hub entry points
    def open_observer() -> None:
        """Open the Live Agent Observer as its own read-only popup.

        A separate process with a single-instance guard, so reopening from the
        dashboard can never orphan a second window or touch this process's
        event loop.
        """

        import subprocess  # nosec B404: argv is fixed list with shell=False; values are not user-controlled
        import sys as _sys

        from . import observer

        state_dir = str(Path(db_path).resolve().parent)
        launched, message = observer.launch(
            db_path,
            selected_run.get() or "latest",
            workspace=str(Path(db_path).resolve().parent.parent),
            state_dir=state_dir,
        )
        if not launched and "already open" not in message:
            status.set(f"observer: {message}")
            command = [
                _sys.executable, "-m", "orchestrator", "observer",
                "--db", db_path, "--run", selected_run.get() or "latest",
                "--state-dir", state_dir,
            ]
            try:
                subprocess.Popen(command, start_new_session=True,
                             cwd=str(root_dir()))  # nosec B603 B404: argv is fixed list; values are not user-controlled
            except Exception as exc:  # noqa: BLE001 - best effort
                status.set(f"observer: {type(exc).__name__}: {exc}")
                return
        status.set(
            "observer running — its own window, closes only when you close it"
            if launched
            else "observer already open"
        )

    def open_run_report() -> None:
        """Write and open the end-of-run report for the selected run."""

        from .run_report import build_report, write_report

        state_dir = str(Path(db_path).resolve().parent)
        try:
            from .replay import ReplayService

            with ReplayService(db_path) as service:
                run = service.resolve_run(selected_run.get() or "latest")
            if run is None:
                status.set("no run selected — nothing to report")
                return
            run_id = run["run_id"]
            full = read_run(db_path, run_id)
            sections = build_report(
                full,
                subtasks=read_subtasks(db_path, run_id),
                events=read_events(db_path, run_id),
                task_report=full.get("final_report_obj") or {},
                names={},
                workspace=full.get("workspace"),
            )
            path = write_report(sections, state_dir)
        except Exception as exc:  # noqa: BLE001 - reporting must not break the UI
            status.set(f"report: {type(exc).__name__}: {exc}")
            return
        if path is None:
            status.set("report: unable to write the report")
            return
        status.set(f"report written — {path} (opening)")
        _open_path(path)

    def _open_path(path: Any) -> None:
        import subprocess  # nosec B404: argv is fixed list with shell=False; values are not user-controlled
        import sys as _sys

        opener = "open" if _sys.platform == "darwin" else "xdg-open"
        # Best effort: a platform without a usable opener must not break opening a report.
        with contextlib.suppress(Exception):  # pragma: no cover - platform dependent
            subprocess.Popen([opener, str(path)], start_new_session=True)  # nosec B603 B404: argv is fixed list; opener is system default (open/xdg-open)

    hub = ttk.Frame(top, padding=(0, 0, 0, 0))
    hub.pack(side=tk.RIGHT, padx=(0, 8))
    ttk.Button(
        hub, text="Observer popup", command=open_observer, style="Accent.TButton"
    ).pack(side=tk.LEFT, padx=4)
    ttk.Button(
        hub, text="End-of-run report", command=open_run_report
    ).pack(side=tk.LEFT, padx=4)

    # Each module owns one tab, so a failure in one leaves the others usable.

    for name, frame, builder in (
        ("replay", replay_frame, build_replay_tab),
        ("flow", flow_frame, _build_flow),
        ("files", files_frame, _build_files),
        ("human-in-the-loop", hitl_frame, _build_hitl),
    ):
        try:
            builder(frame, db_path)
        except Exception as exc:  # noqa: BLE001 - keep the other tabs usable
            status.set(f"{name} tab failed to start: {type(exc).__name__}: {exc}")

    refresh_view()
    root.mainloop()
    return 0


def root_dir() -> Any:
    from pathlib import Path as _Path

    return _Path(__file__).resolve().parent.parent


def read_run(db_path: str, run_id: str) -> Dict[str, Any]:
    from .store import Store

    store = Store(db_path)
    try:
        run = store.get_run(run_id) or {}
    finally:
        store.close()
    if run.get("final_report"):
        try:
            run["final_report_obj"] = json.loads(run["final_report"])
        except (TypeError, ValueError):
            run["final_report_obj"] = {}
    else:
        run["final_report_obj"] = {}
    return run


def read_subtasks(db_path: str, run_id: str) -> List[Dict[str, Any]]:
    from .store import Store

    store = Store(db_path)
    try:
        return store.subtasks(run_id)
    finally:
        store.close()


def read_events(db_path: str, run_id: str) -> List[Dict[str, Any]]:
    from .store import Store

    store = Store(db_path)
    try:
        return store.events(run_id, limit=100000)
    finally:
        store.close()


def _build_flow(frame: Any, db_path: str) -> Any:
    from .dashboard_flow_ui import build_flow_tab

    return build_flow_tab(frame, db_path)


def _build_files(frame: Any, db_path: str) -> Any:
    from .dashboard_files_ui import build_files_tab

    return build_files_tab(frame, db_path)


def _build_hitl(frame: Any, db_path: str) -> Any:
    from .dashboard_hitl_ui import build_hitl_tab

    return build_hitl_tab(frame, db_path)


def limits_from_config(config: RuntimeConfig) -> Dict[str, Any]:
    return {
        "max_rework": config.max_rework,
        "max_parallel": config.max_parallel,
        "max_steps": config.max_steps,
        "max_plan_tasks": config.max_plan_tasks,
        "request_timeout": config.request_timeout,
        "run_timeout": config.run_timeout,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only orchestration dashboard")
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--run", default="latest")
    parser.add_argument("--refresh", type=float, default=1.5)
    args = parser.parse_args(argv)

    config = RuntimeConfig.build(
        args.workspace,
        state_dir=args.state_dir,
        manifest_path=args.manifest,
    )
    return run_dashboard(
        str(config.db_path()),
        run_id=args.run,
        refresh=args.refresh,
        limits=limits_from_config(config),
    )


if __name__ == "__main__":
    raise SystemExit(main())
