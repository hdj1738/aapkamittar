"""The Live Agent Observer: session state, human translation and naming.

This module deliberately owns **no persistence layer** of its own. It reads the
events the orchestrator already records (through
:class:`orchestrator.replay.ReplayService`), keeps friendly display names in a
single small JSON memory file, and manages a one-instance pid file. Nothing here
writes to the state database, and no observer history is stored — the artifact
kept at the end of a run is the report
(:mod:`orchestrator.run_report`).

Signal rules used throughout:

* Agent status and progress come from recorded events only.
* "Progress" is stated as completed/total **subtasks** when the run actually has
  subtasks; when it does not, the observer says the count of recorded steps
  instead of inventing a percentage.
* Anything unknown is shown as "not reported" rather than guessed.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: Display statuses, in the order shown to the operator.
STATUS_PLANNING = "Planning"
STATUS_WORKING = "Working"
STATUS_REVIEWING = "Reviewing"
STATUS_WAITING = "Waiting"
STATUS_COMPLETED = "Completed"
STATUS_FAILED = "Failed"
STATUS_IDLE = "Idle"
STATUS_UNKNOWN = "Not reported"

#: Environment variable that disables the automatic popup without code changes.
DISABLE_ENV = "ORCHESTRATOR_OBSERVER"

#: Run states the popup treats as "this run will never change again".
TERMINAL_RUN_STATES = ("COMPLETED", "FAILED", "CANCELLED")

#: Command-line flag the launcher passes so an auto-opened popup can retire.
AUTO_CLOSE_FLAG = "--auto-close"

#: Polls an auto-opened popup stays open after its run reaches a terminal
#: state: the operator still sees the final result, then the window goes away
#: instead of quietly holding a window and the single-instance lock forever.
TERMINAL_GRACE_POLLS = 3

#: Polls an auto-opened popup survives its state database being gone. A run's
#: workspace can be a temporary directory that is cleaned up afterwards, which
#: takes the database with it; the popup must not outlive its data.
MISSING_DB_POLLS = 2

#: Event name -> operator-facing status.
_EVENT_STATUS = {
    "analysis_complete": STATUS_WORKING,
    "plan_ready": STATUS_PLANNING,
    "plan_invalid": STATUS_WORKING,
    "agent_started": STATUS_WORKING,
    "agent_completed": STATUS_COMPLETED,
    "agent_failed": STATUS_FAILED,
    "agent_blocked": STATUS_WAITING,
    "worker_handoff": STATUS_WORKING,
    "worker_blocked": STATUS_WAITING,
    "worker_failed": STATUS_FAILED,
    "review_decision": STATUS_REVIEWING,
    "qa_decision": STATUS_REVIEWING,
    "audit_decision": STATUS_REVIEWING,
    "rework_started": STATUS_WORKING,
    "rework_stalled": STATUS_WAITING,
    "rework_limit": STATUS_FAILED,
    "dependency_blocked": STATUS_WAITING,
    "subtask_blocked_after_interruption": STATUS_WAITING,
    "already_terminal": STATUS_IDLE,
}

#: Events that mean the run itself is over for that agent.
_TERMINAL_EVENTS = ("agent_completed", "agent_failed", "agent_blocked")

#: Human phrasing for events the operator is likely to see. Anything not listed
#: here falls back to its humanised event name and the recorded message — never
#: to invented prose.
_PHRASES: Dict[str, str] = {
    "run_started": "Picked up the task",
    "run_completed": "Run finished successfully",
    "run_failed": "Run ended in failure",
    "run_cancelled": "Run was cancelled",
    "state_transition": "Run moved to the next stage",
    "analysis_complete": "Finished analysing the request",
    "context_loaded": "Loaded project context",
    "context_truncated": "Trimmed context to fit the budget",
    "context_warning": "Context budget was tight",
    "plan_ready": "Produced the plan",
    "plan_invalid": "Rejected the plan and asked for a retry",
    "agent_started": "Started its assigned task",
    "agent_completed": "Finished its assigned task",
    "agent_failed": "Failed its assigned task",
    "agent_blocked": "Is blocked and waiting for help",
    "worker_handoff": "Handed its work to the reviewer",
    "worker_blocked": "Is blocked and waiting for help",
    "worker_failed": "Failed its assigned task",
    "review_decision": "Reviewed the work",
    "qa_decision": "Ran QA checks",
    "audit_decision": "Audited the work",
    "rework_started": "Started rework after feedback",
    "rework_stalled": "Rework is not converging",
    "rework_limit": "Rework attempts were exhausted",
    "permission_check": "Checked whether it was allowed to act",
    "tool_permission_denied": "Was denied permission",
    "tool_call_started": "Reached for a tool",
    "tool_call_completed": "Used a tool successfully",
    "tool_call_failed": "Tried to use a tool and it failed",
    "tool_denied": "Was denied permission",
    "model_request_started": "Started a model call",
    "model_request_completed": "Model call finished",
    "model_request_failed": "Model call failed",
    "model_call": "Made a model call",
    "dependency_blocked": "Is waiting on another task",
    "final_report": "Wrote the final report",
    "report_write_failed": "Could not write the final report",
    "already_terminal": "Has nothing left to do",
}


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _short(value: Any, limit: int = 110) -> str:
    text = _text(value).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def humanise(event_name: str) -> str:
    """Human-readable name for an event type, e.g. ``agent_started`` → 'agent started'."""

    name = _text(event_name) or "event"
    return name.replace("_", " ").strip()


def describe_event(event: Dict[str, Any]) -> str:
    """Translate one recorded event into one sentence for a non-engineer.

    The sentence only restates what the event recorded: its phrase, the agent,
    the task, and its recorded message. When no phrase exists the event name is
    humanised instead, so nothing is invented.
    """

    if not isinstance(event, dict):
        return "unknown activity"
    name = _text(event.get("event"))
    if not name:
        return "unknown activity"
    phrase = _PHRASES.get(name) or humanise(name)
    details: List[str] = []
    message = _text(event.get("message")).strip()
    if message and message not in (name, humanise(name)):
        details.append(_short(message, 90))
    status = _text(event.get("status"))
    if status and status not in ("completed", "started", ""):
        details.append(f"({status})")
    task = _text(event.get("task_id"))
    if task:
        details.append(f"task {task}")
    if not details:
        return phrase
    return f"{phrase} — {'; '.join(details[:2])}"


def status_for_events(events: Sequence[Dict[str, Any]]) -> str:
    """The observer status implied by an agent's own events, most recent wins."""

    status = STATUS_UNKNOWN
    for event in events:
        name = _text(event.get("event"))
        if name in _EVENT_STATUS:
            status = _EVENT_STATUS[name]
        elif _text(event.get("level")) == "ERROR":
            status = STATUS_FAILED
        elif status == STATUS_UNKNOWN:
            status = STATUS_IDLE
    return status


