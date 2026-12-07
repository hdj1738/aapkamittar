"""Tests for the read-only dashboard data layer."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from orchestrator.approvals import pending_approvals
from orchestrator.contracts import Plan, PlannedTask
from orchestrator.dashboard import read_snapshot
from orchestrator.store import RunState, Store


class DashboardSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "state.db")
        self.store = Store(self.db_path)
        self.run = self.store.create_run(
            "Build a counter feature",
            self.tmpdir.name,
            "mcp_governance/manifest.json",
            "mock",
        )
        self.run_id = self.run["run_id"]
        plan = Plan(
            tasks=(
                PlannedTask(
                    task_id="T1",
                    description="Counter component",
                    role="frontend_engineer",
                    scope=("src/components",),
                    acceptance_criteria=("Counter exists",),
                    expected_output=("src/components/Counter.tsx",),
                ),
                PlannedTask(
                    task_id="T2",
                    description="Counter API",
                    role="backend_engineer",
                    dependencies=("T9",),
                    scope=("src/api",),
                    acceptance_criteria=("API exists",),
                    expected_output=("src/api/counter.ts",),
                ),
            ),
            notes="test plan",
        )
        self.store.save_plan(self.run_id, plan)
        for task_id in ("T1", "T2"):
            self.store.set_subtask_state(self.run_id, task_id, "READY")
            self.store.set_subtask_state(self.run_id, task_id, "RUNNING")
            self.store.increment_subtask_attempt(self.run_id, task_id, rework=False)
        self.store.increment_subtask_attempt(self.run_id, "T2", rework=True)
        self.store.save_subtask_results(
            self.run_id,
            "T2",
            last_error="API dependency is not ready",
        )
        self.store.record_event(
            self.run_id,
            "INFO",
            "model_call",
            "moderate-standard (mock) attempt=1 ok=True 12ms",
            role="frontend_engineer",
            task_id="T1",
            data={
                "ok": True,
                "duration_ms": 12,
                "model_alias": "moderate-standard",
                "provider": "mock",
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )
        self.store.record_event(
            self.run_id,
            "ERROR",
            "tool_denied",
            "write outside scope",
            role="backend_engineer",
            task_id="T2",
        )
        self.store.update_run(self.run_id, state=RunState.RUNNING)

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()
        os.environ.pop("MCP_AUDIT_LOG", None)

    def test_snapshot_reports_agents_tasks_usage_and_limits(self):
        snapshot = read_snapshot(
            self.db_path,
            run_id="latest",
            limits={
                "max_rework": 2,
                "max_parallel": 2,
                "max_steps": 200,
                "max_plan_tasks": 12,
                "request_timeout": 60,
                "run_timeout": 1800,
            },
        )
        self.assertIsNone(snapshot["error"])
        self.assertEqual(snapshot["run"]["run_id"], self.run_id)
        self.assertEqual(len(snapshot["tasks"]), 2)
        self.assertEqual(snapshot["usage"]["model_calls"], 1)
        self.assertEqual(snapshot["usage"]["total_tokens"], 15)
        self.assertEqual(snapshot["usage"]["rework_used"], 1)
        self.assertEqual(snapshot["usage"]["rework_left"], 1)

        agents = {agent["role"]: agent for agent in snapshot["agents"]}
        self.assertEqual(agents["frontend_engineer"]["state"], "RUNNING")
        self.assertEqual(agents["frontend_engineer"]["current_task"]["task_id"], "T1")
        self.assertEqual(agents["backend_engineer"]["max_rework"], 1)
        self.assertEqual(agents["backend_engineer"]["rework_left"], 1)
        self.assertEqual(agents["backend_engineer"]["usage"]["calls"], 0)

        warnings = "\n".join(snapshot["warnings"])
        self.assertIn("waiting on dependency: T9", warnings)
        self.assertIn("tool_denied", warnings)

    def test_snapshot_accepts_unique_run_suffix(self):
        snapshot = read_snapshot(self.db_path, run_id=self.run_id[-6:])
        self.assertIsNone(snapshot["error"])
        self.assertEqual(snapshot["run"]["run_id"], self.run_id)

    def test_live_messages_are_newest_first_with_labels(self):
        snapshot = read_snapshot(self.db_path, run_id="latest")
        messages = snapshot["messages"]
        self.assertEqual(len(messages), 2)
        # Newest first: the tool_denied event was recorded last.
        self.assertEqual(messages[0]["event"], "tool_denied")
        self.assertEqual(messages[0]["label"], "tool denied")
        self.assertEqual(messages[0]["role"], "backend_engineer")
        self.assertEqual(messages[0]["task_id"], "T2")
        self.assertEqual(messages[0]["level"], "ERROR")
        self.assertEqual(messages[1]["event"], "model_call")
        self.assertEqual(messages[1]["label"], "model call")
        self.assertTrue(messages[0]["time"])

    def test_agent_activity_describes_what_the_agent_is_doing(self):
        snapshot = read_snapshot(self.db_path, run_id="latest")
        agents = {agent["role"]: agent for agent in snapshot["agents"]}

        frontend = agents["frontend_engineer"]
        self.assertIn("working on T1", frontend["activity"])
        self.assertIn("Counter component", frontend["activity"])

        # A role with no tasks and no events is explicitly idle.
        self.assertEqual(
            agents["code_auditor"]["activity"], "idle - no activity recorded"
        )

    def test_model_call_activity_reports_alias_and_duration(self):
        # Finish T1 so the agent is no longer "working on" a task and its
        # activity falls back to describing its last recorded event.
        self.store.set_subtask_state(self.run_id, "T1", "REVIEW")
        self.store.set_subtask_state(self.run_id, "T1", "COMPLETED")
        snapshot = read_snapshot(self.db_path, run_id="latest")
        agents = {agent["role"]: agent for agent in snapshot["agents"]}
        activity = agents["frontend_engineer"]["activity"]
        self.assertIn("moderate-standard", activity)
        self.assertIn("12 ms", activity)

    def test_elapsed_time_is_reported(self):
        snapshot = read_snapshot(self.db_path, run_id="latest")
        self.assertIsNotNone(snapshot["elapsed_s"])
        self.assertGreaterEqual(snapshot["elapsed_s"], 0.0)

    def test_missing_database_is_reported_not_created(self):
        missing = os.path.join(self.tmpdir.name, "missing.db")
        snapshot = read_snapshot(missing)
        self.assertIn("not found", snapshot["error"])
        self.assertFalse(os.path.exists(missing))

    def test_snapshot_reports_pending_approvals_with_audit_log(self):
        """With an audit log showing pending approvals, the dashboard snapshot
        includes a "Pending human approvals" section naming agent, category,
        action, target and the grant channel (the out-of-band env-var mechanism),
        and marks it read-only."""
        self.tmpdir_audit = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "state.db")
        self.audit_log = os.path.join(self.tmpdir_audit.name, "mcp_audit.log")
        self.store = Store(self.db_path)
        self.run = self.store.create_run(
            "Build a counter feature",
            self.tmpdir.name,
            "mcp_governance/manifest.json",
            "mock",
        )
        self.run_id = self.run["run_id"]
        plan = Plan(
            tasks=(
                PlannedTask(
                    task_id="T1",
                    description="Counter component",
                    role="frontend_engineer",
                    scope=("src/components",),
                    acceptance_criteria=("Counter exists",),
                    expected_output=("src/components/Counter.tsx",),
                ),
            ),
            notes="test plan",
        )
        self.store.save_plan(self.run_id, plan)
        for task_id in ("T1",):
            self.store.set_subtask_state(self.run_id, task_id, "READY")
            self.store.set_subtask_state(self.run_id, task_id, "RUNNING")
            self.store.increment_subtask_attempt(self.run_id, task_id, rework=False)
        self.store.increment_subtask_attempt(self.run_id, "T1", rework=True)
        self.store.save_subtask_results(
            self.run_id,
            "T1",
            last_error="API dependency is not ready",
        )
        self.store.record_event(
            self.run_id,
            "INFO",
            "model_call",
            "moderate-standard (mock) attempt=1 ok=True 12ms",
            role="frontend_engineer",
            task_id="T1",
            data={
                "ok": True,
                "duration_ms": 12,
                "model_alias": "moderate-standard",
                "provider": "mock",
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )
        self.store.update_run(self.run_id, state=RunState.RUNNING)

        # Write a pending approval to the audit log
        with open(self.audit_log, "w") as f:
            f.write(json.dumps({
                "event": "approval_request",
                "agent_role": "frontend_engineer",
                "category": "approval",
                "action": "grant_access",
                "target": "src/components",
                "reason": "User consent required",
                "decision": "APPROVAL_REQUIRED",
                "request_id": "req-001",
            }) + "\n")

        # So that pending_approvals picks up our audit log
        os.environ["MCP_AUDIT_LOG"] = self.audit_log
        snapshot = read_snapshot(
                self.db_path,
                run_id="latest",
                limits={
                    "max_rework": 2,
                    "max_parallel": 2,
                    "max_steps": 200,
                    "max_plan_tasks": 12,
                    "request_timeout": 60,
                    "run_timeout": 1800,
                },
            )

        self.assertIsNone(snapshot["error"])
        self.assertEqual(snapshot["run"]["run_id"], self.run_id)

        # The snapshot must contain a pending approvals indicator
        approvals_text = snapshot.get("approvals", "")
        # render_pending output mentions pending approvals with agent, grant channel, etc.
        self.assertIn("pending", approvals_text.lower())
        self.assertIn("frontend_engineer", approvals_text)
        self.assertIn("grant_access", approvals_text)
        self.assertIn("src/components", approvals_text)
        self.assertIn("MCP_APPROVE", approvals_text)  # grant channel
        # The read-only boundary is stated in the render_pending footer text
        self.assertIn("out-of-band channel", approvals_text)

        # Verify the approval details are correct
        pending = pending_approvals(self.audit_log)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].agent_role, "frontend_engineer")
        self.assertEqual(pending[0].category, "approval")
        self.assertEqual(pending[0].action, "grant_access")
        self.assertEqual(pending[0].target, "src/components")
        self.assertEqual(pending[0].grant_key(),
                         "MCP_APPROVE_FRONTEND_ENGINEER_APPROVAL_GRANT_ACCESS")

        self.store.close()
        self.tmpdir_audit.cleanup()

    def test_snapshot_no_pending_when_no_audit_log(self):
        """Absent/empty audit log renders a clean 'none pending' state; no crash."""
        self.tmpdir_noaudit = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir_noaudit.name, "state.db")
        self.store = Store(self.db_path)
        self.run = self.store.create_run(
            "Build a counter feature",
            self.tmpdir.name,
            "mcp_governance/manifest.json",
            "mock",
        )
        self.run_id = self.run["run_id"]

        # No audit log present - read_snapshot should handle cleanly
        snapshot = read_snapshot(
            self.db_path,
            run_id="latest",
            limits={
                "max_rework": 2,
                "max_parallel": 2,
                "max_steps": 200,
                "max_plan_tasks": 12,
                "request_timeout": 60,
                "run_timeout": 1800,
            },
        )

        self.assertIsNone(snapshot["error"])
        approvals_text = snapshot.get("approvals", "")
        # When no audit log or no pending approvals, should show "none pending"
        self.assertIn("no pending", approvals_text.lower())

        self.store.close()
        self.tmpdir_noaudit.cleanup()

    def test_snapshot_malformed_audit_log_no_crash(self):
        """A malformed audit log must not crash the popup."""
        self.tmpdir_malformed = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir_malformed.name, "state.db")
        self.store = Store(self.db_path)
        self.run = self.store.create_run(
            "Build a counter feature",
            self.tmpdir.name,
            "mcp_governance/manifest.json",
            "mock",
        )
        self.run_id = self.run["run_id"]

        audit_log_path = os.path.join(self.tmpdir_malformed.name, "mcp_audit.log")
        # Write a malformed audit log (not JSONL, or bad JSON)
        with open(audit_log_path, "w") as f:
            f.write("this is not valid json\\n{broken json\\n")
            # Also include one valid line
            f.write(json.dumps({
                "event": "approval_request",
                "agent_role": "frontend_engineer",
                "category": "approval",
                "action": "grant_access",
                "target": "src/components",
                "reason": "User consent required",
                "decision": "APPROVAL_REQUIRED",
                "request_id": "req-001",
            }) + "\n")

        # Set env var to point to the malformed log
        with patch.dict(os.environ, {"MCP_AUDIT_LOG": audit_log_path}):
            snapshot = read_snapshot(
                self.db_path,
                run_id="latest",
                limits={
                    "max_rework": 2,
                    "max_parallel": 2,
                    "max_steps": 200,
                    "max_plan_tasks": 12,
                    "request_timeout": 60,
                    "run_timeout": 1800,
                },
            )

        self.assertIsNone(snapshot["error"])
        # Should not crash; should show clean state
        approvals_text = snapshot.get("approvals", "")
        self.assertTrue(
            "no pending" in approvals_text.lower() or "none" in approvals_text.lower())

        self.store.close()
        self.tmpdir_malformed.cleanup()


if __name__ == "__main__":
    unittest.main()
