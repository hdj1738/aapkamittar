"""Standalone CLI for the HITL approval queue.

Registration is intentionally not patched into ``orchestrator/cli.py`` because
that file is shared with the Phase 1 observability work.  Run it as::

    python -m orchestrator.hitl pending
    python -m orchestrator.hitl approve APR-... --actor alice
    python -m orchestrator.hitl serve

The CLI calls the same :class:`ApprovalService` as the HTTP API, so the same
authorization, validation, idempotency and audit rules apply.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .api import APIConfig, create_server
from .models import (
    HITLError,
    Principal,
    RiskLevel,
    ValidationError,
    parse_iso,
    utc_now,
)
from .policies import ActionContext, EscalationPolicyEngine
from .service import ApprovalService
from .store import ApprovalStore, default_db_path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_STATIC = _REPO_ROOT / "frontend" / "src" / "features" / "approvals"


def _principal(args: argparse.Namespace) -> Principal:
    actor = (
        getattr(args, "actor", None)
        or os.environ.get("HITL_APPROVER_ID")
        or getpass.getuser()
    )
    actor = str(actor).strip()
    if not actor:
        raise ValidationError("an actor identity is required (--actor or HITL_APPROVER_ID)")
    role = str(
        getattr(args, "role", None)
        or os.environ.get("HITL_APPROVER_ROLE")
        or "approver"
    ).strip()
    return Principal(actor=actor, role=role, authenticated=True, source="cli")


def _service(args: argparse.Namespace) -> Tuple[ApprovalService, ApprovalStore]:
    store = ApprovalStore(args.db or default_db_path())
    allowlist = tuple(
        item.strip()
        for item in (os.environ.get("HITL_APPROVERS") or "").split(",")
        if item.strip()
    )
    manifest = getattr(args, "manifest", None) or os.environ.get("MCP_MANIFEST")
    workspace = getattr(args, "workspace", None) or os.getcwd()
    engine = EscalationPolicyEngine.from_manifest_path(
        manifest, workspace=workspace
    )
    service = ApprovalService(
        store,
        policies=engine,
        approver_allowlist=allowlist,
        workspace=workspace,
    )
    return service, store


def _json(value: Any) -> None:
    print(json.dumps(value, indent=2, default=str, sort_keys=True))


def _table(items: Sequence[Any]) -> None:
    if not items:
        print("no approval requests matched")
        return
    print(
        f"{'APPROVAL':<30} {'STATUS':<10} {'RISK':<9} {'RUN':<26}"
        f" {'AGENT':<18} OPERATION"
    )
    for item in items:
        action = item.requested_action or {}
        operation = " ".join(
            str(part)
            for part in (
                action.get("action") or action.get("operation") or item.approval_type,
                action.get("target") or "",
            )
            if part
        )
        print(
            f"{item.approval_id:<30} {item.status.value:<10}"
            f" {item.risk_level.value:<9} {item.run_id[:24]:<26}"
            f" {item.requesting_agent[:16]:<18} {operation[:48]}"
        )


def _cmd_list(args: argparse.Namespace) -> int:
    service, store = _service(args)
    try:
        principal = _principal(args)
        items, total = service.list(
            principal,
            status=args.status,
            run_id=args.run,
            agent=args.agent,
            limit=args.limit,
            offset=args.offset,
            order=args.order,
        )
    finally:
        store.close()
    if args.json:
        _json({"items": [item.as_dict() for item in items], "total": total})
    else:
        _table(items)
        print(f"\n{len(items)} of {total} request(s)")
    return 0


def _cmd_pending(args: argparse.Namespace) -> int:
    args.status = "PENDING"
    return _cmd_list(args)


def _cmd_history(args: argparse.Namespace) -> int:
    service, store = _service(args)
    try:
        principal = _principal(args)
        items, total = service.history(
            principal, limit=args.limit, offset=args.offset
        )
    finally:
        store.close()
    if args.json:
        _json({"items": [item.as_dict() for item in items], "total": total})
    else:
        _table(items)
        print(f"\n{len(items)} of {total} decided request(s)")
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    service, store = _service(args)
    try:
        principal = _principal(args)
        approval = service.get(args.approval_id, principal)
        audit = service.audit(args.approval_id, principal)
        pauses = store.pauses_for_approval(args.approval_id)
    finally:
        store.close()
    payload = {
        "approval": approval.as_dict(),
        "audit": audit,
        "pauses": pauses,
    }
    if args.json:
        _json(payload)
    else:
        _print_detail(approval, audit, pauses)
    return 0


def _print_detail(approval: Any, audit: Sequence[Dict[str, Any]], pauses: Sequence[Dict[str, Any]]) -> None:
    print(f"Approval:       {approval.approval_id}")
    print(f"Status:         {approval.status.value}")
    print(f"Risk:           {approval.risk_level.value}")
    print(f"Run:            {approval.run_id}")
    print(f"Task:           {approval.task_id or '-'}")
    print(f"Agent:          {approval.requesting_agent}")
    print(f"Type:           {approval.approval_type}")
    print(f"Policy:         {approval.policy_key or '-'}")
    print(f"Created:        {approval.created_at}")
    print(f"Expires:        {approval.expires_at}")
    print(f"Description:    {approval.description}")
    print("Requested action:")
    print(json.dumps(approval.requested_action, indent=2, sort_keys=True))
    if approval.context:
        print("Context:")
        print(json.dumps(approval.context, indent=2, sort_keys=True, default=str))
    if approval.decision:
        print("Decision:")
        print(json.dumps(approval.decision.as_dict(), indent=2, sort_keys=True))
    if pauses:
        print("Pauses:")
        for pause in pauses:
            print(
                f"  {pause['pause_id']} {pause['state']} {pause['updated_at']}"
            )
    print("Audit:")
    for entry in audit:
        print(
            f"  {entry['ts']} {entry['event']:<32} {entry['actor'] or '-':<20}"
            f" {entry['message'][:120]}"
        )


def _decide(args: argparse.Namespace, action: str) -> int:
    service, store = _service(args)
    try:
        principal = _principal(args)
        if action == "approve":
            result = service.approve(
                args.approval_id, principal, reason=args.reason
            )
        elif action == "reject":
            result = service.reject(
                args.approval_id, principal, reason=args.reason
            )
        else:
            result = service.cancel(
                args.approval_id, principal, reason=args.reason
            )
    finally:
        store.close()
    if args.json:
        _json(result.as_dict())
    else:
        print(
            f"{result.approval.approval_id}: {result.approval.status.value}"
            + (" (idempotent)" if result.idempotent else "")
        )
        if result.approval.decision:
            decision = result.approval.decision
            print(
                f"decision: {decision.decision.value} by {decision.actor}"
                f" at {decision.decided_at}"
            )
            if decision.reason:
                print(f"reason: {decision.reason}")
    return 0


def _cmd_approve(args: argparse.Namespace) -> int:
    return _decide(args, "approve")


def _cmd_reject(args: argparse.Namespace) -> int:
    return _decide(args, "reject")


def _cmd_cancel(args: argparse.Namespace) -> int:
    return _decide(args, "cancel")


def _cmd_request_changes(args: argparse.Namespace) -> int:
    service, store = _service(args)
    try:
        principal = _principal(args)
        approval = service.request_changes(
            args.approval_id, principal, message=args.message
        )
    finally:
        store.close()
    if args.json:
        _json({"approval": approval.as_dict()})
    else:
        print(f"{approval.approval_id}: clarification requested; still PENDING")
    return 0


def _cmd_expire(args: argparse.Namespace) -> int:
    service, store = _service(args)
    try:
        expired = service.expire_due()
    finally:
        store.close()
    if args.json:
        _json({"expired": [item.as_dict() for item in expired]})
    else:
        if not expired:
            print("no pending approvals are due to expire")
        for item in expired:
            print(f"{item.approval_id}: EXPIRED")
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    service, store = _service(args)
    try:
        principal = _principal(args)
        audit = service.audit(args.approval_id, principal)
    finally:
        store.close()
    if args.json:
        _json({"audit": audit})
    else:
        for entry in audit:
            print(
                f"{entry['ts']} {entry['event']:<32} {entry['actor'] or '-':<20}"
                f" {entry['message']}"
            )
    return 0


def _cmd_create(args: argparse.Namespace) -> int:
    if args.action_json:
        try:
            requested_action = json.loads(args.action_json)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"--action-json is not valid JSON: {exc.msg}") from exc
    else:
        requested_action = {
            "action": args.action or "explicit_human_approval",
            "target": args.target or "",
            "category": args.category or "",
        }
    if not isinstance(requested_action, dict) or not requested_action:
        raise ValidationError("requested_action must be a non-empty JSON object")

    metadata: Dict[str, Any] = {}
    if args.metadata_json:
        try:
            parsed = json.loads(args.metadata_json)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"--metadata-json is not valid JSON: {exc.msg}") from exc
        if not isinstance(parsed, dict):
            raise ValidationError("--metadata-json must be a JSON object")
        metadata = parsed

    actor = _principal(args)
    payload = {
        "run_id": args.run_id,
        "task_id": args.task_id,
        "requesting_agent": args.agent or actor.actor,
        "approval_type": args.type,
        "description": args.description,
        "requested_action": requested_action,
        "risk_level": args.risk,
        "expires_in": args.expires_in,
        "metadata": metadata,
        "dedupe": not args.no_dedupe,
    }
    if args.policy_key:
        payload["policy_key"] = args.policy_key
    if args.context_json:
        try:
            context = json.loads(args.context_json)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"--context-json is not valid JSON: {exc.msg}") from exc
        if not isinstance(context, dict):
            raise ValidationError("--context-json must be a JSON object")
        payload["context"] = context

    service, store = _service(args)
    try:
        created = service.create_request(payload, actor)
    finally:
        store.close()
    if args.json:
        _json(created.as_dict())
    else:
        print(f"{created.approval.approval_id}: {created.approval.status.value}")
        if created.deduplicated:
            print("an equivalent pending request already exists; returned it")
        if created.policy and created.policy.required:
            print(
                f"policy: {created.policy.policy_key} ({created.policy.risk_level.value})"
                f" — {created.policy.reason}"
            )
    return 0


def _cmd_policy_check(args: argparse.Namespace) -> int:
    service, store = _service(args)
    try:
        payload = {
            "requested_action": {
                "action": args.action,
                "target": args.target,
                "category": args.category,
            }
        }
        decision = service.policy_check(
            payload, agent=args.agent or "", run_id=args.run_id or ""
        )
    finally:
        store.close()
    if args.json:
        _json(decision.as_dict())
    else:
        print(
            f"required={decision.required} policy={decision.policy_key}"
            f" risk={decision.risk_level.value}"
        )
        print(decision.reason)
        print(decision.explanation)
    return 0


def _cmd_authorize(args: argparse.Namespace) -> int:
    service, store = _service(args)
    try:
        result = service.authorize_execution(
            approval_id=args.approval_id,
            action=args.action,
            target=args.target or "",
            category=args.category or "",
            agent=args.agent or "",
            run_id=args.run_id or "",
            task_id=args.task_id or "",
        )
    finally:
        store.close()
    if args.json:
        _json(result.as_dict())
    else:
        print(
            f"allowed={result.allowed} approval_required={result.approval_required}"
            f" approval_satisfied={result.approval_satisfied}"
            f" governance_required={result.governance_required}"
        )
        print(result.reason)
    return 0 if result.allowed else 4


def _cmd_serve(args: argparse.Namespace) -> int:
    approver_token = (
        args.approver_token
        or os.environ.get(args.approver_token_env or "HITL_APPROVER_TOKEN")
        or ""
    )
    requester_token = (
        args.requester_token
        or os.environ.get(args.requester_token_env or "HITL_REQUESTER_TOKEN")
        or None
    )
    read_token = (
        args.read_token
        or os.environ.get(args.read_token_env or "HITL_READ_TOKEN")
        or None
    )
    static_dir = args.static_dir
    if static_dir is None and _DEFAULT_STATIC.is_dir():
        static_dir = str(_DEFAULT_STATIC)
    config = APIConfig(
        host=args.host,
        port=args.port,
        approver_token=approver_token,
        requester_token=requester_token,
        read_token=read_token,
        approver_allowlist=tuple(
            item.strip()
            for item in (os.environ.get("HITL_APPROVERS") or "").split(",")
            if item.strip()
        ),
        cors_origin=args.cors_origin,
        static_dir=static_dir,
        allow_anonymous=args.allow_anonymous,
    )
    service, store = _service(args)
    try:
        server = create_server(service, config)
    except Exception:
        store.close()
        raise
    host, port = server.server_address[:2]
    print(f"HITL approvals API listening on http://{host}:{port}", file=sys.stderr)
    if static_dir:
        print(f"dashboard: http://{host}:{port}/approvals", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping HITL API", file=sys.stderr)
    finally:
        server.server_close()
        store.close()
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m orchestrator.hitl",
        description="Human-in-the-loop approval control plane.",
    )
    parser.add_argument("--db", default=None, help="HITL SQLite database path")
    parser.add_argument("--actor", default=None, help="verified caller identity")
    parser.add_argument("--role", default=None, help="caller role (approver, agent, viewer)")
    parser.add_argument("--workspace", default=None, help="workspace root for policy matching")
    parser.add_argument("--manifest", default=None, help="permission manifest for policy hints")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_cmd = subparsers.add_parser("list", help="list approval requests")
    list_cmd.add_argument("--status", default=None)
    list_cmd.add_argument("--run", default=None)
    list_cmd.add_argument("--agent", default=None)
    list_cmd.add_argument("--limit", type=int, default=50)
    list_cmd.add_argument("--offset", type=int, default=0)
    list_cmd.add_argument("--order", default="desc", choices=("asc", "desc"))
    list_cmd.set_defaults(func=_cmd_list)

    pending = subparsers.add_parser("pending", help="list pending approvals")
    pending.add_argument("--run", default=None)
    pending.add_argument("--agent", default=None)
    pending.add_argument("--limit", type=int, default=50)
    pending.add_argument("--offset", type=int, default=0)
    pending.add_argument("--order", default="asc", choices=("asc", "desc"))
    pending.set_defaults(func=_cmd_pending, status="PENDING")

    history = subparsers.add_parser("history", help="list decided approvals")
    history.add_argument("--limit", type=int, default=50)
    history.add_argument("--offset", type=int, default=0)
    history.set_defaults(func=_cmd_history)

    show = subparsers.add_parser("show", help="show one approval with audit history")
    show.add_argument("approval_id")
    show.set_defaults(func=_cmd_show)

    approve = subparsers.add_parser("approve", help="approve a pending request")
    approve.add_argument("approval_id")
    approve.add_argument("--reason", default="")
    approve.set_defaults(func=_cmd_approve)

    reject = subparsers.add_parser("reject", help="reject a pending request")
    reject.add_argument("approval_id")
    reject.add_argument("--reason", default="")
    reject.set_defaults(func=_cmd_reject)

    cancel = subparsers.add_parser("cancel", help="cancel a pending request")
    cancel.add_argument("approval_id")
    cancel.add_argument("--reason", default="")
    cancel.set_defaults(func=_cmd_cancel)

    changes = subparsers.add_parser(
        "request-changes", help="ask the requester for clarification"
    )
    changes.add_argument("approval_id")
    changes.add_argument("--message", required=True)
    changes.set_defaults(func=_cmd_request_changes)

    expire = subparsers.add_parser("expire", help="expire all due pending requests")
    expire.set_defaults(func=_cmd_expire)

    audit = subparsers.add_parser("audit", help="show the audit trail for one approval")
    audit.add_argument("approval_id")
    audit.set_defaults(func=_cmd_audit)

    create = subparsers.add_parser("create", help="create an approval request")
    create.add_argument("--run-id", required=True)
    create.add_argument("--task-id", default=None)
    create.add_argument("--agent", default=None)
    create.add_argument("--type", default="explicit_human_approval")
    create.add_argument("--description", required=True)
    create.add_argument("--risk", default=RiskLevel.MEDIUM.value)
    create.add_argument("--action", default=None)
    create.add_argument("--target", default=None)
    create.add_argument("--category", default=None)
    create.add_argument("--action-json", default=None)
    create.add_argument("--context-json", default=None)
    create.add_argument("--metadata-json", default=None)
    create.add_argument("--policy-key", default=None)
    create.add_argument("--expires-in", type=int, default=1800)
    create.add_argument("--no-dedupe", action="store_true")
    create.set_defaults(func=_cmd_create)

    policy = subparsers.add_parser("policy-check", help="explain whether an action needs approval")
    policy.add_argument("--action", required=True)
    policy.add_argument("--target", default="")
    policy.add_argument("--category", default="")
    policy.add_argument("--agent", default="")
    policy.add_argument("--run-id", default="")
    policy.set_defaults(func=_cmd_policy_check)

    authorize = subparsers.add_parser(
        "authorize", help="check whether an approval authorizes an operation"
    )
    authorize.add_argument("--approval-id", required=True)
    authorize.add_argument("--action", required=True)
    authorize.add_argument("--target", default="")
    authorize.add_argument("--category", default="")
    authorize.add_argument("--agent", default="")
    authorize.add_argument("--run-id", default="")
    authorize.add_argument("--task-id", default="")
    authorize.set_defaults(func=_cmd_authorize)

    serve = subparsers.add_parser("serve", help="serve the HTTP API and dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    serve.add_argument("--approver-token", default=None)
    serve.add_argument("--requester-token", default=None)
    serve.add_argument("--read-token", default=None)
    serve.add_argument("--approver-token-env", default="HITL_APPROVER_TOKEN")
    serve.add_argument("--requester-token-env", default="HITL_REQUESTER_TOKEN")
    serve.add_argument("--read-token-env", default="HITL_READ_TOKEN")
    serve.add_argument("--static-dir", default=None)
    serve.add_argument("--cors-origin", default=None)
    serve.add_argument("--allow-anonymous", action="store_true")
    serve.set_defaults(func=_cmd_serve)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except HITLError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        if exc.details:
            print(json.dumps(exc.details, indent=2, default=str), file=sys.stderr)
        return 3 if exc.http_status in (401, 403) else 4 if exc.http_status in (404, 409, 410) else 2
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


__all__ = ["main"]
