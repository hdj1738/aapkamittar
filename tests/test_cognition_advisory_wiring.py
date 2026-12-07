"""The supervisor wiring: three hooks, all config-gated, all fail-soft.

``off`` behaves exactly as phase 2; ``shadow`` records and scores without
injecting; ``live`` appends the advisory block, may lower the rework limit
within bounds, and scores after the terminal run. A broken advisory engine
never changes a run's outcome.
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.learning.models import (  # noqa: E402
    Episode,
    new_episode_id,
)
from orchestrator.learning.store import LearningStore  # noqa: E402
from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402
from orchestrator.store import Store  # noqa: E402

#: The classifier maps "pytest" to the verification-gap family, so this task
#: text keys the advisory on the signature the seeded episodes carry.
_TASK = "write the pytest suite for the counter component"
_SIGNATURE = "run:failed:verification_gap"


class _FakeLog:
    """The narrow EventLog surface the hooks use."""

    def __init__(self) -> None:
        self.events: List[Dict[str, Any]] = []

    def info(self, event: str, message: str, **fields: Any) -> None:
        self.events.append({"level": "INFO", "event": event, "message": message, **fields})

    def warn(self, event: str, message: str, **fields: Any) -> None:
        self.events.append({"level": "WARN", "event": event, "message": message, **fields})

    def record(self, event: str, message: str = "", **fields: Any) -> None:
        self.events.append(
            {"level": fields.pop("level", "INFO"), "event": event, "message": message, **fields}
        )

    def names(self) -> List[str]:
        return [item["event"] for item in self.events]


class AdvisoryWiringTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.workspace = Path(self._dir.name)
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test workspace\n", encoding="utf-8")
        self.prompts: List[str] = []

    # ------------------------------------------------------------------ harness
    def _plan(self) -> Dict[str, Any]:
        return {
            "notes": "advisory wiring test",
            "tasks": [
                {
                    "task_id": "T1",
                    # "pytest" keys the advisory on the verification-gap
                    # family, the signature the seeded episodes carry.
                    "description": "Write the pytest suite for the Counter component",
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

    def _orchestrator(self) -> Any:
        plan = self._plan()
        paths = {task["task_id"]: task["expected_output"][0] for task in plan["tasks"]}
        outer = self

        def handler(request: ModelRequest) -> Dict[str, Any]:
            outer.prompts.append(request.prompt)
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_id = re.search(r"task_id: (\S+)", request.prompt)
                role = re.search(r"assigned_role: (\S+)", request.prompt)
                assert task_id and role
                return {
                    "task_id": task_id.group(1),
                    "assigned_agent": role.group(1),
                    "objective": f"deliver {paths[task_id.group(1)]}",
                    "summary": f"delivered {paths[task_id.group(1)]}",
                    "input_artifacts": [],
                    "allowed_directories": [],
                    "forbidden_directories": [],
                    "expected_output": [paths[task_id.group(1)]],
                    "dependencies": [],
                    "acceptance_criteria": ["Counter exists"],
                    "completion_status": "completed",
                    "files_modified": [paths[task_id.group(1)]],
                    "test_results": "not run",
                    "file_changes": [
                        {"path": paths[task_id.group(1)], "content": "export const a = 1;\n"}
                    ],
                }
            if request.purpose == "qa":
                return {
                    "decision": "ACCEPT",
                    "summary": "mock QA accepts the deterministic output",
                    "acceptance_criteria": [
                        {"criterion": "Counter exists", "met": True, "evidence": "mock"}
                    ],
                    "tests_run": [],
                    "findings": [],
                }
            if request.purpose == "audit":
                return {
                    "decision": "APPROVE",
                    "summary": "mock auditor approves the deterministic output",
                    "findings": [],
                    "scope_violations": [],
                    "acceptance_blocked": False,
                }
            return {"decision": "ACCEPT", "reasons": []}

        return build(workspace=str(self.workspace), backend=MockBackend(handler))

    def _learning(self, orchestrator: Any) -> LearningStore:
        store = LearningStore(str(Path(orchestrator.config.state_dir) / "learning.db"))
        self.addCleanup(store.close)
        return store

    def _seed(self, store: LearningStore, successes: int, failures: int) -> None:
        for index in range(successes):
            store.upsert_episode(self._episode("success", f"S{index}"))
        for index in range(failures):
            store.upsert_episode(self._episode("failed", f"F{index}"))

    @staticmethod
    def _episode(outcome: str, run_id: str) -> Episode:
        from orchestrator.learning.models import EpisodeOutcome as _Outcome

        return Episode(
            episode_id=new_episode_id(),
            run_id=f"SEED-{outcome}-{run_id}",
            task_id=None,
            kind="run",
            outcome=_Outcome(outcome),
            signature=_SIGNATURE,
            summary="seeded",
            role="qa_engineer",
            model_alias="simple-fast",
            domain_pack="software",
            request="stabilise the pytest suite",
            metrics={},
            context={},
            created_at="",
        )

    def _state(self, orchestrator: Any) -> Store:
        state = Store(str(orchestrator.config.db_path()))
        self.addCleanup(state.close)
        return state

    # ------------------------------------------------------------------ modes
    def test_off_mode_prompt_and_events_are_identical(self) -> None:
        orchestrator = self._orchestrator()
        learning = self._learning(orchestrator)
        self._seed(learning, 2, 1)
        result = orchestrator.run_task(_TASK)
        self.assertEqual(result["run"]["state"], "COMPLETED")
        self.assertFalse(any("predictor_advisory" in prompt for prompt in self.prompts))
        events = [
            item["event"]
            for item in self._state(orchestrator).events(run_id=result["run"]["run_id"])
        ]
        self.assertEqual([name for name in events if name.startswith("cognition_advisory")], [])

    def test_shadow_mode_records_without_injecting(self) -> None:
        orchestrator = self._orchestrator()
        orchestrator.config.cognitive_advisory_mode = "shadow"
        learning = self._learning(orchestrator)
        self._seed(learning, 2, 1)
        result = orchestrator.run_task(_TASK)
        run_id = result["run"]["run_id"]
        self.assertFalse(any("predictor_advisory" in prompt for prompt in self.prompts))
        rows = learning.cognition_applications(run_id=run_id)
        self.assertTrue(rows, "shadow mode records the advisory applications")
        events = [item["event"] for item in self._state(orchestrator).events(run_id=run_id)]
        self.assertIn("cognition_advisory_shadow", events)

    def test_live_mode_appends_the_advisory_block(self) -> None:
        orchestrator = self._orchestrator()
        orchestrator.config.cognitive_advisory_mode = "live"
        orchestrator.config.cognitive_min_episodes = 0
        learning = self._learning(orchestrator)
        self._seed(learning, 1, 2)
        result = orchestrator.run_task(_TASK)
        self.assertEqual(result["run"]["state"], "COMPLETED")
        self.assertTrue(
            any("predictor_advisory" in prompt for prompt in self.prompts),
            "live mode injects the advisory block into a prompt",
        )
        block = next(prompt for prompt in self.prompts if "predictor_advisory" in prompt)
        self.assertIn("task_success", block)
        self.assertIn("baseline-1", block)
        self.assertIn("never overrides", block)

    def test_advisory_failure_never_fails_the_run(self) -> None:
        from orchestrator.learning.advisory import AdvisoryEngine

        orchestrator = self._orchestrator()
        orchestrator.config.cognitive_advisory_mode = "shadow"
        learning = self._learning(orchestrator)
        self._seed(learning, 2, 1)
        original = AdvisoryEngine.advisory_for

        def broken(self: Any, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("advisory is broken")

        AdvisoryEngine.advisory_for = broken  # type: ignore[method-assign]
        try:
            result = orchestrator.run_task(_TASK)
        finally:
            AdvisoryEngine.advisory_for = original  # type: ignore[method-assign]
        self.assertEqual(result["run"]["state"], "COMPLETED")
        events = [
            item["event"]
            for item in self._state(orchestrator).events(run_id=result["run"]["run_id"])
        ]
        self.assertIn("cognition_advisory_failed", events)

    def test_scoring_runs_after_terminal_capture(self) -> None:
        orchestrator = self._orchestrator()
        orchestrator.config.cognitive_advisory_mode = "shadow"
        learning = self._learning(orchestrator)
        self._seed(learning, 2, 1)
        result = orchestrator.run_task(_TASK)
        run_id = result["run"]["run_id"]
        events = [item["event"] for item in self._state(orchestrator).events(run_id=run_id)]
        self.assertIn("cognition_advisory_scored", events)
        rows = learning.cognition_applications(run_id=run_id)
        self.assertTrue(rows)
        for row in rows:
            self.assertIsNotNone(row["outcome"])
            self.assertIsNotNone(row["actual"])

    def test_rework_advisory_only_lowers_the_limit(self) -> None:
        from orchestrator.learning.advisory import AdvisoryEngine

        orchestrator = self._orchestrator()
        orchestrator.config.cognitive_advisory_mode = "live"
        orchestrator.config.cognitive_min_episodes = 0
        learning = self._learning(orchestrator)
        self._seed(learning, 1, 2)
        task = {"task_id": "T1", "role": "frontend_engineer"}

        log = _FakeLog()
        limit = orchestrator.supervisor._advisory_rework_limit("RUN-1", task, ["tests failed"], log)
        # base rate 1/3 → calibrated 0.44 → cap 1 → min(2, 1) = 1.
        self.assertEqual(limit, 1)
        event = next(item for item in log.events if item["event"] == "cognition_rework_advisory")
        self.assertEqual(event["payload"]["old"], 2)
        self.assertEqual(event["payload"]["new"], 1)

        # Strong evidence keeps the policy limit; the advisory never raises it.
        self._seed(learning, 8, 0)
        strong = orchestrator.supervisor._advisory_rework_limit(
            "RUN-2", task, ["tests failed"], _FakeLog()
        )
        self.assertEqual(strong, 2)

        # A broken advisory engine keeps the policy limit and says so.
        original = AdvisoryEngine.advisory_for

        def broken(self: Any, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("advisory is broken")

        AdvisoryEngine.advisory_for = broken  # type: ignore[method-assign]
        try:
            failing_log = _FakeLog()
            failed = orchestrator.supervisor._advisory_rework_limit(
                "RUN-3", task, ["tests failed"], failing_log
            )
        finally:
            AdvisoryEngine.advisory_for = original  # type: ignore[method-assign]
        self.assertEqual(failed, 2)
        self.assertIn("cognition_advisory_failed", failing_log.names())


    def test_live_mode_banner_appears_once_per_prompt(self) -> None:
            # The lesson block and the predictor block each carry an
            # "advisory only" contract; when both render, the banner is not repeated.
            orchestrator = self._orchestrator()
            orchestrator.config.cognitive_advisory_mode = "live"
            orchestrator.config.cognitive_min_episodes = 0
            learning = self._learning(orchestrator)
            self._seed(learning, 1, 2)
            # A validated lesson for the same task makes the lesson block non-empty.
            from orchestrator.learning.models import Lesson, LessonOrigin, LessonStatus

            learning.insert_lesson(
                Lesson(
                    lesson_id="",
                    situation="write the pytest suite",
                    recommended_action="start from a red test",
                    signature="run:failed:verification_gap",
                    status=LessonStatus.VALIDATED,
                    origin=LessonOrigin.HUMAN_CONFIRMED,
                    confidence=0.9,
                    sample_size=3,
                    evidence_runs=("RUN-1",),
                    scope="",
                    not_applicable_when="",
                    limitations="",
                    created_at="",
                    updated_at="",
                )
            )
            orchestrator.run_task(_TASK)
            self.assertTrue(
                any("predictor_advisory" in prompt for prompt in self.prompts),
                "live mode injects the advisory block",
            )
            for prompt in self.prompts:
                if "predictor_advisory" in prompt:
                    self.assertEqual(
                        prompt.count("never overrides"),
                        1,
                        "the advisory-only banner is stated once per prompt",
                    )
                    break


if __name__ == "__main__":
    unittest.main()
