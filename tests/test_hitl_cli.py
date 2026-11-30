"""Tests for the standalone HITL CLI."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest

import hitl_test_support as support

from orchestrator.hitl.cli import main


class CLITest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmpdir.name, "approvals.db")
        self.previous_approvers = os.environ.get("HITL_APPROVERS")
        os.environ["HITL_APPROVERS"] = "alice"

    def tearDown(self):
        if self.previous_approvers is None:
            os.environ.pop("HITL_APPROVERS", None)
        else:
            os.environ["HITL_APPROVERS"] = self.previous_approvers
        self.tmpdir.cleanup()

    def run_cli(self, *argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def _create(self, agent="system_architect"):
        code, out, err = self.run_cli(
            "--actor",
            agent,
            "--role",
            "agent",
            "--json",
            "create",
            "--run-id",
            "TASK-20261129120000-ABCDEF",
            "--task-id",
            "T1",
            "--agent",
            agent,
            "--type",
            "file_modification",
            "--description",
            "shared contract change",
            "--action",
            "file.modify",
            "--target",
            "src/types/index.ts",
            "--category",
            "file",
            "--risk",
            "high",
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        return payload["approval"]["approval_id"]

    def test_create_list_and_show(self):
        approval_id = self._create()
        code, out, err = self.run_cli(
            "--actor", "alice", "--role", "approver", "--json", "list"
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["approval_id"], approval_id)

        code, out, err = self.run_cli(
            "--actor", "alice", "--role", "approver", "--json", "show", approval_id
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["approval"]["approval_id"], approval_id)
        self.assertTrue(payload["audit"])

    def test_approve_and_history(self):
        approval_id = self._create()
        code, out, err = self.run_cli(
            "--actor", "alice", "--role", "approver", "--json", "approve", approval_id
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["approval"]["status"], "APPROVED")

        code, out, err = self.run_cli(
            "--actor", "alice", "--role", "approver", "--json", "history"
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["total"], 1)

    def test_pending_listing(self):
        self._create()
        code, out, err = self.run_cli(
            "--actor", "alice", "--role", "approver", "--json", "pending"
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["total"], 1)

    def test_reject_and_cancel(self):
        approval_id = self._create()
        code, out, err = self.run_cli(
            "--actor", "alice", "--role", "approver", "--json", "reject", approval_id
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["approval"]["status"], "REJECTED")

        second = self._create(agent="backend_engineer")
        code, out, err = self.run_cli(
            "--actor",
            "backend_engineer",
            "--role",
            "agent",
            "--json",
            "cancel",
            second,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["approval"]["status"], "CANCELLED")

    def test_agent_role_cannot_approve(self):
        approval_id = self._create()
        code, out, err = self.run_cli(
            "--actor", "alice", "--role", "agent", "approve", approval_id
        )
        self.assertEqual(code, 3)
        self.assertIn("not authorized", err)

    def test_approver_outside_the_allowlist_is_rejected(self):
        approval_id = self._create()
        code, out, err = self.run_cli(
            "--actor", "mallory", "--role", "approver", "approve", approval_id
        )
        self.assertEqual(code, 3)
        self.assertIn("allowlist", err)

    def test_unknown_approval_returns_an_error_code(self):
        code, out, err = self.run_cli(
            "--actor", "alice", "--role", "approver", "show", "APR-20261129T120000Z-NOPE"
        )
        self.assertEqual(code, 4)
        self.assertIn("unknown approval", err)

    def test_policy_check_explains_why_approval_is_required(self):
        code, out, err = self.run_cli(
            "--actor",
            "alice",
            "--role",
            "approver",
            "--json",
            "policy-check",
            "--action",
            "file.modify",
            "--target",
            "src/types/index.ts",
            "--category",
            "file",
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["required"])
        self.assertEqual(payload["policy_key"], "shared_contract_change")

    def test_authorize_requires_an_approval_id(self):
        code, out, err = self.run_cli(
            "--actor",
            "alice",
            "--role",
            "approver",
            "--json",
            "authorize",
            "--approval-id",
            "APR-20261129T120000Z-NOPE",
            "--action",
            "file.modify",
            "--target",
            "src/types/index.ts",
            "--category",
            "file",
        )
        self.assertEqual(code, 4)
        self.assertIn("allowed", out)


if __name__ == "__main__":
    unittest.main()
