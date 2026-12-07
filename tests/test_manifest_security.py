"""Regression tests for least-privilege file scopes in the real manifest."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from mcp_governance import interceptor

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST_PATH = os.path.join(PROJECT_ROOT, "mcp_governance", "manifest.json")


class ManifestScopeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(MANIFEST_PATH, encoding="utf-8") as handle:
            cls.manifest = json.load(handle)

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = self.tmpdir.name
        for relative in (
            "src/components",
            "src/api",
            "src/types",
            "tests",
            "docs",
            ".agent_tasks",
        ):
            os.makedirs(os.path.join(self.workspace, relative), exist_ok=True)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _allowed(self, role: str, method: str, path: str) -> bool:
        request = {
            "jsonrpc": "2.0",
            "id": "test",
            "method": method,
            "params": {"path": path},
        }
        result = interceptor._intercept(
            request, role, self.workspace, self.manifest
        )
        return result is request

    def test_non_implementation_roles_cannot_create_arbitrary_files(self):
        cases = [
            ("product_manager", "src/components/evil.tsx"),
            ("system_architect", "src/components/evil.tsx"),
            ("task_planner", "src/components/evil.tsx"),
            ("qa_engineer", "src/components/evil.tsx"),
        ]
        for role, path in cases:
            with self.subTest(role=role):
                self.assertFalse(self._allowed(role, "files.create", path))

    def test_scoped_creates_are_allowed(self):
        cases = [
            ("product_manager", "docs/prd.md"),
            ("task_planner", ".agent_tasks/task_spec.json"),
            ("qa_engineer", "tests/test_feature.py"),
        ]
        for role, path in cases:
            with self.subTest(role=role):
                self.assertTrue(self._allowed(role, "files.create", path))

    def test_system_architect_shared_contract_requires_approval(self):
        # Writing the shared contract is a governance modification and requires
        # human approval; it is not a plain allow.
        self.assertFalse(self._allowed("system_architect", "files.create", "src/types/index.ts"))

    def test_frontend_and_backend_are_directory_isolated(self):
        self.assertTrue(
            self._allowed(
                "frontend_engineer", "files.write", "src/components/Counter.tsx"
            )
        )
        self.assertFalse(
            self._allowed(
                "frontend_engineer", "files.write", "src/types/index.ts"
            )
        )
        self.assertFalse(
            self._allowed(
                "frontend_engineer", "files.write", "src/api/counter.ts"
            )
        )

        self.assertTrue(
            self._allowed("backend_engineer", "files.write", "src/api/counter.ts")
        )
        self.assertFalse(
            self._allowed("backend_engineer", "files.write", "src/types/index.ts")
        )
        self.assertFalse(
            self._allowed(
                "backend_engineer", "files.write", "src/components/Counter.tsx"
            )
        )

    def test_qa_cannot_modify_implementation_files(self):
        self.assertTrue(
            self._allowed("qa_engineer", "files.write", "tests/test_feature.py")
        )
        self.assertFalse(
            self._allowed("qa_engineer", "files.write", "src/components/Counter.tsx")
        )


if __name__ == "__main__":
    unittest.main()
