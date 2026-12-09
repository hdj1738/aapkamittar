"""Final task reporting.

The report is built from persisted state only, so it can be regenerated after a
process restart and never reports work that was not recorded.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from .store import RunState

_VERDICTS = {
    RunState.COMPLETED: "verified_success",
    RunState.COMPLETED_WITH_FAILURES: "delivered_with_limitations",
    RunState.FAILED: "failed",
    RunState.BLOCKED: "blocked",
    RunState.CANCELLED: "cancelled",
}


def _aggregate_models(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    summary: Dict[tuple, Dict[str, Any]] = {}
    for record in records:
        key = (record.get("role"), record.get("model_alias"), record.get("provider"))
        entry = summary.setdefault(
            key,
            {
                "role": key[0],
                "model_alias": key[1],
                "provider": key[2],
                "calls": 0,
                "failures": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            },
        )
        entry["calls"] += 1
        if not record.get("ok"):
            entry["failures"] += 1
        usage = record.get("usage") or {}
        if isinstance(usage, dict):
            entry["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            entry["completion_tokens"] += int(usage.get("completion_tokens") or 0)
    return sorted(summary.values(), key=lambda item: (str(item["role"]), str(item["model_alias"])))


def _collect_models(events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for event in events:
        if event.get("event") != "model_call":
            continue
        data = event.get("data")
        if isinstance(data, dict):
            records.append(data)
    return _aggregate_models(records)


def _collect_tests(events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    tests: List[Dict[str, Any]] = []
    for event in events:
        if event.get("event") != "test_completed":
            continue
        data = event.get("data") or {}
        if not isinstance(data, dict):
            continue
        tests.append(
            {
                "task_id": event.get("task_id"),
                "role": event.get("role"),
                "command": data.get("command"),
                "passed": data.get("passed"),
                "exit_code": data.get("exit_code"),
                "denied": data.get("denied", False),
                "duration_ms": data.get("duration_ms"),
                "error": data.get("error"),
            }
        )
    return tests


def build_report(
    run: Dict[str, Any],
    subtasks: List[Dict[str, Any]],
    events: List[Dict[str, Any]],
    *,
    model_records: Optional[List[Dict[str, Any]]] = None,
    limitations: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    state = run["state"]
    plan = run.get("plan") or {}
    planned = plan.get("tasks") if isinstance(plan, dict) else []

    completed = [task for task in subtasks if task["state"] == "COMPLETED"]
    failed = [task for task in subtasks if task["state"] == "FAILED"]
    blocked = [task for task in subtasks if task["state"] == "BLOCKED"]
    unfinished = [
        task
        for task in subtasks
        if task["state"] not in ("COMPLETED", "FAILED", "BLOCKED")
    ]

    verdict = _VERDICTS.get(state, "in_progress")
    if state == RunState.FAILED and completed:
        verdict = "partial"
    if state == RunState.COMPLETED:
        verified = all(
            (task.get("qa") or {}).get("decision") == "ACCEPT"
            and (task.get("audit") or {}).get("decision") == "APPROVE"
            for task in completed
        )
        if not verified:
            verdict = "implemented_unverified"

    files_changed: List[str] = []
    for task in subtasks:
        for path in task.get("files_modified") or []:
            if path not in files_changed:
                files_changed.append(path)

    findings: List[Dict[str, Any]] = []
    for task in subtasks:
        audit = task.get("audit") or {}
        for finding in audit.get("findings") or []:
            if isinstance(finding, dict):
                item = dict(finding)
                item["task_id"] = task["task_id"]
                findings.append(item)
        qa = task.get("qa") or {}
        for note in qa.get("findings") or []:
            findings.append(
                {
                    "task_id": task["task_id"],
                    "severity": "low",
                    "issue": str(note),
                    "source": "qa",
                }
            )

    rework_attempts = sum(int(task.get("rework") or 0) for task in subtasks)
    agents_used = sorted({task["role"] for task in subtasks})
    if any(event.get("role") == "qa_engineer" for event in events):
        agents_used.append("qa_engineer")
    if any(event.get("role") == "code_auditor" for event in events):
        agents_used.append("code_auditor")
    agents_used = sorted(set(agents_used + ["orchestrator"]))

    qa_decisions = sorted(
        {d for task in subtasks if task.get("qa") for d in [task.get("qa", {}).get("decision")] if d}
    )
    audit_decisions = sorted(
        {d for task in subtasks if task.get("audit") for d in [task.get("audit", {}).get("decision")] if d}
    )

    unresolved: List[str] = []
    for task in failed:
        unresolved.append(f"{task['task_id']} failed: {task.get('last_error') or 'see findings'}")
    for task in blocked:
        unresolved.append(f"{task['task_id']} blocked: {task.get('last_error') or 'see findings'}")
    for task in unfinished:
        unresolved.append(f"{task['task_id']} did not finish ({task['state']})")
    if run.get("error"):
        error = run["error"]
        if isinstance(error, dict):
            unresolved.append(f"run error: {error.get('category')}: {error.get('message')}")
        else:
            unresolved.append(f"run error: {error}")

    default_limitations = [
        "Worker code was generated by a configured model through the LiteLLM gateway;"
        " verification is limited to what the recorded tests and reviews show.",
        "The runtime passes trusted role identity to the MCP interceptor directly;"
        " kernel-verified launcher credentials require the E.2.1 OS prerequisites.",
    ]
    all_limitations = list(limitations or []) + default_limitations

    return {
        "task_id": run["run_id"],
        "original_task": run["task"],
        "workspace": run["workspace"],
        "final_status": state,
        "verdict": verdict,
        "manifest": run.get("manifest_path"),
        "model_backend": run.get("model_backend"),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "plan_summary": {
            "notes": plan.get("notes", "") if isinstance(plan, dict) else "",
            "planned_tasks": len(planned) if isinstance(planned, list) else len(subtasks),
            "tasks": [
                {
                    "task_id": task["task_id"],
                    "role": task["role"],
                    "state": task["state"],
                    "attempts": task["attempts"],
                    "rework": task["rework"],
                    "decision": task.get("decision"),
                }
                for task in subtasks
            ],
        },
        "tasks_completed": [task["task_id"] for task in completed],
        "tasks_failed": [task["task_id"] for task in failed],
        "tasks_blocked": [task["task_id"] for task in blocked],
        "tasks_unfinished": [task["task_id"] for task in unfinished],
        "agents_used": agents_used,
        "models": _aggregate_models(model_records) if model_records else _collect_models(events),
        "files_changed": files_changed,
        "tests_run": _collect_tests(events),
        "qa_decisions": qa_decisions,
        "auditor_decisions": audit_decisions,
        "rework_attempts": rework_attempts,
        "findings": findings,
        "limitations": all_limitations,
        "unresolved_issues": unresolved,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"# Task report — {report['task_id']}")
    lines.append("")
    lines.append(f"- **Verdict:** `{report['verdict']}`")
    lines.append(f"- **Final status:** `{report['final_status']}`")
    lines.append(f"- **Workspace:** `{report['workspace']}`")
    lines.append(f"- **Model backend:** `{report['model_backend']}`")
    lines.append(f"- **Manifest:** `{report['manifest']}`")
    lines.append("")
    lines.append("## Original task")
    lines.append("")
    lines.append(report["original_task"])
    lines.append("")
    lines.append("## Plan")
    lines.append("")
    summary = report.get("plan_summary") or {}
    if summary.get("notes"):
        lines.append(summary["notes"])
        lines.append("")
    for task in summary.get("tasks", []):
        lines.append(
            f"- `{task['task_id']}` ({task['role']}): {task['state']}"
            f", attempts={task['attempts']}, rework={task['rework']}"
            f", decision={task.get('decision') or 'n/a'}"
        )
    lines.append("")
    lines.append("## Results")
    lines.append("")
    lines.append(f"- Completed: {', '.join(report['tasks_completed']) or 'none'}")
    lines.append(f"- Failed: {', '.join(report['tasks_failed']) or 'none'}")
    lines.append(f"- Blocked: {', '.join(report['tasks_blocked']) or 'none'}")
    lines.append(f"- Unfinished: {', '.join(report['tasks_unfinished']) or 'none'}")
    lines.append(f"- Agents used: {', '.join(report['agents_used']) or 'none'}")
    lines.append(f"- Rework attempts: {report['rework_attempts']}")
    lines.append("")
    lines.append("## Models")
    lines.append("")
    if report["models"]:
        for model in report["models"]:
            lines.append(
                f"- `{model['role']}` -> `{model['model_alias']}` ({model['provider']}):"
                f" calls={model['calls']}, failures={model['failures']},"
                f" tokens={model['prompt_tokens']}+{model['completion_tokens']}"
            )
    else:
        lines.append("- No model calls recorded in this report.")
    lines.append("")
    lines.append("## Files changed")
    lines.append("")
    lines.extend(f"- `{path}`" for path in report["files_changed"])
    if not report["files_changed"]:
        lines.append("- none")
    lines.append("")
    lines.append("## Tests")
    lines.append("")
    if report["tests_run"]:
        for test in report["tests_run"]:
            status = "passed" if test.get("passed") else "failed"
            if test.get("denied"):
                status = "denied"
            lines.append(
                f"- `{test.get('command')}` by {test.get('role')} for"
                f" {test.get('task_id')}: {status}"
                + (f" ({test.get('error')})" if test.get("error") else "")
            )
    else:
        lines.append("- No tests were executed.")
    lines.append("")
    lines.append("## QA and audit")
    lines.append("")
    lines.append(f"- QA decisions: {', '.join(report['qa_decisions']) or 'none'}")
    lines.append(f"- Auditor decisions: {', '.join(report['auditor_decisions']) or 'none'}")
    lines.append("")
    lines.append("## Findings")
    lines.append("")
    if report["findings"]:
        for finding in report["findings"]:
            lines.append(
                f"- [{finding.get('severity', 'low')}] {finding.get('task_id', '')}"
                f" `{finding.get('file', '')}`: {finding.get('issue', '')}"
                + (f" — evidence: {finding.get('evidence')}" if finding.get("evidence") else "")
            )
    else:
        lines.append("- No findings recorded.")
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    lines.extend(f"- {item}" for item in report["limitations"])
    lines.append("")
    lines.append("## Unresolved issues")
    lines.append("")
    if report["unresolved_issues"]:
        lines.extend(f"- {item}" for item in report["unresolved_issues"])
    else:
        lines.append("- none")
    lines.append("")
    return "\n".join(lines)
