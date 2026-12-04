"""Standalone CLI for the Assigned-to-Human workspace.

Registered as ``assignments`` in ``orchestrator/cli.py`` and runnable directly::

    python -m orchestrator.human_tasks propose --title "Rotate the staging key"
    python -m orchestrator.human_tasks list --status assigned
    python -m orchestrator.human_tasks show HAT-abcdef012345
    python -m orchestrator.human_tasks assign HAT-... --actor you
    python -m orchestrator.human_tasks start HAT-... --actor you
    python -m orchestrator.human_tasks submit HAT-... --kind decision --content "yes"
    python -m orchestrator.human_tasks review HAT-...
    python -m orchestrator.human_tasks decide HAT-... accept --feedback "clear"
    python -m orchestrator.human_tasks waiting-on --run RUN-...

The CLI calls the same :class:`AssignmentService` the runtime would, so the
same validation, lifecycle and audit rules apply. Output is JSON with ``--json``
so the workspace can be scripted.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from typing import Any, Dict, Optional, Sequence

from .models import (
    HumanTaskError,
    ValidationError,
)
from .service import AssignmentService
from .store import AssignmentStore, default_db_path


def _store(args: argparse.Namespace) -> AssignmentStore:
    state_dir = getattr(args, "state_dir", None) or ".orchestrator"
    return AssignmentStore(str(default_db_path(state_dir)))


def _service(args: argparse.Namespace) -> AssignmentService:
    return AssignmentService(_store(args))


def _actor(args: argparse.Namespace, default: str = "cat") -> str:
    return getattr(args, "actor", None) or default


def _human_actor(args: argparse.Namespace) -> str:
    """Resolve the human operator without ever asking for a credential."""

    actor = getattr(args, "actor", None)
    if actor:
        return str(actor)
    try:
        return getpass.getuser()
    except Exception:  # pragma: no cover - platform dependent
        return "human"


def _emit(payload: Any, as_json: bool) -> None:
    print(json.dumps(payload, indent=2) if as_json else _render(payload))


def _render(payload: Any) -> str:
    if isinstance(payload, dict) and "assignment_id" in payload:
        assignment = payload
        lines = [
            f"{assignment['assignment_id']} [{assignment['status']}]"
            f" {assignment['title']}",
            f"    objective: {assignment['objective']}",
            f"    why human: {assignment['why_human']}",
            f"    effort: ~{assignment['estimated_minutes']} min"
            f" ({assignment['difficulty']}, {assignment['priority']})",
        ]
        for index, step in enumerate(assignment["instructions"], start=1):
            lines.append(f"    step {index}: {step}")
        lines.append(f"    expected: {assignment['expected_output']}")
        for criterion in assignment["acceptance_criteria"]:
            lines.append(f"    criteria: {criterion}")
        if assignment.get("assigned_to"):
            lines.append(f"    assigned to: {assignment['assigned_to']}")
        return "\n".join(lines)
    if isinstance(payload, dict):
        return json.dumps(payload, indent=2)
    if isinstance(payload, list):
        if not payload:
            return "(none)"
        return "\n".join(_render(item) if isinstance(item, dict) else str(item) for item in payload)
    return str(payload)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def _cmd_propose(args: argparse.Namespace) -> int:
    service = _service(args)
    payload: Dict[str, Any] = {
        "title": args.title,
        "objective": args.objective,
        "why_human": args.why_human,
        "instructions": list(args.instruction or []),
        "prerequisites": list(args.prerequisite or []),
        "expected_output": args.expected_output,
        "example": args.example or "",
        "estimated_minutes": args.estimated_minutes,
        "difficulty": args.difficulty,
        "acceptance_criteria": list(args.criterion or []),
        "learning_value": args.learning_value or "",
        "priority": args.priority,
        "dependencies": list(args.dependency or []),
        "due_at": args.due_at,
        "linked_run_id": args.run_id,
        "linked_task_id": args.task_id,
    }
    try:
        assignment = service.create(payload, actor=_actor(args))
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(assignment.as_dict(), args.json)
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    service = _service(args)
    try:
        assignments = service.list_assignments(
            status=args.status, linked_run_id=args.run_id, limit=args.limit
        )
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit([item.as_dict() for item in assignments], args.json)
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    service = _service(args)
    try:
        _emit(service.outcome(args.assignment_id), args.json)
    except HumanTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _cmd_assign(args: argparse.Namespace) -> int:
    service = _service(args)
    try:
        assignment = service.assign(args.assignment_id, _human_actor(args))
    except HumanTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(assignment.as_dict(), args.json)
    return 0


def _cmd_start(args: argparse.Namespace) -> int:
    service = _service(args)
    try:
        assignment = service.start(args.assignment_id, _human_actor(args))
    except HumanTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(assignment.as_dict(), args.json)
    return 0


def _cmd_submit(args: argparse.Namespace) -> int:
    service = _service(args)
    try:
        assignment, submission = service.submit(
            args.assignment_id,
            _human_actor(args),
            kind=args.kind,
            content=args.content or "",
            evidence=list(args.evidence or []),
        )
    except HumanTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit({"assignment": assignment.as_dict(), "submission": submission.as_dict()}, args.json)
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    service = _service(args)
    try:
        assignment = service.begin_review(args.assignment_id, _actor(args))
    except HumanTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(assignment.as_dict(), args.json)
    return 0


def _cmd_decide(args: argparse.Namespace) -> int:
    service = _service(args)
    try:
        assignment, review = service.decide(
            args.assignment_id, args.decision, args.feedback or "", _actor(args)
        )
    except HumanTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit({"assignment": assignment.as_dict(), "review": review.as_dict()}, args.json)
    return 0


def _cmd_block(args: argparse.Namespace) -> int:
    service = _service(args)
    try:
        assignment = service.block(args.assignment_id, _human_actor(args), args.reason or "")
    except HumanTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(assignment.as_dict(), args.json)
    return 0


def _cmd_cancel(args: argparse.Namespace) -> int:
    service = _service(args)
    try:
        assignment = service.cancel(args.assignment_id, _actor(args), args.reason or "")
    except HumanTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(assignment.as_dict(), args.json)
    return 0


def _cmd_waiting_on(args: argparse.Namespace) -> int:
    service = _service(args)
    assignments = service.waiting_on(args.run_id)
    _emit([item.as_dict() for item in assignments], args.json)
    return 0


def _cmd_expire(args: argparse.Namespace) -> int:
    service = _service(args)
    expired = service.expire_due()
    _emit([item.as_dict() for item in expired], args.json)
    return 0


def _add_json(parser: argparse.ArgumentParser) -> None:
    # ``SUPPRESS`` keeps a subcommand-level ``--json`` from clobbering the
    # top-level flag when both are defined for the same destination.
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="machine-readable output",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m orchestrator.human_tasks",
        description="Assigned-to-Human workspace: genuine human work, tracked.",
    )
    parser.add_argument("--state-dir", default=None, help="runtime state directory")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    subparsers = parser.add_subparsers(dest="command", required=True)

    propose = subparsers.add_parser("propose", help="propose a human assignment")
    propose.add_argument("--title", required=True)
    propose.add_argument("--objective", required=True, help="one sentence")
    propose.add_argument("--why-human", required=True, help="why CAT cannot do this alone")
    propose.add_argument(
        "--instruction", action="append", help="one exact step (repeatable)"
    )
    propose.add_argument("--prerequisite", action="append", help="tools, access, files")
    propose.add_argument("--expected-output", required=True)
    propose.add_argument("--example", default=None, help="an example or template")
    propose.add_argument("--estimated-minutes", type=int, default=30)
    propose.add_argument("--difficulty", default="moderate", choices=["easy", "moderate", "hard"])
    propose.add_argument("--criterion", action="append", help="one acceptance criterion (repeatable)")
    propose.add_argument("--learning-value", default=None)
    propose.add_argument("--priority", default="normal", choices=["low", "normal", "high", "urgent"])
    propose.add_argument("--dependency", action="append", help="HAT-... assignment id")
    propose.add_argument("--due-at", default=None, help="ISO-8601 due date")
    propose.add_argument("--run-id", default=None, help="linked CAT run")
    propose.add_argument("--task-id", default=None, help="linked CAT task")
    propose.add_argument("--actor", default=None)
    propose.set_defaults(func=_cmd_propose)
    _add_json(propose)

    listing = subparsers.add_parser("list", help="list assignments")
    listing.add_argument("--status", default=None)
    listing.add_argument("--run-id", default=None)
    listing.add_argument("--limit", type=int, default=50)
    listing.set_defaults(func=_cmd_list)
    _add_json(listing)

    show = subparsers.add_parser("show", help="full outcome: state, submissions, reviews, audit")
    show.add_argument("assignment_id")
    show.set_defaults(func=_cmd_show)
    _add_json(show)

    assign = subparsers.add_parser("assign", help="assign a proposal to a human")
    assign.add_argument("assignment_id")
    assign.add_argument("--actor", default=None)
    assign.set_defaults(func=_cmd_assign)
    _add_json(assign)

    start = subparsers.add_parser("start", help="start an assigned task")
    start.add_argument("assignment_id")
    start.add_argument("--actor", default=None)
    start.set_defaults(func=_cmd_start)
    _add_json(start)

    submit = subparsers.add_parser("submit", help="hand work back")
    submit.add_argument("assignment_id")
    submit.add_argument("--kind", default="text", choices=["text", "file", "link", "decision", "evidence"])
    submit.add_argument("--content", default=None, help="text, decision or evidence content")
    submit.add_argument("--evidence", action="append", help="a path or URL (repeatable)")
    submit.add_argument("--actor", default=None)
    submit.set_defaults(func=_cmd_submit)
    _add_json(submit)

    review = subparsers.add_parser("review", help="begin reviewing a submission")
    review.add_argument("assignment_id")
    review.add_argument("--actor", default=None)
    review.set_defaults(func=_cmd_review)
    _add_json(review)

    decide = subparsers.add_parser("decide", help="accept or request revision")
    decide.add_argument("assignment_id")
    decide.add_argument("decision", choices=["accept", "needs_revision"])
    decide.add_argument("--feedback", default=None)
    decide.add_argument("--actor", default=None)
    decide.set_defaults(func=_cmd_decide)
    _add_json(decide)

    block = subparsers.add_parser("block", help="record a blocker with its reason")
    block.add_argument("assignment_id")
    block.add_argument("--reason", default=None)
    block.add_argument("--actor", default=None)
    block.set_defaults(func=_cmd_block)
    _add_json(block)

    cancel = subparsers.add_parser("cancel", help="cancel with a reason")
    cancel.add_argument("assignment_id")
    cancel.add_argument("--reason", default=None)
    cancel.add_argument("--actor", default=None)
    cancel.set_defaults(func=_cmd_cancel)
    _add_json(cancel)

    waiting = subparsers.add_parser("waiting-on", help="human work still gating a run")
    waiting.add_argument("run_id")
    waiting.set_defaults(func=_cmd_waiting_on)
    _add_json(waiting)

    expire = subparsers.add_parser("expire", help="expire assignments past their due date")
    expire.set_defaults(func=_cmd_expire)
    _add_json(expire)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except HumanTaskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2