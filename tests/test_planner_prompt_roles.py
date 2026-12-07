"""The planner prompt must offer exactly the roles the contract accepts.

Regression: the prompt hardcoded its role options and still named
``task_planner`` after that role was removed from ``PLAN_ROLES`` (the plan is
already the planner's deliverable). A live run on 2026-12-07 failed because
the model followed the prompt, emitted ``task_planner``, and the contract
rejected the plan on both attempts. The options are now derived from the
contract; this test pins them together.
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import cast

from orchestrator.agents import AgentRegistry, Dispatcher
from orchestrator.config import RuntimeConfig
from orchestrator.contracts import PLAN_ROLES, ROLES
from orchestrator.models import ModelRouter

MANIFEST = Path(__file__).resolve().parents[1] / "mcp_governance" / "manifest.json"


class _StubRouter:
    """planning_prompt never calls the router; a bare object is enough."""


class PlannerPromptRolesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.config = RuntimeConfig(
            workspace=self.tmpdir.name,
            state_dir=self.tmpdir.name,
            manifest_path=str(MANIFEST),
            test_commands=("python3 -m unittest",),
        )
        self.dispatcher = Dispatcher(
            cast(ModelRouter, _StubRouter()), AgentRegistry(self.config, manifest)
        )

    def test_role_options_equal_the_contract_exactly(self) -> None:
        prompt = self.dispatcher.planning_prompt("a task", "", "summary", None)
        match = re.search(r'"role": "([^"]+)"', prompt)
        assert match is not None, "the prompt must show the role options"
        listed = tuple(match.group(1).split("|"))
        self.assertEqual(
            listed,
            PLAN_ROLES,
            "the prompt's role options drifted from PLAN_ROLES",
        )

    def test_no_retired_role_is_offered(self) -> None:
        prompt = self.dispatcher.planning_prompt("a task", "", "summary", None)
        match = re.search(r'"role": "([^"]+)"', prompt)
        assert match is not None, "the prompt must show the role options"
        options = match.group(1).split("|")
        for role in ROLES:
            if role not in PLAN_ROLES:
                self.assertNotIn(role, options, f"{role} is not a plan role anymore")

    def test_summary_marks_undeliverable_roles_reference_only(self) -> None:
        from orchestrator.capabilities import ROLE_CAPABILITIES, Capability

        summary = self.dispatcher.registry.summary()
        for role in ROLES:
            line = next(
                (ln for ln in summary.splitlines() if ln.startswith(f"- {role}:")), ""
            )
            self.assertTrue(line, f"{role} missing from the planner summary")
            deliverable = Capability.DELIVER_ARTIFACT in ROLE_CAPABILITIES.get(
                role, frozenset()
            )
            if deliverable:
                self.assertNotIn("reference paths only", line)
            else:
                self.assertIn(
                    "reference paths only",
                    line,
                    f"{role} cannot hold a scope but its manifest paths are"
                    " shown as assignable",
                )


if __name__ == "__main__":
    unittest.main()