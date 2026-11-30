"""Standalone CLI for the File Conflict Detection & Integration Gate Engine.

Commands are intentionally not patched into ``orchestrator/cli.py`` because
that file is shared with the Phase 1 observability work.  Run them as::

    python -m orchestrator.conflict_detection conflicts status
    python -m orchestrator.conflict_detection conflicts scan
    python -m orchestrator.conflict_detection conflicts report
    python -m orchestrator.conflict_detection conflicts ownership
    python -m orchestrator.conflict_detection integration check
    python -m orchestrator.conflict_detection integration plan

The CLI calls the same :class:`IntegrationCoordinator` and
:class:`IntegrationGateEngine` as the programmatic API, so the same rules
apply everywhere.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence

from .coordinator import (
    AgentBranchInfo,
    IntegrationCoordinator,
    IntegrationPlan,
)
from .gates import GateConfig, IntegrationGateEngine
from .models import (
    ConflictSeverity,
    ConflictState,
    GateOutcome,
    IntegrationReadiness,
    OwnershipScope,
    utc_now,
    validate_agent_id,
    validate_branch,
    validate_file_path,
)
from .store import ConflictStore, default_db_path


def _print_error(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def _build_store(db_path: Optional[str]) -> ConflictStore:
    path = db_path or default_db_path()
    return ConflictStore(path)


# ---------------------------------------------------------------- conflicts
def _cmd_conflicts_status(args: argparse.Namespace) -> int:
    store = _build_store(args.db)
    try:
        conflicts = store.list_conflicts(
            status=args.status,
            severity=args.severity,
            agent=args.agent,
            branch=args.branch,
            limit=args.limit,
            offset=args.offset,
        )
    finally:
        store.close()

    if args.json:
        print(json.dumps([c.as_dict() for c in conflicts], indent=2, default=str))
        return 0

    if not conflicts:
        print("no conflicts recorded")
        return 0

    print(f"{'CONFLICT ID':<20} {'SEVERITY':<10} {'CATEGORY':<30} {'STATUS':<12}")
    for c in conflicts:
        print(
            f"{c.conflict_id:<20} {c.severity:<10} {c.category:<30}"
            f" {c.status:<12}"
        )
        print(f"  agents: {', '.join(c.agents)}")
        print(f"  branches: {', '.join(c.branches)}")
        print(f"  files: {', '.join(c.files)}")
        print(f"  {c.explanation[:120]}")
        print()
    return 0


def _cmd_conflicts_scan(args: argparse.Namespace) -> int:
    repo_path = args.repo or "."
    store = _build_store(args.db)
    try:
        coordinator = IntegrationCoordinator(repo_path, store=store)
        # Register agent branches from CLI args
        for agent_branch in args.agent_branch:
            parts = agent_branch.split(":", 2)
            if len(parts) != 3:
                return _print_error(
                    f"--agent-branch must be agent_id:branch:worktree_path, got: {agent_branch}"
                )
            agent_id, branch, worktree = parts
            coordinator.register_agent_branch(
                agent_id=agent_id,
                branch=branch,
                worktree_path=worktree,
                base_commit=args.base_commit or "",
                task_id="",
            )

        result = coordinator.detect_conflicts(
            base_commit=args.base_commit,
            include_line_ranges=True,
        )

        if args.json:
            output = {
                "conflicts": [c.as_dict() for c in result.conflicts],
                "overlapping_files": result.overlapping_files,
                "line_range_overlaps": {
                    f: [
                        {"branch_a": a, "branch_b": b, "range": list(r)}
                        for a, b, r in overlaps
                    ]
                    for f, overlaps in result.line_range_overlaps.items()
                },
                "critical_count": len(result.critical),
                "high_count": len(result.high),
                "unresolved_count": len(result.unresolved),
                "generated_at": result.generated_at,
            }
            print(json.dumps(output, indent=2, default=str))
            return 0

        print(f"Scanned {len(result.reports)} branch(es)")
        print(f"Conflicts: {len(result.conflicts)} total")
        print(f"  Critical: {len(result.critical)}")
        print(f"  High: {len(result.high)}")
        print(f"  Unresolved: {len(result.unresolved)}")

        if result.overlapping_files:
            print("\nOverlapping files (changed by multiple branches):")
            for f, branches in sorted(result.overlapping_files.items()):
                print(f"  {f}: {', '.join(branches)}")

        if result.line_range_overlaps:
            print("\nPotential line-range overlaps (heuristic):")
            for f, overlaps in sorted(result.line_range_overlaps.items()):
                for a, b, r in overlaps:
                    print(f"  {f}: {a} vs {b}, lines {r[0]}-{r[1]}")

        if result.conflicts:
            print("\nConflicts:")
            for c in result.conflicts:
                print(
                    f"  [{c.severity.upper()}] {c.conflict_id}: {c.explanation[:100]}"
                )

        return 0
    finally:
        store.close()


def _cmd_conflicts_report(args: argparse.Namespace) -> int:
    repo_path = args.repo or "."
    store = _build_store(args.db)
    try:
        coordinator = IntegrationCoordinator(repo_path, store=store)

        # Register agent branches
        for agent_branch in args.agent_branch:
            parts = agent_branch.split(":", 2)
            if len(parts) != 3:
                return _print_error(
                    f"--agent-branch must be agent_id:branch:worktree_path, got: {agent_branch}"
                )
            agent_id, branch, worktree = parts
            coordinator.register_agent_branch(
                agent_id=agent_id,
                branch=branch,
                worktree_path=worktree,
                base_commit=args.base_commit or "",
                task_id="",
            )

        integration_report = coordinator.generate_report(
            agent_id=args.agent,
            base_commit=args.base_commit,
            test_summary={},
        )

        if args.json:
            print(json.dumps(integration_report.as_dict(), indent=2, default=str))
            return 0

        print(f"Integration Report: {integration_report.report_id}")
        print(f"Branch: {integration_report.branch}")
        print(f"Agent: {integration_report.agent_id}")
        print(f"Readiness: {integration_report.readiness}")
        print(f"Generated: {integration_report.generated_at}")
        print()

        print("Gates:")
        for g in integration_report.gates:
            print(f"  [{g.outcome}] {g.gate_name}: {g.explanation[:100]}")

        print()
        print(f"Conflicts: {len(integration_report.conflicts)}")
        for c in integration_report.conflicts:
            print(
                f"  [{c.severity.upper()}] {c.category}: {c.explanation[:100]}"
            )

        print()
        if integration_report.recommendations:
            print("Recommendations:")
            for r in integration_report.recommendations:
                print(f"  - {r}")
        else:
            print("No specific recommendations.")

        return 0
    finally:
        store.close()


def _cmd_conflicts_ownership(args: argparse.Namespace) -> int:
    store = _build_store(args.db)
    try:
        if args.action == "list":
            records = store.list_ownership(
                agent_id=args.agent,
                branch=args.branch,
                status=args.status,
            )
            if args.json:
                print(json.dumps([r.as_dict() for r in records], indent=2, default=str))
            else:
                if not records:
                    print("no ownership records")
                else:
                    print(f"{'RECORD ID':<20} {'AGENT':<20} {'BRANCH':<30} {'STATUS':<10}")
                    for r in records:
                        print(
                            f"{r.record_id:<20} {r.agent_id:<20} {r.branch:<30}"
                            f" {r.status:<10}"
                        )
                        print(f"  files: {', '.join(r.files[:5])}")
                        print(f"  base_commit: {r.base_commit[:12]}...")
            return 0

        if args.action == "overlap":
            pairs = store.find_overlapping_ownership()
            if args.json:
                print(json.dumps(
                    [[a.as_dict(), b.as_dict()] for a, b in pairs],
                    indent=2, default=str,
                ))
            else:
                if not pairs:
                    print("no overlapping ownership records")
                else:
                    print(f"Found {len(pairs)} overlapping ownership pair(s):")
                    for a, b in pairs:
                        print(f"  {a.agent_id} ({a.branch}) <-> {b.agent_id} ({b.branch})")
            return 0

        if args.action == "owner-for":
            if not args.file:
                return _print_error("--file is required for owner-for action")
            owners = store.find_owner_for_file(args.file, exclude_agent=args.exclude_agent)
            if args.json:
                print(json.dumps([r.as_dict() for r in owners], indent=2, default=str))
            else:
                if not owners:
                    print(f"No registered owner for '{args.file}'")
                else:
                    print(f"Owners of '{args.file}':")
                    for r in owners:
                        print(f"  {r.agent_id} ({r.branch}) - record {r.record_id}")
            return 0

        return _print_error(f"unknown ownership action: {args.action}")
    finally:
        store.close()


# ---------------------------------------------------------------- integration
def _cmd_integration_check(args: argparse.Namespace) -> int:
    repo_path = args.repo or "."
    store = _build_store(args.db)
    try:
        coordinator = IntegrationCoordinator(repo_path, store=store)

        # Register agent branches
        for agent_branch in args.agent_branch:
            parts = agent_branch.split(":", 2)
            if len(parts) != 3:
                return _print_error(
                    f"--agent-branch must be agent_id:branch:worktree_path, got: {agent_branch}"
                )
            agent_id, branch, worktree = parts
            coordinator.register_agent_branch(
                agent_id=agent_id,
                branch=branch,
                worktree_path=worktree,
                base_commit=args.base_commit or "",
                task_id="",
            )

        test_summary = {}
        if args.test_results:
            try:
                test_summary = json.loads(args.test_results)
            except json.JSONDecodeError:
                return _print_error(f"--test-results must be valid JSON, got: {args.test_results}")

        result = coordinator.check_integration(
            agent_id=args.agent,
            base_commit=args.base_commit,
            test_summary=test_summary,
            htil_approval_ids=args.htil_approval_id or (),
            htil_approval_satisfied=args.htil_approved,
        )

        if args.json:
            print(json.dumps({
                "readiness": result.readiness.decision,
                "explanation": result.readiness.explanation,
                "blocking_conflicts": result.readiness.blocking_conflicts,
                "missing_approvals": result.readiness.missing_approvals,
                "recommended_actions": result.readiness.recommended_actions,
                "gate_results": [g.as_dict() for g in result.gate_results],
            }, indent=2, default=str))
            return 0

        print(f"Integration Check for agent '{args.agent}'")
        print(f"Branch: {coordinator.get_agent_branch(args.agent).branch}")
        print(f"Readiness: {result.readiness.decision}")
        print(f"Explanation: {result.readiness.explanation}")
        print()

        if result.readiness.blocking_conflicts:
            print("Blocking conflicts:")
            for cid in result.readiness.blocking_conflicts:
                print(f"  - {cid}")

        if result.readiness.missing_approvals:
            print("Missing approvals:")
            for aid in result.readiness.missing_approvals:
                print(f"  - {aid}")

        if result.readiness.recommended_actions:
            print("Recommended actions:")
            for action in result.readiness.recommended_actions:
                print(f"  - {action}")

        print()
        print("Gate results:")
        for g in result.gate_results:
            print(f"  [{g.outcome}] {g.gate_name}: {g.explanation[:100]}")

        return 0 if not result.is_blocked else 1
    finally:
        store.close()


def _cmd_integration_plan(args: argparse.Namespace) -> int:
    repo_path = args.repo or "."
    store = _build_store(args.db)
    try:
        coordinator = IntegrationCoordinator(repo_path, store=store)

        # Register agent branches
        for agent_branch in args.agent_branch:
            parts = agent_branch.split(":", 2)
            if len(parts) != 3:
                return _print_error(
                    f"--agent-branch must be agent_id:branch:worktree_path, got: {agent_branch}"
                )
            agent_id, branch, worktree = parts
            coordinator.register_agent_branch(
                agent_id=agent_id,
                branch=branch,
                worktree_path=worktree,
                base_commit=args.base_commit or "",
                task_id="",
            )

        plan = coordinator.plan_integration(
            base_commit=args.base_commit,
        )

        if args.json:
            print(json.dumps(plan.as_dict(), indent=2, default=str))
            return 0

        print(f"Integration Plan: {plan.plan_id}")
        print(f"Base commit: {plan.base_commit}")
        print()
        print("Recommended order:")
        for i, branch in enumerate(plan.recommended_order, 1):
            marker = " (BLOCKED)" if branch in plan.blocked_branches else ""
            print(f"  {i}. {branch}{marker}")
        print()
        if plan.dependencies:
            print("Dependencies:")
            for branch, deps in plan.dependencies.items():
                print(f"  {branch} depends on: {', '.join(deps)}")
        if plan.blocked_branches:
            print(f"Blocked branches: {', '.join(plan.blocked_branches)}")
        print()
        print(f"Reasoning: {plan.reasoning}")
        return 0
    finally:
        store.close()


# ---------------------------------------------------------------- parser
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m orchestrator.conflict_detection",
        description="File Conflict Detection & Integration Gate Engine.",
    )
    parser.add_argument("--db", default=None, help="conflict database path")
    parser.add_argument("--repo", default=".", help="Git repository path")
    parser.add_argument(
        "--base-commit", default=None, help="base commit for comparison"
    )
    parser.add_argument(
        "--agent-branch", action="append", default=[],
        help="Register agent_id:branch:worktree_path (repeatable)",
    )
    parser.add_argument(
        "--agent", default=None, help="target agent_id"
    )
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument(
        "--limit", type=int, default=50, help="result limit"
    )
    parser.add_argument("--offset", type=int, default=0, help="result offset")
    parser.add_argument("--status", default=None, help="filter by conflict status")
    parser.add_argument("--severity", default=None, help="filter by conflict severity")

    subparsers = parser.add_subparsers(dest="command", required=True)

    # ---- conflicts ----
    conflicts = subparsers.add_parser("conflicts", help="conflict management")
    conflict_sub = conflicts.add_subparsers(dest="subcommand", required=True)

    status_cmd = conflict_sub.add_parser("status", help="show recorded conflicts")
    status_cmd.add_argument("--agent", default=None)
    status_cmd.add_argument("--branch", default=None)
    status_cmd.set_defaults(func=_cmd_conflicts_status)

    scan_cmd = conflict_sub.add_parser("scan", help="scan Git state for conflicts")
    scan_cmd.add_argument(
        "--agent-branch", action="append", default=[],
        help="Register agent_id:branch:worktree_path (repeatable)",
    )
    scan_cmd.set_defaults(func=_cmd_conflicts_scan)

    report_cmd = conflict_sub.add_parser("report", help="generate integration report")
    report_cmd.add_argument("agent", help="target agent_id")
    report_cmd.add_argument(
        "--agent-branch", action="append", default=[],
        help="Register agent_id:branch:worktree_path (repeatable)",
    )
    report_cmd.set_defaults(func=_cmd_conflicts_report)

    ownership_cmd = conflict_sub.add_parser("ownership", help="ownership registry")
    ownership_sub = ownership_cmd.add_subparsers(dest="action", required=True)

    ownership_list = ownership_sub.add_parser("list", help="list ownership records")
    ownership_list.add_argument("--agent", default=None)
    ownership_list.add_argument("--branch", default=None)
    ownership_list.add_argument("--status", default="ACTIVE")
    ownership_list.set_defaults(func=_cmd_conflicts_ownership)

    ownership_overlap = ownership_sub.add_parser("overlap", help="find overlapping ownership")
    ownership_overlap.set_defaults(func=_cmd_conflicts_ownership)

    ownership_owner = ownership_sub.add_parser("owner-for", help="find owner for a file")
    ownership_owner.add_argument("file", help="file path")
    ownership_owner.add_argument("--exclude-agent", default=None)
    ownership_owner.set_defaults(func=_cmd_conflicts_ownership)

    # ---- integration ----
    integration = subparsers.add_parser("integration", help="integration gates")
    integration_sub = integration.add_subparsers(dest="subcommand", required=True)

    check_cmd = integration_sub.add_parser("check", help="run integration gates")
    check_cmd.add_argument("agent", help="target agent_id")
    check_cmd.add_argument(
        "--agent-branch", action="append", default=[],
        help="Register agent_id:branch:worktree_path (repeatable)",
    )
    check_cmd.add_argument(
        "--test-results", default=None, help="JSON test summary"
    )
    check_cmd.add_argument(
        "--htil-approval-id", action="append", default=[],
        help="HITL approval ID (repeatable)",
    )
    check_cmd.add_argument(
        "--htil-approved", action="store_true",
        help="HITL approval already satisfied",
    )
    check_cmd.set_defaults(func=_cmd_integration_check)

    plan_cmd = integration_sub.add_parser("plan", help="integration plan")
    plan_cmd.add_argument(
        "--agent-branch", action="append", default=[],
        help="Register agent_id:branch:worktree_path (repeatable)",
    )
    plan_cmd.set_defaults(func=_cmd_integration_plan)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return _print_error(str(exc))


if __name__ == "__main__":  # pragma: no cover - CLI boundary
    raise SystemExit(main())
