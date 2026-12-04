"""Standalone CLI for the learning subsystem.

Registered alongside the other subsystem CLIs and runnable directly::

    python -m orchestrator.learning list
    python -m orchestrator.learning list --status validated
    python -m orchestrator.learning show LES-...
    python -m orchestrator.learning validate LES-... --actor you
    python -m orchestrator.learning propose --situation ... --action ... --signature ...
    python -m orchestrator.learning retire LES-... --reason "superseded by ..."

Every command calls the same :class:`LearningEngine` the runtime uses, so the
same validation, evidence and audit rules apply. ``--json`` prints the full
records for scripting.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, Optional, Sequence

from .engine import LearningEngine
from .models import LearningError, ValidationError
from .store import LearningStore, default_db_path


def _engine(args: argparse.Namespace) -> LearningEngine:
    state_dir = getattr(args, "state_dir", None) or ".orchestrator"
    return LearningEngine(LearningStore(str(default_db_path(state_dir))))


def _emit(payload: Any, as_json: bool) -> None:
    print(json.dumps(payload, indent=2) if as_json else _render(payload))


def _render(payload: Any) -> str:
    if isinstance(payload, dict) and "lesson" in payload:
        lesson = payload["lesson"]
        lines = [
            f"{lesson['lesson_id']} [{lesson['status']}] {lesson['situation']}",
            f"    action: {lesson['recommended_action']}",
            f"    signature: {lesson['signature']}  origin: {lesson['origin']}"
            f"  confidence: {lesson['confidence']:.2f}  samples: {lesson['sample_size']}",
            f"    evidence runs: {', '.join(lesson['evidence_runs']) or '(none)'}",
        ]
        if lesson.get("scope"):
            lines.append(f"    scope: {lesson['scope']}")
        if lesson.get("not_applicable_when"):
            lines.append(f"    not applicable when: {lesson['not_applicable_when']}")
        if lesson.get("limitations"):
            lines.append(f"    limitations: {lesson['limitations']}")
        applications = payload.get("applications") or []
        if applications:
            lines.append(f"    applications: {len(applications)}")
            for item in applications[-5:]:
                lines.append(
                    f"      {item['application_id']} run={item['run_id']}"
                    f" outcome={item['outcome']}"
                )
        return "\n".join(lines)
    if isinstance(payload, dict):
        return json.dumps(payload, indent=2)
    if isinstance(payload, list):
        if not payload:
            return "(none)"
        return "\n".join(_render(item) if isinstance(item, dict) else str(item) for item in payload)
    return str(payload)


def _cmd_list(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        lessons = engine.lessons(status=args.status)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit([item.as_dict() for item in lessons], args.json)
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        detail = engine.lesson_detail(args.lesson_id)
    except LearningError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(detail, args.json)
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        lesson = engine.validate_lesson(
            args.lesson_id, actor=args.actor or "cat", reason=args.reason or ""
        )
    except (LearningError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(lesson.as_dict(), args.json)
    return 0


def _cmd_propose(args: argparse.Namespace) -> int:
    engine = _engine(args)
    payload: Dict[str, Any] = {
        "situation": args.situation,
        "recommended_action": args.action,
        "signature": args.signature,
        "scope": args.scope or "",
        "not_applicable_when": args.not_when or "",
        "evidence_runs": list(args.evidence_run or []),
        "confidence": args.confidence,
    }
    try:
        lesson = engine.propose_human_lesson(payload, actor=args.actor or "human")
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(lesson.as_dict(), args.json)
    return 0


def _cmd_retire(args: argparse.Namespace) -> int:
    engine = _engine(args)
    try:
        lesson = engine.retire_lesson(args.lesson_id, args.actor or "cat", args.reason or "")
    except (LearningError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _emit(lesson.as_dict(), args.json)
    return 0


def _add_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="machine-readable output",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m orchestrator.learning",
        description="Evidence-based learning: lessons from verified outcomes.",
    )
    parser.add_argument("--state-dir", default=None, help="runtime state directory")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    subparsers = parser.add_subparsers(dest="command", required=True)

    listing = subparsers.add_parser("list", help="list lessons")
    listing.add_argument(
        "--status", default=None, help="proposed|validated|retired|rejected"
    )
    listing.set_defaults(func=_cmd_list)
    _add_json(listing)

    show = subparsers.add_parser("show", help="one lesson with applications and audit")
    show.add_argument("lesson_id")
    show.set_defaults(func=_cmd_show)
    _add_json(show)

    validate = subparsers.add_parser(
        "validate", help="promote a proposed lesson (needs evidence)"
    )
    validate.add_argument("lesson_id")
    validate.add_argument("--actor", default=None)
    validate.add_argument("--reason", default=None)
    validate.set_defaults(func=_cmd_validate)
    _add_json(validate)

    propose = subparsers.add_parser(
        "propose", help="record a human-stated lesson as proposed"
    )
    propose.add_argument("--situation", required=True)
    propose.add_argument("--action", required=True, help="recommended action")
    propose.add_argument("--signature", required=True)
    propose.add_argument("--scope", default=None)
    propose.add_argument("--not-when", default=None)
    propose.add_argument("--evidence-run", action="append", help="a supporting run id")
    propose.add_argument("--confidence", type=float, default=0.5)
    propose.add_argument("--actor", default=None)
    propose.set_defaults(func=_cmd_propose)
    _add_json(propose)

    retire = subparsers.add_parser("retire", help="retire or reject a lesson with a reason")
    retire.add_argument("lesson_id")
    retire.add_argument("--reason", default=None)
    retire.add_argument("--actor", default=None)
    retire.set_defaults(func=_cmd_retire)
    _add_json(retire)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except LearningError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2