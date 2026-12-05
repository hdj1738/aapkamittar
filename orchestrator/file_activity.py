"""File Activity Explorer data.

Connects workspace file activity to the agent and task that caused it, using
only what is actually recorded:

* **recorded** — from orchestrator events (``tool_call_started/completed/failed``
  with a path, ``permission_check`` with a path, denials) and from the run's
  subtask ``files_modified`` lists.
* **git** — read-only inspection of the workspace repository (``git log``,
  ``git diff``), used only to add commit context that the orchestrator never
  recorded.

Every row carries its ``source`` so the UI can label "recorded by the run"
against "from Git", and nothing is inferred that no event, subtask field or Git
command supports.
"""

from __future__ import annotations

import subprocess  # nosec B404: subprocess imported for git operations; commands are constructed with fixed argv
from typing import Any, Dict, List, Optional, Sequence, Tuple

RECORDED = "recorded"
GIT = "git"

#: Event names that carry a filesystem path in their payload.
_PATH_EVENTS = (
    "tool_call_started",
    "tool_call_completed",
    "tool_call_failed",
    "permission_check",
    "tool_permission_denied",
    "tool_denied",
)

_ACTION_FROM_EVENT = {
    "files.create": "created",
    "files.write": "modified",
    "files.read": "read",
    "files.list": "listed",
    "files.delete": "deleted",
    "files.move": "moved",
}

_ACTION_FROM_TOOL = {
    "read_file": "read",
    "list_directory": "listed",
    "write_file": "modified",
    "run_tests": "ran tests",
    "verify_changed_files": "verified",
}


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _payload(event: Dict[str, Any]) -> Dict[str, Any]:
    payload = event.get("payload")
    if payload is None:
        payload = event.get("data")
    return payload if isinstance(payload, dict) else {}


def _path_of(event: Dict[str, Any]) -> Optional[str]:
    payload = _payload(event)
    for key in ("path", "target", "file"):
        value = _text(payload.get(key)).strip()
        if value:
            return value
    return None


def _action_of(event: Dict[str, Any], path: Optional[str]) -> str:
    payload = _payload(event)
    method = _text(payload.get("method"))
    if method in _ACTION_FROM_EVENT:
        return _ACTION_FROM_EVENT[method]
    tool = _text(payload.get("tool"))
    if tool in _ACTION_FROM_TOOL:
        return _ACTION_FROM_TOOL[tool]
    name = _text(event.get("event"))
    if name == "permission_check":
        return "checked access to"
    if payload.get("created") is True:
        return "created"
    return "touched"


def _agent_of(event: Dict[str, Any]) -> str:
    return _text(event.get("agent_id")) or _text(event.get("role")) or "orchestrator"


