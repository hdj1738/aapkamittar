"""The pre-review gate must stop a defect before a reviewer reads it.

A run once shipped a storefront whose JavaScript never executed, and the
reviewer said the files existed — because it only read them. These tests drive
the real orchestration loop with the mock backend and assert that a defect is
caught by a recorded check, with feedback specific enough to fix.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402

BROKEN_PYTHON = "def greet(name)\n    return f'Hello, {name}!'\n"
GOOD_PYTHON = "def greet(name):\n    return f'Hello, {name}!'\n"
GOOD_PYTHON_WITH_FAREWELL = (
    "def greet(name):\n    return f'Hello, {name}!'\n\n\n"
    "def farewell(name):\n    return f'Goodbye, {name}!'\n"
)
TARGET = "src/api/greeting.py"


class GateWiringTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/api", ".orchestrator"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
        self.addCleanup(self.tmpdir.cleanup)

    def _run(self, contents: List[str], plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Run the loop, delivering the Nth content on the Nth worker call."""

        if plan is None:
            plan = {
                "notes": "gate test",
                "tasks": [
                    {
                        "task_id": "T1",
                        "description": "Create the greeting module",
                        "role": "backend_engineer",
                        "dependencies": [],
                        "scope": ["src/api"],
                        "acceptance_criteria": ["greeting.py defines greet()"],
                        "expected_output": [TARGET],
                        "run_tests": False,
                        "verification": "read the file",
                    }
                ],
            }
        calls = {"worker": 0, "qa": 0}

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                index = min(calls["worker"], len(contents) - 1)
                calls["worker"] += 1
                return {
                    "task_id": "T1",
                    "assigned_agent": "backend_engineer",
                    "objective": "Complete T1",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": [TARGET],
                    "dependencies": [],
                    "acceptance_criteria": ["greeting.py defines greet()"],
                    "completion_status": "completed",
                    "files_modified": [TARGET],
                    "test_results": [],
                    "file_changes": [
                        {"path": TARGET, "content": contents[index]}
                    ],
                }
            if request.purpose == "qa":
                calls["qa"] += 1
                return {
                    "decision": "ACCEPT",
                    "summary": "accepted",
                    "acceptance_criteria": [
                        {"criterion": "greeting.py defines greet()", "met": True,
                         "evidence": "present"}
                    ],
                    "tests_run": [],
                    "findings": [],
                }
            if request.purpose == "audit":
                return {
                    "decision": "APPROVE",
                    "summary": "approved",
                    "findings": [],
                    "scope_violations": [],
                    "acceptance_blocked": False,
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
            result = orchestrator.run_task("Gate wiring task", quiet=True)
        finally:
            orchestrator.close()
        result["worker_calls"] = calls["worker"]
        result["qa_calls"] = calls["qa"]
        result["events"] = self._events()
        return result

    def _events(self) -> List[Dict[str, Any]]:
        db = sqlite3.connect(
            f"file:{self.workspace}/.orchestrator/state.db?mode=ro", uri=True
        )
        db.row_factory = sqlite3.Row
        rows = []
        for row in db.execute("SELECT event, level, message, data_json FROM events"):
            try:
                payload = json.loads(row["data_json"] or "{}")
            except ValueError:
                payload = {}
            rows.append(
                {
                    "event": row["event"],
                    "level": row["level"],
                    "message": row["message"] or "",
                    "data": payload,
                }
            )
        db.close()
        return rows

    def _task(self, result: Dict[str, Any]) -> Dict[str, Any]:
        return next(t for t in result["subtasks"] if t["task_id"] == "T1")

    def _gate_events(self, result: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [e for e in result["events"] if e["event"] == "verification_gate"]

    # ---------------------------------------------------------------- broken
    def test_a_broken_file_is_caught_by_a_recorded_check(self):
        result = self._run([BROKEN_PYTHON, GOOD_PYTHON])
        gates = self._gate_events(result)
        self.assertTrue(gates, "no verification_gate event was recorded")
        failing = [g for g in gates if not g["data"].get("ok")]
        self.assertTrue(failing, "the broken attempt was never marked as failing")
        checks = failing[0]["data"].get("checks") or []
        self.assertTrue(checks, "the gate recorded no checks")
        self.assertIn("py_compile", checks[0].get("command", ""))
        self.assertIsInstance(checks[0].get("exit_code"), int)

    def test_a_broken_file_is_reworked_and_then_completes(self):
        result = self._run([BROKEN_PYTHON, GOOD_PYTHON])
        task = self._task(result)
        self.assertEqual(task["state"], "COMPLETED")
        self.assertEqual(task["attempts"], 2)
        self.assertEqual(task["rework"], 1)

    def test_the_feedback_names_the_command_and_exit_code(self):
        result = self._run([BROKEN_PYTHON, GOOD_PYTHON])
        failed = [
            e for e in result["events"] if e["event"] == "verification_failed"
        ]
        self.assertTrue(failed, "no verification_failed event was recorded")
        message = failed[0]["message"]
        self.assertIn("syntax check", message)
        self.assertIn("exit", message)
        self.assertIn("greeting.py", message)

    def test_a_broken_attempt_never_reaches_qa(self):
        result = self._run([BROKEN_PYTHON, GOOD_PYTHON])
        # QA is asked once, for the repaired attempt, because the gate rejects
        # the broken one before the review stage runs.
        self.assertEqual(result["qa_calls"], 1)
        self.assertEqual(result["worker_calls"], 2)

    # ------------------------------------------------------------ persistent
    def test_a_persistently_broken_file_ends_the_run(self):
        result = self._run([BROKEN_PYTHON])
        task = self._task(result)
        self.assertNotEqual(task["state"], "COMPLETED")
        self.assertEqual(result["run"]["state"], "FAILED")

    def test_a_persistently_broken_file_is_reported_specifically(self):
        result = self._run([BROKEN_PYTHON])
        failed = [
            e for e in result["events"] if e["event"] == "verification_failed"
        ]
        self.assertTrue(failed)
        self.assertIn("greeting.py", failed[0]["message"])
        self.assertNotIn("criterion not met", failed[0]["message"])

    # ------------------------------------------------------------------ clean
    def test_a_clean_file_completes_without_rework(self):
        result = self._run([GOOD_PYTHON])
        task = self._task(result)
        self.assertEqual(task["state"], "COMPLETED")
        self.assertEqual(task["attempts"], 1)
        self.assertEqual(task["rework"], 0)

    def test_a_clean_file_records_a_passing_gate(self):
        result = self._run([GOOD_PYTHON])
        gates = self._gate_events(result)
        self.assertTrue(gates)
        self.assertTrue(gates[0]["data"].get("ok"))
        self.assertEqual(gates[0]["data"]["checks"][0]["kind"], "parsed")


# ------------------------------------------------------- criterion checks
    def test_a_mechanically_false_criterion_beats_an_accepting_reviewer(self):
        """QA says ACCEPT and the auditor says APPROVE; the check still wins."""

        plan = {
            "notes": "criterion gate",
            "tasks": [
                {
                    "task_id": "T1",
                    "description": "Create the greeting module",
                    "role": "backend_engineer",
                    "dependencies": [],
                    "scope": ["src/api"],
                    "acceptance_criteria": [
                        "greeting.py contains a farewell function"
                    ],
                    "expected_output": ["src/api/greeting.py"],
                    "run_tests": False,
                    "verification": "read the file",
                }
            ],
        }
        result = self._run([GOOD_PYTHON, GOOD_PYTHON_WITH_FAREWELL], plan=plan)
        task = self._task(result)

        self.assertEqual(task["attempts"], 2, "the criterion should force a rework")
        self.assertEqual(result["qa_calls"], 1, "QA is asked only for the repair")
        checks = [
            e for e in result["events"] if e["event"] == "criterion_check"
        ]
        self.assertTrue(checks, "no criterion_check event was recorded")
        payload = checks[0]["data"]
        self.assertFalse(any(c.get("ok") for c in payload["checks"]))
        self.assertIn("farewell", payload["checks"][0]["evidence"])

    def test_a_mechanically_true_criterion_lets_the_run_through(self):
        plan = {
            "notes": "criterion gate",
            "tasks": [
                {
                    "task_id": "T1",
                    "description": "Create the greeting module",
                    "role": "backend_engineer",
                    "dependencies": [],
                    "scope": ["src/api"],
                    "acceptance_criteria": ["greeting.py defines a greet function"],
                    "expected_output": ["src/api/greeting.py"],
                    "run_tests": False,
                    "verification": "read the file",
                }
            ],
        }
        result = self._run([GOOD_PYTHON], plan=plan)
        self.assertEqual(self._task(result)["attempts"], 1)
        checks = [
            e for e in result["events"] if e["event"] == "criterion_check"
        ]
        self.assertTrue(checks)
        self.assertTrue(checks[0]["data"]["checks"][0]["ok"])

    def test_an_undecidable_criterion_is_not_reported_as_met(self):
        plan = {
            "notes": "criterion gate",
            "tasks": [
                {
                    "task_id": "T1",
                    "description": "Create the greeting module",
                    "role": "backend_engineer",
                    "dependencies": [],
                    "scope": ["src/api"],
                    "acceptance_criteria": ["the tone feels friendly"],
                    "expected_output": ["src/api/greeting.py"],
                    "run_tests": False,
                    "verification": "read the file",
                }
            ],
        }
        result = self._run([GOOD_PYTHON], plan=plan)
        self.assertEqual(self._task(result)["state"], "COMPLETED")
        checks = [
            e for e in result["events"] if e["event"] == "criterion_check"
        ]
        self.assertTrue(checks)
        self.assertIsNone(checks[0]["data"]["checks"][0].get("ok"))
        self.assertEqual(checks[0]["data"]["checks"][0]["kind"], "unverified")


HUMAN_ONLY_CRITERION = (
    "The page renders correctly in a browser (manual visual check)"
)


class HumanCriterionDemotionTest(unittest.TestCase):
    """A criterion only a human can check must not drive the rework loop.

    Live run TASK-20261208034233-C7ABAD: the auditor marked the manual visual
    check acceptance-blocking, rework reproduced identical output, and the
    circuit breaker failed a complete, correct site. Human-only criteria are
    demoted to defer-to-human advisories; genuine defects still force rework.
    """

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/api", ".orchestrator"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
        self.addCleanup(self.tmpdir.cleanup)

    def _task(self, result: Dict[str, Any]) -> Dict[str, Any]:
        return next(t for t in result["subtasks"] if t["task_id"] == "T1")

    def _run(self, contents, *, criteria, qa_unmet, audit_blocked, audit_findings):
        plan = {
            "notes": "demotion test",
            "tasks": [
                {
                    "task_id": "T1",
                    "description": "Deliver the artifact",
                    "role": "backend_engineer",
                    "dependencies": [],
                    "scope": ["src/api"],
                    "acceptance_criteria": criteria,
                    "expected_output": [TARGET],
                    "run_tests": False,
                    "verification": "read the file",
                }
            ],
        }

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                return {
                    "task_id": "T1",
                    "assigned_agent": "backend_engineer",
                    "objective": "Complete T1",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": [TARGET],
                    "dependencies": [],
                    "acceptance_criteria": criteria,
                    "completion_status": "completed",
                    "files_modified": [TARGET],
                    "test_results": [],
                    "file_changes": [
                        {"path": TARGET, "content": contents[0]}
                    ],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "accepted",
                    "acceptance_criteria": [
                        {
                            "criterion": item,
                            "met": item not in qa_unmet,
                            "evidence": "mock",
                        }
                        for item in criteria
                    ],
                    "tests_run": [],
                    "findings": [],
                }
            if request.purpose == "audit":
                return {
                    "decision": "APPROVE",
                    "summary": "approved",
                    "findings": audit_findings,
                    "scope_violations": [],
                    "acceptance_blocked": audit_blocked,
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
            return orchestrator.run_task("Demotion task", quiet=True)
        finally:
            orchestrator.close()

    def _reasons(self, result):
        reasons = []
        for event in result["events"]:
            if event["event"] in ("review_decision", "agent_completed"):
                reasons.append(str(event.get("message") or ""))
                data = event.get("data") or {}
                if isinstance(data, dict):
                    reasons.extend(str(r) for r in data.get("reasons") or [])
        return reasons

    def test_human_only_criterion_does_not_force_rework(self):
        result = self._run(
            [GOOD_PYTHON],
            criteria=[HUMAN_ONLY_CRITERION],
            qa_unmet={HUMAN_ONLY_CRITERION},
            audit_blocked=True,
            audit_findings=[
                {
                    "severity": "medium",
                    "file": TARGET,
                    "issue": "No evidence of manual visual verification that the page renders correctly",
                    "evidence": "no screenshots or test logs",
                    "required_correction": "",
                    "blocks_acceptance": True,
                }
            ],
        )
        self.assertEqual(self._task(result)["state"], "COMPLETED")
        self.assertEqual(self._task(result)["attempts"], 1)
        self.assertFalse(
            any(HUMAN_ONLY_CRITERION in r for r in self._reasons(result)),
            "human-only criterion must not appear as a blocking reason",
        )

    def test_genuine_defect_criterion_still_forces_rework(self):
        genuine = "greeting.py defines greet()"
        result = self._run(
            [GOOD_PYTHON],
            criteria=[genuine],
            qa_unmet={genuine},
            audit_blocked=True,
            audit_findings=[
                {
                    "severity": "high",
                    "file": TARGET,
                    "issue": "greet function missing from the delivered file",
                    "evidence": "file content has no greet definition",
                    "required_correction": "define greet()",
                    "blocks_acceptance": True,
                }
            ],
        )
        # Escalation adds one round: the first identical repeat now re-runs the
        # worker with delivery-mismatch feedback before the loop stops, so a
        # genuine defect gets the initial attempt + one rework + one
        # escalation round before the task fails (still fails — the defect
        # is never waved through).
        self.assertEqual(self._task(result)["attempts"], 3)
        self.assertTrue(
            any(genuine in r for r in self._reasons(result)),
            "genuine defect must still be reported as a blocking reason",
        )

    def test_defer_advisory_is_recorded_for_human_criteria(self):
        result = self._run(
            [GOOD_PYTHON],
            criteria=[HUMAN_ONLY_CRITERION],
            qa_unmet={HUMAN_ONLY_CRITERION},
            audit_blocked=False,
            audit_findings=[],
        )
        deferral_events = [
            e for e in result["events"] if e["event"] == "human_verification_deferred"
        ]
        self.assertTrue(deferral_events, "no deferral event was recorded")
        self.assertIn("deferred to human verification", str(deferral_events[0]))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

# --------------------------------------------- unchecked file types (run level)
class UncheckedFilesInARunTest(unittest.TestCase):
    """A delivered file nothing can check must never read as a pass.

    The gate used to record ``ok: true`` for an unchecked file type and log
    "delivered files passed their checks", which is the same silent pass the
    module was written to prevent. It now reports "not checked" and names the
    file, without failing a run for a defect-free deliverable.
    """

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components/site", ".orchestrator"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
        self.addCleanup(self.tmpdir.cleanup)

    def _run(self, path: str, content: str) -> Dict[str, Any]:
        plan = {
            "notes": "unchecked file type",
            "tasks": [
                {
                    "task_id": "T1",
                    "description": "Build the storefront page",
                    "role": "frontend_engineer",
                    "dependencies": [],
                    "scope": ["src/components/site"],
                    "acceptance_criteria": ["the page is delivered to the workspace"],
                    "expected_output": [path],
                    "run_tests": False,
                    "verification": "inspect the file",
                }
            ],
        }

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                return {
                    "task_id": "T1",
                    "assigned_agent": "frontend_engineer",
                    "objective": "Complete T1",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": [path],
                    "dependencies": [],
                    "acceptance_criteria": ["page delivered"],
                    "completion_status": "completed",
                    "files_modified": [path],
                    "test_results": [],
                    "file_changes": [{"path": path, "content": content}],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "accepted",
                    "acceptance_criteria": [],
                    "tests_run": [],
                    "findings": [],
                }
            if request.purpose == "audit":
                return {
                    "decision": "APPROVE",
                    "summary": "approved",
                    "findings": [],
                    "scope_violations": [],
                    "acceptance_blocked": False,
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
            result = orchestrator.run_task("Unchecked type task", quiet=True)
        finally:
            orchestrator.close()
        result["events"] = self._events()
        return result

    def _events(self) -> List[Dict[str, Any]]:
        db = sqlite3.connect(
            f"file:{self.workspace}/.orchestrator/state.db?mode=ro", uri=True
        )
        db.row_factory = sqlite3.Row
        rows = []
        for row in db.execute("SELECT event, level, message, data_json FROM events"):
            try:
                payload = json.loads(row["data_json"] or "{}")
            except ValueError:
                payload = {}
            rows.append(
                {
                    "event": row["event"],
                    "level": row["level"],
                    "message": row["message"],
                    "data": payload,
                }
            )
        db.close()
        return rows

    def test_an_unchecked_file_does_not_fail_the_run(self):
        result = self._run("src/components/site/index.html", "<html><body>hi</body></html>\n")
        self.assertEqual(result["run"]["state"], "COMPLETED")

    def test_the_gate_records_not_checked_not_passed(self):
        result = self._run("src/components/site/index.html", "<html><body>hi</body></html>\n")
        gates = [e for e in result["events"] if e["event"] == "verification_gate"]
        self.assertTrue(gates, "no verification_gate event was recorded")
        payload = gates[0]["data"]
        self.assertTrue(payload.get("ok"), "an unchecked file must not fail the run")
        self.assertEqual(payload["checks"][0]["ok"], None)
        self.assertEqual(payload["checks"][0]["kind"], "unchecked")
        self.assertEqual(len(payload.get("unverified")), 1)
        self.assertIn("index.html", payload["unverified"][0])

    def test_the_event_message_does_not_claim_a_pass(self):
        result = self._run("src/components/site/styles.css", "body { color: red }\n")
        gates = [e for e in result["events"] if e["event"] == "verification_gate"]
        self.assertTrue(gates)
        message = gates[0]["message"]
        self.assertNotIn("passed their checks", message)
        self.assertIn("not checked", message)
        self.assertIn("styles.css", message)
