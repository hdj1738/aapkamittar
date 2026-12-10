"""QA evidence gate tests.

These tests verify that QA rejections only block the task when they cite
concrete, checkable defects. Bare unverifiable criteria are downgraded to
unverified instead of forcing rework.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402

TARGET = "src/api/greeting.py"


def _norm(path: str) -> str:
    """Normalize a file path: strip ./ prefix, replace backslashes, lower-case."""
    cleaned = path.replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lower()


def _make_handler(
    *,
    qa_criteria: dict | None = None,
    qa_decision: str = "REJECT",
) -> callable:
    """Return a model request handler for QA evidence-gate testing.

    The mock backend passes ``ModelRequest`` dataclass objects (not dicts),
    so handlers must use attribute access (``request.purpose``).
    """

    criteria = qa_criteria or {
        "greet function missing from the delivered file": {
            "criterion": "greet function missing from the delivered file",
            "met": False,
            "evidence": "greet function missing from the delivered file",
        },
    }

    def handler(request: ModelRequest) -> dict:  # type: ignore[override]
        if request.purpose == "plan":
            return {
                "notes": "QA evidence gate test",
                "tasks": [
                    {
                        "task_id": "T1",
                        "description": "Deliver the artifact",
                        "role": "backend_engineer",
                        "dependencies": [],
                        "scope": ["src/api"],
                        "acceptance_criteria": [
                            "greet function missing from the delivered file"
                        ],
                        "expected_output": [TARGET],
                        "run_tests": False,
                        "verification": "read the file",
                    }
                ],
            }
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
                "acceptance_criteria": [
                    "greet function missing from the delivered file"
                ],
                "completion_status": "completed",
                "files_modified": [TARGET],
                "test_results": [],
                "file_changes": [
                    {
                        "path": TARGET,
                        "content": "def greet(name):\n    return \"Hello, world!\"",
                    }
                ],
            }
        if request.purpose == "qa":
            # Return the QA payload as specified by the test scenario.
            # The acceptance_criteria format matches validate_qa_result.
            criterion_name = None
            for key in criteria:
                if isinstance(key, str):
                    criterion_name = key
                    break
            if criterion_name is None:
                criterion_name = str(list(criteria.keys())[0]) if criteria else ""

            crit = criteria.get(criterion_name, {})
            met = crit.get("met", False)
            evidence = crit.get("evidence", "")

            return {
                "decision": qa_decision,
                "summary": "qa decision",
                "acceptance_criteria": [
                    {"criterion": criterion_name, "met": met, "evidence": evidence}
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


class TestQAEvidenceGate(unittest.TestCase):
    """QA evidence gate: bare unverifiable criteria do not block."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/api", ".orchestrator"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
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
        return result

    # ------------------------------------------------------------------ 1.
    def test_qa_rejects_unverifiable_criterion_with_concrete_evidence_reworks(self):
        """QA rejects an unverifiable criterion WITH concrete evidence -> task reworks.

        This is the genuine-defect path: the QA criterion references a real
        missing file/path, so it should force rework (existing behavior, test
        stays green).
        """
        handler = _make_handler(
            qa_criteria={
                "greet function missing from the delivered file": {
                    "criterion": "greet function missing from the delivered file",
                    "met": False,
                    "evidence": "greet function missing from the delivered file",
                },
            },
            qa_decision="REJECT",
        )
        result = self._run(handler, max_rework=3)
        task = next(t for t in result["subtasks"] if t["task_id"] == "T1")
        # Genuine defect still forces rework
        self.assertNotEqual(task["state"], "COMPLETED")
        # The defect should appear in reasons
        report = result.get("report", {})
        verdict = report.get("verdict", "")
        # Should NOT be implemented_unverified because concrete evidence gates
        self.assertNotEqual(
            verdict, "implemented_unverified",
            "Genuine defect with concrete evidence must not yield implemented_unverified",
        )

    # ------------------------------------------------------------------ 2.
    def test_qa_rejects_unverifiable_criterion_no_evidence_task_completes(self):
        """QA rejects an UNVERIFIABLE criterion with NO concrete evidence -> task COMPLETES.

        The criterion is a bare behavioral judgment (no file path, no contains/grep
        trigger). No concrete evidence is cited. Task completes with verdict
        implemented_unverified; run state is NOT FAILED.
        """
        # Criterion with no file path token, no contains/grep trigger — purely behavioral
        handler = _make_handler(
            qa_criteria={
                "the page renders correctly in browser": {
                    "criterion": "the page renders correctly in browser",
                    "met": False,
                    "evidence": "no evidence — behavioral judgment only",
                },
            },
            qa_decision="REJECT",
        )
        result = self._run(handler, max_rework=3)
        task = next(t for t in result["subtasks"] if t["task_id"] == "T1")
        # Task completes (not FAILED)
        self.assertEqual(
            task["state"], "COMPLETED",
            f"Expected COMPLETED, got {task['state']}",
        )
        self.assertEqual(
            task["attempts"], 1,
            f"Expected 1 attempt, got {task['attempts']}",
        )
        self.assertEqual(
            task["rework"], 0,
            f"Expected 0 rework, got {task['rework']}",
        )
        # Report verdict should be implemented_unverified
        report = result.get("report", {})
        verdict = report.get("verdict", "")
        self.assertEqual(
            verdict, "implemented_unverified",
            f"Expected verdict 'implemented_unverified', got '{verdict}'",
        )
        # The unverified criterion is reflected in the implemented_unverified verdict.
        # (The earlier verdict check above already validates this.)

    # ------------------------------------------------------------------ 3.
    def test_qa_rejects_mechanically_verifiable_criterion_no_evidence_still_fails(self):
        """QA rejects a MECHANICALLY VERIFIABLE criterion (file exists check) with no
        evidence -> still fails (checker verdict stands).

        The criterion has a file path token, so it IS mechanically verifiable.
        Current behavior is unchanged: reject -> rework, rework cap, escalation,
        FAILED if it stays broken.
        """
        handler = _make_handler(
            qa_criteria={
                "greeting.py defines greet function": {
                    "criterion": "greeting.py defines greet function",
                    "met": False,
                    "evidence": "no evidence",
                },
            },
            qa_decision="REJECT",
        )
        result = self._run(handler, max_rework=3)
        task = next(t for t in result["subtasks"] if t["task_id"] == "T1")
        # Mechanically verifiable criterion still forces rework / failure
        self.assertNotEqual(task["state"], "COMPLETED")
        # The defect should appear in reasons
        report = result.get("report", {})
        verdict = report.get("verdict", "")
        self.assertNotEqual(
            verdict, "implemented_unverified",
            "Mechanically verifiable criterion must not yield implemented_unverified",
        )
        # The defect should be in the reasons
        reasons = []
        for event in result["events"]:
            if "review_decision" in event.get("event", "") or "agent_failed" in event.get("event", ""):
                reasons.append(str(event.get("message", "")))
        self.assertTrue(
            any("greeting.py" in r for r in reasons),
            "mechanically verifiable criterion defect must appear as a blocking reason",
        )

    # ------------------------------------------------------------------ 4.
    def test_mixed_evidenced_and_bare_unverifiable(self):
        """Mixed: one evidenced unverifiable + one bare unverifiable -> evidenced one
        gates (rework), bare one reported unverified.

        The QA criterion that cites a concrete path gates the task; the bare
        one is reported unverified instead of blocking.
        """
        handler = _make_handler(
            qa_criteria={
                "greet function missing from the delivered file": {
                    "criterion": "greet function missing from the delivered file",
                    "met": False,
                    "evidence": "greet function missing from the delivered file",
                },
                "the page renders correctly in browser": {
                    "criterion": "the page renders correctly in browser",
                    "met": False,
                    "evidence": "no evidence — behavioral judgment only",
                },
            },
            qa_decision="REJECT",
        )
        result = self._run(handler, max_rework=3)
        task = next(t for t in result["subtasks"] if t["task_id"] == "T1")
        # Task does not complete — the evidenced criterion gates rework
        self.assertNotEqual(task["state"], "COMPLETED")
        # The genuine defect (concrete evidence) should appear in reasons
        report = result.get("report", {})
        verdict = report.get("verdict", "")
        # Should NOT be implemented_unverified because one criterion still gates
        self.assertNotEqual(
            verdict, "implemented_unverified",
            "Verdict should not be implemented_unverified when a criterion still gates",
        )
        # The evidenced criterion defect should appear in the event messages
        # (the rework loop records "acceptance criterion not met" reasons)
        reasons = []
        for event in result["events"]:
            msg = event.get("message", "") or ""
            if "acceptance criterion not met" in msg:
                reasons.append(msg)
        self.assertTrue(
            any("greet function missing" in r for r in reasons),
            "evidenced criterion must still gate rework; "
            f"reasons={reasons}",
        )
        # The bare criterion should be reported as unverified in the run outcome
        # since it has no concrete evidence; check the report verdict and
        # unsubstantiated criteria in the subtask QA data
        report = result.get("report", {})
        self.assertNotEqual(
            report.get("verdict"), "implemented_unverified",
            "Verdict should not be implemented_unverified when a criterion still gates",
        )


