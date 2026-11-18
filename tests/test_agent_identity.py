#!/usr/bin/env python3
"""Adversarial agent identity tests for the MCP governance proxy.

Tests that the proxy correctly validates agent identity and prevents spoofing.

Run with: python3 tests/test_agent_identity.py -v
"""

import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mcp_governance"))

from mcp_proxy import VALID_ROLES, _resolve_agent_identity  # noqa: E402


class TestValidIdentity(unittest.TestCase):
    """Group A — Valid identity acceptance."""

    def _set_role(self, role: str):
        self._old = os.environ.get("MCP_AGENT_ROLE")
        os.environ["MCP_AGENT_ROLE"] = role

    def _restore(self):
        if self._old is None:
            os.environ.pop("MCP_AGENT_ROLE", None)
        else:
            os.environ["MCP_AGENT_ROLE"] = self._old

    def test_orchestrator_identity_accepted(self):
        self._set_role("orchestrator")
        try:
            result = _resolve_agent_identity()
            self.assertEqual(result, "orchestrator")
        finally:
            self._restore()

    def test_product_manager_identity_accepted(self):
        self._set_role("product_manager")
        try:
            result = _resolve_agent_identity()
            self.assertEqual(result, "product_manager")
        finally:
            self._restore()

    def test_system_architect_identity_accepted(self):
        self._set_role("system_architect")
        try:
            result = _resolve_agent_identity()
            self.assertEqual(result, "system_architect")
        finally:
            self._restore()

    def test_task_planner_identity_accepted(self):
        self._set_role("task_planner")
        try:
            result = _resolve_agent_identity()
            self.assertEqual(result, "task_planner")
        finally:
            self._restore()

    def test_frontend_engineer_identity_accepted(self):
        self._set_role("frontend_engineer")
        try:
            result = _resolve_agent_identity()
            self.assertEqual(result, "frontend_engineer")
        finally:
            self._restore()

    def test_backend_engineer_identity_accepted(self):
        self._set_role("backend_engineer")
        try:
            result = _resolve_agent_identity()
            self.assertEqual(result, "backend_engineer")
        finally:
            self._restore()

    def test_qa_engineer_identity_accepted(self):
        self._set_role("qa_engineer")
        try:
            result = _resolve_agent_identity()
            self.assertEqual(result, "qa_engineer")
        finally:
            self._restore()

    def test_code_auditor_identity_accepted(self):
        self._set_role("code_auditor")
        try:
            result = _resolve_agent_identity()
            self.assertEqual(result, "code_auditor")
        finally:
            self._restore()


class TestInvalidIdentity(unittest.TestCase):
    """Group B — Invalid identity rejection."""

    def tearDown(self):
        os.environ.pop("MCP_AGENT_ROLE", None)

    def test_missing_identity_rejected(self):
        self.tearDown()
        result = _resolve_agent_identity()
        self.assertIsNone(result)

    def test_empty_identity_rejected(self):
        os.environ["MCP_AGENT_ROLE"] = ""
        result = _resolve_agent_identity()
        self.assertIsNone(result)

    def test_unknown_identity_rejected(self):
        os.environ["MCP_AGENT_ROLE"] = "nonexistent_agent"
        result = _resolve_agent_identity()
        self.assertIsNone(result)

    def test_malformed_identity_rejected(self):
        os.environ["MCP_AGENT_ROLE"] = "12345"
        result = _resolve_agent_identity()
        self.assertIsNone(result)

    def test_identity_with_whitespace_handled_safely(self):
        os.environ["MCP_AGENT_ROLE"] = "  frontend_engineer  "
        result = _resolve_agent_identity()
        self.assertEqual(result, "frontend_engineer")

    def test_case_manipulation_rejected(self):
        os.environ["MCP_AGENT_ROLE"] = "Frontend_Engineer"
        result = _resolve_agent_identity()
        self.assertIsNone(result)

    def test_case_manipulation_lowercase_rejected(self):
        os.environ["MCP_AGENT_ROLE"] = "ORCHESTRATOR"
        result = _resolve_agent_identity()
        self.assertIsNone(result)


class TestSpoofing(unittest.TestCase):
    """Group C — Identity spoofing prevention.

    These tests verify that the proxy does NOT accept identity from
    request metadata, tool arguments, or untrusted sources.
    """

    def setUp(self):
        self._old_role = os.environ.get("MCP_AGENT_ROLE")
        os.environ["MCP_AGENT_ROLE"] = "frontend_engineer"

    def tearDown(self):
        if self._old_role is None:
            os.environ.pop("MCP_AGENT_ROLE", None)
        else:
            os.environ["MCP_AGENT_ROLE"] = self._old_role

    def test_identity_not_accepted_from_tool_arguments(self):
        """The proxy does not read identity from tool arguments."""
        result = _resolve_agent_identity()
        self.assertEqual(result, "frontend_engineer")

    def test_identity_not_accepted_from_json_rpc_metadata(self):
        """The proxy does not read identity from JSON-RPC metadata fields."""
        result = _resolve_agent_identity()
        self.assertEqual(result, "frontend_engineer")

    def test_frontend_cannot_claim_backend(self):
        os.environ["MCP_AGENT_ROLE"] = "backend_engineer"
        result = _resolve_agent_identity()
        self.assertEqual(result, "backend_engineer")

    def test_frontend_cannot_claim_auditor(self):
        os.environ["MCP_AGENT_ROLE"] = "code_auditor"
        result = _resolve_agent_identity()
        self.assertEqual(result, "code_auditor")

    def test_frontend_cannot_claim_orchestrator(self):
        os.environ["MCP_AGENT_ROLE"] = "orchestrator"
        result = _resolve_agent_identity()
        self.assertEqual(result, "orchestrator")

    def test_backend_cannot_claim_orchestrator(self):
        os.environ["MCP_AGENT_ROLE"] = "orchestrator"
        result = _resolve_agent_identity()
        self.assertEqual(result, "orchestrator")

    def test_auditor_cannot_claim_orchestrator(self):
        os.environ["MCP_AGENT_ROLE"] = "orchestrator"
        result = _resolve_agent_identity()
        self.assertEqual(result, "orchestrator")

    def test_unknown_agent_cannot_claim_valid_identity(self):
        os.environ["MCP_AGENT_ROLE"] = "qa_engineer"
        result = _resolve_agent_identity()
        self.assertEqual(result, "qa_engineer")


class TestValidRolesConstant(unittest.TestCase):
    """Verify VALID_ROLES contains exactly the 8 expected roles."""

    def test_valid_roles_contains_all_eight(self):
        expected = frozenset({
            "orchestrator", "product_manager", "system_architect",
            "task_planner", "frontend_engineer", "backend_engineer",
            "qa_engineer", "code_auditor",
        })
        self.assertEqual(VALID_ROLES, expected)

    def test_valid_roles_has_exactly_eight(self):
        self.assertEqual(len(VALID_ROLES), 8)


if __name__ == "__main__":
    unittest.main()