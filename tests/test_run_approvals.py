"""Tests for the read-only pending-approvals view of the audit log.

The runtime previously had no command to show what a run was blocked on. This
command reuses the interceptor's fail-closed audit log to make those requests
discoverable, without granting anything or re-deciding policy.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import List

from orchestrator.approvals import (
    PendingApproval,
    pending_approvals,
    render_pending,
)


def _record(**overrides):
    base = {
        "timestamp": "2026-01-01T00:00:00Z",
        "agent_role": "frontend_engineer",
        "category": "file",
        "action": "create",
        "permission": "create",
        "target": "src/types/x.ts",
        "request_id": "req-1",
    }
    base.update(overrides)
    return base


def _write_log(tmp: str, records: List[dict]) -> str:
    path = Path(tmp) / "audit.log"
    with open(path, "w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")
    return str(path)


class PendingApprovalsTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_requested_not_consumed_is_pending(self):
        path = _write_log(
            self.tmpdir.name,
            [_record(event="approval_request", decision="APPROVAL_REQUIRED",
                      reason="modifying_governance_rules")],
        )
        pending = pending_approvals(path)
        self.assertEqual(len(pending), 1)
        item = pending[0]
        self.assertEqual(item.agent_role, "frontend_engineer")
        self.assertEqual(item.category, "file")
        self.assertEqual(item.action, "create")
        self.assertEqual(item.target, "src/types/x.ts")
        self.assertEqual(item.reason, "modifying_governance_rules")
        self.assertEqual(item.grant_key(), "MCP_APPROVE_FRONTEND_ENGINEER_FILE_CREATE")

    def test_consumed_request_is_not_pending(self):
        records = [
            _record(agent_role="qa_engineer", action="delete",
                    permission="delete", target="tests/old.py",
                    request_id="req-b",
                    event="approval_request", decision="APPROVAL_REQUIRED"),
            _record(agent_role="qa_engineer", action="delete",
                    permission="delete", target="tests/old.py",
                    request_id="req-b",
                    event="approval_consumed", decision="ALLOW",
                    reason="approval_consumed"),
        ]
        path = _write_log(self.tmpdir.name, records)
        self.assertEqual(pending_approvals(path), [])

    def test_different_request_id_is_separate_pending(self):
        records = [
            _record(request_id="req-b", action="delete", permission="delete",
                    event="approval_request", decision="APPROVAL_REQUIRED"),
            _record(request_id="req-b", action="delete", permission="delete",
                    event="approval_consumed", decision="ALLOW", reason="approval_consumed"),
            _record(request_id="req-c", action="create", permission="create",
                    event="approval_request", decision="APPROVAL_REQUIRED"),
        ]
        path = _write_log(self.tmpdir.name, records)
        pending = pending_approvals(path)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].request_id, "req-c")

    def test_missing_audit_log_returns_empty(self):
        self.assertEqual(pending_approvals(str(Path(self.tmpdir.name) / "nope.log")), [])

    def test_malformed_lines_are_ignored(self):
        path = Path(self.tmpdir.name) / "audit.log"
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("not json\n")
            handle.write(json.dumps(_record(event="approval_request",
                                            decision="APPROVAL_REQUIRED")) + "\n")
        pending = pending_approvals(str(path))
        self.assertEqual(len(pending), 1)

    def test_render_pending_lists_and_never_grants(self):
        pending = [
            PendingApproval(
                agent_role="frontend_engineer",
                category="file",
                action="create",
                target="src/types/x.ts",
                reason="modifying_governance_rules",
                request_id="req-1",
            )
        ]
        text = render_pending(pending)
        self.assertIn("1 pending", text)
        self.assertIn("MCP_APPROVE_FRONTEND_ENGINEER_FILE_CREATE", text)
        self.assertIn("only reports", text)

    def test_render_empty(self):
        self.assertEqual(render_pending([]), "No pending run-loop approvals.")


if __name__ == "__main__":
    unittest.main()