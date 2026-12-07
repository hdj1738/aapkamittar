"""Read-only view of pending run-loop approvals from the audit log.

The policy interceptor is fail-closed: every approval it requests and every
approval it consumes is written to a structured, append-only audit log
(``mcp_audit.log`` by default, overridable with ``MCP_AUDIT_LOG``). Reusing that
record is what lets an operator finally *see* what a run is blocked on from a
separate shell — the visibility the runtime previously lacked, with no new
trust surface:

* this module never grants, denies, or fabricates an approval;
* it never reads the manifest or re-decides policy;
* the interceptor's approval store stays the single source of truth, and a
  request shown here is only satisfiable through the same trusted out-of-band
  channel the interceptor already enforces.

The interceptor's approval store is per-process, so an operator grants within
the run's environment (the documented ``MCP_APPROVE_*`` /
``MCP_APPROVAL_ID`` channel the interceptor reads, or the trusted human
interface). This command exists to make that request discoverable and the grant
target explicit, not to become a second enforcement point.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple

#: Default audit log location (current working directory), matching the
#: interceptor's own default so the two agree without extra configuration.
DEFAULT_AUDIT_LOG = "mcp_audit.log"


def audit_log_path() -> str:
    """Resolve the audit log path the same way the interceptor does."""

    return os.environ.get("MCP_AUDIT_LOG") or DEFAULT_AUDIT_LOG


@dataclass(frozen=True)
class PendingApproval:
    """One approval the runtime has requested but not yet consumed."""

    agent_role: str
    category: str
    action: str
    target: str
    reason: str
    request_id: str

    def grant_key(self) -> str:
        """The environment variable the interceptor reads to grant this request."""

        return (
            f"MCP_APPROVE_{_env_component(self.agent_role)}"
            f"_{_env_component(self.category)}"
            f"_{_env_component(self.action)}"
        )

    def as_dict(self) -> dict:
        return {
            "agent_role": self.agent_role,
            "category": self.category,
            "action": self.action,
            "target": self.target,
            "reason": self.reason,
            "request_id": self.request_id,
            "grant_via": self.grant_key(),
        }


def _env_component(value: str) -> str:
    """Normalise a binding part to an environment-variable token."""

    import re

    return re.sub(r"[^A-Z0-9]+", "_", (value or "").upper()).strip("_")


def _binding(record: dict) -> Tuple[Any, ...]:
    """The interceptor's approval binding: agent, category, action, target, request."""

    category = record.get("category") or record.get("permission_category") or ""
    action = record.get("action") or record.get("permission") or ""
    return (
        record.get("agent_role", ""),
        category,
        action,
        record.get("target", "") or "",
        str(record.get("request_id", "")),
    )


def _read_records(path: str) -> List[dict]:
    """Read the JSONL audit log; malformed lines are ignored, never fatal."""

    records: List[dict] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    records.append(parsed)
    except OSError:
        return []
    return records


def pending_approvals(path: Optional[str] = None) -> List[PendingApproval]:
    """Approvals the audit log requested but never recorded as consumed."""

    records = _read_records(path or audit_log_path())

    consumed = {
        _binding(record)
        for record in records
        if record.get("event") == "approval_consumed"
    }

    pending: List[PendingApproval] = []
    seen = set()
    for record in records:
        if record.get("event") != "approval_request":
            continue
        if str(record.get("decision", "")).upper() != "APPROVAL_REQUIRED":
            continue
        binding = _binding(record)
        if binding in consumed or binding in seen:
            continue
        seen.add(binding)
        pending.append(
            PendingApproval(
                agent_role=str(record.get("agent_role", "") or ""),
                category=str(record.get("category") or ""),
                action=str(record.get("action") or record.get("permission") or ""),
                target=str(record.get("target", "") or ""),
                reason=str(record.get("reason", "") or ""),
                request_id=str(record.get("request_id", "") or ""),
            )
        )
    return pending


def render_pending(pending: List[PendingApproval]) -> str:
    """Human-readable list of pending approvals with their grant path."""

    if not pending:
        return "No pending run-loop approvals."
    lines = [f"{len(pending)} pending run-loop approval(s):"]
    for item in pending:
        lines.append(
            f"  - {item.agent_role} wants {item.action} on {item.target}"
            f" ({item.category}); reason: {item.reason}"
            f"  grant via: {item.grant_key()}=1"
            f"  (request {item.request_id})"
        )
    lines.append(
        "Grants apply inside the run's environment through the trusted"
        " out-of-band channel the interceptor enforces; this command only reports."
    )
    return "\n".join(lines)


__all__ = [
    "PendingApproval",
    "audit_log_path",
    "pending_approvals",
    "render_pending",
]