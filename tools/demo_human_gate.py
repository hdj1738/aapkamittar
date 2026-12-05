#!/usr/bin/env python3
"""Demonstrate the Assigned-to-Human execution gate end to end.

Runs a mock-backend orchestration whose plan declares that one task needs a
human decision, then walks the full loop with narration:

1. CAT pauses the run and proposes the assignment (``execution_paused``).
2. The operator lists what CAT is waiting for (``waiting_on``).
3. A premature resume is refused-without-dispatch (still paused).
4. The operator submits a decision; CAT records the review.
5. After acceptance the resume executes the gated task and the run completes.

This is a demonstration, not a test: the assertions live in
``tests/test_human_gate.py``. Run it with::

    python tools/demo_human_gate.py [--keep]
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402
from orchestrator.store import RunState  # noqa: E402

PLAN: Dict[str, Any] = {
    "notes": "gate demo",
    "tasks": [
        {
            "task_id": "T1",
            "description": "Ship the landing page copy",
            "role": "frontend_engineer",
            "dependencies": [],
            "scope": ["src/components"],
            "acceptance_criteria": ["index.html contains the literal Rose-noir Coffee"],
            "expected_output": ["src/components/index.html"],
            "run_tests": False,
            "verification": "read the file",
            "requires_human_decision": "approve the brand tagline before it ships",
        }
    ],
}


def handler(request: ModelRequest) -> Dict[str, Any]:
    if request.purpose == "plan":
        return PLAN
    if request.purpose == "worker":
        task_match = re.search(r"task_id: (\S+)", request.prompt)
        role_match = re.search(r"assigned_role: (\S+)", request.prompt)
        # nosec B101 assert task_match is not None and role_match is not None
        if not task_match or not role_match:
            raise ValueError("task_id and assigned_role must be present in request purpose")
        task_id = task_match.group(1)
        role = role_match.group(1)
        return {
            "task_id": task_id,
            "assigned_agent": role,
            "objective": "ship the copy",
            "input_artifacts": [],
            "allowed_directories": [],
            "forbidden_directories": [],
            "expected_output": ["src/components/index.html"],
            "dependencies": [],
            "acceptance_criteria": ["index.html contains the literal Rose-noir Coffee"],
            "completion_status": "completed",
            "files_modified": ["src/components/index.html"],
            "test_results": "not run",
            "file_changes": [
                {
                    "path": "src/components/index.html",
                    "content": "<h1>Rose-noir Coffee</h1>\n",
                }
            ],
        }
    if request.purpose == "qa":
        return {
            "decision": "ACCEPT",
            "summary": "ok",
            "acceptance_criteria": [],
            "tests_run": [],
            "findings": [],
        }
    return {"decision": "APPROVE", "summary": "ok", "findings": [], "acceptance_blocked": False}


def banner(text: str) -> None:
    print(f"\n=== {text} ===")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="keep the demo workspace")
    args = parser.parse_args()

    workspace = Path(tempfile.mkdtemp(prefix="cat_gate_demo_"))
    for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
        (workspace / relative).mkdir(parents=True, exist_ok=True)
    (workspace / "AGENTS.md").write_text("# Gate demo\n", encoding="utf-8")
    (workspace / "src/types/index.ts").write_text(
        "export interface Copy { headline: string }\n", encoding="utf-8"
    )
    print(f"workspace: {workspace}")

    orchestrator = build(workspace=str(workspace), backend=MockBackend(handler))

    banner("1. CAT runs and hits the human gate")
    first = orchestrator.run_task("ship the landing page copy", quiet=True)
    run_id = first["run"]["run_id"]
    print(f"run state: {first['run']['state']}")
    if first["run"]["state"] != RunState.PAUSED:
        print("DEMO FAILED: the run did not pause")
        return 1
    pause_events = [e for e in first["events"] if e["event"] == "execution_paused"]
    payload = (pause_events[-1].get("payload") or {}) if pause_events else {}
    print(f"paused on: {[a['assignment_id'] for a in payload.get('assignments', [])]}")

    banner("2. What is CAT waiting for?")
    from orchestrator.human_tasks.service import AssignmentService
    from orchestrator.human_tasks.store import AssignmentStore, default_db_path

    service = AssignmentService(
        AssignmentStore(str(default_db_path(str(workspace / ".orchestrator"))))
    )
    for assignment in service.waiting_on(run_id):
        print(f"{assignment.assignment_id} [{assignment.status.value}] {assignment.title}")
        print(f"  why human: {assignment.why_human}")
        print(f"  steps: {' | '.join(assignment.instructions)}")

    banner("3. Resuming before the decision is refused-without-dispatch")
    second = orchestrator.resume(run_id, quiet=True)
    print(f"run state: {second['run']['state']} (no worker ran)")

    banner("4. The operator decides")
    assignment = service.waiting_on(run_id)[0]
    service.start(assignment.assignment_id, "operator")
    service.submit(
        assignment.assignment_id,
        "operator",
        kind="decision",
        content="use the tagline 'Slow-crafted coffee, fast friendship'",
    )
    service.begin_review(assignment.assignment_id, "cat")
    service.decide(
        assignment.assignment_id, "accept", "tagline approved and recorded", "cat"
    )
    print(f"assignment {assignment.assignment_id} accepted")

    banner("5. CAT resumes and completes")
    third = orchestrator.resume(run_id, quiet=True)
    print(f"run state: {third['run']['state']}")
    for task in third["subtasks"]:
        print(f"  {task['task_id']}: {task['state']}")
    names = [event["event"] for event in third["events"]]
    print(f"events: {', '.join(n for n in names if 'human' in n or 'resum' in n or 'paused' in n)}")
    delivered = workspace / "src/components/index.html"
    print(f"delivered: {delivered} -> {delivered.read_text(encoding='utf-8').strip()!r}")

    ok = third["run"]["state"] == RunState.COMPLETED
    print(f"\nDEMO {'PASSED' if ok else 'FAILED'}")
    if not args.keep:
        import shutil

        shutil.rmtree(workspace, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())