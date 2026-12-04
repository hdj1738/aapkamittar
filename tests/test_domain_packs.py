"""Tests for modular domain expansion.

The roadmap requires one domain pack proved end-to-end beyond software. These
tests cover the pack contract (a pack may add checks and vocabulary, never
permissions or overrides), deterministic selection, honest discovery (missing
or malformed descriptors are reported, never invented), and a real run proving
the selected pack's checks reach the planner prompt.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.domains.models import (  # noqa: E402
    ValidationError,
    validate_pack_payload,
)
from orchestrator.domains.registry import DomainRegistry  # noqa: E402
from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]


class PackContractTests(unittest.TestCase):
    def test_a_valid_pack_loads(self) -> None:
        pack = validate_pack_payload(
            {
                "pack_id": "demo",
                "name": "Demo",
                "version": "1.0",
                "description": "a demo pack",
                "task_types": ["demo_task"],
            }
        )
        self.assertEqual(pack.pack_id, "demo")
        self.assertEqual(pack.task_types, ("demo_task",))

    def test_packs_cannot_carry_permissions_or_overrides(self) -> None:
        for key in ("permissions", "manifest", "capabilities", "security", "override"):
            with self.assertRaises(ValidationError) as ctx:
                validate_pack_payload(
                    {
                        "pack_id": "demo",
                        "name": "Demo",
                        "version": "1.0",
                        "description": "d",
                        "task_types": ["x"],
                        key: {"file": {"write": True}},
                    }
                )
            self.assertIn(key, str(ctx.exception))

    def test_schema_violations_are_refused(self) -> None:
        base = {
            "pack_id": "demo",
            "name": "Demo",
            "version": "1.0",
            "description": "d",
            "task_types": ["x"],
        }
        for field, value in (
            ("pack_id", "Demo-Domain"),
            ("pack_id", "d"),
            ("version", "1"),
            ("description", ""),
            ("task_types", []),
            ("task_types", "x"),
            ("task_types", [""]),
        ):
            payload = dict(base)
            payload[field] = value
            with self.assertRaises(ValidationError, msg=field):
                validate_pack_payload(payload)

    def test_render_states_that_a_pack_cannot_grant_permissions(self) -> None:
        pack = validate_pack_payload(
            {
                "pack_id": "demo",
                "name": "Demo",
                "version": "1.2",
                "description": "d",
                "task_types": ["demo"],
                "validation_rules": ["artifacts must be reproducible"],
                "terminology": ["artifact"],
            }
        )
        block = pack.render()
        self.assertIn('<domain_pack id="demo" version="1.2">', block)
        self.assertIn("artifacts must be reproducible", block)
        self.assertIn("cannot grant", block)
        self.assertIn("domain vocabulary: artifact", block)


class RepoPackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = DomainRegistry.discover()

    def test_the_shipped_packs_load_and_validate(self) -> None:
        ids = [pack.pack_id for pack in self.registry.ordered()]
        self.assertIn("software", ids)
        self.assertIn("data_science", ids)
        self.assertEqual(self.registry.notes, ())
        for pack in self.registry.ordered():
            self.assertTrue(pack.validation_rules)

    def test_software_is_the_documented_default(self) -> None:
        block, pack, reason = self.registry.render_for("bake a cake for the office")
        assert pack is not None
        self.assertEqual(pack.pack_id, "software")
        self.assertIn("default", reason)

    def test_a_data_science_task_selects_the_data_science_pack(self) -> None:
        block, pack, reason = self.registry.render_for(
            "explore the kaggle dataset, engineer features, train a model and"
            " prepare the submission file"
        )
        assert pack is not None
        self.assertEqual(pack.pack_id, "data_science")
        self.assertIn("matched", reason)
        self.assertIn("notebook", block)
        self.assertIn("submission file", block)

    def test_a_software_task_selects_the_software_pack(self) -> None:
        _block, pack, reason = self.registry.render_for(
            "fix the counter component implementation in src/components"
        )
        assert pack is not None
        self.assertEqual(pack.pack_id, "software")
        self.assertIn("matched", reason)

    def test_a_website_mentioning_data_does_not_select_data_science(self) -> None:
        # Regression: token-only matching let the word "data" (from
        # data_analysis) pull a website task into the data-science pack. A
        # multi-word declared type must now appear as a phrase.
        _block, pack, reason = self.registry.render_for(
            "Build a marketing website: index.html with a hero, a menu section"
            " and a contact section, styles.css, app.js rendering the menu from"
            " a data array, and menu.json with the menu data"
        )
        self.assertEqual(pack.pack_id, "software")
        self.assertIn("default", reason)

    def test_a_real_data_analysis_task_selects_the_data_science_pack(self) -> None:
        _block, pack, reason = self.registry.render_for(
            "do exploratory data analysis on the kaggle dataset, engineer"
            " features and train a model"
        )
        assert pack is not None
        self.assertEqual(pack.pack_id, "data_science")
        self.assertIn("data_analysis", reason)
        self.assertIn("kaggle", reason)

    def test_selection_is_deterministic(self) -> None:
        text = "explore the kaggle dataset and prepare a submission"
        first = self.registry.select(text)
        for _ in range(3):
            self.assertEqual(self.registry.select(text), first)

    def test_empty_task_text_selects_nothing(self) -> None:
        block, pack, reason = self.registry.render_for("")
        self.assertIsNone(pack)
        self.assertEqual(block, "")
        self.assertIn("no matchable words", reason)


class DiscoveryHonestyTests(unittest.TestCase):
    def test_missing_directory_is_reported_not_invented(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = DomainRegistry.discover(Path(tmp) / "nope")
        self.assertEqual(registry.packs, ())
        self.assertIn("no domain directory", registry.notes[0])

    def test_malformed_descriptor_is_dropped_with_a_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "broken.json").write_text("{not json", encoding="utf-8")
            (Path(tmp) / "overreach.json").write_text(
                json.dumps(
                    {
                        "pack_id": "over",
                        "name": "Over",
                        "version": "1.0",
                        "description": "d",
                        "task_types": ["x"],
                        "permissions": {"file": {"write": True}},
                    }
                ),
                encoding="utf-8",
            )
            registry = DomainRegistry.discover(Path(tmp))
        self.assertEqual(registry.packs, ())
        self.assertEqual(len(registry.notes), 2)
        self.assertIn("broken.json", registry.notes[0])
        self.assertIn("permissions", registry.notes[1])


class DomainRunIntegrationTest(unittest.TestCase):
    """A real run must consult the selected pack before planning."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Domain workspace\n", encoding="utf-8")
        (self.workspace / "src/types/index.ts").write_text(
            "export interface Counter { value: number }\n", encoding="utf-8"
        )
        self.prompts: List[str] = []

    def _plan(self) -> Dict[str, Any]:
        return {
            "notes": "domain integration",
            "tasks": [
                {
                    "task_id": "T1",
                    "description": "Create Counter",
                    "role": "frontend_engineer",
                    "dependencies": [],
                    "scope": ["src/components"],
                    "acceptance_criteria": ["Counter exists"],
                    "expected_output": ["src/components/Counter.tsx"],
                    "run_tests": False,
                    "verification": "read the file",
                }
            ],
        }

    def _handler(self) -> Any:
        plan = self._plan()

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                self.prompts.append(request.prompt)
                return plan
            if request.purpose == "worker":
                task_id = re.search(r"task_id: (\S+)", request.prompt)
                role = re.search(r"assigned_role: (\S+)", request.prompt)
                assert task_id and role
                return {
                    "task_id": task_id.group(1),
                    "assigned_agent": role.group(1),
                    "objective": "deliver Counter",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": ["src/components/Counter.tsx"],
                    "dependencies": [],
                    "acceptance_criteria": ["Counter exists"],
                    "completion_status": "completed",
                    "files_modified": ["src/components/Counter.tsx"],
                    "test_results": "not run",
                    "file_changes": [
                        {
                            "path": "src/components/Counter.tsx",
                            "content": "export const Counter = 1;\n",
                        }
                    ],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "ok",
                    "acceptance_criteria": [
                        {"criterion": "Counter exists", "met": True, "evidence": "file"}
                    ],
                    "tests_run": [],
                    "findings": [],
                }
            return {
                "decision": "APPROVE",
                "summary": "ok",
                "findings": [],
                "acceptance_blocked": False,
            }

        return handler

    def _run(self, task: str) -> Dict[str, Any]:
        orchestrator = build(
            workspace=str(self.workspace), backend=MockBackend(self._handler())
        )
        return orchestrator.run_task(task, quiet=True)

    def test_selected_pack_reaches_the_planner_prompt_of_a_real_run(self) -> None:
        result = self._run(
            "explore the kaggle dataset and prepare a submission file for the"
            " competition"
        )
        self.assertEqual(result["run"]["state"], "COMPLETED")
        self.assertTrue(self.prompts)
        self.assertIn("<domain_pack", self.prompts[0])
        self.assertIn('id="data_science"', self.prompts[0])
        self.assertIn("notebook", self.prompts[0])

        store_events = [
            event
            for event in result["events"]
            if event.get("event") == "domain_pack_selected"
        ]
        self.assertTrue(store_events)
        payload = store_events[0].get("payload") or {}
        self.assertEqual(payload.get("pack_id"), "data_science")

    def test_a_software_task_gets_the_software_pack(self) -> None:
        result = self._run("fix the counter component implementation in src/components")
        self.assertEqual(result["run"]["state"], "COMPLETED")
        self.assertIn('id="software"', self.prompts[0])
        self.assertIn("regression", self.prompts[0])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()