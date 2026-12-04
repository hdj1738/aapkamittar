"""An internal defect must say where it came from.

A wrong keyword argument once surfaced only as
"unexpected runtime error: TypeError: ..." with no file, line or traceback, so
every diagnosis started from zero. These tests force an internal error and
assert the recorded event carries the stage and the tail of the traceback.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402
from orchestrator.supervisor import Supervisor  # noqa: E402

PLAN = {
    "notes": "diagnostics",
    "tasks": [
        {
            "task_id": "T1",
            "description": "Create a module",
            "role": "backend_engineer",
            "dependencies": [],
            "scope": ["src/api"],
            "acceptance_criteria": ["greeting.py defines greet()"],
            "expected_output": ["src/api/greeting.py"],
            "run_tests": False,
            "verification": "read the file",
        }
    ],
}


class InternalErrorDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/api", ".orchestrator"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
        self.addCleanup(self.tmpdir.cleanup)

    def _run(self) -> Dict[str, Any]:
        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return PLAN
            if request.purpose == "worker":
                return {
                    "task_id": "T1",
                    "assigned_agent": "backend_engineer",
                    "objective": "Complete T1",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": ["src/api/greeting.py"],
                    "dependencies": [],
                    "acceptance_criteria": ["greeting.py defines greet()"],
                    "completion_status": "completed",
                    "files_modified": ["src/api/greeting.py"],
                    "test_results": [],
                    "file_changes": [
                        {"path": "src/api/greeting.py",
                         "content": "def greet(name):\n    return name\n"}
                    ],
                }
            raise AssertionError(f"unexpected purpose: {request.purpose}")

        orchestrator = build(
            str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_rework=2,
            max_parallel=1,
        )
        try:
            return orchestrator.run_task("Diagnostics task", quiet=True)
        finally:
            orchestrator.close()

    def _events(self) -> List[Dict[str, Any]]:
        db = sqlite3.connect(
            f"file:{self.workspace}/.orchestrator/state.db?mode=ro", uri=True
        )
        db.row_factory = sqlite3.Row
        rows = []
        for row in db.execute("SELECT event, message, data_json FROM events"):
            try:
                payload = json.loads(row["data_json"] or "{}")
            except ValueError:
                payload = {}
            rows.append(
                {"event": row["event"], "message": row["message"] or "", "data": payload}
            )
        db.close()
        return rows

    def test_an_internal_error_records_its_stage(self):
        with mock.patch.object(Supervisor, "_worker_round", side_effect=RuntimeError("boom")):
            self._run()
        internal = [e for e in self._events() if e["event"] == "internal_error"]
        self.assertTrue(internal, "no internal_error event was recorded")
        data = internal[0]["data"]
        self.assertIn("supervisor.py", data.get("stage", ""))
        self.assertIn(" in ", data.get("stage", ""))
        self.assertEqual(data.get("type"), "RuntimeError")

    def test_an_internal_error_records_its_traceback_tail(self):
        with mock.patch.object(Supervisor, "_worker_round", side_effect=RuntimeError("boom")):
            self._run()
        internal = [e for e in self._events() if e["event"] == "internal_error"]
        self.assertTrue(internal)
        tail = internal[0]["data"].get("traceback_tail", "")
        self.assertIn("RuntimeError", tail)
        self.assertIn("boom", tail)

    def test_the_wrapped_message_names_the_stage(self):
        with mock.patch.object(Supervisor, "_worker_round", side_effect=RuntimeError("boom")):
            self._run()
        failed = [e for e in self._events() if e["event"] == "run_failed"]
        self.assertTrue(failed)
        self.assertIn("supervisor.py", failed[0]["message"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()