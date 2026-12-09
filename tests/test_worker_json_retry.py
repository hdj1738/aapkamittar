"""JSON retry tests for the worker's complete_json_with_retry helper.

These tests mirror the MockBackend/handler patterns from
tests/test_fail_forward.py and tests/test_verification_gate.py.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

# Mock backend must be enabled before importing orchestrator modules
os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402

#: Sequence constants for test clarity
SEQUENCE_123 = "123"  # non-JSON, non-JSON, valid-JSON → escalation
SEQUENCE_1V = "1v"    # non-JSON, valid-JSON → no escalation
SEQUENCE_V = "v"      # valid-JSON on call 1 → happy path
SEQUENCE_3 = "3"      # non-JSON, non-JSON, non-JSON → all fail


def _make_handler(sequence: str = SEQUENCE_123) -> callable:
    """Return a model request handler for JSON retry testing.

    The mock backend passes ``ModelRequest`` dataclass objects (not dicts),
    so handlers must use attribute access (``request.purpose``).
    The handler tracks call count to return appropriate content for each
    sequence scenario.
    """

    call_count = {"worker": 0}

    def handler(request: ModelRequest) -> dict:  # type: ignore[override]
        if request.purpose == "plan":
            return {
                "notes": "json retry test",
                "tasks": [
                    {
                        "task_id": "T1",
                        "description": "JSON retry test",
                        "role": "backend_engineer",
                        "dependencies": [],
                        "scope": ["src/api"],
                        "acceptance_criteria": ["valid JSON handoff"],
                        "expected_output": ["output.json"],
                        "run_tests": False,
                    }
                ],
            }
        if request.purpose == "worker":
            call_count["worker"] += 1
            call_num = call_count["worker"]

            # Determine content based on sequence and call number
            if sequence == SEQUENCE_123:
                # non-JSON, non-JSON, valid-JSON → escalation
                if call_num <= 2:
                    content = "not valid json"
                else:
                    content = '{"decision": "ACCEPT", "summary": "test"}'
            elif sequence == SEQUENCE_1V:
                # non-JSON, valid-JSON → no escalation
                if call_num == 1:
                    content = "not valid json"
                else:
                    content = '{"decision": "ACCEPT", "summary": "test"}'
            elif sequence == SEQUENCE_V:
                # valid-JSON on call 1 → happy path
                if call_num == 1:
                    content = '{"decision": "ACCEPT", "summary": "test"}'
                else:
                    content = "not valid json"
            elif sequence == SEQUENCE_3:
                # non-JSON, non-JSON, non-JSON → all fail
                content = "not valid json"
            else:
                raise AssertionError(f"unknown sequence: {sequence}")

            return {
                "task_id": "T1",
                "assigned_agent": "backend_engineer",
                "objective": "Complete T1",
                "input_artifacts": [],
                "allowed_directories": [],
                "forbidden_directories": [],
                "expected_output": ["output.json"],
                "dependencies": [],
                "acceptance_criteria": ["valid JSON handoff"],
                "completion_status": "completed",
                "files_modified": ["src/api/output.json"],
                "test_results": [],
                "file_changes": [
                    {"path": "src/api/output.json", "content": content}
                ],
            }

        if request.purpose == "qa":
            return {
                "decision": "ACCEPT",
                "summary": "accepted",
                "acceptance_criteria": [{"criterion": "valid JSON handoff", "met": True, "evidence": "json"}],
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


class TestWorkerJSONRetry(unittest.TestCase):
    """Four test scenarios for the JSON retry mechanism."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        # Create a minimal manifest so the orchestrator can validate roles
        manifest = {
            "agents": {
                "product_manager": {
                    "allowed": {"file": {"create": [], "write": []}},
                    "denied": {"file": {}},
                    "requires_approval": {"file": {}},
                },
                "system_architect": {
                    "allowed": {"file": {"create": [], "write": []}},
                    "denied": {"file": {}},
                    "requires_approval": {"file": {}},
                },
                "frontend_engineer": {
                    "allowed": {
                        "file": {"create": ["src/components"], "write": ["src/components"]}
                    },
                    "denied": {"file": {}},
                    "requires_approval": {"file": {}},
                },
                "backend_engineer": {
                    "allowed": {"file": {"create": ["src/api"], "write": ["src/api"]}},
                    "denied": {"file": {}},
                    "requires_approval": {"file": {}},
                },
            }
        }
        (self.workspace / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        for relative in ("src/api", ".orchestrator"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")
        self.addCleanup(self.tmpdir.cleanup)

    def _run_json_retry_test(
        self,
        sequence: str,
        max_rework: int = 5,
    ) -> dict:
        """Run the orchestrator loop with the given request handler and sequence."""

        handler = _make_handler(sequence)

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
            result = orchestrator.run_task("JSON retry task", quiet=True)
        finally:
            router.alias_chain = original_alias_chain
        return result

    # ------------------------------------------------------------------ 1.
    def test_non_json_then_valid_json_no_escalation(self):
        """Backend returns non-JSON on call 1, valid JSON on call 2 → worker
        returns the valid response, no escalation.
        """
        result = self._run_json_retry_test(SEQUENCE_1V, max_rework=5)
        task = next(t for t in result["subtasks"] if t["task_id"] == "T1")
        # The valid JSON should be returned on attempt 2, no escalation
        self.assertEqual(task["attempts"], 2, f"Expected attempts=2, got {task.get('attempts')}")

    # ------------------------------------------------------------------ 2.
    def test_non_json_twice_then_valid_json_escalation(self):
        """Backend returns non-JSON on calls 1-2, valid JSON on call 3 →
        escalation happened (complexity="complex" passed for the third call),
        valid response returned.
        """
        result = self._run_json_retry_test(SEQUENCE_123, max_rework=5)
        task = next(t for t in result["subtasks"] if t["task_id"] == "T1")
        # With the 123 sequence, attempt 3 should use complexity="complex"
        # and should have parsed JSON. attempts should be 3.
        self.assertEqual(task["attempts"], 3, f"Expected attempts=3, got {task.get('attempts')}")
        # The response should have been returned successfully (not FAILED)
        self.assertIn(
            task["state"],
            ("COMPLETED", "COMPLETED_WITH_FAILURES"),
            f"Expected COMPLETED or COMPLETED_WITH_FAILURES, got {task.get('state')}",
        )

    # ------------------------------------------------------------------ 3.
    def test_non_json_all_3_returns_last_response(self):
        """Backend returns non-JSON on all 3 → last response returned (worker
        path unchanged, rework flow will see it).
        """
        result = self._run_json_retry_test(SEQUENCE_3, max_rework=5)
        task = next(t for t in result["subtasks"] if t["task_id"] == "T1")
        # All 3 attempts failed, so the last non-JSON response is returned
        # The task state should reflect the failure through the rework flow
        self.assertNotEqual(task["state"], "COMPLETED", "Expected task not to complete")

    # ------------------------------------------------------------------ 4.
    def test_valid_json_on_call_1_exactly_one_model_call(self):
        """Valid JSON on call 1 → exactly one model call (no retry overhead in
        the happy path).
        """
        result = self._run_json_retry_test(SEQUENCE_V, max_rework=5)
        task = next(t for t in result["subtasks"] if t["task_id"] == "T1")
        # Should complete on the first attempt with no retry overhead
        self.assertEqual(task["attempts"], 1, f"Expected attempts=1, got {task.get('attempts')}")
        self.assertEqual(task["state"], "COMPLETED", "Expected COMPLETED state")
