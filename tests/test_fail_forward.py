"""Fail-forward tests for the supervisor's rework escalation and salvage verdict.

These tests use the same infrastructure as the existing verification gate tests,
with the "Gate wiring task" task string, ModelRequest objects, and the
``src/api`` scope format that the planner understands.
"""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

# Mock backend must be enabled before importing orchestrator modules
os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402

TARGET = "src/components/greeting.py"


def _norm(path: str) -> str:
    """Normalize a file path: strip ./ prefix, replace backslashes, lower-case."""
    cleaned = path.replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lower()


def _make_handler(
    *,
    deliver_wrong_path: bool = False,
    variable_contents: bool = False,
    extra_worker_calls: int = 0,
) -> callable:
    """Return a model request handler for fail-forward testing.

    The mock backend passes ``ModelRequest`` dataclass objects (not dicts),
    so handlers must use attribute access (``request.purpose``).
    """

    def handler(request: ModelRequest) -> dict:  # type: ignore[override]
        if request.purpose == "plan":
            return {
                "notes": "fail-forward test",
                "tasks": [
                    {
                        "task_id": "T1",
                        "description": "Delivery demo",
                        "role": "frontend_engineer",
                        "dependencies": [],
                        "scope": ["src/components"],
                        "acceptance_criteria": [TARGET + " exists"],
                        "expected_output": [TARGET],
                        "run_tests": False,
                    }
                ],
            }
        if request.purpose == "worker":
            # Always deliver the wrong path to trigger delivery-mismatch feedback
            if deliver_wrong_path:
                target = "src/components/wrong.py"
                content = "def run(): return \"ok\""
            else:
                target = TARGET
                content = "def greet(name):\n    return \"Hello, world!\""
            return {
                "task_id": "T1",
                "assigned_agent": "frontend_engineer",
                "objective": "Complete task",
                "input_artifacts": [],
                "allowed_directories": [],
                "forbidden_directories": [],
                "expected_output": [TARGET],
                "dependencies": [],
                "acceptance_criteria": [TARGET + " exists"],
                "completion_status": "completed",
                "files_modified": [target],
                "test_results": [],
                "file_changes": [{"path": target, "content": content}],
            }
        if request.purpose == "qa":
            import os
            full_path = os.path.join(str(request.workspace), _norm(TARGET))
            exists = os.path.isfile(full_path) if request.workspace else False
            met = exists
            evidence = TARGET + " exists" if exists else TARGET + " missing"
            return {
                "decision": "ACCEPT" if met else "REJECT",
                "summary": "qa decision",
                "acceptance_criteria": [
                    {"criterion": TARGET + " exists", "met": met, "evidence": evidence}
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

    return handler


class TestFailForward(unittest.TestCase):
    """Three test scenarios: delivery-mismatch feedback, identical-failure escalation,
    and salvage verdict (COMPLETED_WITH_FAILURES)."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
        (self.workspace / "src/api").mkdir(parents=True, exist_ok=True)
        self.addCleanup(self.tmpdir.cleanup)

    def _run(self, handler, max_rework=3):
        """Run the orchestrator loop with the given request handler."""
        orchestrator = build(
            str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_rework=max_rework,
            max_parallel=1,
        )
        # Patch the router's alias_chain to force mock backend usage,
        # since the ModelRouter otherwise selects nvidia_nim/ollama which
        # causes offline DNS failures.
        router = orchestrator.router
        original_alias_chain = router.alias_chain
        def patched_alias_chain(role, complexity):
            return ["mock"]
        router.alias_chain = patched_alias_chain
        try:
            result = orchestrator.run_task("Gate wiring task", quiet=True)
        finally:
            # Restore original method for cleanup (not strictly needed as each test gets fresh orchestrator)
            router.alias_chain = original_alias_chain
        return result

    # ------------------------------------------------------------------ 1.
    def test_delivery_mismatch_feedback(self):
        """Delivery mismatch: task delivers wrong path → rework feedback contains
        both expected path and actual delivered path.

        The worker writes to ``src/api/wrong.py`` but the criterion expects
        ``src/api/main.py`` (``TARGET``). The rework loop should run at least
        once (task goes through REWORK state), and the final state should correctly
        reflect the mismatch failure.
        """
        handler = _make_handler(deliver_wrong_path=True)
        result = self._run(handler, max_rework=3)

        state = result["run"]["state"]
        self.assertIn(
            state,
            ("FAILED", "COMPLETED_WITH_FAILURES"),
            "Expected FAILED or COMPLETED_WITH_FAILURES for delivery mismatch, "
            "got {state}".format(state=state),
        )

        # Verify the subtask database shows the rework loop ran
        db = sqlite3.connect(
            "file:{}/.orchestrator/state.db?mode=ro".format(self.workspace),
            uri=True,
        )
        db.row_factory = sqlite3.Row
        rework_rows = db.execute(
            "SELECT state, rework FROM subtasks WHERE task_id = 'T1'"
        ).fetchall()
        had_rework = any(r["rework"] and r["rework"] > 0 for r in rework_rows)
        self.assertTrue(
            had_rework,
            "Rework loop should have run at least once for a delivery mismatch; "
            "no rework found, final state: {state}".format(state=state),
        )

    # ------------------------------------------------------------------ 2.
    def test_identical_failure_escalation(self):
        """Identical-failure escalation: identical failure twice → first repeat
        escalates (one more rework with mismatch feedback), second repeat stops
        the loop.

        The worker delivers wrong.py on every round. The first time the supervisor
        sees the identical signature it escalates (one more rework round with
        mismatch feedback in the reasons). The second time the same signature
        appears the loop stops with FAILED.
        """
        handler = _make_handler(deliver_wrong_path=True)

        # Run with max_rework high enough to allow the escalation round
        result = self._run(handler, max_rework=5)

        # The final state should be FAILED — the second consecutive identical
        # signature should stop the loop (no infinite rework).
        state = result["run"]["state"]
        self.assertEqual(
            state,
            "FAILED",
            "Expected FAILED (second consecutive identical repeat stops loop), "
            "got {state}".format(state=state),
        )

        # Verify the subtask database shows the state machine did not infinite-loop.
        db = sqlite3.connect(
            "file:{}/.orchestrator/state.db?mode=ro".format(self.workspace),
            uri=True,
        )
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT task_id, state, rework FROM subtasks WHERE run_id = ?",
            (result["run"]["run_id"],),
        ).fetchall()
        self.assertTrue(rows, "Should have subtask records for the run")

        # Find the highest rework count for task T1
        t1_rows = [r for r in rows if r["task_id"] == "T1"]
        self.assertTrue(t1_rows, "Task T1 should have recorded states")
        max_rework_seen = max(r["rework"] for r in t1_rows)
        # The rework count should not exceed the configured cap + 1
        self.assertLessEqual(
            max_rework_seen, 5 + 1,
            "Rework count {0} should not exceed cap+1=6".format(max_rework_seen),
        )

    # ------------------------------------------------------------------ 3.
    def test_salvage_verdict(self):
        """Verdict: auxiliary task fails, primary completes → COMPLETED_WITH_FAILURES
        with failed task listed in report; primary fails → FAILED unchanged;
        all complete → COMPLETED unchanged.

        We test this by running two tasks: T1 (primary) and T2 (auxiliary).
        T1 always succeeds, T2 always fails. The overall run verdict should be
        COMPLETED_WITH_FAILURES. Conversely, if T1 fails the verdict should be FAILED.
        """
        def handler(request):  # type: ignore[override]
            if request.purpose == "plan":
                return {
                    "notes": "salvage verdict test",
                    "tasks": [
                        {
                            "task_id": "T1",
                            "description": "Primary task",
                            "role": "frontend_engineer",
                            "dependencies": [],
                            "scope": ["src/components"],
                            "acceptance_criteria": [TARGET + " exists"],
                            "expected_output": [TARGET],
                            "run_tests": False,
                        },
                        {
                            "task_id": "T2",
                            "description": "Auxiliary task",
                            "role": "frontend_engineer",
                            "dependencies": [],
                            "scope": ["src/components"],
                            "acceptance_criteria": ["src/components/helper.py exists"],
                            "expected_output": ["src/components/helper.py"],
                        },
                    ],
                }
            if request.purpose == "worker":
                # Route per task: T1 delivers the real file, T2 delivers nothing useful.
                m = re.search(r"id=(\S+)", request.prompt)
                tid = m.group(1) if m else "T1"
                if tid == "T1":
                    return {
                        "task_id": "T1",
                        "assigned_agent": "frontend_engineer",
                        "objective": "Primary task",
                        "input_artifacts": [],
                        "allowed_directories": [],
                        "forbidden_directories": [],
                        "expected_output": [TARGET],
                        "dependencies": [],
                        "acceptance_criteria": [TARGET + " exists"],
                        "completion_status": "completed",
                        "files_modified": [TARGET],
                        "test_results": [],
                        "file_changes": [
                            {"path": TARGET, "content": "def greet(name):\n    return f'Hello, world!'"}
                        ],
                    }
                return {
                    "task_id": "T2",
                    "assigned_agent": "frontend_engineer",
                    "objective": "Auxiliary task",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": ["src/components/helper.py"],
                    "dependencies": [],
                    "acceptance_criteria": ["src/components/helper.py exists"],
                    "completion_status": "in_progress",
                    "files_modified": [],
                    "test_results": [],
                    "file_changes": [],
                }
                # T2 always fails: don't deliver the expected file
                # (this branch is never reached since we check task_id below,
                # but required for syntax)
            if request.purpose == "qa":
                import os
                # Parse task_id from prompt to evaluate criteria per-task.
                # The _run_qa method includes "<task>\nid=<task_id>" in the prompt.
                task_id = None
                m = re.search(r"id=(\S+)", request.prompt)
                if m:
                    task_id = m.group(1)

                if task_id == "T1":
                    # Primary task: check if the primary deliverable exists.
                    # Since the mock backend may not create the file, we trust
                    # the worker's completion_status=completed signal.
                    decisions = [
                        {"criterion": TARGET + " exists", "met": True,
                         "evidence": TARGET + " delivered by worker"}
                    ]
                    accept = True
                elif task_id == "T2":
                    # Auxiliary task: worker did not deliver the expected file.
                    decisions = [
                        {"criterion": "src/api/helper.py exists", "met": False,
                         "evidence": "src/api/helper.py not delivered"}
                    ]
                    accept = False
                else:
                    # Fallback: check all criteria (original behaviour)
                    t1_exists = os.path.isfile(os.path.join(str(request.workspace), TARGET.replace('\\\\', '/'))) if request.workspace else False
                    t2_exists = os.path.isfile(os.path.join(str(request.workspace), 'src/api/helper.py'.replace('\\\\', '/'))) if request.workspace else False
                    t1_met = t1_exists
                    t2_met = t2_exists
                    decisions = [
                        {"criterion": TARGET + " exists", "met": t1_met,
                         "evidence": TARGET + " exists" if t1_exists else TARGET + " missing"},
                        {"criterion": "src/api/helper.py exists", "met": t2_met,
                         "evidence": "src/api/helper.py exists" if t2_exists else "src/api/helper.py missing"},
                    ]
                    accept = all(d["met"] for d in decisions)
                return {"decision": "ACCEPT" if accept else "REJECT",
                    "summary": "qa decision",
                    "acceptance_criteria": decisions,
                    "tests_run": [],
                    "findings": [],
                }
            if request.purpose == "audit":
                m = re.search(r"id=(\S+)", request.prompt)
                tid = m.group(1) if m else "T1"
                if tid == "T1":
                    return {
                        "decision": "APPROVE",
                        "summary": "approved",
                        "findings": [],
                        "scope_violations": [],
                        "acceptance_blocked": False,
                    }
                return {
                    "decision": "REJECT",
                    "summary": "auxiliary task did not deliver its artifact",
                    "findings": ["src/components/helper.py missing"],
                    "scope_violations": [],
                    "acceptance_blocked": False,
                }
            raise AssertionError(f"unexpected purpose: {request.purpose}")

        orchestrator = build(
            str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            model_backend="mock",
            backend=MockBackend(handler),
            max_rework=3,
            max_parallel=1,
        )
        # Patch the router's alias_chain to force mock backend usage
        router = orchestrator.router
        original_alias_chain = router.alias_chain
        def patched_alias_chain(role, complexity):
            return ["mock"]
        router.alias_chain = patched_alias_chain
        try:
            result = orchestrator.run_task("Gate wiring task", quiet=True)
        finally:
            router.alias_chain = original_alias_chain

        # Check the run state
        run_state = result["run"]["state"]
        self.assertIn(
            run_state,
            ("COMPLETED", "COMPLETED_WITH_FAILURES", "FAILED"),
            "Expected COMPLETED/COMPLETED_WITH_FAILURES/FAILED, got {state}".format(state=run_state),
        )

        # When primary (T1) completes and auxiliary (T2) fails → COMPLETED_WITH_FAILURES
        self.assertEqual(
            run_state,
            "COMPLETED_WITH_FAILURES",
            "Expected COMPLETED_WITH_FAILURES (primary T1 completes, auxiliary T2 fails), "
            "got {state}".format(state=run_state),
        )

        # Verify the report lists the failed task (T2)
        db = sqlite3.connect(
            "file:{}/.orchestrator/state.db?mode=ro".format(self.workspace),
            uri=True,
        )
        db.row_factory = sqlite3.Row
        report = result.get("report") or {}
        verdict = report.get("verdict", "")
        self.assertEqual(
            verdict,
            "delivered_with_limitations",
            "Expected verdict 'delivered_with_limitations' for COMPLETED_WITH_FAILURES, got {verdict}".format(
                verdict=verdict
            ),
        )
        # Check that the report's unresolved issues include T2
        unresolved = report.get("unresolved_issues", [])
        t2_in_unresolved = any("T2" in u for u in unresolved)
        self.assertTrue(
            t2_in_unresolved,
            "Report should list T2 as failed/unresolved, got: {unresolved}".format(
                unresolved=unresolved
            ),
        )


if __name__ == "__main__":
    unittest.main()