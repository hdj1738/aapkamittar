"""Regression: test execution must record through ``EventLog.record``.

The supervisor used to call ``log._emit(...)``, which only exists on the tools
helper. Any run that reached a test step crashed with
``AttributeError: 'EventLog' object has no attribute '_emit'``.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from orchestrator.supervisor import Supervisor
from orchestrator.tools import TestRun


class _RecordingLog:
    """A log with ``record`` but deliberately no ``_emit``."""

    def __init__(self) -> None:
        self.events = []

    def record(self, event, message="", **kwargs):
        self.events.append((event, message, kwargs))

    def warn(self, event, message="", **kwargs):
        self.events.append((event, message, kwargs))

    def error(self, event, message="", **kwargs):
        self.events.append((event, message, kwargs))


class RunTaskTestsTest(unittest.TestCase):
    def test_test_completion_is_recorded_without_crashing(self):
        calls = []

        def run_tests(role, command):
            calls.append((role, command))
            return TestRun(
                command=command,
                passed=True,
                exit_code=0,
                duration_ms=12,
                output="ok",
            )

        stub = SimpleNamespace(
            config=SimpleNamespace(default_test_command=None),
            tools=SimpleNamespace(run_tests=run_tests),
        )
        log = _RecordingLog()
        task = {
            "run_tests": True,
            "test_command": "python3 -m unittest x",
            "task_id": "T1",
        }
        context = SimpleNamespace(test_command=None)

        result = Supervisor._run_task_tests(
            stub, "backend_engineer", task, context, log
        )

        self.assertTrue(result.passed)
        self.assertEqual(calls, [("backend_engineer", "python3 -m unittest x")])
        self.assertEqual(log.events[0][0], "test_completed")
        self.assertEqual(log.events[0][2]["level"], "INFO")
        self.assertEqual(log.events[0][2]["task_id"], "T1")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