def from_events(
    events: Sequence[Dict[str, Any]],
    *,
    path_prefix: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Every recorded file action, oldest first, one row per event that had a path.

    Denied attempts are kept and marked ``denied`` — the attempt is part of the
    agent's activity history even though nothing was written.
    """

    rows: List[Dict[str, Any]] = []
    for event in events:
        name = _text(event.get("event"))
        if name not in _PATH_EVENTS:
            continue
        path = _path_of(event)
        if not path:
            continue
        if path_prefix and not path.startswith(path_prefix):
            continue
        payload = _payload(event)
        denied = _text(event.get("status")) in ("failed", "denied", "error", "blocked")
        rows.append(
            {
                "source": RECORDED,
                "path": path,
                "action": _action_of(event, path),
                "agent": _agent_of(event),
                "task_id": _text(event.get("task_id")) or None,
                "ts": event.get("ts"),
                "status": "denied" if denied else "ok",
                "reason": _text(payload.get("reason") or payload.get("error")) or None,
                "event": name,
                "event_id": event.get("event_id"),
                "bytes": payload.get("bytes") if isinstance(payload.get("bytes"), int) else None,
                "created": payload.get("created"),
            }
        )
    rows.sort(key=lambda row: (str(row.get("ts") or ""), str(row.get("path"))))
    return rows


def from_subtasks(subtasks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The files a run's own subtask records say were changed, per task."""

    rows: List[Dict[str, Any]] = []
    for task in subtasks or []:
        for path in task.get("files_modified") or []:
            rows.append(
                {
                    "source": RECORDED,
                    "path": _text(path),
                    "action": "modified",
                    "agent": _text(task.get("role")) or "unassigned",
                    "task_id": _text(task.get("task_id")) or None,
                    "ts": task.get("updated_at") or task.get("created_at"),
                    "status": "recorded",
                    "reason": "listed in the task handoff",
                    "event": "subtask_files_modified",
                    "event_id": None,
                    "bytes": None,
                    "created": None,
                }
            )
    return rows


def summarise(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Counters per action, agent and path for the explorer header."""

    by_action: Dict[str, int] = {}
    by_agent: Dict[str, int] = {}
    by_path: Dict[str, int] = {}
    for row in rows:
        key = str(row.get("action") or "touched")
        by_action[key] = by_action.get(key, 0) + 1
        agent = str(row.get("agent") or "unknown")
        by_agent[agent] = by_agent.get(agent, 0) + 1
        path = str(row.get("path") or "unknown")
        by_path[path] = by_path.get(path, 0) + 1
    return {
        "actions": by_action,
        "agents": by_agent,
        "paths": by_path,
        "total": len(rows),
        "denied": sum(1 for row in rows if row.get("status") == "denied"),
    }


# ------------------------------------------------------------------------- git side


def _git(args: Sequence[str], cwd: Optional[str], timeout: float = 5.0) -> Tuple[bool, str]:
    if not cwd:
        return False, ""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )  # nosec B603 B404 B607: argv is fixed list with git executable; values not user-controlled; git is a standard system utility
    except (OSError, subprocess.SubprocessError):
        return False, ""
    if result.returncode != 0:
        return False, ""
    return True, result.stdout


def is_repository(path: Optional[str]) -> bool:
    """True only when *path* itself is (or is inside) a Git working tree."""

    if not path:
        return False
    ok, _ = _git(["rev-parse", "--is-inside-work-tree"], path)
    return ok


def commits_for_paths(
    paths: Sequence[str],
    *,
    workspace: Optional[str],
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Commit context for the given paths, read-only.

    Returns rows the UI can label as ``git``; an empty list means "no commit
    information recorded", which the explorer must say rather than imply that no
    commit happened.
    """

    paths = [path for path in paths if path]
    if not paths or not workspace or not is_repository(workspace):
        return []
    ok, output = _git(
        [
            "log",
            f"-n{max(1, int(limit))}",
            "--date=iso-strict",
            "--format=%H%x1f%h%x1f%an%x1f%ad%x1f%s",
            "--",
            *paths,
        ],
        workspace,
    )
    if not ok:
        return []
    rows: List[Dict[str, Any]] = []
    for line in output.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 5:
            continue
        rows.append(
            {
                "source": GIT,
                "commit": parts[0],
                "short": parts[1],
                "author": parts[2],
                "date": parts[3],
                "subject": parts[4],
                "paths": list(paths),
            }
        )
    return rows


def diff_for_path(path: str, *, workspace: Optional[str], limit: int = 20000) -> Dict[str, Any]:
    """A working-tree diff for one path, truncated for display."""

    if not workspace or not is_repository(workspace):
        return {"source": GIT, "path": path, "available": False, "reason": "no repository"}
    ok, output = _git(["diff", "--", path], workspace)
    if not ok or not output.strip():
        status_ok, status = _git(["status", "--porcelain", "--", path], workspace)
        return {
            "source": GIT,
            "path": path,
            "available": False,
            "reason": "no uncommitted changes recorded"
            if not status_ok or not status.strip()
            else "diff unavailable",
        }
    truncated = output[:limit]
    return {
        "source": GIT,
        "path": path,
        "available": True,
        "truncated": len(output) > limit,
        "diff": truncated,
    }


def workspace_files(workspace: Optional[str]) -> List[str]:
    """Tracked files in the workspace, for a "not touched by this run"-free view."""

    if not workspace or not is_repository(workspace):
        return []
    ok, output = _git(["ls-files"], workspace)
    if not ok:
        return []
    return [line.strip() for line in output.splitlines() if line.strip()]


__all__ = [
    "GIT",
    "RECORDED",
    "commits_for_paths",
    "diff_for_path",
    "from_events",
    "from_subtasks",
    "is_repository",
    "summarise",
    "workspace_files",
]