"""Interactive execution-debugger logic for the Replay/Timeline tab.

Everything in this module is pure: it works on the already-persisted event
dictionaries that :class:`orchestrator.replay.ReplayService` returns, it never
touches the database, never re-executes a tool and never calls a model. That
keeps the debugger deterministic and testable without a display, while the
Tkinter layer in :mod:`orchestrator.dashboard_ui` only renders the results.

Four capabilities:

* :func:`reconstruct_state` / :func:`apply_event` - rebuild what each agent and
  task was doing at any point in a run, by folding the recorded events.
* :func:`search_events` - case-insensitive partial search over the fields that
  actually exist in the persisted event, including the sanitized payload.
* :class:`PlaybackController` - play/pause/stop, variable speed stepping,
  first/last, and end-of-run handling that never blocks the UI.
* :func:`resolve_jump` - turn "event 452", "EVT-…" or a raw event id into an
  index, raising a friendly :class:`JumpError` when the target is unknown.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: Wall-clock milliseconds one event takes at 1x speed.
DEFAULT_STEP_MS = 700

#: Available playback speeds, slowest first.
PLAYBACK_SPEEDS: Tuple[float, ...] = (0.25, 0.5, 1.0, 2.0, 4.0)

#: Fields searched by :func:`search_events`. Everything listed here is present
#: on every persisted event, so a malformed or missing payload can never break
#: a search.
SEARCH_FIELDS: Tuple[str, ...] = (
    "event",
    "label",
    "category",
    "agent_id",
    "role",
    "task_id",
    "status",
    "message",
    "event_id",
    "correlation_id",
)

#: Status strings that mean an agent/task ended unsuccessfully.
_FAILED = ("failed", "denied", "error", "blocked")

#: Payload keys inspected by the state reconstruction (all optional).
_ALIAS_KEYS = ("model_alias", "alias")
_TOOL_KEYS = ("tool", "method")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _payload_text(event: Dict[str, Any]) -> str:
    """A searchable string for an event's payload, safe for any shape."""

    payload = event.get("payload")
    if payload is None:
        payload = event.get("data")
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload
    try:
        return json.dumps(payload, default=str, sort_keys=True)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return str(payload)


def _safe_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def event_matches(event: Dict[str, Any], needle: str) -> bool:
    """True when *needle* appears anywhere searchable in *event*.

    Both sides are case-folded, so "MOCK", "Mock" and "mock" all match.
    """

    if not needle:
        return True
    wanted = _text(needle).strip().casefold()
    if any(
        wanted in _text(event.get(field_name)).casefold() for field_name in SEARCH_FIELDS
    ):
        return True
    return wanted in _payload_text(event).casefold()


def search_events(
    events: Sequence[Dict[str, Any]],
    query: Optional[str],
    *,
    fields: Optional[Sequence[str]] = None,
) -> List[int]:
    """Return the ascending indices of events matching *query*.

    The search is case-insensitive and matches partial text in the event name,
    label, category, agent, task, status, message, ids and payload. An empty
    query returns no matches so callers can distinguish "nothing typed" from
    "typed but nothing matched". A malformed or missing payload is simply not
    searched, never an error.
    """

    needle = _text(query).strip().casefold()
    if not needle:
        return []
    wanted = tuple(fields) if fields else SEARCH_FIELDS
    matches: List[int] = []
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            continue
        if any(needle in _text(event.get(name)).casefold() for name in wanted):
            matches.append(index)
            continue
        if ("payload" in wanted or set(wanted) >= set(SEARCH_FIELDS)) and needle in _payload_text(
        event
    ).casefold():
            matches.append(index)
    return matches


# ---------------------------------------------------------------------------
# state reconstruction
# ---------------------------------------------------------------------------


def _blank_state() -> Dict[str, Any]:
    return {
        "run": {"state": None, "task": None, "last_ts": None},
        "agents": {},
        "tasks": {},
        "approvals": [],
        "counts": {"events": 0, "model_calls": 0, "tool_calls": 0,
                   "allowed": 0, "denied": 0, "failures": 0},
    }


def _agent(state: Dict[str, Any], name: Optional[str]) -> Dict[str, Any]:
    key = name or "unattributed"
    entry = state["agents"].get(key)
    if entry is None:
        entry = {
            "agent": key,
            "state": "IDLE",
            "current_task": None,
            "model_calls": 0,
            "model_failures": 0,
            "tool_calls": 0,
            "allowed": 0,
            "denied": 0,
            "failures": 0,
            "moments": 0,
            "first_seen": None,
            "last_seen": None,
            "last_action": None,
            "last_status": None,
            "last_ts": None,
            "aliases": [],
        }
        state["agents"][key] = entry
    return entry


