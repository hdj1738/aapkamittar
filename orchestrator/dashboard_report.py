"""Pure data helpers behind the dashboard's replay tab.

Nothing in this module touches Tk. The dashboard UI calls these functions and
tests exercise them directly, so the "what was each agent doing, moment by
moment" logic is verified without a display.

Two outputs matter:

* :func:`agent_activity` - groups a run's events per agent into an ordered list
  of moments (one moment per event) with durations, statuses and failure counts.
* :func:`render_markdown_report` - the same data as a Markdown document, so a
  recorded run can be exported and handed to another AI agent for review.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence

from .eventtypes import CATEGORIES

#: Panel colours for the dashboard theme (also used by the exported report so a
#: screenshot and a export look the same).
PINK_THEME: Dict[str, str] = {
    "bg": "#fff5f9",
    "panel": "#ffe4f0",
    "field": "#ffffff",
    "text": "#5a1030",
    "muted": "#a8698a",
    "accent": "#e91e63",
    "accent_soft": "#f8bbd0",
    "accent_alt": "#ad1457",
    "border": "#f3c6da",
    "failed": "#b0004e",
    "warning": "#b26a00",
    "completed": "#7b1fa2",
    "started": "#0b6b8a",
}

#: ASCII cats. Kept short so they do not dominate the window.
CATS: Sequence[str] = (
    r"      /\_/\  ",
    r"     ( o.o ) ",
    r"      > ^ <  ",
    r"     /|   |\ ",
    r"    (_|   |_)",
)

CAT_BANNER = (
    "      /\\_/\\        Multi-Agent Orchestrator — read-only dashboard\n"
    "     ( o.o )       every agent, every moment  ^⸝^⸝^\n"
    "      > ^ <        pink, cats, and honest numbers\n"
    "     /|   |\\       `^⸝^⸝^\n"
    "    (_|   |_)"
)

CAT_NOTE = "=^..^=  a cat supervises every run  ^⸝^⸝^"

_FAILURE_STATUSES = ("failed", "denied", "error", "blocked")


def _safe_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _moment(event: Dict[str, Any], message_limit: int = 400) -> Dict[str, Any]:
    """One row per event: what happened, when, to whom, and how long it took."""

    return {
        "sequence": event.get("sequence"),
        "ts": event.get("ts"),
        "event": event.get("event"),
        "label": event.get("label"),
        "category": event.get("category") or "other",
        "status": event.get("status") or "-",
        "task_id": event.get("task_id"),
        "duration_ms": event.get("duration_ms"),
        "message": (event.get("message") or "")[:message_limit],
    }


def agent_activity(
    events: Iterable[Dict[str, Any]],
    *,
    message_limit: int = 400,
) -> List[Dict[str, Any]]:
    """Group events per agent, ordered by when each agent first appears.

    Each entry carries the agent's full moment-by-moment history plus roll-ups
    (counts per category, failures, total duration, first/last timestamp), which
    is what the dashboard tree and the exported report render.
    """

    grouped: Dict[str, Dict[str, Any]] = {}
    for event in events:
        agent = event.get("agent_id") or event.get("role") or "unattributed"
        entry = grouped.setdefault(
            agent,
            {
                "agent": agent,
                "moments": [],
                "by_category": {name: 0 for name in CATEGORIES},
                "failures": 0,
                "total_duration_ms": 0,
                "first_seen": None,
                "last_seen": None,
            },
        )
        moment = _moment(event, message_limit)
        entry["moments"].append(moment)
        category = moment["category"]
        entry["by_category"][category] = (
            entry["by_category"].get(category, 0) + 1
        )
        if moment["status"] in _FAILURE_STATUSES:
            entry["failures"] += 1
        entry["total_duration_ms"] += _safe_int(moment["duration_ms"])
        ts = moment["ts"]
        if ts:
            if entry["first_seen"] is None:
                entry["first_seen"] = ts
            entry["last_seen"] = ts

    activity: List[Dict[str, Any]] = []
    for entry in grouped.values():
        moments = sorted(
            entry["moments"],
            key=lambda m: (
                _safe_int(m["sequence"]),
                str(m["ts"] or ""),
            ),
        )
        entry["moments"] = moments
        entry["moment_count"] = len(moments)
        entry["current"] = moments[-1] if moments else None
        activity.append(entry)
    activity.sort(key=lambda item: (str(item["first_seen"] or ""), item["agent"]))
    return activity


def _format_ms(value: Any) -> str:
    if value is None or value == "":
        return "-"
    try:
        return f"{int(value)}ms"
    except (TypeError, ValueError):
        return str(value)


def _escape(text: Any) -> str:
    return str(text if text is not None else "-").replace("|", "\\|").replace("\n", " ")


def render_markdown_report(
    run: Optional[Dict[str, Any]],
    activity: Sequence[Dict[str, Any]],
    *,
    checkpoints: Optional[Sequence[Dict[str, Any]]] = None,
    stats: Optional[Dict[str, Any]] = None,
    errors: Optional[Sequence[Dict[str, Any]]] = None,
    models: Optional[Dict[str, Any]] = None,
    detail: str = "redacted",
    generated_at: Optional[str] = None,
) -> str:
    """Render a run as a self-contained Markdown report for another agent.

    The report repeats the moment-by-moment agent history, the roll-up counters,
    checkpoints and failures, so a reader that never saw this repository can
    reason about what happened and when.
    """

    run = run or {}
    stats = stats or {}
    models = models or {}
    checkpoints = list(checkpoints or [])
    errors = list(errors or [])
    lines: List[str] = []

    lines.append("# Replay report — what each agent did, moment by moment")
    lines.append("")
    lines.append(f"- **Run:** `{run.get('run_id', 'unknown')}`")
    if run.get("task"):
        lines.append(f"- **Task:** {_escape(run['task'])}")
    lines.append(f"- **State:** {run.get('state', 'unknown')}")
    lines.append(f"- **Detail level:** `{detail}`")
    if generated_at:
        lines.append(f"- **Generated:** {generated_at}")
    lines.append("")

    events = int(stats.get("events", 0) or 0)
    lines.append("## Roll-up")
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("|---|---|")
    lines.append(f"| Events | {events} |")
    lines.append(f"| Agents observed | {len(activity)} |")
    lines.append(f"| Failures | {stats.get('failures', 0)} |")
    lines.append(f"| Model calls | {stats.get('model_calls', 0)} |")
    lines.append(f"| Tool calls | {stats.get('tool_calls', 0)} |")
    by_category = stats.get("by_category") or {}
    for category in CATEGORIES:
        lines.append(f"| Events · {category} | {by_category.get(category, 0)} |")
    lines.append("")

    lines.append(f"## Agents, moment by moment ({len(activity)})")
    lines.append("")
    if not activity:
        lines.append("_No events were recorded for this run._")
    for entry in activity:
        current = entry.get("current") or {}
        lines.append(
            f"### `{entry['agent']}` — {entry['moment_count']} moment(s), "
            f"{entry['failures']} failure(s), "
            f"{_format_ms(entry['total_duration_ms'])} recorded duration"
        )
        lines.append("")
        lines.append(
            f"- First seen: {entry['first_seen'] or '-'}  "
        )
        lines.append(f"- Last seen: {entry['last_seen'] or '-'}")
        if current:
            lines.append(
                f"- Last action: `{current.get('event')}` "
                f"({_escape(current.get('label'))}) → {_escape(current.get('status'))}"
            )
        lines.append("")
        lines.append("| # | Time | Event | Category | Status | Duration | Task | What happened |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for index, moment in enumerate(entry["moments"], start=1):
            lines.append(
                "| {n} | {ts} | `{event}` | {cat} | {status} | {dur} | {task} | {msg} |".format(
                    n=index,
                    ts=moment.get("ts") or "-",
                    event=moment.get("event"),
                    cat=moment.get("category"),
                    status=moment.get("status"),
                    dur=_format_ms(moment.get("duration_ms")),
                    task=moment.get("task_id") or "-",
                    msg=_escape(moment.get("message")),
                )
            )
        lines.append("")

    lines.append("## Checkpoints")
    lines.append("")
    if checkpoints:
        for checkpoint in checkpoints:
            lines.append(
                f"- seq `{checkpoint.get('sequence')}` · **{_escape(checkpoint.get('state'))}** · "
                f"{_escape(checkpoint.get('label'))} · "
                f"agent `{checkpoint.get('agent_id') or '-'}` · "
                f"task `{checkpoint.get('task_id') or '-'}` · {checkpoint.get('created_at')}"
            )
    else:
        lines.append("_No checkpoints recorded._")
    lines.append("")

    lines.append("## Models")
    lines.append("")
    calls = models.get("calls") or []
    if calls:
        lines.append("| Role | Alias | Provider | OK | Duration | Total tokens |")
        lines.append("|---|---|---|---|---|---|")
        for call in calls:
            lines.append(
                "| {role} | {alias} | {provider} | {ok} | {dur} | {tokens} |".format(
                    role=call.get("role") or "-",
                    alias=call.get("model_alias") or "-",
                    provider=call.get("provider") or "-",
                    ok="yes" if call.get("ok") else "no",
                    dur=_format_ms(call.get("duration_ms")),
                    tokens=call.get("total_tokens", "-"),
                )
            )
    else:
        lines.append("_No model calls recorded._")
    lines.append("")

    lines.append("## Failures and errors")
    lines.append("")
    if errors:
        for error in errors:
            lines.append(
                f"- `{error.get('event_id')}` · {_escape(error.get('ts'))} · "
                f"`{error.get('event')}` · {_escape(error.get('status'))} · "
                f"agent `{error.get('agent_id') or '-'}` · {_escape(error.get('message'))}"
            )
    else:
        lines.append("_No failures recorded._")
    lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(
        f"_{CAT_NOTE}_ — exported at `{detail}` detail from the read-only replay "
        "service. Payloads were sanitized before persistence, so no credentials "
        "appear here even at `full` detail."
    )
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "CATS",
    "CAT_BANNER",
    "CAT_NOTE",
    "PINK_THEME",
    "agent_activity",
    "render_markdown_report",
]