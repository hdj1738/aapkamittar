"""Tests for the delivery normalisation of double-escaped JSON.

Live runs showed a real, deterministic model defect: the worker returns
``menu.json`` as a JSON *string literal* containing the intended JSON
(``"[\\n {\\n ..."``). The mechanical verifier refuses such a file — correctly
— and every rework attempt fails identically, so the run stops. The runtime
now repairs the encoding layer, never the data, and these tests pin both the
repair and its narrowness:

* only ``.json`` targets are considered;
* only a JSON string literal whose decoded value is a JSON object or array is
  rewritten;
* everything else (legitimate JSON strings, non-JSON paths, already-valid
  JSON) is left byte-identical;
* the repair is recorded as a ``tool_call_normalised`` event on the real path,
  so it is visible in the audit trail rather than silent.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402
from orchestrator.tools import normalise_delivered_text  # noqa: E402


def _escaped_json() -> str:
    """A menu.json as a model double-escaping it: a JSON string literal."""

    return json.dumps('[\n  {\n    "name": "Espresso", "price": 3.5\n  }\n]')


class NormaliseUnitTests(unittest.TestCase):
    def test_a_double_escaped_json_delivery_is_repaired(self) -> None:
        content, repaired = normalise_delivered_text("src/api/menu.json", _escaped_json())
        self.assertTrue(repaired)
        parsed = json.loads(content)
        self.assertEqual(parsed[0]["name"], "Espresso")

    def test_a_legitimate_json_string_file_is_untouched(self) -> None:
        content, repaired = normalise_delivered_text(
            "src/api/menu.json", json.dumps("hello")
        )
        self.assertFalse(repaired)
        self.assertEqual(content, '"hello"')

    def test_valid_json_is_untouched(self) -> None:
        original = '{"name": "Espresso"}'
        content, repaired = normalise_delivered_text("src/api/menu.json", original)
        self.assertFalse(repaired)
        self.assertEqual(content, original)

    def test_a_non_json_target_is_untouched(self) -> None:
        content, repaired = normalise_delivered_text("src/api/menu.txt", _escaped_json())
        self.assertFalse(repaired)

    def test_a_json_string_whose_payload_is_not_json_is_untouched(self) -> None:
        content, repaired = normalise_delivered_text(
            "src/api/menu.json", json.dumps("not json { at all")
        )
        self.assertFalse(repaired)

    def test_a_broken_outer_string_is_untouched(self) -> None:
        content, repaired = normalise_delivered_text("src/api/menu.json", '"unterminated')
        self.assertFalse(repaired)

    def test_content_is_only_trimmed_when_repaired(self) -> None:
        padded = f"\n  {_escaped_json()}\n"
        content, repaired = normalise_delivered_text("src/api/menu.json", padded)
        self.assertTrue(repaired)
        self.assertFalse(content.startswith("\n"))


class NormalisedRunTest(unittest.TestCase):
    """A full run whose worker double-escapes its JSON delivery."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Normalisation\n", encoding="utf-8")
        (self.workspace / "src/types/index.ts").write_text(
            "export interface MenuItem { id: string; name: string; price: number }\n",
            encoding="utf-8",
        )

    def test_a_double_escaped_delivery_is_repaired_and_recorded(self) -> None:
        plan = {
            "notes": "normalisation run",
            "tasks": [
                {
                    "task_id": "T1",
                    "description": "Create the menu data",
                    "role": "backend_engineer",
                    "dependencies": [],
                    "scope": ["src/api"],
                    "acceptance_criteria": ['menu.json contains the literal "name"'],
                    "expected_output": ["src/api/menu.json"],
                    "run_tests": False,
                    "verification": "parse the file",
                }
            ],
        }

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_match = re.search(r"task_id: (\S+)", request.prompt)
                role_match = re.search(r"assigned_role: (\S+)", request.prompt)
                assert task_match is not None and role_match is not None
                task_id = task_match.group(1)
                role = role_match.group(1)
                return {
                    "task_id": task_id,
                    "assigned_agent": role,
                    "objective": "deliver the menu",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": ["src/api/menu.json"],
                    "dependencies": [],
                    "acceptance_criteria": ['menu.json contains the literal "name"'],
                    "completion_status": "completed",
                    "files_modified": ["src/api/menu.json"],
                    "test_results": "not run",
                    "file_changes": [
                        {"path": "src/api/menu.json", "content": _escaped_json()}
                    ],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "ok",
                    "acceptance_criteria": [],
                    "tests_run": [],
                    "findings": [],
                }
            return {
                "decision": "APPROVE",
                "summary": "ok",
                "findings": [],
                "acceptance_blocked": False,
            }

        orchestrator = build(
            workspace=str(self.workspace), backend=MockBackend(handler)
        )
        result = orchestrator.run_task("deliver the menu data", quiet=True)
        self.assertEqual(result["run"]["state"], "COMPLETED")

        # The file on disk is real JSON.
        delivered = self.workspace / "src/api/menu.json"
        parsed = json.loads(delivered.read_text(encoding="utf-8"))
        self.assertEqual(parsed[0]["name"], "Espresso")

        # And the repair is on the record, not silent.
        names = [event["event"] for event in result["events"]]
        self.assertIn("tool_call_normalised", names)
        event = next(e for e in result["events"] if e["event"] == "tool_call_normalised")
        payload = event.get("payload") or {}
        self.assertEqual(payload.get("repair"), "json-unescape")
        self.assertEqual(payload.get("path"), "src/api/menu.json")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()