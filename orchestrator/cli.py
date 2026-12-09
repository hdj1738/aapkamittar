"""Command-line interface: ``python -m orchestrator``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import __version__
from .agents import AgentRegistry
from .capability_registry import (
    CapabilityKind,
    CapabilityRegistry,
    discover_from_repo,
)
from .config import RuntimeConfig
from .env import load_dotenv
from .errors import OrchestratorError
from .identity import identity_report
from .models import configured_aliases, redact
from .runtime import Orchestrator, build, load_manifest
from .store import RunState

_EXIT_CODES = {
    RunState.COMPLETED: 0,
    RunState.COMPLETED_WITH_FAILURES: 2,
    RunState.FAILED: 1,
    RunState.BLOCKED: 3,
    RunState.CANCELLED: 4,
}


def _add_target_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default=None, help="project/workspace root")
    parser.add_argument("--state-dir", default=None, help="runtime state directory")
    parser.add_argument("--manifest", dest="manifest_path", default=None, help="permission manifest")


def _add_control_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--max-rework", type=int, default=None, help="bounded correction cycles")
    parser.add_argument("--max-parallel", type=int, default=None, help="maximum safe parallelism")
    parser.add_argument("--request-timeout", type=float, default=None, help="per-request timeout")
    parser.add_argument("--run-timeout", type=float, default=None, help="whole-run timeout")


def _builder(args: argparse.Namespace) -> Orchestrator:
    return build(
        args.workspace,
        state_dir=args.state_dir,
        manifest_path=args.manifest_path,
        max_rework=getattr(args, "max_rework", None),
        max_parallel=getattr(args, "max_parallel", None),
        request_timeout=getattr(args, "request_timeout", None),
        run_timeout=getattr(args, "run_timeout", None),
    )


def _print_error(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def _run_logs(state_dir: str, run_id: str) -> Tuple[str, str]:
    """The (log, pid) paths a detached run writes to inside its state dir."""

    runs_dir = Path(state_dir) / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    return str(runs_dir / f"{run_id}.log"), str(runs_dir / f"{run_id}.pid")


def _spawn_detached(child_argv: Sequence[str], *, log_path: str, pid_path: str) -> int:
    """Run the rest of a run in a detached child that outlives this shell.

    ``start_new_session=True`` detaches the child from the controlling
    terminal, so a parent shell exiting no longer kills a live run (the
    limitation ``resume`` was built to recover from). Output goes to a log file
    and the pid is recorded, so the operator can monitor with ``status`` and
    kill with the recorded pid if needed.
    """

    import subprocess  # nosec B404: subprocess imported for CLI operations; commands are validated

    with open(log_path, "a", encoding="utf-8") as log_handle:
        proc = subprocess.Popen(
            [sys.executable, "-m", "orchestrator", *child_argv],
            stdout=log_handle,
            stderr=log_handle,
            stdin=subprocess.DEVNULL,
            cwd=os.getcwd(),
            start_new_session=True,
        )  # nosec B603 B404: argv is fixed list with sys.executable and orchestrator module
    Path(pid_path).write_text(f"{proc.pid}\n", encoding="utf-8")
    return proc.pid


def _cmd_run(args: argparse.Namespace) -> int:
    task = " ".join(args.task).strip()
    if not task:
        return _print_error("task description must not be empty")
    orchestrator = _builder(args)
    try:
        run = orchestrator.submit(task)
    except OrchestratorError as exc:
        orchestrator.close()
        return _print_error(exc.message)
    run_id = run["run_id"]

    if getattr(args, "detach", False):
        # Detach: the parent only creates the run and hands execution to a
        # detached child (``resume`` re-enters the normal execution path), so
        # the run survives the parent shell exiting.
        log_path, pid_path = _run_logs(str(orchestrator.config.state_dir), run_id)
        pid = _spawn_detached(
            [
                "resume",
                run_id,
                "--quiet",
                "--workspace",
                str(orchestrator.config.workspace),
                "--state-dir",
                str(orchestrator.config.state_dir),
            ],
            log_path=log_path,
            pid_path=pid_path,
        )
        orchestrator.close()
        print(f"task {run_id} detached (pid {pid})", file=sys.stderr)
        print(f"log: {log_path}")
        print(f"pid: {pid_path}")
        print(f"monitor with: python -m orchestrator status {run_id}")
        return 0

    try:
        result = orchestrator.execute(run_id, quiet=args.quiet)
    except OrchestratorError as exc:
        return _print_error(exc.message)
    finally:
        orchestrator.close()

    run = result["run"]
    report = result["report"]
    if not args.quiet:
        from .reporting import render_markdown

        print(render_markdown(report))
    from .personality import check_line, closing_line

    line = closing_line(
        str(run["state"]),
        str(report.get("verdict") or ""),
        run["run_id"],
        f"{orchestrator.config.state_dir}/reports/{run['run_id']}.md",
    )
    problems = check_line(line)
    if problems:  # the voice contract is enforced, not aspirational
        print(f"error: closing line violates the voice rules: {problems}", file=sys.stderr)
        return _EXIT_CODES.get(run["state"], 1)
    print(line, file=sys.stderr)
    return _EXIT_CODES.get(run["state"], 1)


def _cmd_status(args: argparse.Namespace) -> int:
    orchestrator = _builder(args)
    try:
        data = orchestrator.status(args.task_id)
    except OrchestratorError as exc:
        return _print_error(exc.message)
    finally:
        orchestrator.close()

    run = data["run"]
    if args.json:
        print(json.dumps(data, indent=2, default=str))
        return 0
    print(f"Task:    {run['run_id']}")
    print(f"State:   {run['state']}")
    print(f"Created: {run['created_at']}")
    print(f"Updated: {run['updated_at']}")
    print(f"Backend: {run['model_backend']}")
    print(f"Cancellation requested: {'yes' if run['cancel_requested'] else 'no'}")
    print(f"Task:    {run['task']}")
    if run.get("error"):
        error = run["error"]
        print(f"Error:   {error.get('category')}: {error.get('message')}")
    subtasks = data["subtasks"]
    if subtasks:
        print("\nPlan:")
        for task in subtasks:
            print(
                f"  {task['task_id']:<16} {task['state']:<10} {task['role']:<18}"
                f" attempts={task['attempts']} rework={task['rework']}"
                + (f"  {task['last_error'][:100]}" if task.get("last_error") else "")
            )
    events = data["events"]
    if events:
        print("\nRecent events:")
        for event in events[-10:]:
            print(
                f"  {event['ts']} {event['level']:<5} {event['event']}:"
                f" {event['message'][:160]}"
            )
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    orchestrator = _builder(args)
    try:
        data = orchestrator.show(args.task_id)
        markdown = orchestrator.markdown(args.task_id)
    except OrchestratorError as exc:
        return _print_error(exc.message)
    finally:
        orchestrator.close()
    if args.json:
        print(json.dumps(data, indent=2, default=str))
    else:
        print(markdown)
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    orchestrator = _builder(args)
    try:
        runs = orchestrator.list(limit=args.limit)
    except OrchestratorError as exc:
        return _print_error(exc.message)
    finally:
        orchestrator.close()
    if args.json:
        print(json.dumps(runs, indent=2, default=str))
        return 0
    if not runs:
        print("no tasks recorded for this workspace")
        return 0
    print(f"{'TASK':<32} {'STATE':<10} {'UPDATED':<26} TASK")
    for run in runs:
        print(
            f"{run['run_id']:<32} {run['state']:<10} {run['updated_at']:<26}"
            f" {run['task'][:60]}"
        )
    return 0


def _cmd_resume(args: argparse.Namespace) -> int:
    orchestrator = _builder(args)
    try:
        result = orchestrator.resume(args.task_id, quiet=args.quiet)
    except OrchestratorError as exc:
        return _print_error(exc.message)
    finally:
        orchestrator.close()
    run = result["run"]
    report = result["report"]
    if not args.quiet:
        from .reporting import render_markdown

        print(render_markdown(report))
    print(f"{run['run_id']}: {run['state']}", file=sys.stderr)
    return _EXIT_CODES.get(run["state"], 1)


def _cmd_cancel(args: argparse.Namespace) -> int:
    orchestrator = _builder(args)
    try:
        result = orchestrator.cancel(args.task_id)
    except OrchestratorError as exc:
        return _print_error(exc.message)
    finally:
        orchestrator.close()
    print(result["message"])
    run = result["run"]
    print(f"state: {run['state']}")
    return 0


def _cmd_approvals(args: argparse.Namespace) -> int:
    """List pending run-loop approvals from the interceptor's audit log.

    Read-only: it reports what the runtime requested and never consumed, and
    names the trusted out-of-band channel that grants each one. The interceptor
    remains the only enforcer.
    """

    from .approvals import audit_log_path, pending_approvals, render_pending

    path = getattr(args, "audit_log", None) or audit_log_path()
    pending = pending_approvals(path)
    if args.json:
        print(json.dumps([item.as_dict() for item in pending], indent=2))
    else:
        print(render_pending(pending))
    return 0


def _cmd_dashboard(args: argparse.Namespace) -> int:
    from .dashboard import limits_from_config, run_dashboard

    try:
        config = RuntimeConfig.build(
            args.workspace,
            state_dir=args.state_dir,
            manifest_path=args.manifest_path,
        )
    except OrchestratorError as exc:
        return _print_error(exc.message)
    return run_dashboard(
        str(config.db_path()),
        run_id=args.run,
        refresh=args.refresh,
        limits=limits_from_config(config),
    )


def _cmd_doctor(args: argparse.Namespace) -> int:
    try:
        config = RuntimeConfig.build(
            args.workspace,
            state_dir=args.state_dir,
            manifest_path=args.manifest_path,
        )
    except OrchestratorError as exc:
        return _print_error(exc.message)

    problems: List[str] = []
    print(f"workspace:      {config.workspace}")
    print(f"state_dir:      {config.state_dir}")
    print(f"manifest:       {config.manifest_path}")
    print(f"model_backend:  {config.model_backend}")
    print(f"gateway_url:    {config.gateway_url}")

    try:
        orchestrator = _builder(args)
    except OrchestratorError as exc:
        problems.append(exc.message)
        orchestrator = None
    if orchestrator is not None:
        try:
            print(f"roles:          {', '.join(orchestrator.registry.roles())}")
            print("routing aliases:")
            for alias in sorted(configured_aliases()):
                print(f"  - {alias}")
        except OrchestratorError as exc:
            problems.append(exc.message)
        finally:
            if config.model_backend == "gateway":
                healthy, detail = orchestrator.backend.health() if orchestrator else (False, "unavailable")
                print(f"gateway health: {'ok' if healthy else 'unavailable'} — {detail}")
                if not healthy:
                    problems.append(detail)
            orchestrator.close()

    identity = identity_report()
    print(f"identity:       {identity['identity_source']} (trusted layer: {identity['trusted_layer']})")
    print(f"launcher:       {'available' if identity['launcher_available'] else 'unavailable'}")
    print(f"  {identity['launcher_detail']}")

    if config.model_backend == "gateway":
        key_env = config.gateway_api_key_env
        print(f"gateway key env: {key_env} ({'set' if __import__('os').environ.get(key_env) else 'not set'})")

    if problems:
        print("\nproblems:")
        for problem in problems:
            print(f"  - {redact(problem, 300)}")
        return 1
    return 0


def _replay_db(args: argparse.Namespace) -> str:
    """Resolve the state database without requiring a valid manifest."""

    state_dir = getattr(args, "state_dir", None)
    workspace = getattr(args, "workspace", None)
    base = (
        Path(state_dir).expanduser()
        if state_dir
        else Path(workspace).expanduser() / ".orchestrator"
        if workspace
        else Path.cwd() / ".orchestrator"
    )
    return str(base / "state.db")


def _print_event_line(event: Dict[str, Any]) -> None:
    print(
        f"{event.get('sequence'):>5} {str(event.get('ts'))[:26]:<26}"
        f" {str(event.get('category') or '-'):<10}"
        f" {str(event.get('event')):<28}"
        f" {str(event.get('agent_id') or '-'):<18}"
        f" {str(event.get('task_id') or '-'):<10}"
        f" {str(event.get('status') or '-'):<10}"
        f" {str(event.get('message') or '')[:80]}"
    )


def _cmd_history(args: argparse.Namespace) -> int:
    from .replay import ReplayService

    try:
        with ReplayService(_replay_db(args)) as service:
            data = service.runs(
                limit=args.limit, offset=args.offset, state=args.state
            )
    except (FileNotFoundError, OSError) as exc:
        return _print_error(str(exc))
    if args.json:
        print(json.dumps(data, indent=2, default=str))
        return 0
    if not data["runs"]:
        print("no recorded runs")
        return 0
    print(f"{'TASK':<32} {'STATE':<10} {'UPDATED':<26} TASK")
    for run in data["runs"]:
        print(
            f"{run['run_id']:<32} {run['state']:<10}"
            f" {run['updated_at']:<26} {str(run['task'])[:60]}"
        )
    print(
        f"\n{data['total']} run(s); showing {len(data['runs'])}"
        f" from offset {data['offset']}"
    )
    return 0


def _cmd_timeline(args: argparse.Namespace) -> int:
    from .replay import ReplayService

    try:
        with ReplayService(_replay_db(args)) as service:
            timeline = service.timeline(
                args.run_id,
                agent=args.agent,
                category=args.category,
                event_type=args.type,
                errors_only=args.errors,
                limit=args.limit,
                offset=args.offset,
                include_payload=args.include_payloads,
            )
    except (FileNotFoundError, OSError) as exc:
        return _print_error(str(exc))
    if timeline is None:
        return _print_error(f"no matching run for '{args.run_id}'")
    if args.json:
        print(json.dumps(timeline, indent=2, default=str))
        return 0
    run = timeline["run"]
    stats = timeline["stats"]
    print(f"Run:   {run['run_id']} [{run['state']}] {str(run['task'])[:80]}")
    print(
        f"Stats: events={stats['events']} failures={stats['failures']}"
        f" model_calls={stats['model_calls']} tool_calls={stats['tool_calls']}"
        f" agents={stats['agent_count']}"
    )
    print(
        f"{'SEQ':>5} {'TIME':<26} {'CAT':<10} {'EVENT':<28} {'AGENT':<18}"
        f" {'TASK':<10} {'STATUS':<10} MESSAGE"
    )
    for event in timeline["events"]:
        _print_event_line(event)
        if args.include_payloads and event.get("payload"):
            print(
                "      payload:",
                json.dumps(event["payload"], default=str)[:1000],
            )
    pagination = timeline["pagination"]
    print(
        f"\n{len(timeline['events'])} of {pagination['total']} event(s);"
        f" has_more={pagination['has_more']}"
    )
    if timeline["checkpoints"]:
        print("\nCheckpoints:")
        for checkpoint in timeline["checkpoints"]:
            print(
                f"  seq={checkpoint['sequence']} {checkpoint['state']}"
                f" {checkpoint['label']} [{checkpoint['agent_id'] or '-'}]"
            )
    return 0


def _cmd_events(args: argparse.Namespace) -> int:
    from .replay import ReplayService

    try:
        with ReplayService(_replay_db(args)) as service:
            run = service.resolve_run(args.run_id)
            if run is None:
                return _print_error(f"no matching run for '{args.run_id}'")
            page = service.events(
                run["run_id"],
                agent=args.agent,
                category=args.category,
                event_type=args.type,
                status=args.status,
                errors_only=args.errors,
                limit=args.limit,
                offset=args.offset,
                include_payload=args.include_payloads,
                detail=args.detail,
            )
    except (FileNotFoundError, OSError) as exc:
        return _print_error(str(exc))
    if args.json:
        print(json.dumps(page, indent=2, default=str))
        return 0
    for event in page["events"]:
        _print_event_line(event)
        if args.include_payloads and event.get("payload"):
            print(
                "      payload:",
                json.dumps(event["payload"], default=str)[:1000],
            )
    print(
        f"\n{len(page['events'])} of {page['total']} event(s);"
        f" has_more={page['has_more']}"
    )
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    from .replay import ReplayService

    try:
        with ReplayService(_replay_db(args)) as service:
            if args.json:
                bundle = service.export_bundle(
                    args.run_id, detail=args.detail
                )
                print(json.dumps(bundle, indent=2, default=str))
                return 0
            timeline = service.timeline(args.run_id, limit=args.limit)
    except (FileNotFoundError, OSError) as exc:
        return _print_error(str(exc))
    if timeline is None:
        return _print_error(f"no matching run for '{args.run_id}'")
    run = timeline["run"]
    stats = timeline["stats"]
    print(f"Run:   {run['run_id']} [{run['state']}] {str(run['task'])[:80]}")
    print(
        f"Stats: events={stats['events']} failures={stats['failures']}"
        f" model_calls={stats['model_calls']} tool_calls={stats['tool_calls']}"
        f" agents={', '.join(stats['agents']) or 'none'}"
    )
    print("\nRecent events:")
    for event in timeline["events"][-10:]:
        _print_event_line(event)
    if timeline["checkpoints"]:
        print("\nCheckpoints:")
        for checkpoint in timeline["checkpoints"]:
            print(
                f"  seq={checkpoint['sequence']} {checkpoint['state']}"
                f" {checkpoint['label']} [{checkpoint['agent_id'] or '-'}]"
            )
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    from .replay import ReplayService

    try:
        with ReplayService(_replay_db(args)) as service:
            fmt = args.format
            if args.out:
                path = service.export_to_file(
                    args.run_id, args.out, fmt=fmt, detail=args.detail
                )
                print(path)
            elif fmt in ("md", "markdown"):
                print(service.export_markdown(args.run_id, detail=args.detail))
            else:
                print(
                    json.dumps(
                        service.export_bundle(args.run_id, detail=args.detail),
                        indent=2,
                        default=str,
                    )
                )
    except (FileNotFoundError, OSError, ValueError) as exc:
        return _print_error(str(exc))
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    from .api import serve

    return serve(
        _replay_db(args),
        host=args.host,
        port=args.port,
        token=args.token,
    )


def _cmd_hitl(args: argparse.Namespace) -> int:
    """Forward to the standalone HITL CLI (``python -m orchestrator.hitl``)."""

    from .hitl.cli import main as hitl_main

    return int(hitl_main(list(getattr(args, "args", None) or [])))


def _cmd_conflicts(args: argparse.Namespace) -> int:
    """Forward to the conflict detection CLI (``python -m orchestrator.conflict_detection``)."""

    from .conflict_detection.cli import main as conflicts_main

    return int(conflicts_main(list(getattr(args, "args", None) or [])))


def _cmd_observe(args: argparse.Namespace) -> int:
    """Open the read-only Live Agent Observer popup for a run."""

    from .observer_ui import run_observer

    return run_observer(
        _replay_db(args),
        args.run_id,
        workspace=getattr(args, "workspace", None),
        state_dir=getattr(args, "state_dir", None),
        auto_close=bool(getattr(args, "auto_close", False)),
    )


def _cmd_report_file(args: argparse.Namespace) -> int:
    """Regenerate an end-of-run report and print where it was written."""

    from .run_report import build_report, write_report
    from .store import Store

    db = _replay_db(args)
    if not os.path.exists(db):
        return _print_error(f"no state database at {db}")
    state_dir = str(Path(db).resolve().parent)
    store = Store(db)
    try:
        run = None
        from .replay import ReplayService

        with ReplayService(db) as service:
            run = service.resolve_run(args.run_id)
        if run is None:
            return _print_error(f"no matching run for '{args.run_id}'")
        run_id = run["run_id"]
        full = store.get_run(run_id) or {}
        subtasks = store.subtasks(run_id)
        events = store.events(run_id, limit=100000)
        sections = build_report(
            full,
            subtasks=subtasks,
            events=events,
            task_report=json.loads(full["final_report"]) if full.get("final_report") else {},
            workspace=full.get("workspace"),
            names={},
        )
        path = write_report(sections, state_dir)
    finally:
        store.close()
    if path is None:
        return _print_error("unable to write the report")
    print(path)
    if args.open:
        import subprocess  # nosec B404: subprocess imported for report opening; opener is system default
        import sys
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, str(path)])  # nosec B603 B404: argv is fixed list, opener is system default (open/xdg-open)
    return 0


def _capability_registry(args: argparse.Namespace) -> CapabilityRegistry:
    """Build the capability registry the same way a run does.

    Lightweight on purpose: no gateway or backend is constructed, because
    capability discovery only reads the routing policy, the gateway
    configuration, the manifest, the skill lockfile and the tool surface.
    """

    config = RuntimeConfig.build(
        args.workspace, state_dir=args.state_dir, manifest_path=args.manifest_path
    )
    manifest = load_manifest(config.manifest_path)
    registry = AgentRegistry(config, manifest)
    return discover_from_repo(manifest, registry)


def _cmd_capabilities(args: argparse.Namespace) -> int:
    try:
        registry = _capability_registry(args)
    except OrchestratorError as exc:
        return _print_error(exc.message)

    action = args.capability_action
    if action == "list":
        kind = CapabilityKind(args.kind) if args.kind else None
        if args.json:
            print(json.dumps([record.as_dict() for record in registry.records(kind)], indent=2))
            return 0
        for record in registry.records(kind):
            state = record.availability.value
            if record.availability_reason:
                state += f" ({record.availability_reason})"
            print(f"{record.id} — {state} — risk {record.risk_level.value}")
            if record.required_permissions:
                needs = ", ".join(ref.as_path() for ref in record.required_permissions)
                print(f"    needs: {needs}")
        for note in registry.notes:
            print(f"note: {note}")
        return 0

    if action == "show":
        record = registry.get(args.capability_id)
        if record is None:
            return _print_error(f"unknown capability '{args.capability_id}'")
        print(json.dumps(record.as_dict(), indent=2))
        return 0

    if action == "select":
        selection = registry.select(
            kind=CapabilityKind(args.kind),
            task_types=list(args.task_type or []),
            role=args.role,
            capability=args.capability,
        )
        if args.json:
            print(json.dumps(selection.decision.as_dict(), indent=2))
        else:
            print(selection.decision.message())
            for item in selection.decision.alternatives:
                print(f"    alternative: {item}")
        return 0 if selection.ok else 1

    if action == "evaluate":
        report = registry.evaluate(args.capability_id)
        if args.json:
            print(json.dumps(report, indent=2))
        elif "error" in report:
            return _print_error(f"unknown capability '{args.capability_id}'")
        else:
            print(f"{report['capability_id']}: {report['availability']}")
            if report.get("reason"):
                print(f"    reason: {report['reason']}")
            for check in report.get("checked", []):
                print(f"    checked: {check}")
        return 0
    return _print_error(f"unknown capabilities action '{action}'")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m orchestrator",
        description="Bounded multi-agent orchestration runtime.",
    )
    parser.add_argument("--version", action="version", version=f"orchestrator {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="submit and execute a task")
    run.add_argument("task", nargs="+", help="task description")
    _add_target_options(run)
    _add_control_options(run)
    run.add_argument("--quiet", action="store_true", help="suppress progress and report output")
    run.add_argument(
        "--detach",
        action="store_true",
        help="run in a detached child process that survives the parent shell"
        " exiting; monitor with 'status' and recover with 'resume'",
    )
    run.set_defaults(func=_cmd_run)

    status = subparsers.add_parser("status", help="show task status and recent events")
    status.add_argument("task_id", help="task/run id (a unique suffix is accepted)")
    _add_target_options(status)
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=_cmd_status)

    show = subparsers.add_parser("show", help="display the final report and details")
    show.add_argument("task_id")
    _add_target_options(show)
    show.add_argument("--json", action="store_true")
    show.set_defaults(func=_cmd_show)

    list_cmd = subparsers.add_parser("list", help="list recent tasks for this workspace")
    _add_target_options(list_cmd)
    list_cmd.add_argument("--limit", type=int, default=20)
    list_cmd.add_argument("--json", action="store_true")
    list_cmd.set_defaults(func=_cmd_list)

    resume = subparsers.add_parser("resume", help="resume a safely resumable task")
    resume.add_argument("task_id")
    _add_target_options(resume)
    _add_control_options(resume)
    resume.add_argument("--quiet", action="store_true")
    resume.set_defaults(func=_cmd_resume)

    cancel = subparsers.add_parser("cancel", help="request safe cancellation")
    cancel.add_argument("task_id")
    _add_target_options(cancel)
    cancel.set_defaults(func=_cmd_cancel)

    approvals = subparsers.add_parser(
        "approvals",
        help="list pending run-loop approvals from the interceptor audit log (read-only)",
    )
    approvals.add_argument(
        "--audit-log",
        dest="audit_log",
        default=None,
        help="audit log path (defaults to MCP_AUDIT_LOG or ./mcp_audit.log)",
    )
    approvals.add_argument("--json", action="store_true")
    approvals.set_defaults(func=_cmd_approvals)

    dashboard = subparsers.add_parser(
        "dashboard", help="open the read-only live dashboard"
    )
    _add_target_options(dashboard)
    dashboard.add_argument("--run", default="latest", help="run id or unique suffix")
    dashboard.add_argument(
        "--refresh", type=float, default=1.5, help="refresh interval in seconds"
    )
    dashboard.set_defaults(func=_cmd_dashboard)

    doctor = subparsers.add_parser("doctor", help="check runtime configuration and connectivity")
    capabilities = subparsers.add_parser(
        "capabilities",
        help="inspect the unified capability registry (models, agents, skills, tools, plugins)",
    )
    capabilities.add_argument(
        "capability_action",
        choices=("list", "show", "select", "evaluate"),
        help="list every capability, show one, run a permission-aware selection, or re-evaluate one",
    )
    capabilities.add_argument("capability_id", nargs="?", default=None, help="capability id for show/evaluate")
    capabilities.add_argument("--kind", default=None, help="filter by family: model|agent|skill|tool|plugin")
    capabilities.add_argument(
        "--task-type",
        action="append",
        default=None,
        help="task type a capability must serve (repeatable)",
    )
    capabilities.add_argument("--role", default=None, help="role the capability would be used as")
    capabilities.add_argument("--capability", default=None, help="capability token the selection must provide")
    capabilities.add_argument("--json", action="store_true")
    _add_target_options(capabilities)
    capabilities.set_defaults(func=_cmd_capabilities)
    _add_target_options(doctor)
    doctor.set_defaults(func=_cmd_doctor)

    hitl = subparsers.add_parser(
        "hitl",
        help="human-in-the-loop approval control plane (see `hitl --help`)",
    )
    hitl.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    hitl.set_defaults(func=_cmd_hitl)

    conflicts = subparsers.add_parser(
        "conflicts",
        help="file conflict detection and integration gate (see `conflicts --help`)",
    )
    conflicts.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    conflicts.set_defaults(func=_cmd_conflicts)

    history = subparsers.add_parser(
        "history", help="list recorded runs from the state database"
    )
    _add_target_options(history)
    history.add_argument("--limit", type=int, default=50)
    history.add_argument("--offset", type=int, default=0)
    history.add_argument("--state", default=None, help="filter by run state")
    history.add_argument("--json", action="store_true")
    history.set_defaults(func=_cmd_history)

    timeline = subparsers.add_parser(
        "timeline", help="show the ordered execution timeline for a run"
    )
    _add_target_options(timeline)
    timeline.add_argument("run_id", nargs="?", default="latest")
    timeline.add_argument("--agent", default=None)
    timeline.add_argument("--category", default=None)
    timeline.add_argument("--type", dest="type", default=None)
    timeline.add_argument("--errors", action="store_true")
    timeline.add_argument("--limit", type=int, default=200)
    timeline.add_argument("--offset", type=int, default=0)
    timeline.add_argument("--include-payloads", action="store_true")
    timeline.add_argument("--json", action="store_true")
    timeline.set_defaults(func=_cmd_timeline)

    events = subparsers.add_parser(
        "events", help="query structured events for a run"
    )
    _add_target_options(events)
    events.add_argument("run_id", nargs="?", default="latest")
    events.add_argument("--agent", default=None)
    events.add_argument("--category", default=None)
    events.add_argument("--type", dest="type", default=None)
    events.add_argument("--status", default=None)
    events.add_argument("--errors", action="store_true")
    events.add_argument("--limit", type=int, default=200)
    events.add_argument("--offset", type=int, default=0)
    events.add_argument(
        "--detail", choices=("metadata", "redacted", "full"), default=None
    )
    events.add_argument("--include-payloads", action="store_true")
    events.add_argument("--json", action="store_true")
    events.set_defaults(func=_cmd_events)

    replay = subparsers.add_parser(
        "replay", help="summarize a recorded run or export its bundle"
    )
    _add_target_options(replay)
    replay.add_argument("run_id", nargs="?", default="latest")
    replay.add_argument("--limit", type=int, default=20)
    replay.add_argument(
        "--detail", choices=("metadata", "redacted", "full"), default="redacted"
    )
    replay.add_argument("--json", action="store_true")
    replay.set_defaults(func=_cmd_replay)

    report = subparsers.add_parser(
        "report", help="export a run report as JSON or Markdown"
    )
    _add_target_options(report)
    report.add_argument("run_id", nargs="?", default="latest")
    report.add_argument(
        "--format", choices=("json", "markdown", "md"), default="json"
    )
    report.add_argument("--out", default=None, help="write to this path")
    report.add_argument(
        "--detail", choices=("metadata", "redacted", "full"), default="redacted"
    )
    report.set_defaults(func=_cmd_report)

    observe = subparsers.add_parser(
        "observer", help="open the read-only Live Agent Observer popup"
    )
    _add_target_options(observe)
    observe.add_argument("run_id", nargs="?", default="latest")
    observe.add_argument(
        "--auto-close",
        action="store_true",
        help="close this window by itself when its run finishes; used by the"
        " automatic popup, not by an operator who opened it themselves",
    )
    observe.set_defaults(func=_cmd_observe)

    report_file = subparsers.add_parser(
        "run-report", help="write the end-of-run report for a run"
    )
    _add_target_options(report_file)
    report_file.add_argument("run_id", nargs="?", default="latest")
    report_file.add_argument("--open", action="store_true", help="open it when written")
    report_file.set_defaults(func=_cmd_report_file)

    serve = subparsers.add_parser(
        "serve", help="run the read-only replay HTTP API"
    )
    _add_target_options(serve)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--token", default=None)
    serve.set_defaults(func=_cmd_serve)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    load_dotenv()
    # `hitl` and `conflicts` own their own option grammar, so they are forwarded
    # verbatim instead of being re-declared here. Parser entries exist only so
    # they appear in `python -m orchestrator --help`.
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in ("hitl", "conflicts", "assignments"):
        command, rest = raw[0], raw[1:]
        if command == "hitl":
            from .hitl.cli import main as subsystem_main
        elif command == "assignments":
            from .human_tasks.cli import main as subsystem_main
        else:
            from .conflict_detection.cli import main as subsystem_main
        try:
            return int(subsystem_main(rest))
        except KeyboardInterrupt:
            print("\ninterrupted", file=sys.stderr)
            return 130
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except OrchestratorError as exc:
        return _print_error(exc.message)