def _task(state: Dict[str, Any], task_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not task_id:
        return None
    entry = state["tasks"].get(task_id)
    if entry is None:
        entry = {
            "task_id": task_id,
            "agent": None,
            "state": "PENDING",
            "decision": None,
            "last_ts": None,
            "last_event": None,
        }
        state["tasks"][task_id] = entry
    return entry


def _bump_alias(entry: Dict[str, Any], payload: Dict[str, Any]) -> None:
    for key in _ALIAS_KEYS:
        alias = payload.get(key)
        if alias and alias not in entry["aliases"]:
            entry["aliases"].append(alias)


def _payload_of(event: Dict[str, Any]) -> Dict[str, Any]:
    payload = event.get("payload")
    if payload is None:
        payload = event.get("data")
    return payload if isinstance(payload, dict) else {}


def apply_event(state: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    """Fold one persisted event into *state* (mutates and returns it).

    The rules are deliberately conservative and deterministic: only events that
    carry explicit meaning change derived state, so replaying the same event
    list always produces the same answer, and unknown event names simply bump
    the counters instead of guessing.
    """

    if not isinstance(event, dict):
        return state
    name = _text(event.get("event"))
    agent_id = event.get("agent_id") or event.get("role")
    task_id = event.get("task_id")
    status = _text(event.get("status"))
    ts = event.get("ts")
    payload = _payload_of(event)

    state["counts"]["events"] += 1
    agent = _agent(state, agent_id)
    agent["moments"] += 1
    if ts:
        agent["first_seen"] = agent["first_seen"] or ts
        agent["last_seen"] = ts
    agent["last_action"] = event.get("label") or name
    agent["last_status"] = status or None
    agent["last_ts"] = ts

    task = _task(state, task_id)
    if task is not None:
        task["last_ts"] = ts
        task["last_event"] = name
        # the agent that first touched the task owns it; later reviewers do not
        if task["agent"] is None:
            task["agent"] = agent["agent"]

    if status in _FAILED:
        agent["failures"] += 1
        state["counts"]["failures"] += 1

    if name == "run_started":
        state["run"]["task"] = state["run"].get("task")
    elif name == "state_transition":
        message = _text(event.get("message"))
        if "->" in message:
            target = message.split("->", 1)[1].strip()
            state["run"]["state"] = target.split(":", 1)[0].strip() or state["run"]["state"]
    elif name == "run_completed":
        state["run"]["state"] = "COMPLETED"
        agent["state"] = "COMPLETED"
    elif name == "run_failed":
        state["run"]["state"] = "FAILED"
        agent["state"] = "FAILED"
    elif name == "run_cancelled":
        state["run"]["state"] = "CANCELLED"
        agent["state"] = "CANCELLED"
    elif name == "run_error":
        state["run"]["state"] = "ERROR"
        agent["state"] = "FAILED"

    if name in ("agent_started", "agent_completed", "agent_failed", "agent_blocked"):
        agent["state"] = {
            "agent_started": "RUNNING",
            "agent_completed": "COMPLETED",
            "agent_failed": "FAILED",
            "agent_blocked": "BLOCKED",
        }[name]
        agent["current_task"] = task_id
    elif name in ("model_request_started", "model_request_completed", "model_request_failed"):
        agent["state"] = "RUNNING"
        if name == "model_request_completed":
            state["counts"]["model_calls"] += 1
            agent["model_calls"] += 1
            if status in _FAILED:
                agent["model_failures"] += 1
        if name == "model_request_failed":
            agent["model_failures"] += 1
        _bump_alias(agent, payload)
    elif name in ("model_call",):
        agent["state"] = "RUNNING"
        state["counts"]["model_calls"] += 1
        agent["model_calls"] += 1
        _bump_alias(agent, payload)
        if status in _FAILED:
            agent["model_failures"] += 1
    elif name in ("tool_call_started", "tool_call_completed", "tool_call_failed"):
        agent["state"] = "RUNNING"
        state["counts"]["tool_calls"] += 1
        agent["tool_calls"] += 1
        for key in _TOOL_KEYS:
            if payload.get(key) and payload[key] not in agent["aliases"]:
                agent["aliases"].append((f"{'tool:' if key == 'tool' else 'method:'}{payload[key]}"))
    elif name == "permission_check":
        if status in _FAILED:
            state["counts"]["denied"] += 1
            agent["denied"] += 1
        else:
            state["counts"]["allowed"] += 1
            agent["allowed"] += 1
    elif name.startswith("tool_permission"):
        state["counts"]["denied"] += 1
        agent["denied"] += 1

    if task is not None:
        if name == "worker_handoff":
            task["state"] = "HANDOFF"
            if status in _FAILED:
                task["state"] = "FAILED"
        elif name == "review_decision":
            message = _text(event.get("message")).strip().upper()
            if message.startswith("ACCEPT"):
                task["decision"] = "ACCEPT"
                task["state"] = "COMPLETED"
            elif message.startswith("REJECT"):
                task["decision"] = "REJECT"
                task["state"] = "REJECTED"
            elif message.startswith("BLOCK"):
                task["decision"] = "BLOCK"
                task["state"] = "BLOCKED"
        elif name in ("agent_completed", "agent_failed", "agent_blocked"):
            task["state"] = (
                "COMPLETED" if name == "agent_completed" else name.split("_", 1)[1].upper()
            )

    if name.startswith("approval_") or name.startswith("execution_"):
        entry = {
            "event": name,
            "event_id": event.get("event_id"),
            "approval_id": payload.get("approval_id"),
            "status": status,
            "ts": ts,
            "agent": agent["agent"],
        }
        state["approvals"].append(entry)

    state["run"]["last_ts"] = ts
    return state


def reconstruct_state(events: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Rebuild the run's state by folding every event in order.

    Deterministic: the same events always produce the same state, and the fold
    starts from a blank state, so partial replays (e.g. during playback) yield
    the state as of that point in the run.
    """

    state = _blank_state()
    for event in events:
        apply_event(state, event)
    state["agents"] = {
        key: state["agents"][key]
        for key in sorted(state["agents"], key=lambda k: (state["agents"][k]["last_seen"] or "", k))
    }
    state["tasks"] = dict(sorted(state["tasks"].items()))
    return state


def state_at(events: Sequence[Dict[str, Any]], index: int) -> Dict[str, Any]:
    """Reconstruct the state after the events up to and including *index*."""

    if index < 0:
        return _blank_state()
    return reconstruct_state(events[: index + 1])


# ---------------------------------------------------------------------------
# jump to event
# ---------------------------------------------------------------------------


class JumpError(ValueError):
    """Raised when a jump target cannot be resolved; message is user-facing."""


def resolve_jump(
    target: Any,
    events: Sequence[Dict[str, Any]],
    *,
    sequences: Optional[Sequence[Any]] = None,
) -> int:
    """Resolve a user-typed jump target to an event index.

    Accepts a sequence number ("452"), a row id ("452" fallback), a full event
    id ("EVT-…"), or a bare event id. Raises :class:`JumpError` with a friendly
    message for anything else, so the UI can show it instead of crashing.
    """

    if not events:
        raise JumpError("no events recorded for this run — nothing to jump to")
    text = _text(target).strip()
    if not text:
        raise JumpError("type a sequence number or an event id (EVT-…)")

    wanted = sequences if sequences is not None else [
        event.get("sequence") for event in events
    ]

    if text.isdigit():
        as_number: Optional[int] = _safe_int(text)
        if as_number is not None:
            for index, sequence in enumerate(wanted):
                if _safe_int(sequence) == as_number:
                    return index
        if as_number is not None and 0 <= as_number < len(events):
            return as_number
        raise JumpError(f"no event with sequence {text} (run has {len(events)} events)")

    needle = text.casefold()
    for index, event in enumerate(events):
        if _text(event.get("event_id")).casefold() == needle:
            return index
    if not needle.startswith("evt-"):
        for index, event in enumerate(events):
            if _text(event.get("event_id")).casefold().endswith(needle):
                return index
    raise JumpError(f"no event with id '{text}'")


def format_progress(index: int, total: int) -> str:
    """Human-readable playback progress, e.g. "12 / 54 (22%)"."""

    if total <= 0:
        return "0 / 0"
    shown = max(0, min(index + 1, total))
    percent = int(round(shown / total * 100))
    return f"{shown} / {total} ({percent}%)"


# ---------------------------------------------------------------------------
# playback controller
# ---------------------------------------------------------------------------


@dataclass
class PlaybackController:
    """Non-blocking playback over a fixed list of events.

    The controller holds *when* the next step is due; the caller drives it from
    a cancellable ``after`` callback by passing the elapsed milliseconds, so a
    slow or busy UI event loop can never block the window.

    Identical timestamps are handled by stepping on the accumulated elapsed
    time rather than on event timestamps: every event is shown for its turn,
    even when the recorder wrote them in the same millisecond.
    """

    count: int = 0
    step_ms: int = DEFAULT_STEP_MS
    speeds: Tuple[float, ...] = PLAYBACK_SPEEDS
    index: int = -1
    playing: bool = False
    speed: float = 1.0
    finished: bool = False
    _elapsed: float = field(default=0.0, init=False, repr=False)

    # ------------------------------------------------------------- position
    @property
    def total(self) -> int:
        return self.count

    @property
    def position(self) -> int:
        """Index of the current event, or -1 when nothing is selected."""

        return self.index

    @property
    def progress(self) -> str:
        return format_progress(self.index, self.count)

    def set_count(self, count: int) -> None:
        """Adopt a new event list length, clamping the current position."""

        self.count = max(0, int(count))
        self.index = min(self.index, self.count - 1)
        self._elapsed = 0.0
        if self.count == 0:
            self.playing = False
            self.index = -1
            self.finished = False

    # -------------------------------------------------------------- control
    def play(self) -> bool:
        """Start or resume playback. Returns True when now playing.

        Pressing play at the end of a run (or on an empty run) starts again
        from the first event, which is what a "play" button should do.
        """

        if self.count == 0:
            self.playing = False
            return False
        if self.finished or self.index >= self.count - 1:
            self.index = -1
            self.finished = False
        self.playing = True
        return True

    def pause(self) -> None:
        self.playing = False

    def toggle(self) -> bool:
        if self.playing:
            self.pause()
            return False
        return self.play()

    def stop(self) -> None:
        """Stop and reset: nothing selected, playback parked at the start."""

        self.playing = False
        self.finished = False
        self.index = -1
        self._elapsed = 0.0

    def first(self) -> int:
        self._elapsed = 0.0
        self.finished = False
        self.index = 0 if self.count else -1
        return self.index

    def last(self) -> int:
        self._elapsed = 0.0
        self.finished = False
        self.index = self.count - 1
        return self.index

    def next(self) -> int:
        """Advance one event, clamping at the end and flagging end-of-run."""

        if self.count == 0:
            return -1
        if self.index < self.count - 1:
            self.index += 1
            self.finished = False
            self._elapsed = 0.0
        else:
            self.index = self.count - 1
            self.finished = True
            self.playing = False
        return self.index

    def prev(self) -> int:
        if self.count == 0:
            return -1
        if self.index > 0:
            self.index -= 1
        elif self.index < 0:
            self.index = 0
        self.finished = False
        self._elapsed = 0.0
        return self.index

    def seek(self, index: int) -> int:
        """Jump to an absolute index, clamped and marked as not finished."""

        if self.count == 0:
            return -1
        self.index = max(0, min(int(index), self.count - 1))
        self.finished = False
        self._elapsed = 0.0
        return self.index

    def seek_event_id(self, event_id: Any) -> int:
        raise JumpError("seek_event_id requires the event list; use resolve_jump")

    def set_speed(self, speed: Any) -> float:
        try:
            value = float(speed)
        except (TypeError, ValueError):
            return self.speed
        if value in self.speeds:
            self.speed = value
        else:  # snap to the nearest offered speed
            self.speed = min(self.speeds, key=lambda s: abs(s - value))
        return self.speed

    def cycle_speed(self) -> float:
        position = self.speeds.index(self.speed) if self.speed in self.speeds else 2
        self.speed = self.speeds[(position + 1) % len(self.speeds)]
        return self.speed

    # -------------------------------------------------------------- ticking
    def advance(self, elapsed_ms: float) -> Optional[int]:
        """Advance playback by *elapsed_ms* of wall-clock time.

        Returns the new index when it changed, or None when the controller is
        idle. Steps of more than one event (bursts of ``after`` callbacks while
        the UI was busy) collapse into one call, so the UI stays responsive and
        the run never advances faster than real time allows.
        """

        if not self.playing or self.count == 0:
            return None
        if self.index >= self.count - 1:
            self.finished = True
            self.playing = False
            return None
        self._elapsed += max(0.0, float(elapsed_ms)) * self.speed
        stepped = False
        while self._elapsed >= self.step_ms:
            self._elapsed -= self.step_ms
            if self.index < self.count - 1:
                self.index += 1
                stepped = True
            else:
                self.finished = True
                self.playing = False
                break
        return self.index if stepped else None


__all__ = [
    "DEFAULT_STEP_MS",
    "JumpError",
    "PLAYBACK_SPEEDS",
    "PlaybackController",
    "SEARCH_FIELDS",
    "apply_event",
    "event_matches",
    "format_progress",
    "reconstruct_state",
    "resolve_jump",
    "search_events",
    "state_at",
]