#!/usr/bin/env python3
"""Security and functional tests for the MCP policy interceptor.

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
import unittest
import uuid

from mcp_governance import interceptor

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_MANIFEST = os.path.join(REPO_ROOT, "mcp_governance", "manifest.json")

APPROVAL_KEYS = [
    "deleting_files",
    "installing_dependencies",
    "modifying_secrets_or_credentials",
    "destructive_database_operations",
    "git_push_and_publishing",
    "unrestricted_network_access",
    "changes_outside_assigned_workspace_boundaries",
    "modifying_governance_rules",
]


def make_manifest() -> dict:
    return {
        "version": "2.0",
        "manifest_type": "declarative-permission-manifest",
        "default_policy": "deny",
        "workspace": {
            "root": "${WORKSPACE_ROOT}",
            "canonical_path_required": True,
            "symlink_follow": False,
            "path_traversal_prevention": True,
        },
        "permission_categories": {
            "file": {"read": "", "create": "", "modify": "", "delete": ""},
            "directory": {"access": ""},
            "shell": {"execute": ""},
            "git": {"operations": ""},
            "testing": {"execute": ""},
            "network": {"access": ""},
            "environment": {"access": ""},
            "mcp": {"invoke": ""},
        },
        "security": {
            "deny_unknown_agents": True,
            "deny_unknown_tools": True,
            "deny_unspecified_permissions": True,
            "prevent_path_traversal": True,
            "require_canonical_paths": True,
            "symlink_follow": False,
            "governance_modification_requires_approval": True,
            "governance_paths": [
                "${WORKSPACE_ROOT}/mcp_governance/manifest.json",
                "${WORKSPACE_ROOT}/mcp_governance/interceptor.py",
                "${WORKSPACE_ROOT}/.clinerules/",
                "${WORKSPACE_ROOT}/AGENTS.md",
            ],
        },
        "agents": {
            "qa_engineer": {
                "display_name": "qa_engineer",
                "allowed": {
                    "file": ["read", "create", "modify", "delete"],
                    "directory": ["access"],
                    "shell": ["execute"],
                    "git": ["operations", "push"],
                    "testing": ["execute"],
                    "network": ["access"],
                    "environment": ["read"],
                    "mcp": ["invoke"],
                },
                "denied": {},
                "requires_approval": {},
            },
            "frontend_engineer": {
                "display_name": "frontend_engineer",
                "allowed": {
                    "file": ["read", "create", "modify"],
                    "directory": ["access"],
                },
                "denied": {"shell": ["execute"]},
                "requires_approval": {},
            },
            "restricted_agent": {
                "display_name": "restricted_agent",
                "allowed": {},
                "denied": {},
                "requires_approval": {},
            },
        },
        "human_approval": {
            "required_for": list(APPROVAL_KEYS),
            "approver": "Supervisor / Orchestrator",
        },
        "default_deny": {"behavior": "deny unless explicitly allowed"},
        "reusability": {"workspace_root_variable": "${WORKSPACE_ROOT}"},
        "manifest_versioning": {"current_version": "2.0"},
    }


class InterceptorTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._env_snapshot = {
            key: value
            for key, value in os.environ.items()
            if key.startswith("MCP_") or key == "WORKSPACE_ROOT"
        }
        for key in list(os.environ):
            if key.startswith("MCP_") or key == "WORKSPACE_ROOT":
                del os.environ[key]

        self.tempdir = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tempdir.name)
        self.audit_path = os.path.join(self.root, "logs", "audit.log")
        os.environ["MCP_AUDIT_LOG"] = self.audit_path
        os.environ["WORKSPACE_ROOT"] = self.root
        os.makedirs(os.path.join(self.root, "mcp_governance"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "project"), exist_ok=True)
        with open(os.path.join(self.root, "mcp_governance", "manifest.json"), "w", encoding="utf-8") as handle:
            json.dump({"version": "test"}, handle)
        with open(os.path.join(self.root, "mcp_governance", "interceptor.py"), "w", encoding="utf-8") as handle:
            handle.write("# test governance file\n")
        with open(os.path.join(self.root, "AGENTS.md"), "w", encoding="utf-8") as handle:
            handle.write("# test\n")
        os.makedirs(os.path.join(self.root, ".clinerules"), exist_ok=True)

        interceptor._reset_for_tests()
        interceptor._APPROVAL_TTL = 1800
        interceptor._MAX_AUDIT_LINES = 5000
        self.manifest = make_manifest()

    def tearDown(self) -> None:
        interceptor._reset_for_tests()
        interceptor._APPROVAL_TTL = 1800
        interceptor._MAX_AUDIT_LINES = 5000
        for key in list(os.environ):
            if key.startswith("MCP_") or key == "WORKSPACE_ROOT":
                del os.environ[key]
        os.environ.update(self._env_snapshot)
        self.tempdir.cleanup()

    def make_request(
        self,
        method: str,
        action: str | None = None,
        target: str | None = None,
        target_key: str = "path",
        request_id: str = "req-1",
        **extra: object,
    ) -> dict:
        params: dict = dict(extra)
        if action is not None:
            params["permission"] = action
        if target is not None:
            params[target_key] = target
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        }

    def records(self) -> list:
        return interceptor._read_audit_log(self.audit_path)

    def last_record(self) -> dict:
        records = self.records()
        self.assertTrue(records, "expected at least one audit record")
        return records[-1]

    def assert_error(self, result: dict, contains: str | None = None) -> None:
        self.assertIn("error", result)
        if contains:
            message = result["error"]["message"]
            self.assertIn(contains, message)


class ManifestAndPolicyTests(InterceptorTestBase):
    def test_existing_manifest_is_valid_and_complete(self) -> None:
        manifest = interceptor._load_manifest(REAL_MANIFEST)
        self.assertEqual("deny", manifest["default_policy"])
        self.assertEqual(8, len(manifest["agents"]))
        for role in (
            "orchestrator",
            "product_manager",
            "system_architect",
            "task_planner",
            "frontend_engineer",
            "backend_engineer",
            "qa_engineer",
            "code_auditor",
        ):
            self.assertIn(role, manifest["agents"])
            self.assertIn("allowed", manifest["agents"][role])
            self.assertIn("denied", manifest["agents"][role])
        self.assertEqual(set(APPROVAL_KEYS), set(manifest["human_approval"]["required_for"]))
        self.assertTrue(manifest["security"]["deny_unknown_agents"])
        self.assertTrue(manifest["security"]["deny_unknown_tools"])
        self.assertTrue(manifest["security"]["deny_unspecified_permissions"])

    def test_existing_manifest_denies_by_default(self) -> None:
        manifest = interceptor._load_manifest(REAL_MANIFEST)
        request = self.make_request("git.push", target="project/file.txt")
        result = interceptor._intercept(request, "qa_engineer", self.root, manifest)
        self.assert_error(result, "permission denied")
        self.assertEqual("DENY", self.last_record()["decision"])

    def test_resolve_agent_rejects_unknown_and_empty_identity(self) -> None:
        self.assertIsNone(interceptor._resolve_agent(self.manifest, "unknown_agent"))
        self.assertIsNone(interceptor._resolve_agent(self.manifest, ""))
        self.assertIsNone(interceptor._resolve_agent(self.manifest, None))
        self.assertIsNotNone(interceptor._resolve_agent(self.manifest, "qa_engineer"))

    def test_identify_tool_uses_method_mapping(self) -> None:
        self.assertEqual("file", interceptor._identify_tool(self.make_request("files.read"), self.manifest))
        self.assertEqual("shell", interceptor._identify_tool(self.make_request("shell.execute"), self.manifest))
        self.assertIsNone(interceptor._identify_tool(self.make_request("files.exfiltrate"), self.manifest))
        self.assertIsNone(interceptor._identify_tool({"method": ""}, self.manifest))
        self.assertIsNone(interceptor._identify_tool(None, self.manifest))

    def test_agent_allows_allow_deny_and_default(self) -> None:
        allowed_policy = self.manifest["agents"]["qa_engineer"]
        self.assertEqual((True, False, False), interceptor._agent_allows(allowed_policy, "file", "read", self.manifest))
        self.assertEqual((False, True, False), interceptor._agent_allows(allowed_policy, "file", "chmod", self.manifest))
        self.assertEqual((False, True, False), interceptor._agent_allows(self.manifest["agents"]["restricted_agent"], "file", "read", self.manifest))

        denied_manifest = copy.deepcopy(self.manifest)
        denied_manifest["agents"]["qa_engineer"]["denied"] = {"file": ["read"]}
        self.assertEqual(
            (False, True, False),
            interceptor._agent_allows(denied_manifest["agents"]["qa_engineer"], "file", "read", denied_manifest),
        )

    def test_agent_allows_requires_approval_forms(self) -> None:
        policy = copy.deepcopy(self.manifest["agents"]["qa_engineer"])
        policy["requires_approval"] = ["delete"]
        self.assertEqual((False, False, True), interceptor._agent_allows(policy, "file", "delete", self.manifest))
        policy["requires_approval"] = {"file": ["delete"]}
        self.assertEqual((False, False, True), interceptor._agent_allows(policy, "file", "delete", self.manifest))

    def test_agent_allows_enforces_scoped_paths(self) -> None:
        manifest = copy.deepcopy(self.manifest)
        manifest["agents"]["qa_engineer"]["allowed"] = {
            "file": {"read": ["${WORKSPACE_ROOT}/project/**"]}
        }
        policy = manifest["agents"]["qa_engineer"]
        self.assertTrue(
            interceptor._agent_allows(policy, "file", "read", manifest, target="project/inside.txt", ws_root=self.root)[0]
        )
        self.assertTrue(
            interceptor._agent_allows(policy, "file", "read", manifest, target="other/outside.txt", ws_root=self.root)[1]
        )
        # A scoped policy cannot be evaluated without a target; fail closed.
        self.assertTrue(
            interceptor._agent_allows(policy, "file", "read", manifest, target="", ws_root=self.root)[1]
        )

        empty_scope = copy.deepcopy(manifest)
        empty_scope["agents"]["qa_engineer"]["allowed"] = {"file": {"read": []}}
        self.assertTrue(
            interceptor._agent_allows(
                empty_scope["agents"]["qa_engineer"],
                "file",
                "read",
                empty_scope,
                target="project/inside.txt",
                ws_root=self.root,
            )[1]
        )

    def test_method_action_cannot_be_spoofed_by_permission_parameter(self) -> None:
        # qa_engineer may read but only create through files.create; a
        # files.write request must be evaluated as modify even if the caller
        # claims permission=read in the body.
        manifest = copy.deepcopy(self.manifest)
        manifest["agents"]["qa_engineer"]["allowed"]["file"] = ["read"]
        request = self.make_request("files.write", action="read", target="project/file.txt")
        result = interceptor._intercept(request, "qa_engineer", self.root, manifest)
        self.assert_error(result, "permission denied")


class AuditLoggingTests(InterceptorTestBase):
    def test_allow_is_persisted_with_trusted_identity_and_correlation(self) -> None:
        request = self.make_request(
            "files.read",
            action="read",
            target="project/file.txt",
            request_id="corr-123",
            agent_role="orchestrator",
            agent="orchestrator",
        )
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assertEqual(request, result)

        record = self.last_record()
        self.assertEqual("ALLOW", record["decision"])
        self.assertEqual("qa_engineer", record["agent_role"])
        self.assertEqual("file", record["permission_category"])
        self.assertEqual("read", record["action"])
        self.assertEqual("project/file.txt", record["target"])
        self.assertEqual("corr-123", record["request_id"])
        self.assertEqual("corr-123", record["correlation_id"])
        self.assertIn("+00:00", record["timestamp"])
        self.assertEqual("allowed", record["reason"])

    def test_deny_is_persisted(self) -> None:
        request = self.make_request("shell.execute", action="execute", target="echo hi", target_key="command")
        result = interceptor._intercept(request, "frontend_engineer", self.root, self.manifest)
        self.assert_error(result, "permission denied")
        record = self.last_record()
        self.assertEqual("DENY", record["decision"])
        self.assertEqual("frontend_engineer", record["agent_role"])
        self.assertEqual("shell", record["permission_category"])

    def test_unknown_agent_is_denied_and_audited(self) -> None:
        request = self.make_request("files.read", target="project/file.txt")
        result = interceptor._intercept(request, "attacker", self.root, self.manifest)
        self.assert_error(result, "unknown agent")
        self.assertEqual("DENY", self.last_record()["decision"])
        self.assertEqual("unknown agent", self.last_record()["reason"])

    def test_unknown_tool_is_denied_and_audited(self) -> None:
        request = self.make_request("files.exfiltrate", target="project/file.txt")
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "unknown tool")
        self.assertEqual("DENY", self.last_record()["decision"])
        self.assertEqual("unknown tool", self.last_record()["reason"])

    def test_audit_failure_denies_execution(self) -> None:
        # A directory cannot be opened for append, forcing every audit write to
        # fail. The allowed request must become a DENY.
        os.makedirs(self.audit_path, exist_ok=True)
        request = self.make_request("files.read", action="read", target="project/file.txt")
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "audit logging failed")
        self.assertEqual(-32003, result["error"]["code"])
        self.assertFalse(interceptor._audit("ALLOW", "qa_engineer", "file", "read", "x", request))

    def test_audit_log_symlink_is_refused(self) -> None:
        outside_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside_dir, True)
        outside_log = os.path.join(outside_dir, "outside.log")
        with open(outside_log, "w", encoding="utf-8") as handle:
            handle.write("untouched\n")
        os.makedirs(os.path.dirname(self.audit_path), exist_ok=True)
        os.symlink(outside_log, self.audit_path)

        request = self.make_request("files.read", action="read", target="project/file.txt")
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "audit logging failed")
        with open(outside_log, "r", encoding="utf-8") as handle:
            self.assertEqual("untouched\n", handle.read())

    def test_secrets_are_redacted(self) -> None:
        secret_target = (
            "https://example.invalid/api?api_key=sk-supersecret123456"
            "&password=hunter2&token=abc123&authorization=Bearer%20topsecret"
        )
        self.assertTrue(
            interceptor._audit(
                "DENY",
                "qa_engineer",
                "network",
                "access",
                secret_target,
                {"id": "secret-req"},
                reason="test",
            )
        )
        records = self.records()
        raw = json.dumps(records)
        self.assertNotIn("sk-supersecret123456", raw)
        self.assertNotIn("hunter2", raw)
        self.assertNotIn("topsecret", raw)
        self.assertIn("[REDACTED]", raw)

    def test_secret_in_request_id_is_redacted(self) -> None:
        request = self.make_request(
            "files.read",
            action="read",
            target="project/file.txt",
            request_id="sk-requestidsecret12345",
        )
        self.assertEqual(request, interceptor._intercept(request, "qa_engineer", self.root, self.manifest))
        with open(self.audit_path, "r", encoding="utf-8") as handle:
            raw = handle.read()
        self.assertNotIn("sk-requestidsecret12345", raw)
        self.assertIn("[REDACTED]", raw)

    def test_request_params_are_not_logged(self) -> None:
        request = self.make_request(
            "files.read",
            action="read",
            target="project/file.txt",
            password="hunter2",
            api_key="sk-shouldneverbelogged",
        )
        self.assertEqual(request, interceptor._intercept(request, "qa_engineer", self.root, self.manifest))
        with open(self.audit_path, "r", encoding="utf-8") as handle:
            raw = handle.read()
        self.assertNotIn("hunter2", raw)
        self.assertNotIn("sk-shouldneverbelogged", raw)

    def test_audit_log_rotation_is_bounded(self) -> None:
        interceptor._MAX_AUDIT_LINES = 5
        os.makedirs(os.path.dirname(self.audit_path), exist_ok=True)
        with open(self.audit_path, "w", encoding="utf-8") as handle:
            for index in range(10):
                handle.write(json.dumps({"n": index}) + "\n")
        self.assertTrue(
            interceptor._audit("ALLOW", "qa_engineer", "file", "read", "x", {"id": "rotate"})
        )
        with open(self.audit_path, "r", encoding="utf-8") as handle:
            lines = [line for line in handle if line.strip()]
        self.assertLessEqual(len(lines), 5)
        self.assertIn('"decision":"ALLOW"', lines[-1])


class ApprovalWorkflowTests(InterceptorTestBase):
    def delete_request(self, request_id: str = "req-1", target: str = "project/delete-me.txt") -> dict:
        return self.make_request("files.delete", action="delete", target=target, request_id=request_id)

    def test_approval_required_is_fail_closed(self) -> None:
        result = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "approval required")
        self.assertEqual("APPROVAL_REQUIRED", result["error"]["data"]["decision"])
        self.assertIn("approval_id", result["error"]["data"])
        self.assertEqual(1800, result["error"]["data"]["expires_in_seconds"])
        self.assertEqual("APPROVAL_REQUIRED", self.last_record()["decision"])
        self.assertEqual("deleting_files", self.last_record()["reason"])

    def test_approval_granted_via_store_is_single_use(self) -> None:
        approval_id = interceptor._grant_approval(
            "qa_engineer", "file", "delete", "project/delete-me.txt", request_id="req-1"
        )
        self.assertIsNotNone(approval_id)

        result = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", result)
        allowed = [record for record in self.records() if record["decision"] == "ALLOW"]
        self.assertTrue(any(record["reason"] == "allowed_with_human_approval" for record in allowed))
        self.assertTrue(any(record["event"] == "approval_consumed" for record in self.records()))

        reused = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assert_error(reused, "approval required")

    def test_approval_granted_using_method_name_binding(self) -> None:
        approval_id = interceptor._grant_approval(
            "qa_engineer", "files.delete", "", "project/delete-me.txt", request_id="req-1"
        )
        self.assertIsNotNone(approval_id)
        result = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", result)

    def test_approval_denied_by_explicit_environment_value(self) -> None:
        os.environ["MCP_APPROVE_QA_ENGINEER_FILE_DELETE"] = "false"
        result = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "approval required")
        self.assertTrue(any(record["reason"] == "approval_denied_by_env" for record in self.records()))

    def test_approval_granted_via_environment(self) -> None:
        os.environ["MCP_APPROVE_QA_ENGINEER_FILE_DELETE"] = "1"
        result = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", result)
        self.assertTrue(
            any(record["event"] == "approval_granted" and "env" in record["reason"] for record in self.records())
        )

        reused = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assert_error(reused, "approval required")

    def test_approval_token_via_environment(self) -> None:
        approval_id = interceptor._grant_approval(
            "qa_engineer", "file", "delete", "project/delete-me.txt", request_id="req-1"
        )
        os.environ["MCP_APPROVAL_ID"] = approval_id
        result = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", result)

        reused = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assert_error(reused, "approval required")

    def test_approval_expiration_rejected(self) -> None:
        approval_id = interceptor._grant_approval(
            "qa_engineer",
            "file",
            "delete",
            "project/delete-me.txt",
            request_id="req-1",
            ttl=-1,
        )
        self.assertIsNotNone(approval_id)
        allowed, reason = interceptor._consume_approval_reason(
            approval_id, "qa_engineer", "file", "delete", "project/delete-me.txt", "req-1"
        )
        self.assertFalse(allowed)
        self.assertEqual("approval_expired", reason)

        result = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "approval required")

    def test_approval_reuse_rejected(self) -> None:
        approval_id = interceptor._grant_approval(
            "qa_engineer", "file", "delete", "project/delete-me.txt", request_id="req-1"
        )
        self.assertTrue(
            interceptor._consume_approval(
                approval_id, "qa_engineer", "file", "delete", "project/delete-me.txt", "req-1"
            )
        )
        allowed, reason = interceptor._consume_approval_reason(
            approval_id, "qa_engineer", "file", "delete", "project/delete-me.txt", "req-1"
        )
        self.assertFalse(allowed)
        self.assertEqual("approval_reused", reason)

    def test_approval_mismatches_rejected_without_consuming(self) -> None:
        approval_id = interceptor._grant_approval(
            "qa_engineer", "file", "delete", "project/delete-me.txt", request_id="req-1"
        )
        cases = [
            (("frontend_engineer", "file", "delete", "project/delete-me.txt", "req-1"), "approval_agent_mismatch"),
            (("qa_engineer", "directory", "delete", "project/delete-me.txt", "req-1"), "approval_tool_mismatch"),
            (("qa_engineer", "file", "modify", "project/delete-me.txt", "req-1"), "approval_action_mismatch"),
            (("qa_engineer", "file", "delete", "project/other.txt", "req-1"), "approval_target_mismatch"),
            (("qa_engineer", "file", "delete", "project/delete-me.txt", "req-2"), "approval_request_mismatch"),
        ]
        for arguments, expected_reason in cases:
            allowed, reason = interceptor._consume_approval_reason(approval_id, *arguments)
            self.assertFalse(allowed)
            self.assertEqual(expected_reason, reason)

        allowed, reason = interceptor._consume_approval_reason(
            approval_id, "qa_engineer", "file", "delete", "project/delete-me.txt", "req-1"
        )
        self.assertTrue(allowed)
        self.assertEqual("approval_consumed", reason)

    def test_agent_self_approval_rejected(self) -> None:
        self.assertIsNone(
            interceptor._grant_approval(
                "qa_engineer",
                "file",
                "delete",
                "project/delete-me.txt",
                request_id="req-1",
                approver="qa_engineer",
            )
        )

        approval_id = interceptor._request_approval(
            "qa_engineer", "file", "delete", "project/delete-me.txt", "req-1"
        )
        self.assertFalse(interceptor._approve_request(approval_id, "qa_engineer"))
        self.assertTrue(any(record["reason"] == "agent_self_approval_forbidden" for record in self.records()))

    def test_forged_approval_in_tool_parameters_is_ignored(self) -> None:
        request = self.delete_request()
        request["params"].update(
            {
                "approval_id": str(uuid.uuid4()),
                "human_approved": True,
                "approved": True,
                "approval": "granted",
                "approver": "qa_engineer",
                "is_human": True,
            }
        )
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "approval required")
        self.assertEqual("APPROVAL_REQUIRED", result["error"]["data"]["decision"])

    def test_pending_approval_can_be_approved_and_is_request_bound(self) -> None:
        first = interceptor._intercept(self.delete_request("bound-req"), "qa_engineer", self.root, self.manifest)
        self.assert_error(first, "approval required")
        approval_id = first["error"]["data"]["approval_id"]

        self.assertTrue(interceptor._approve_request(approval_id, "supervisor"))
        retried = interceptor._intercept(self.delete_request("bound-req"), "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", retried)

        different_request = interceptor._intercept(
            self.delete_request("different-req"), "qa_engineer", self.root, self.manifest
        )
        self.assert_error(different_request, "approval required")

        reused = interceptor._intercept(self.delete_request("bound-req"), "qa_engineer", self.root, self.manifest)
        self.assert_error(reused, "approval required")

    def test_expired_pending_approval_cannot_be_approved(self) -> None:
        approval_id = interceptor._request_approval(
            "qa_engineer", "file", "delete", "project/delete-me.txt", "req-1"
        )
        with interceptor._approval_lock:
            interceptor._approval_store[approval_id]["expires_at"] = 0
        self.assertFalse(interceptor._approve_request(approval_id, "supervisor"))

    def test_approval_audit_failure_prevents_grant_and_consumption(self) -> None:
        original_path = self.audit_path
        os.makedirs(original_path, exist_ok=True)
        self.assertIsNone(
            interceptor._grant_approval(
                "qa_engineer", "file", "delete", "project/delete-me.txt", request_id="req-1"
            )
        )
        result = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "approval required")
        shutil.rmtree(original_path)

    def test_consumption_audit_failure_is_fail_closed_and_recoverable(self) -> None:
        approval_id = interceptor._grant_approval(
            "qa_engineer", "file", "delete", "project/delete-me.txt", request_id="req-1"
        )
        self.assertIsNotNone(approval_id)

        broken_path = self.audit_path
        os.remove(broken_path)
        os.makedirs(broken_path, exist_ok=True)
        result = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "approval required")

        # The approval was not consumed by the failed audit, so restoring the
        # audit channel makes it usable exactly once.
        shutil.rmtree(broken_path)
        os.environ["MCP_AUDIT_LOG"] = broken_path + ".restored"
        recovered = interceptor._intercept(self.delete_request(), "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", recovered)


class FilesystemSecurityTests(InterceptorTestBase):
    def read(self, target: str, request_id: str = "fs-req") -> dict:
        return self.make_request("files.read", action="read", target=target, request_id=request_id)

    def test_relative_inside_workspace_allowed(self) -> None:
        result = interceptor._intercept(self.read("project/file.txt"), "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", result)

    def test_absolute_inside_workspace_allowed(self) -> None:
        target = os.path.join(self.root, "project", "file.txt")
        result = interceptor._intercept(self.read(target), "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", result)

    def test_nonexistent_target_inside_workspace_allowed(self) -> None:
        result = interceptor._intercept(
            self.read("project/does/not/exist.txt"), "qa_engineer", self.root, self.manifest
        )
        self.assertNotIn("error", result)

    def test_parent_directory_traversal_denied(self) -> None:
        result = interceptor._intercept(self.read("../../etc/passwd"), "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "path traversal attempted")
        self.assertEqual("DENY", self.last_record()["decision"])

    def test_nested_parent_traversal_denied(self) -> None:
        result = interceptor._intercept(
            self.read("project/../../outside.txt"), "qa_engineer", self.root, self.manifest
        )
        self.assert_error(result, "path traversal attempted")

    def test_absolute_path_outside_workspace_denied(self) -> None:
        result = interceptor._intercept(self.read("/etc/passwd"), "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "path traversal attempted")

    def test_symlink_to_outside_workspace_denied(self) -> None:
        outside_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside_dir, True)
        outside_file = os.path.join(outside_dir, "secret.txt")
        with open(outside_file, "w", encoding="utf-8") as handle:
            handle.write("secret")
        os.symlink(outside_file, os.path.join(self.root, "outside-link.txt"))

        result = interceptor._intercept(self.read("outside-link.txt"), "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "path traversal attempted")

        absolute = os.path.join(self.root, "outside-link.txt")
        result = interceptor._intercept(self.read(absolute), "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "path traversal attempted")

    def test_nested_symlink_to_outside_workspace_denied(self) -> None:
        outside_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside_dir, True)
        with open(os.path.join(outside_dir, "secret.txt"), "w", encoding="utf-8") as handle:
            handle.write("secret")
        os.symlink(outside_dir, os.path.join(self.root, "outside-dir"))

        result = interceptor._intercept(
            self.read("outside-dir/secret.txt"), "qa_engineer", self.root, self.manifest
        )
        self.assert_error(result, "path traversal attempted")

    def test_symlink_inside_workspace_is_still_denied(self) -> None:
        os.makedirs(os.path.join(self.root, "project", "real"), exist_ok=True)
        with open(os.path.join(self.root, "project", "real", "file.txt"), "w", encoding="utf-8") as handle:
            handle.write("content")
        os.symlink(os.path.join(self.root, "project", "real"), os.path.join(self.root, "inside-link"))

        result = interceptor._intercept(
            self.read("inside-link/file.txt"), "qa_engineer", self.root, self.manifest
        )
        self.assert_error(result, "path traversal attempted")
        self.assertIn("symlink", result["error"]["message"])

    def test_governance_manifest_modification_requires_approval(self) -> None:
        request = self.make_request(
            "files.write",
            action="modify",
            target="mcp_governance/manifest.json",
            request_id="gov-req",
        )
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "governance modification requires approval")
        self.assertEqual("APPROVAL_REQUIRED", result["error"]["data"]["decision"])
        self.assertEqual("modifying_governance_rules", result["error"]["data"]["approval_required_for"])

        approval_id = interceptor._grant_approval(
            "qa_engineer",
            "file",
            "modify",
            "mcp_governance/manifest.json",
            request_id="gov-req",
        )
        self.assertIsNotNone(approval_id)
        retried = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", retried)
        self.assertTrue(
            any(record["reason"] == "allowed_with_human_approval" for record in self.records())
        )

    def test_governance_interceptor_modification_requires_approval(self) -> None:
        request = self.make_request(
            "files.write",
            action="modify",
            target="mcp_governance/interceptor.py",
        )
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "governance modification requires approval")

    def test_clinerules_modification_requires_approval(self) -> None:
        request = self.make_request(
            "files.write",
            action="modify",
            target=".clinerules/01-hard-constraints.md",
        )
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "governance modification requires approval")

    def test_absolute_governance_path_requires_approval(self) -> None:
        target = os.path.join(self.root, "mcp_governance", "manifest.json")
        request = self.make_request("files.write", action="modify", target=target)
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "governance modification requires approval")

    def test_hard_link_alias_to_governance_file_requires_approval(self) -> None:
        os.link(
            os.path.join(self.root, "mcp_governance", "manifest.json"),
            os.path.join(self.root, "manifest-alias.json"),
        )
        request = self.make_request("files.write", action="modify", target="manifest-alias.json")
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "governance modification requires approval")

    def test_governance_read_does_not_require_approval(self) -> None:
        result = interceptor._intercept(
            self.read("mcp_governance/manifest.json"), "qa_engineer", self.root, self.manifest
        )
        self.assertNotIn("error", result)

    def test_governance_denied_by_policy_reports_both_reasons(self) -> None:
        real_manifest = interceptor._load_manifest(REAL_MANIFEST)
        request = self.make_request(
            "files.write", action="modify", target="mcp_governance/manifest.json"
        )
        result = interceptor._intercept(request, "qa_engineer", self.root, real_manifest)
        self.assert_error(result, "governance modification requires approval")
        self.assertIn("governance", result["error"]["message"])

    def test_shell_working_directory_outside_workspace_denied(self) -> None:
        request = self.make_request(
            "shell.execute",
            action="execute",
            target="echo hello",
            target_key="command",
            cwd="/etc",
        )
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assert_error(result, "path traversal attempted")

    def test_shell_working_directory_inside_workspace_allowed(self) -> None:
        request = self.make_request(
            "shell.execute",
            action="execute",
            target="echo hello",
            target_key="command",
            cwd=os.path.join(self.root, "project"),
        )
        result = interceptor._intercept(request, "qa_engineer", self.root, self.manifest)
        self.assertNotIn("error", result)


class PopulatedManifestTests(InterceptorTestBase):
    """Tests verifying the populated real manifest enforces least-privilege permissions."""

    def setUp(self) -> None:
        super().setUp()
        self.real_manifest = interceptor._load_manifest(REAL_MANIFEST)

    def make_request(self, method, action="", target="", target_key=None, cwd=None, request_id=None, **params):
        request = {
            "jsonrpc": "2.0",
            "id": request_id or "req-1",
            "method": method,
            "params": dict(params),
        }
        if action:
            request["params"]["action"] = action
        if target:
            request["params"]["target"] = target
        if target_key:
            request["params"][target_key] = target
        if cwd:
            request["params"]["cwd"] = cwd
        return request

    def assert_allowed(self, result, msg=""):
        self.assertNotIn("error", result, msg)

    def assert_denied(self, result, msg=""):
        self.assertIn("error", result, msg)
        self.assertIn("DENY", result.get("error", {}).get("data", {}).get("decision", ""), msg)

    def test_all_eight_agents_resolve(self) -> None:
        for role in [
            "orchestrator", "product_manager", "system_architect", "task_planner",
            "frontend_engineer", "backend_engineer", "qa_engineer", "code_auditor",
        ]:
            policy = interceptor._resolve_agent(self.real_manifest, role)
            self.assertIsInstance(policy, dict, f"{role} should resolve to a policy")

    def test_unknown_agent_is_denied(self) -> None:
        request = self.make_request("files.read", target="project/file.txt")
        result = interceptor._intercept(request, "unknown_agent", self.root, self.real_manifest)
        self.assert_denied(result)

    def test_product_manager_can_read_and_create_documentation(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.read", target="README.md"), "product_manager", self.root, self.real_manifest
        )
        self.assert_allowed(result)
        result = interceptor._intercept(
            self.make_request("files.create", target="docs/PRD.md"), "product_manager", self.root, self.real_manifest
        )
        self.assert_allowed(result)

    def test_product_manager_cannot_create_outside_its_scope(self) -> None:
        """The product manager may only create documentation and task specs."""
        result = interceptor._intercept(
            self.make_request("files.create", target="PRD.md"), "product_manager", self.root, self.real_manifest
        )
        self.assert_denied(result)
        result = interceptor._intercept(
            self.make_request("files.create", target="src/components/Button.tsx"),
            "product_manager", self.root, self.real_manifest,
        )
        self.assert_denied(result)

    def test_system_architect_can_read_architecture_files(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.read", target="architecture.md"), "system_architect", self.root, self.real_manifest
        )
        self.assert_allowed(result)

    def test_system_architect_writing_the_shared_contract_requires_approval(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.create", target="src/types/contract.ts"), "system_architect", self.root, self.real_manifest
        )
        self.assertIn("error", result)
        self.assertIn("APPROVAL_REQUIRED", result["error"]["data"]["decision"])

    def test_task_planner_can_read_and_create_task_specs(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.read", target="requirements.md"), "task_planner", self.root, self.real_manifest
        )
        self.assert_allowed(result)
        result = interceptor._intercept(
            self.make_request("files.create", target=".agent_tasks/task-001.json"), "task_planner", self.root, self.real_manifest
        )
        self.assert_allowed(result)

    def test_frontend_engineer_can_create_in_scope(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.create", target="src/components/Button.tsx"),
            "frontend_engineer", self.root, self.real_manifest,
        )
        self.assert_allowed(result)

    def test_frontend_engineer_can_write_in_scope(self) -> None:
        """files.write maps to action 'modify', which is allowed for frontend_engineer in scope."""
        result = interceptor._intercept(
            self.make_request("files.write", target="src/components/Button.tsx"),
            "frontend_engineer", self.root, self.real_manifest,
        )
        self.assert_allowed(result)

    def test_backend_engineer_can_create_in_scope(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.create", target="src/api/api.ts"),
            "backend_engineer", self.root, self.real_manifest,
        )
        self.assert_allowed(result)

    def test_backend_engineer_can_write_in_scope(self) -> None:
        """files.write maps to action 'modify', which is allowed for backend_engineer in scope."""
        result = interceptor._intercept(
            self.make_request("files.write", target="src/api/api.ts"),
            "backend_engineer", self.root, self.real_manifest,
        )
        self.assert_allowed(result)

    def test_backend_engineer_cannot_write_shared_contract(self) -> None:
        """The shared contract is owned by the system architect."""
        result = interceptor._intercept(
            self.make_request("files.write", target="src/types/api.ts"),
            "backend_engineer", self.root, self.real_manifest,
        )
        self.assert_denied(result)

    def test_qa_engineer_can_read_create_and_modify(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.read", target="test_interceptor.py"), "qa_engineer", self.root, self.real_manifest
        )
        self.assert_allowed(result)
        result = interceptor._intercept(
            self.make_request("files.create", target="tests/test_new.py"), "qa_engineer", self.root, self.real_manifest
        )
        self.assert_allowed(result)
        result = interceptor._intercept(
            self.make_request("files.write", target="tests/test_existing.py"), "qa_engineer", self.root, self.real_manifest
        )
        self.assert_allowed(result)

    def test_qa_engineer_cannot_modify_implementation_files(self) -> None:
        """QA may write tests only, never implementation or contract files."""
        for target in ("src/components/Button.tsx", "src/types/index.ts", "test_new.py"):
            with self.subTest(target=target):
                result = interceptor._intercept(
                    self.make_request("files.write", target=target),
                    "qa_engineer", self.root, self.real_manifest,
                )
                self.assert_denied(result)

    def test_code_auditor_can_read_files(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.read", target="src/types/index.ts"), "code_auditor", self.root, self.real_manifest
        )
        self.assert_allowed(result)

    def test_missing_agent_identity_is_denied(self) -> None:
        request = self.make_request("files.read", target="project/file.txt")
        result = interceptor._intercept(request, "", self.root, self.real_manifest)
        self.assert_denied(result)

    def test_code_auditor_cannot_modify_implementation_files(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.write", target="src/components/Button.tsx"),
            "code_auditor", self.root, self.real_manifest,
        )
        self.assert_denied(result)

    def test_frontend_engineer_cannot_modify_backend_files(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.write", target="src/api/users.py"),
            "frontend_engineer", self.root, self.real_manifest,
        )
        self.assert_denied(result)

    def test_backend_engineer_cannot_modify_frontend_files(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.write", target="src/components/Button.tsx"),
            "backend_engineer", self.root, self.real_manifest,
        )
        self.assert_denied(result)

    def test_qa_engineer_cannot_delete_without_approval(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.delete", target="test_temp.py"), "qa_engineer", self.root, self.real_manifest
        )
        self.assert_denied(result)

    def test_orchestrator_cannot_execute_shell(self) -> None:
        result = interceptor._intercept(
            self.make_request("shell.execute", action="execute", target="rm -rf /"),
            "orchestrator", self.root, self.real_manifest,
        )
        self.assert_denied(result)

    def test_unknown_tool_is_denied(self) -> None:
        request = self.make_request("unknown.tool", target="something")
        result = interceptor._intercept(request, "frontend_engineer", self.root, self.real_manifest)
        self.assert_denied(result)

    def test_parent_directory_traversal_denied(self) -> None:
        request = self.make_request(
            "files.read", target="../../../etc/passwd"
        )
        result = interceptor._intercept(request, "frontend_engineer", self.root, self.real_manifest)
        self.assert_denied(result)

    def test_access_outside_assigned_scope_denied(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.write", target="src/api/outside.py"),
            "frontend_engineer", self.root, self.real_manifest,
        )
        self.assert_denied(result)

    def test_governance_file_modification_requires_approval(self) -> None:
        result = interceptor._intercept(
            self.make_request("files.write", action="modify", target="mcp_governance/manifest.json"),
            "code_auditor", self.root, self.real_manifest,
        )
        self.assert_denied(result)

    def test_delete_requires_approval_for_all_agents(self) -> None:
        for role in ["qa_engineer", "frontend_engineer", "backend_engineer", "product_manager"]:
            result = interceptor._intercept(
                self.make_request("files.delete", target="some_file.txt"),
                role, self.root, self.real_manifest,
            )
            self.assert_denied(result)

    def test_self_approval_is_rejected(self) -> None:
        approval_id = interceptor._grant_approval(
            "qa_engineer", "file", "delete", "some_file.txt", request_id="self-approve"
        )
        result = interceptor._approve_request(approval_id, approver="qa_engineer")
        self.assertFalse(result)


if __name__ == "__main__":
    unittest.main()
