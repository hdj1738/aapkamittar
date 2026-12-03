"""Regression: a task may repair a file owned by a completed dependency.

Without this, a consumer task judged on a dependency's file deadlocks the run:
it is reworked for a defect it cannot touch, and the scope block turns a fixable
problem into a permanent BLOCK.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from orchestrator.supervisor import Supervisor

SUBTASKS = {
    "T1": {"state": "COMPLETED", "scope": ["src/api/products.js"]},
    "T2": {"state": "RUNNING", "scope": ["src/api/products.js"]},
    "T3": {"state": "BLOCKED", "scope": ["src/api/products.js"]},
}


def _supervisor_stub():
    return SimpleNamespace(
        store=SimpleNamespace(get_subtask=lambda run_id, task_id: SUBTASKS.get(task_id))
    )


class DependencyScopeTest(unittest.TestCase):
    def test_own_scope_is_writable(self):
        stub = _supervisor_stub()
        task = {"scope": ["src/components/"], "dependencies": []}
        self.assertTrue(
            Supervisor._path_writable(stub, "src/components/app.js", task, "run")
        )

    def test_completed_dependency_scope_is_writable(self):
        stub = _supervisor_stub()
        task = {"scope": ["src/components/"], "dependencies": ["T1"]}
        self.assertTrue(
            Supervisor._path_writable(stub, "src/api/products.js", task, "run")
        )

    def test_unfinished_dependency_scope_is_not_writable(self):
        stub = _supervisor_stub()
        task = {"scope": ["src/components/"], "dependencies": ["T2"]}
        self.assertFalse(
            Supervisor._path_writable(stub, "src/api/products.js", task, "run")
        )

    def test_failed_dependency_scope_is_not_writable(self):
        stub = _supervisor_stub()
        task = {"scope": ["src/components/"], "dependencies": ["T3"]}
        self.assertFalse(
            Supervisor._path_writable(stub, "src/api/products.js", task, "run")
        )

    def test_unknown_dependency_does_not_grant_scope(self):
        stub = _supervisor_stub()
        task = {"scope": ["src/components/"], "dependencies": ["TYPO"]}
        self.assertFalse(
            Supervisor._path_writable(stub, "src/api/products.js", task, "run")
        )

    def test_no_dependency_key_is_safe(self):
        stub = _supervisor_stub()
        task = {"scope": ["src/components/"]}
        self.assertFalse(
            Supervisor._path_writable(stub, "src/api/products.js", task, "run")
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()