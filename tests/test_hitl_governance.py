"""Governance must remain independent of HITL approval.

This test proves the core safety property: a satisfied human approval does not
grant filesystem, shell or tool permissions, and it does not disable the
existing manifest/interceptor.  The native orchestrator must still run its
governance check after validating the HITL approval.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

import hitl_test_support as support

from mcp_governance import interceptor
from mcp_governance.interceptor import intercept_request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class GovernancePreservedTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.workspace.name, "src", "types"), exist_ok=True)
        self.store, self.service, self.clock = support.make_service(self.tmpdir.name)
        self.agent = support.agent("frontend_engineer")
        self.human = support.approver("alice")
        with open(os.path.join(REPO_ROOT, "mcp_governance", "manifest.json"), encoding="utf-8") as handle:
            self.manifest = json.load(handle)
        # Keep the governance audit log out of the repository: this test proves
        # behaviour, it must not append to the shared tracked audit file.
        self.previous_audit_path = interceptor._AUDIT_LOG_PATH
        interceptor._AUDIT_LOG_PATH = os.path.join(self.workspace.name, "governance-audit.log")

    def tearDown(self):
        interceptor._AUDIT_LOG_PATH = self.previous_audit_path
        self.store.close()
        self.tmpdir.cleanup()
        self.workspace.cleanup()

    def test_hitl_approval_does_not_grant_governance_permission(self):
        created = self.service.create_request(
            support.request_payload(
                requesting_agent="frontend_engineer",
                requested_action={
                    "action": "file.modify",
                    "category": "file",
                    "target": "src/types/index.ts",
                },
            ),
            self.agent,
        )
        self.service.approve(created.approval.approval_id, self.human)

        # HITL reports the approval is satisfied...
        authorization = self.service.authorize_execution(
            approval_id=created.approval.approval_id,
            action="file.modify",
            target="src/types/index.ts",
            category="file",
            agent="frontend_engineer",
            run_id="TASK-20261129120000-ABCDEF",
            task_id="T1",
        )
        self.assertTrue(authorization.allowed)
        self.assertTrue(authorization.governance_required)

        # ...but the existing interceptor still denies the operation.
        request = {
            "jsonrpc": "2.0",
            "id": "1",
            "method": "file.modify",
            "params": {
                "target": "src/types/index.ts",
                "path": "src/types/index.ts",
            },
        }
        result = intercept_request(
            request,
            agent_role="frontend_engineer",
            ws_root=self.workspace.name,
            mf=self.manifest,
        )
        self.assertNotEqual(result, request)
        self.assertIn("error", result)
        self.assertEqual(result["error"].get("data", {}).get("decision"), "DENY")

    def test_approval_records_no_filesystem_side_effects(self):
        created = self.service.create_request(
            support.request_payload(requesting_agent="frontend_engineer"), self.agent
        )
        self.service.approve(created.approval.approval_id, self.human)
        self.assertFalse(
            os.path.exists(os.path.join(self.workspace.name, "src", "types", "index.ts"))
        )
        self.assertEqual(os.listdir(os.path.join(self.workspace.name, "src", "types")), [])

    def test_shell_operation_is_not_executed_by_the_approval_layer(self):
        created = self.service.create_request(
            support.request_payload(
                requesting_agent="backend_engineer",
                approval_type="high_impact_integration",
                requested_action={
                    "action": "shell.execute",
                    "category": "shell",
                    "target": "rm -rf build",
                },
            ),
            support.agent("backend_engineer"),
        )
        self.service.approve(created.approval.approval_id, self.human)
        # The approval only changed approval state; nothing ran.
        self.assertEqual(sorted(os.listdir(self.tmpdir.name)), ["approvals.db", "approvals.db-shm", "approvals.db-wal"])


if __name__ == "__main__":
    unittest.main()