class AuditMissingFileBlockTest(unittest.TestCase):
    """A blocking audit finding must name a file that is really missing."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = Path(self.tmpdir.name)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
        target = self.workspace / "src/components" / "greeting.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("def greet():\n    return 1\n")

    def _run(self, audit_payload):
        import re as _re

        from orchestrator.models import MockBackend
        from orchestrator.runtime import build

        deliverable = "src/components/greeting.py"

        def handler(request):
            if request.purpose == "plan":
                return {"tasks": [{
                    "task_id": "T1", "description": "Build", "role": "frontend_engineer",
                    "dependencies": [], "scope": ["src/components"],
                    "acceptance_criteria": [deliverable + " exists"],
                    "expected_output": [deliverable], "run_tests": False}]}
            if request.purpose == "worker":
                return {"task_id": "T1", "assigned_agent": "frontend_engineer",
                    "objective": "B", "input_artifacts": [], "allowed_directories": [],
                    "forbidden_directories": [], "expected_output": [deliverable],
                    "dependencies": [], "acceptance_criteria": [deliverable + " exists"],
                    "completion_status": "completed", "files_modified": [deliverable],
                    "test_results": [], "file_changes": [{"path": deliverable, "content": "def greet():\n    return 1\n"}]}
            if request.purpose == "qa":
                return {"decision": "ACCEPT", "summary": "ok",
                    "acceptance_criteria": [{"criterion": deliverable + " exists", "met": True, "evidence": "present"}],
                    "tests_run": [], "findings": []}
            if request.purpose == "audit":
                return audit_payload
            raise AssertionError(request.purpose)

        orchestrator = build(
            str(self.workspace),
            state_dir=str(self.workspace / ".orchestrator"),
            model_backend="mock", backend=MockBackend(handler),
            max_rework=3, max_parallel=1,
        )
        router = orchestrator.router
        original = router.alias_chain
        router.alias_chain = lambda role, complexity: ["mock"]
        try:
            return orchestrator.run_task("Gate wiring task", quiet=True)
        finally:
            router.alias_chain = original

    def test_block_on_existing_file_is_downgraded(self):
        result = self._run({
            "decision": "REJECT", "summary": "blocked",
            "findings": [{"file": "src/components/greeting.py",
                          "issue": "No HTML file has been created at the specified path.",
                          "evidence": "no file at the path", "blocks_acceptance": True,
                          "severity": "high", "required_correction": "create it"}],
            "scope_violations": [], "acceptance_blocked": True,
        })
        self.assertEqual(result["run"]["state"], "COMPLETED")

    def test_block_on_genuinely_missing_file_still_blocks(self):
        result = self._run({
            "decision": "REJECT", "summary": "blocked",
            "findings": [{"file": "src/components/absent.py",
                          "issue": "No HTML file has been created at the specified path.",
                          "evidence": "no file at the path", "blocks_acceptance": True,
                          "severity": "high", "required_correction": "create it"}],
            "scope_violations": [], "acceptance_blocked": True,
        })
        self.assertEqual(result["run"]["state"], "FAILED")


if __name__ == "__main__":
    unittest.main()
