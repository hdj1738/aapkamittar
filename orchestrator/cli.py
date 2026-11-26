"""Command-line interface: ``python -m orchestrator``."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence

from . import __version__
from .config import RuntimeConfig
from .env import load_dotenv
from .errors import OrchestratorError
from .identity import identity_report
from .models import configured_aliases, routing_module
from .runtime import Orchestrator, build
from .store import RunState

_EXIT_CODES = {
    RunState.COMPLETED: 0,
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


def _cmd_run(args: argparse.Namespace) -> int:
    task = " ".join(args.task).strip()
    if not task:
        return _print_error("task description must not be empty")
    orchestrator = _builder(args)
    try:
        run = orchestrator.submit(task)
        print(f"task {run['run_id']} accepted in {run['workspace']}", file=sys.stderr)
        result = orchestrator.execute(run["run_id"], quiet=args.quiet)
    except OrchestratorError as exc:
        return _print_error(exc.message)
    finally:
        orchestrator.close()

    run = result["run"]
    report = result["report"]
    if not args.quiet:
        from .reporting import render_markdown

        print(render_markdown(report))
    print(
        f"{run['run_id']}: {run['state']} (verdict: {report.get('verdict')})"
        f" — report: {orchestrator.config.state_dir}/reports/{run['run_id']}.md",
        file=sys.stderr,
    )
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
        from .models import redact

        print(f"gateway key env: {key_env} ({'set' if __import__('os').environ.get(key_env) else 'not set'})")

    if problems:
        print("\nproblems:")
        for problem in problems:
            print(f"  - {redact(problem, 300)}")
        return 1
    return 0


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
    _add_target_options(doctor)
    doctor.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    load_dotenv()
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except OrchestratorError as exc:
        return _print_error(exc.message)
