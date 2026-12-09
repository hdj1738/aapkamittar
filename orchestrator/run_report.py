"""The end-of-run report the operator keeps.

Built from what the run actually recorded (events, subtasks, the task report and,
when available, a read-only Git inspection of the workspace). It is written once
at run completion into ``<state_dir>/reports/<run_id>-observer-report.md`` — no
observer database, no observer history table.

Every section states where its facts came from. Anything unavailable is written
as unavailable, never filled in.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import agent_flow, dashboard_report, file_activity
from . import observer as observer_logic
from .eventtypes import CATEGORIES
from .personality import check_line, closing_line

#: Filename pattern for the report kept after each run.
REPORT_SUFFIX = "-observer-report"

_STATUS_WORDS = (
    "COMPLETED",
    "FAILED",
    "BLOCKED",
    "CANCELLED",
    "RUNNING",
    "REVIEW",
    "READY",
    "PLANNING",
    "ANALYZING",
    "REWORK",
    "CREATED",
)


def build_report(
    run: Dict[str, Any],
    *,
    subtasks: Optional[Sequence[Dict[str, Any]]] = None,
    events: Optional[Sequence[Dict[str, Any]]] = None,
    task_report: Optional[Dict[str, Any]] = None,
    names: Optional[Dict[str, str]] = None,
    workspace: Optional[str] = None,
    generated_at: Optional[str] = None,
    test_output: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Assemble every section of the end-of-run report as plain data.

    Returns the structured report plus its Markdown rendering, so the caller can
    store or print the Markdown and tests can assert on the structure.
    """

    subtasks = list(subtasks or [])
    events = list(events or [])
    names = names or {}
    task_report = task_report or {}
    run_state = _run_state(events, run)
    names_by_agent = dict(names)

    rows = observer_logic.agent_rows(events, names=names_by_agent, subtasks=subtasks)
    graph = agent_flow.build_graph(events, subtasks=subtasks, names=names_by_agent)
    file_rows = file_activity.from_events(events) + file_activity.from_subtasks(subtasks)
    file_summary = file_activity.summarise(file_rows)
    commits = file_activity.commits_for_paths(
        sorted(file_summary["paths"]), workspace=workspace, limit=25
    )
    diff_available = bool(workspace) and file_activity.is_repository(workspace)

    state = dashboard_debugger_state(events)
    stats = _stats_from(events)

    sections: Dict[str, Any] = {
        "run": {
            "run_id": run.get("run_id"),
            "task": run.get("task"),
            "state": run_state,
            "workspace": run.get("workspace") or workspace,
            "manifest": run.get("manifest_path"),
            "model_backend": run.get("model_backend"),
            "created_at": run.get("created_at"),
            "updated_at": run.get("updated_at"),
            "generated_at": generated_at,
        },
        "agents": rows,
        "activity": dashboard_report.agent_activity(events),
        "names": names_by_agent,
        "flow": graph,
        "files": file_rows,
        "files_summary": file_summary,
        "commits": commits,
        "git_available": diff_available,
        "subtasks": subtasks,
        "tests": list(test_output or _tests_from_report(task_report)),
        "errors": _errors(events),
        "retries": _retries(events),
        "deliverables": _deliverables(subtasks, file_rows, task_report),
        "summary": _plain_english_summary(
            run, run_state, rows, subtasks, file_summary, stats, commits
        ),
        "stats": stats,
        "state": state,
        "verification": _verification(events),
    }
    sections["markdown"] = render(sections)
    return sections


