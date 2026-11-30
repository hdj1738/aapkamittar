"""Tests for the escalation policy engine and execution authorization."""

from __future__ import annotations

import tempfile
import unittest

import hitl_test_support as support

from orchestrator.hitl.policies import ActionContext, EscalationPolicyEngine


class PolicyEvaluationTest(unittest.TestCase):
    def setUp(self):
        self.engine = EscalationPolicyEngine(workspace="/workspace")

    def _context(self, action, target="", category="", **metadata):
        return ActionContext(
            action=action,
            category=category,
            target=target,
            metadata=metadata,
            workspace="/workspace",
        )

    def test_shared_contract_changes_require_approval(self):
        decision = self.engine.evaluate(
            self._context("file.modify", "src/types/index.ts", "file")
        )
        self.assertTrue(decision.required)
        self.assertEqual(decision.policy_key, "shared_contract_change")
        self.assertEqual(decision.risk_level.value, "high")
        self.assertIn("shared_contract_change", decision.matched_rules)

    def test_governance_changes_are_critical(self):
        decision = self.engine.evaluate(
            self._context("file.modify", "mcp_governance/manifest.json", "file")
        )
        self.assertTrue(decision.required)
        self.assertEqual(decision.risk_level.value, "critical")
        self.assertIn("modifying_governance_rules", decision.matched_rules)

    def test_permission_modification_is_critical(self):
        decision = self.engine.evaluate(
            self._context("file.modify", "permission_matrix.json", "file")
        )
        self.assertTrue(decision.required)
        self.assertIn("permission_modification", decision.matched_rules)

    def test_secret_files_are_critical(self):
        decision = self.engine.evaluate(
            self._context("file.modify", ".env.production", "file")
        )
        self.assertTrue(decision.required)
        self.assertIn("modifying_secrets_or_credentials", decision.matched_rules)

    def test_deletion_requires_approval(self):
        decision = self.engine.evaluate(
            self._context("delete", "src/components/Counter.tsx", "file")
        )
        self.assertTrue(decision.required)
        self.assertIn("deleting_files", decision.matched_rules)

    def test_dependency_install_requires_approval(self):
        decision = self.engine.evaluate(
            self._context("shell.execute", "pip install requests", "shell")
        )
        self.assertTrue(decision.required)
        self.assertIn("installing_dependencies", decision.matched_rules)

    def test_git_push_requires_approval(self):
        decision = self.engine.evaluate(
            self._context("git.push", "origin main", "git")
        )
        self.assertTrue(decision.required)
        self.assertIn("git_push_and_publishing", decision.matched_rules)

    def test_protected_directories_require_approval(self):
        decision = self.engine.evaluate(
            self._context("file.modify", ".git/config", "file")
        )
        self.assertTrue(decision.required)
        self.assertIn("protected_directory_modification", decision.matched_rules)

    def test_explicitly_flagged_operations_require_approval(self):
        decision = self.engine.evaluate(
            self._context("misc.do", "", "", requires_human_approval=True)
        )
        self.assertTrue(decision.required)
        self.assertEqual(decision.policy_key, "explicit_human_approval")

    def test_ordinary_operations_do_not_require_approval(self):
        decision = self.engine.evaluate(
            self._context("file.modify", "src/components/Counter.tsx", "file")
        )
        self.assertFalse(decision.required)
        self.assertIsNone(decision.policy_key)

    def test_manifest_keys_are_honoured(self):
        engine = EscalationPolicyEngine(
            manifest={"human_approval": {"required_for": ["custom_gate"]}}
        )
        context = ActionContext(
            action="custom_gate", metadata={"approval_key": "custom_gate"}
        )
        decision = engine.evaluate(context)
        self.assertTrue(decision.required)
        self.assertEqual(decision.policy_key, "custom_gate")

    def test_explanations_are_human_readable(self):
        decision = self.engine.evaluate(
            self._context("file.modify", "src/types/index.ts", "file")
        )
        self.assertIn("shared contract", decision.explanation.lower())
        self.assertTrue(self.engine.explain(
            self._context("file.modify", "src/types/index.ts", "file")
        ))


class ExecutionAuthorizationTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store, self.service, self.clock = support.make_service(self.tmpdir.name)
        self.agent = support.agent("system_architect")
        self.human = support.approver("alice")

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()

    def _create(self, **overrides):
        return self.service.create_request(
            support.request_payload(**overrides), self.agent
        )

    def test_missing_approval_denies_the_operation(self):
        result = self.service.authorize_execution(
            approval_id=None,
            action="file.modify",
            target="src/types/index.ts",
            category="file",
            agent="system_architect",
            run_id="TASK-20261129120000-ABCDEF",
            task_id="T1",
        )
        self.assertFalse(result.allowed)
        self.assertTrue(result.approval_required)
        self.assertFalse(result.approval_satisfied)
        self.assertTrue(result.governance_required)

    def test_approved_approval_satisfies_the_policy_but_not_governance(self):
        created = self._create()
        self.service.approve(created.approval.approval_id, self.human)
        result = self.service.authorize_execution(
            approval_id=created.approval.approval_id,
            action="file.modify",
            target="src/types/index.ts",
            category="file",
            agent="system_architect",
            run_id="TASK-20261129120000-ABCDEF",
            task_id="T1",
        )
        self.assertTrue(result.allowed)
        self.assertTrue(result.approval_satisfied)
        self.assertTrue(result.governance_required)
        self.assertIn("governance", result.as_dict()["note"].lower())

    def test_approval_for_a_different_target_is_denied(self):
        created = self._create()
        self.service.approve(created.approval.approval_id, self.human)
        result = self.service.authorize_execution(
            approval_id=created.approval.approval_id,
            action="file.modify",
            target="src/types/other.ts",
            category="file",
            agent="system_architect",
            run_id="TASK-20261129120000-ABCDEF",
            task_id="T1",
        )
        self.assertFalse(result.allowed)
        self.assertIn("target differs", result.reason)

    def test_pending_approval_does_not_authorize(self):
        created = self._create()
        result = self.service.authorize_execution(
            approval_id=created.approval.approval_id,
            action="file.modify",
            target="src/types/index.ts",
            category="file",
            agent="system_architect",
            run_id="TASK-20261129120000-ABCDEF",
            task_id="T1",
        )
        self.assertFalse(result.allowed)
        self.assertIn("PENDING", result.reason)

    def test_expired_approval_does_not_authorize(self):
        created = self._create(expires_in=60)
        self.service.approve(created.approval.approval_id, self.human)
        self.clock.advance(120)
        result = self.service.authorize_execution(
            approval_id=created.approval.approval_id,
            action="file.modify",
            target="src/types/index.ts",
            category="file",
            agent="system_architect",
            run_id="TASK-20261129120000-ABCDEF",
            task_id="T1",
        )
        self.assertFalse(result.allowed)
        self.assertIn("expired", result.reason.lower())

    def test_operations_outside_policy_still_require_governance(self):
        result = self.service.authorize_execution(
            approval_id=None,
            action="file.modify",
            target="src/components/Counter.tsx",
            category="file",
            agent="frontend_engineer",
            run_id="TASK-1",
            task_id="T1",
        )
        self.assertTrue(result.allowed)
        self.assertFalse(result.approval_required)
        self.assertTrue(result.governance_required)


if __name__ == "__main__":
    unittest.main()