def current_activity(events: Sequence[Dict[str, Any]]) -> str:
    """What the agent is doing right now, from its most recent event."""

    for event in reversed(list(events)):
        described = describe_event(event)
        if described:
            return _short(described, 120)
    return STATUS_UNKNOWN


def agent_rows(
    events: Sequence[Dict[str, Any]],
    *,
    names: Optional[Dict[str, str]] = None,
    subtasks: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """One row per agent (including dynamically delegated ones), in first-seen order.

    Progress is `completed / total` subtasks when the run actually has subtasks;
    otherwise it is the number of recorded steps, labelled as such so the
    observer never invents a fraction it cannot support.
    """

    names = names or {}
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    order: List[str] = []
    for event in events:
        agent = _text(event.get("agent_id")) or _text(event.get("role")) or "orchestrator"
        if agent not in grouped:
            grouped[agent] = []
            order.append(agent)
        grouped[agent].append(event)

    task_rows = list(subtasks or [])
    progress_mode = "subtasks" if task_rows else "steps"
    total = len(task_rows) if task_rows else max(1, len(events))

    rows: List[Dict[str, Any]] = []
    for agent in order:
        own = grouped[agent]
        completed = 0
        if progress_mode == "subtasks":
            completed = sum(
                1
                for task in task_rows
                if task.get("role") == agent or task.get("agent") == agent
            )
        rows.append(
            {
                "agent": agent,
                "display_name": names.get(agent, agent),
                "status": status_for_events(own),
                "activity": current_activity(own),
                "events": len(own),
                "first_seen": _text(own[0].get("ts")),
                "last_seen": _text(own[-1].get("ts")),
                "current_task": _latest_task(own),
                "progress_mode": progress_mode,
                "progress_done": completed,
                "progress_total": total,
                "last_event": _text(own[-1].get("event")),
                "failures": sum(
                    1
                    for event in own
                    if _text(event.get("status")) in ("failed", "denied", "error", "blocked")
                ),
            }
        )
    rows.sort(key=lambda row: (row["first_seen"], row["agent"]))
    return rows


def _latest_task(events: Sequence[Dict[str, Any]]) -> Optional[str]:
    for event in reversed(list(events)):
        task = _text(event.get("task_id"))
        if task:
            return task
    return None


def run_summary(events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Run-level facts the popup header shows: state, task, counts."""

    run_state = None
    task = None
    last_ts = None
    for event in events:
        if event.get("event") == "state_transition":
            message = _text(event.get("message"))
            if "->" in message:
                run_state = message.split("->", 1)[1].strip().split(":", 1)[0].strip()
        elif event.get("event") in ("run_completed", "run_failed", "run_cancelled"):
            run_state = event["event"].split("_", 1)[1].upper()
        last_ts = _text(event.get("ts"))
    return {
        "run_state": run_state or "in progress",
        "events": len(events),
        "last_ts": last_ts,
        "task": task,
    }


# --------------------------------------------------------------------------- naming


def names_path(state_dir: Optional[str]) -> Path:
    """Where friendly display names live (a small memory file, not a database)."""

    base = Path(state_dir) if state_dir else Path.cwd() / ".orchestrator"
    return base / "observer_names.json"


class AgentNaming:
    """Friendly display names only; identities, models and providers are untouched."""

    def __init__(self, path: Optional[Path]) -> None:
        self.path = Path(path) if path else None
        self._names: Dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            self._names = {
                str(key): str(value)
                for key, value in data.items()
                if isinstance(value, str) and value.strip()
            }

    def get(self, agent: str) -> str:
        return self._names.get(agent, agent)

    def set(self, agent: str, display: str) -> Optional[str]:
        """Rename for display only; an empty value resets to the real identity."""

        cleaned = _text(display).strip()
        if not cleaned or cleaned == agent:
            self._names.pop(agent, None)
        else:
            self._names[agent] = cleaned
        self.save()
        return self.get(agent)

    def save(self) -> bool:
        if self.path is None:
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(self._names, indent=2, sort_keys=True), encoding="utf-8"
            )
            return True
        except OSError:
            return False

    def all(self) -> Dict[str, str]:
        return dict(self._names)


# ------------------------------------------------------------------ single instance


def pid_path(state_dir: Optional[str]) -> Path:
    base = Path(state_dir) if state_dir else Path.cwd() / ".orchestrator"
    return base / "observer.pid"


def is_running(pid_file: Optional[Path]) -> bool:
    """True when a previous observer popup is still alive."""

    if pid_file is None or not pid_file.exists():
        return False
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - belongs to another user
        return True
    except OSError:  # pragma: no cover - defensive
        return False
    return True


def claim(pid_file: Optional[Path]) -> bool:
    """Try to become the single observer instance; False when one exists."""

    if pid_file is None:
        return True
    if is_running(pid_file):
        return False
    try:
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return True
    return True


def release(pid_file: Optional[Path]) -> None:
    """Remove the pid file only if it belongs to this process."""

    if pid_file is None or not pid_file.exists():
        return
    try:
        if int(pid_file.read_text(encoding="utf-8").strip()) != os.getpid():
            return
        pid_file.unlink()
    except (OSError, ValueError):  # pragma: no cover - defensive
        return


def launch(
    db_path: str,
    run_id: str,
    workspace: Optional[str] = None,
    *,
    state_dir: Optional[str] = None,
    enabled: Optional[bool] = None,
    auto_close: bool = False,
    popen: Any = None,
) -> Tuple[bool, str]:
    """Open the observer popup as a detached process.

    Never raises and never blocks the run: a failure returns
    ``(False, reason)``. Disabled by ``ORCHESTRATOR_OBSERVER=0``. A second
    request while one window is open returns ``(False, "already open")``.

    ``auto_close`` tells the child window to retire itself once its run is
    over or its data is gone; only the automatic popup asks for that, because
    an operator who opened the window themselves reads it until they close it.
    """

    explicit = enabled is not None
    if enabled is None:
        enabled = os.environ.get(DISABLE_ENV, "1").strip().lower() not in ("0", "false", "no", "off")
    if not enabled:
        return False, "observer disabled by configuration"
    if not explicit and _running_under_tests():
        # A test suite starts many runs; auto-popping a window per run would
        # exhaust the desktop session. An explicit enabled=True (used by the
        # launch unit tests) still works.
        return False, "observer disabled while running tests"
    if popen is None:
        import subprocess  # nosec B404: subprocess imported for observer launch; command list is fixed

        popen = subprocess.Popen
    try:
        pid_file = pid_path(state_dir)
        if is_running(pid_file):
            return False, "observer already open"
        command = [
            sys.executable,
            "-m",
            "orchestrator",
            "observer",
            str(run_id),
        ]
        if workspace:
            command += ["--workspace", str(workspace)]
        if state_dir:
            command += ["--state-dir", str(state_dir)]
        if auto_close:
            command.append(AUTO_CLOSE_FLAG)
        # Streams are detached deliberately: the popup outlives the run, so
        # inheriting stdout/stderr would keep any capturing caller (a CLI, a
        # test, a pipe) blocked until the operator closes the window.
        import subprocess  # nosec B404: subprocess imported for observer launch; command list is fixed

        popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            cwd=_project_root(),
        )
        return True, "observer launched"
    except Exception as exc:  # noqa: BLE001 - must never break a run
        return False, f"{type(exc).__name__}: {exc}"


class AutoCloseTracker:
    """Decides when an auto-opened popup should retire itself.

    Holds no Tk or filesystem objects, so the rule is testable without a
    window: one ``observe()`` call per poll, returning the reason to close or
    ``None`` to stay open. An operator-opened popup never builds one.
    """

    def __init__(
        self,
        *,
        grace_polls: int = TERMINAL_GRACE_POLLS,
        missing_db_polls: int = MISSING_DB_POLLS,
        enabled: bool = True,
    ) -> None:
        self.enabled = enabled
        self.grace_polls = max(0, int(grace_polls))
        self.missing_db_polls = max(0, int(missing_db_polls))
        self._terminal = 0
        self._missing = 0

    def observe(self, *, db_exists: bool, run_state: Optional[str]) -> Optional[str]:
        """Account for one poll and return why the popup should close, or None."""

        if not self.enabled:
            return None
        if db_exists:
            self._missing = 0
        else:
            self._missing += 1
        if run_state is not None and run_state.strip().upper() in TERMINAL_RUN_STATES:
            self._terminal += 1
        else:
            # A resumed run flips a terminal state back to working, so the
            # window must wait for the new outcome rather than exit early.
            self._terminal = 0
        if self._missing >= self.missing_db_polls:
            return "its state database is gone, so there is nothing left to watch"
        if self._terminal >= self.grace_polls and run_state:
            return f"the run finished as {run_state.strip().lower()}"
        return None


def _running_under_tests() -> bool:
    """True when this process is a test runner, so no popup should ever open.

    Checked by walking the stack for a unittest/pytest frame rather than by
    argv, because ``python -m unittest`` puts the runner path in ``argv[0]``
    and test harnesses are free to rewrite ``sys.argv``.
    """

    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    frame = sys._getframe()
    while frame is not None:
        name = frame.f_code.co_filename.replace("\\", "/")
        if name.endswith(("unittest/case.py", "unittest/suite.py", "_pytest/python.py")):
            return True
        frame = frame.f_back
    return False


def _project_root() -> Optional[str]:
    return str(Path(__file__).resolve().parent.parent)


__all__ = [
    "AgentNaming",
    "DISABLE_ENV",
    "agent_rows",
    "claim",
    "current_activity",
    "describe_event",
    "humanise",
    "is_running",
    "launch",
    "names_path",
    "pid_path",
    "release",
    "run_summary",
    "status_for_events",
]