def _stats_from(events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    by_category: Dict[str, int] = {name: 0 for name in CATEGORIES}
    model_calls = tool_calls = failures = 0
    for event in events:
        name = str(event.get("event") or "")
        category = str(event.get("category") or "other")
        by_category[category] = by_category.get(category, 0) + 1
        if name in ("model_request_completed", "model_call"):
            model_calls += 1
        if name in ("tool_call_completed", "tool_call_started"):
            tool_calls += 1
        if event.get("status") in ("failed", "denied", "error", "blocked"):
            failures += 1
    return {
        "events": len(events),
        "by_category": by_category,
        "model_calls": model_calls,
        "tool_calls": tool_calls,
        "failures": failures,
    }


def _event_data(event: Dict[str, Any]) -> Dict[str, Any]:
    """Payload of an event, accepting a parsed ``data`` or a raw ``data_json``."""

    data = event.get("data")
    if isinstance(data, dict):
        return data
    raw = event.get("data_json")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _verification(events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Split executed evidence from a model's word, for the kept report.

    A criterion decided by a recorded command counts as verified; a criterion
    nothing could decide counts as unverified and is listed by name, so an
    operator can see exactly what the verdict rests on.
    """

    criteria: List[Dict[str, Any]] = []
    file_checks: List[Dict[str, Any]] = []
    for event in events:
        name = str(event.get("event") or "")
        if name == "criterion_check":
            criteria.extend(_event_data(event).get("checks", []) or [])
        elif name == "verification_gate":
            file_checks.extend(_event_data(event).get("checks", []) or [])

    met = [c for c in criteria if c.get("ok") is True]
    unmet = [c for c in criteria if c.get("ok") is False]
    unverified = [c for c in criteria if c.get("ok") is None]
    # A file check with ok=None had no executed check: it counts neither as a
    # pass nor as a failure, and the report names it instead of hiding it.
    file_executed = [c for c in file_checks if c.get("ok") is not None]
    file_passed = [c for c in file_executed if c.get("ok") is True]
    file_failures = [c for c in file_executed if c.get("ok") is False]
    file_unverified = [c for c in file_checks if c.get("ok") is None]
    return {
        "criteria": criteria,
        "criteria_total": len(criteria),
        "file_check_details": file_checks,
        "file_checks": len(file_checks),
        "file_executed": len(file_executed),
        "file_passed": len(file_passed),
        "file_unverified": len(file_unverified),
        "file_unverified_details": file_unverified,
        "met": len(met),
        "unmet": len(unmet),
        "unverified": len(unverified),
        "file_failures": len(file_failures),
    }


def _run_state(events: Sequence[Dict[str, Any]], run: Dict[str, Any]) -> str:
    state = None
    for event in events:
        name = str(event.get("event") or "")
        if name == "state_transition":
            message = str(event.get("message") or "")
            if "->" in message:
                state = message.split("->", 1)[1].strip().split(":", 1)[0].strip()
        elif name in ("run_completed", "run_failed", "run_cancelled", "run_error"):
            state = name.split("_", 1)[1].upper()
    return state or str(run.get("state") or "UNKNOWN")


def dashboard_debugger_state(events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    from . import dashboard_debugger

    return dashboard_debugger.reconstruct_state(events)


def _errors(events: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = []
    for event in events:
        if event.get("status") in ("failed", "denied", "error", "blocked") or str(
            event.get("level")
        ).upper() == "ERROR":
            rows.append(
                {
                    "ts": event.get("ts"),
                    "event": event.get("event"),
                    "agent": event.get("agent_id") or event.get("role") or "orchestrator",
                    "status": event.get("status"),
                    "message": event.get("message"),
                    "event_id": event.get("event_id"),
                }
            )
    return rows


def _retries(events: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    names = ("model_retry", "model_fallback", "rework_started", "rework_stalled")
    return [
        {
            "ts": event.get("ts"),
            "event": event.get("event"),
            "agent": event.get("agent_id") or event.get("role") or "orchestrator",
            "message": event.get("message"),
        }
        for event in events
        if event.get("event") in names
    ]


def _tests_from_report(task_report: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    for entry in task_report.get("test_results") or []:
        rows.append({"source": "task report", **entry})
    return rows


def _deliverables(
    subtasks: Sequence[Dict[str, Any]],
    file_rows: Sequence[Dict[str, Any]],
    task_report: Dict[str, Any],
) -> List[str]:
    deliverables: List[str] = []
    for task in subtasks:
        if str(task.get("state") or "").upper() == "COMPLETED":
            identifiers = list(task.get("expected_output") or [])
            if not identifiers:
                identifiers = list(task.get("files_modified") or [])
            if identifiers:
                deliverables.append(
                    f"{task.get('task_id')} ({task.get('role')}): "
                    + ", ".join(str(item) for item in identifiers)
                )
            else:
                deliverables.append(
                    f"{task.get('task_id')} ({task.get('role')}): "
                    "marked completed with no recorded deliverable"
                )
    for entry in task_report.get("files_changed") or []:
        text = f"file changed: {entry}"
        if text not in deliverables:
            deliverables.append(text)
    if not deliverables and file_rows:
        deliverables = [f"file touched: {row['path']}" for row in file_rows[:20]]
    return deliverables


def _plain_english_summary(
    run: Dict[str, Any],
    run_state: str,
    rows: Sequence[Dict[str, Any]],
    subtasks: Sequence[Dict[str, Any]],
    file_summary: Dict[str, Any],
    stats: Dict[str, Any],
    commits: Sequence[Dict[str, Any]],
) -> List[str]:
    """The paragraph an operator reads first, with no invented facts."""

    lines: List[str] = []
    task_text = str(run.get("task") or "the request").strip()
    total = len(subtasks)
    done = sum(1 for task in subtasks if str(task.get("state") or "").upper() == "COMPLETED")
    failed = sum(1 for task in subtasks if str(task.get("state") or "").upper() == "FAILED")
    lines.append(
        f"You asked for: {task_text}."
    )
    if total:
        lines.append(
            f"The run ended in {run_state} with {done} of {total} task(s) complete"
            + (f" and {failed} failed" if failed else "")
            + "."
        )
    else:
        lines.append(
            f"The run ended in {run_state}. It recorded no planned subtasks, so "
            f"{stats['events']} event(s) are the full account of what happened."
        )
    lines.append(
        f"{len(rows)} agent(s) took part; {stats['model_calls']} model call(s), "
        f"{stats['tool_calls']} tool call(s) and {stats['failures']} failure(s) were recorded."
    )
    if file_summary["total"]:
        actions = ", ".join(
            f"{count} {name}" for name, count in sorted(file_summary["actions"].items())
        )
        lines.append(f"File activity: {actions}, across {len(file_summary['paths'])} path(s).")
    else:
        lines.append("File activity: none recorded for this run.")
    if commits:
        lines.append(f"{len(commits)} commit(s) were found in the workspace for these paths.")
    else:
        lines.append("No commit information was available for these paths.")
    return lines


# --------------------------------------------------------------------------- render


def render(sections: Dict[str, Any]) -> str:
    """Markdown for a report, ordered the way an operator reads it."""

    run = sections["run"]
    lines: List[str] = []
    lines.append(f"# Run report — {run['run_id']}")
    lines.append("")
    lines.append(f"- **Request:** {run['task']}")
    lines.append(f"- **Run:** `{run['run_id']}`")
    lines.append(f"- **Final status:** {run['state']}")
    lines.append(f"- **Started:** {run['created_at'] or 'unknown'}")
    lines.append(f"- **Last activity:** {run['updated_at'] or 'unknown'}")
    lines.append(f"- **Report generated:** {run['generated_at'] or 'at run completion'}")
    lines.append(f"- **Workspace:** {run['workspace'] or 'unknown'}")
    lines.append(f"- **Model backend:** {run['model_backend'] or 'unknown'}")
    lines.append("")

    lines.append("## In plain English")
    lines.append("")
    lines.extend(sections["summary"])
    lines.append("")

    lines.append(f"## Agents ({len(sections['agents'])})")
    lines.append("")
    lines.append("| Agent | Shown as | Status | Doing now | Task | Progress | Recorded events |")
    lines.append("|---|---|---|---|---|---|---|")
    for row in sections["agents"]:
        progress = (
            f"{row['progress_done']}/{row['progress_total']} tasks"
            if row["progress_mode"] == "subtasks"
            else f"{row['progress_total']} steps"
        )
        lines.append(
            "| {agent} | {shown} | {status} | {doing} | {task} | {progress} | {count} |".format(
                agent=row["agent"],
                shown=row["display_name"],
                status=row["status"],
                doing=str(row["activity"]).replace("|", "\\|"),
                task=row["current_task"] or "not reported",
                progress=progress,
                count=row["events"],
            )
        )
    lines.append("")

    lines.append("## What each agent was assigned")
    lines.append("")
    if sections["subtasks"]:
        lines.append("| Task | Agent | Final state | Attempts | Rework | Decision |")
        lines.append("|---|---|---|---|---|---|")
        for task in sections["subtasks"]:
            lines.append(
                "| {task} | {agent} | {state} | {attempts} | {rework} | {decision} |".format(
                    task=task.get("task_id"),
                    agent=task.get("role"),
                    state=task.get("state"),
                    attempts=task.get("attempts"),
                    rework=task.get("rework"),
                    decision=task.get("decision") or "-",
                )
            )
    else:
        lines.append("_No subtasks were recorded for this run._")
    lines.append("")

    lines.append("## Activity timeline")
    lines.append("")
    lines.extend(
        dashboard_report.render_markdown_report(
            run,
            sections.get("activity") or dashboard_report.agent_activity([]),
            checkpoints=[],
            stats=sections["stats"],
            errors=[],
            models=None,
            detail="redacted",
        ).splitlines()[5:]
    )
    lines.append("")

    flow = sections["flow"]
    lines.append(
        "## Agent flow (recorded, not inferred): {agents} agent node(s), "
        "{tasks} task node(s), {edges} relationship(s)".format(**flow["stats"])
    )
    lines.append("")
    if flow["edges"]:
        lines.append("| From | Relationship | To | Recorded by |")
        lines.append("|---|---|---|---|")
        for edge in flow["edges"]:
            lines.append(
                "| {source} | {relation} | {target} | {event} |".format(
                    source=edge["source"],
                    relation=edge["relation"],
                    target=edge["target"],
                    event=edge.get("event") or "subtask table",
                )
            )
    else:
        lines.append("_No agent-to-agent or agent-to-task relationships were recorded._")
    lines.append("")

    lines.append(
        f"## Files ({sections['files_summary']['total']} recorded action(s))"
    )
    lines.append("")
    if sections["files"]:
        lines.append("| Path | Action | Agent | Task | When | Outcome | Source |")
        lines.append("|---|---|---|---|---|---|---|")
        for row in sections["files"]:
            lines.append(
                "| {path} | {action} | {agent} | {task} | {ts} | {status} | {source} |".format(
                    path=row["path"],
                    action=row["action"],
                    agent=row["agent"],
                    task=row.get("task_id") or "-",
                    ts=str(row.get("ts"))[:19] or "-",
                    status=row["status"],
                    source=row["source"],
                )
            )
    else:
        lines.append("_No file activity was recorded in this run's events._")
    lines.append("")

    lines.append("## Commits")
    lines.append("")
    if sections["commits"]:
        for commit in sections["commits"]:
            lines.append(
                f"- `{commit['short']}` {commit['date']} {commit['author']}: "
                f"{commit['subject']} — from Git, not from the run's events"
            )
    elif sections["git_available"]:
        lines.append(
            "_The workspace is a Git repository, but no commit matched these "
            "paths. This does not assert that no commit was made._"
        )
    else:
        lines.append("_No Git repository was available for this run._")
    lines.append("")

    lines.append("## Verification")
    lines.append("")
    verification = sections["verification"]
    if verification["criteria_total"]:
        lines.append(
            f"**{verification['met']} of {verification['criteria_total']} acceptance "
            f"criteria were decided by an executed check.** "
            f"{verification['unmet']} failed it and "
            f"{verification['unverified']} could not be decided mechanically, so "
            "they rest on a reviewer's judgement."
        )
        lines.append("")
        lines.append("| Acceptance criterion | Decided | Evidence | Checked by |")
        lines.append("|---|---|---|---|")
        for check in verification["criteria"]:
            decided = (
                "met" if check.get("ok") is True
                else "not met" if check.get("ok") is False
                else "unverified"
            )
            lines.append(
                f"| {str(check.get('criterion', ''))[:120]} | {decided} | "
                f"{str(check.get('evidence', ''))[:200]} | "
                f"`{str(check.get('command', ''))[:60]}` |"
            )
        lines.append("")
        unverified = [
            check for check in verification["criteria"] if check.get("ok") is None
        ]
        if unverified:
            lines.append(
                "**No executed check applies to these criteria:** "
                + "; ".join(str(c.get("criterion", ""))[:60] for c in unverified[:10])
            )
            lines.append("")
    else:
        lines.append("_No recorded checks. Nothing in this run was verified by execution._")
        lines.append("")

    if verification["file_checks"]:
        lines.append(
            f"**File gates:** {verification['file_checks']} delivered file(s); "
            f"{verification['file_executed']} had a check that executed "
            f"({verification['file_passed']} passed, "
            f"{verification['file_failures']} failed); "
            f"{verification['file_unverified']} could not be checked."
        )
        lines.append("")
        if verification["file_unverified"]:
            lines.append(
                "**No executed check applies to these files:** "
                + "; ".join(
                    f"{str(c.get('path', ''))[:60]} ({c.get('kind', '?')})"
                    for c in verification["file_unverified_details"][:10]
                )
            )
            lines.append("")
        lines.append("| File | Result | Command | Exit |")
        lines.append("|---|---|---|---|")
        for check in verification["file_check_details"]:
            resolved = (
                "passed" if check.get("ok") is True
                else "failed" if check.get("ok") is False
                else "not checked"
            )
            lines.append(
                f"| {str(check.get('path', ''))[:80]} | {resolved} | "
                f"`{str(check.get('command', ''))[:70]}` | "
                f"{check.get('exit_code', '-')} |"
            )
        lines.append("")

    lines.append("## Tests")
    lines.append("")
    if sections["tests"]:
        for entry in sections["tests"]:
            lines.append(f"- {entry}")
    else:
        lines.append("_No test results were recorded._")
    lines.append("")

    lines.append(f"## Errors ({len(sections['errors'])})")
    lines.append("")
    if sections["errors"]:
        for entry in sections["errors"]:
            lines.append(
                f"- {str(entry['ts'])[:19]} `{entry['event']}` "
                f"[{entry.get('status') or 'recorded'}] {entry['message']}"
            )
    else:
        lines.append("_No errors, denials or failures were recorded._")
    lines.append("")

    lines.append(f"## Retries and recovery ({len(sections['retries'])})")
    lines.append("")
    if sections["retries"]:
        for entry in sections["retries"]:
            lines.append(
                f"- {str(entry['ts'])[:19]} `{entry['event']}`: {entry['message']}"
            )
    else:
        lines.append("_No retry or rework events were recorded._")
    lines.append("")

    lines.append(f"## Deliverables ({len(sections['deliverables'])})")
    lines.append("")
    if sections["deliverables"]:
        lines.extend(f"- {item}" for item in sections["deliverables"])
    else:
        lines.append("_No deliverable was recorded._")
    lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(
        "Facts marked *recorded* come from the run's own event log and subtask "
        "records; commit details come from a read-only `git` inspection of the "
        "workspace and are labelled as such. Nothing else is inferred."
    )
    # --- closing line (voice-governed, check_line enforced) ---
    run_state = sections["run"].get("state") or ""
    verification = sections.get("verification", {})
    unverified = verification.get("unverified", 0)

    if run_state == "FAILED":
        verdict = "failed"
    elif run_state == "COMPLETED_WITH_FAILURES":
        verdict = "delivered_with_limitations"  # primary delivered, aux tasks failed
    elif run_state == "COMPLETED" and unverified == 0:
        verdict = "verified_success"
    elif run_state == "COMPLETED" and unverified > 0:
        verdict = ""
    else:
        verdict = ""

    rp = sections["run"].get("run_id") or ""
    closing = closing_line(run_state, verdict, rp, "")

    problems = check_line(closing)
    if problems:
        raise ValueError(
            f"Closing line overclaims — cannot ship: {problems}"
        )

    lines.append(closing)
    lines.append("")
    # -----------------------------------------------------

    return "\n".join(lines)


def report_path(state_dir: Optional[str], run_id: str) -> Path:
    base = Path(state_dir) if state_dir else Path.cwd() / ".orchestrator"
    return base / "reports" / f"{run_id}{REPORT_SUFFIX}.md"


def write_report(
    sections: Dict[str, Any], state_dir: Optional[str]
) -> Optional[Path]:
    """Write the Markdown report; returns the path or None when it cannot."""

    run_id = str(sections.get("run", {}).get("run_id") or "")
    if not run_id:
        return None
    path = report_path(state_dir, run_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sections.get("markdown", ""), encoding="utf-8")
    except OSError:
        return None
    return path


__all__ = ["REPORT_SUFFIX", "build_report", "render", "report_path", "write_report"]