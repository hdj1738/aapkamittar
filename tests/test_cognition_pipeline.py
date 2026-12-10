"""The end-to-end pipeline: a finished run becomes an episode + a CLI.

The hook is the contract that keeps the two systems one: after every run,
``Supervisor._capture_experience`` records the run in the cognitive core —
and a broken memory degrades the capture, never the run. The CLI exposes
the same store the runtime writes, read-only except promote/rollback.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.learning import cli  # noqa: E402
from orchestrator.learning.evaluation import ModelRegistry  # noqa: E402
from orchestrator.learning.interfaces import (  # noqa: E402
    TaskSuccessPredictor,
)
from orchestrator.learning.models import (  # noqa: E402
    Episode,
    EpisodeOutcome,
    PreferencePair,
)
from orchestrator.learning.store import LearningStore  # noqa: E402
from orchestrator.models import MockBackend, ModelRequest  # noqa: E402
from orchestrator.runtime import build  # noqa: E402
from orchestrator.store import Store  # noqa: E402


class _FakeLog:
    """The narrow EventLog surface the hook uses."""

    def __init__(self) -> None:
        self.events: List[Dict[str, Any]] = []

    def info(self, event: str, message: str, **fields: Any) -> None:
        self.events.append({"level": "INFO", "event": event, "message": message, **fields})

    def warn(self, event: str, message: str, **fields: Any) -> None:
        self.events.append({"level": "WARN", "event": event, "message": message, **fields})

    def names(self) -> List[str]:
        return [item["event"] for item in self.events]


class PipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types", ".agent_tasks"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test workspace\n", encoding="utf-8")

    # ------------------------------------------------------------------- harness
    def _plan(self) -> Dict[str, Any]:
        return {
            "notes": "cognition pipeline test",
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

    def _handoff(self, task_id: str, role: str, path: str) -> Dict[str, Any]:
        return {
            "task_id": task_id,
            "assigned_agent": role,
            "objective": f"deliver {path}",
            "input_artifacts": [],
            "allowed_directories": [],
            "forbidden_directories": [],
            "expected_output": [path],
            "dependencies": [],
            "acceptance_criteria": [f"{path} exists"],
            "completion_status": "completed",
            "files_modified": [path],
            "test_results": "not run",
            "file_changes": [{"path": path, "content": f"export const generated = '{task_id}';\n"}],
        }

    def _orchestrator(self) -> Any:
        plan = self._plan()
        paths = {task["task_id"]: task["expected_output"][0] for task in plan["tasks"]}

        def handler(request: ModelRequest) -> Dict[str, Any]:
            if request.purpose == "plan":
                return plan
            if request.purpose == "worker":
                task_id = re.search(r"task_id: (\S+)", request.prompt)
                role = re.search(r"assigned_role: (\S+)", request.prompt)
                assert task_id and role
                return self._handoff(task_id.group(1), role.group(1), paths[task_id.group(1)])
            return {"decision": "ACCEPT", "reasons": []}

        return build(workspace=str(self.workspace), backend=MockBackend(handler))

    def _learning_store(self, orchestrator: Any) -> LearningStore:
        store = LearningStore(str(Path(orchestrator.config.state_dir) / "learning.db"))
        self.addCleanup(store.close)
        return store

    # -------------------------------------------------------------------- hook
    def test_end_to_end_run_produces_an_episode(self) -> None:
        orchestrator = self._orchestrator()
        result = orchestrator.run_task("build a counter")
        run_id = result["run"]["run_id"]
        store = self._learning_store(orchestrator)
        episode = store.episode_for_run(run_id, kind="run")
        self.assertIsNotNone(episode, "a finished run must leave an episode")
        self.assertEqual(episode.metrics["tasks"], 1)
        self.assertTrue(episode.signature.startswith("run:"))
        state = Store(str(orchestrator.config.db_path()))
        self.addCleanup(state.close)
        events = [item["event"] for item in state.events(run_id, limit=2000)]
        self.assertIn("cognition_episode_captured", events)

    def test_hook_failure_never_fails_the_run(self) -> None:
        orchestrator = self._orchestrator()
        result = orchestrator.run_task("build a counter")
        run_id = result["run"]["run_id"]
        log = _FakeLog()
        from orchestrator.learning.experience import ExperienceCollector

        original = ExperienceCollector.capture_if_new

        def broken(self: Any, run_id: str) -> Any:
            raise RuntimeError("memory is broken")

        ExperienceCollector.capture_if_new = broken  # type: ignore[method-assign]
        try:
            orchestrator.supervisor._capture_experience(run_id, log)
        finally:
            ExperienceCollector.capture_if_new = original  # type: ignore[method-assign]
        self.assertIn("cognition_capture_failed", log.names())
        run = Store(str(orchestrator.config.db_path()))
        self.addCleanup(run.close)
        self.assertIsNotNone(run.get_run(run_id), "the run survives a broken memory")

    def test_hook_is_idempotent_on_resume(self) -> None:
        orchestrator = self._orchestrator()
        result = orchestrator.run_task("build a counter")
        run_id = result["run"]["run_id"]
        log = _FakeLog()
        orchestrator.supervisor._capture_experience(run_id, log)
        orchestrator.supervisor._capture_experience(run_id, log)
        store = self._learning_store(orchestrator)
        self.assertEqual(len(store.episodes()), 1)
        self.assertEqual(log.names(), [], "a captured run must not be captured again")
        state = Store(str(orchestrator.config.db_path()))
        self.addCleanup(state.close)
        captured = [
            item["event"]
            for item in state.events(run_id, limit=2000)
            if item["event"] == "cognition_episode_captured"
        ]
        self.assertEqual(len(captured), 1)

    # --------------------------------------------------------------------- CLI
    def _run_cli(self, argv: List[str]) -> str:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli.main(argv)
        self.assertEqual(code, 0, f"CLI failed for {argv}")
        return buffer.getvalue()

    def _run_cli_expect_failure(self, argv: List[str]) -> str:
        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(argv)
        self.assertEqual(code, 2, f"CLI unexpectedly succeeded for {argv}")
        return buffer.getvalue()

    def _cli_store(self, tmp: Path) -> LearningStore:
        store = LearningStore(str(tmp / "learning.db"))
        self.addCleanup(store.close)
        return store

    def test_cli_lists_episodes_and_models(self) -> None:
        work = Path(self.tmpdir.name) / "cli-a"
        work.mkdir()
        store = self._cli_store(work)
        store.upsert_episode(
            Episode(
                episode_id="",
                run_id="TASK-CLI-1",
                task_id=None,
                kind="run",
                outcome=EpisodeOutcome.SUCCESS,
                signature="run:verified_success",
                summary="one task, verified",
                role="orchestrator",
                model_alias="gateway",
                domain_pack="software",
                request="a cli task",
                metrics={"tasks": 1},
                context={},
                created_at="",
            )
        )
        store.register_model("task_success", "1.0.0", implementation="baseline")
        out = self._run_cli(["--state-dir", str(work), "--json", "episodes"])
        rows = json.loads(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["run_id"], "TASK-CLI-1")
        models = json.loads(self._run_cli(["--state-dir", str(work), "--json", "models"]))
        self.assertEqual(models[0]["model_name"], "task_success")

    def test_cli_benchmark_promote_rollback_flow(self) -> None:
        work = Path(self.tmpdir.name) / "cli-b"
        work.mkdir()
        store = self._cli_store(work)

        class Stub(TaskSuccessPredictor):
            name = "task_success"
            version = "stub"

            def predict(self, task: str, context: Dict[str, Any]) -> float:
                return 1.0

            def describe(self) -> Dict[str, Any]:
                return {"name": self.name, "version": self.version, "deterministic": True}

        registry = ModelRegistry(store)
        registry.register("task_success", "1.0.0", implementation="baseline")
        registry.register("task_success", "1.1.0", implementation="baseline")
        self.assertTrue(registry.history("task_success"))
        store.upsert_episode(
            Episode(
                episode_id="",
                run_id="TASK-CLI-B",
                task_id=None,
                kind="run",
                outcome=EpisodeOutcome.SUCCESS,
                signature="run:verified_success",
                summary="one task, verified",
                role="orchestrator",
                model_alias="gateway",
                domain_pack="software",
                request="benchmark seed",
                metrics={"tasks": 1},
                context={},
                created_at="",
            )
        )
        out = json.loads(
            self._run_cli(["--state-dir", str(work), "benchmark", "task_success", "1.0.0"])
        )
        self.assertIn("accuracy", out["metrics"])
        self.assertTrue(out["dataset"]["dataset_hash"])
        promoted = json.loads(
            self._run_cli(
                [
                    "--state-dir",
                    str(work),
                    "promote",
                    "task_success",
                    "1.0.0",
                    "--actor",
                    "you",
                ]
            )
        )
        self.assertEqual(promoted["status"], "active")
        self.assertEqual(promoted["promoted_by"], "you")
        self._run_cli(["--state-dir", str(work), "benchmark", "task_success", "1.1.0"])
        # The gate: a second version that does not measure better is refused.
        refused = self._run_cli_expect_failure(
            [
                "--state-dir",
                str(work),
                "promote",
                "task_success",
                "1.1.0",
                "--actor",
                "you",
            ]
        )
        self.assertIn("gain", refused)
        # Rollback with nothing retired is a clear refusal, never a silent no-op.
        blocked = self._run_cli_expect_failure(
            [
                "--state-dir",
                str(work),
                "rollback",
                "task_success",
                "--actor",
                "you",
                "--reason",
                "regression",
            ]
        )
        self.assertIn("restore", blocked)

    def test_cli_export_preferences_writes_jsonl(self) -> None:
        work = Path(self.tmpdir.name) / "cli-c"
        work.mkdir()
        store = self._cli_store(work)
        store.upsert_episode(
            Episode(
                episode_id="",
                run_id="TASK-EXPORT-OK",
                task_id=None,
                kind="run",
                outcome=EpisodeOutcome.SUCCESS,
                signature="run:verified_success",
                summary="wrote the component",
                role="orchestrator",
                model_alias="gateway",
                domain_pack="software",
                request="export seed",
                metrics={"tasks": 1},
                context={},
                created_at="",
            )
        )
        store.upsert_episode(
            Episode(
                episode_id="",
                run_id="TASK-EXPORT-BAD",
                task_id=None,
                kind="run",
                outcome=EpisodeOutcome.FAILED,
                signature="run:verified_success",
                summary="described it in prose",
                role="orchestrator",
                model_alias="gateway",
                domain_pack="software",
                request="export seed",
                metrics={"tasks": 1},
                context={},
                created_at="",
            )
        )
        store.insert_preference_pair(
            PreferencePair(
                pair_id="",
                episode_id="EPI-1",
                target="action_quality",
                chosen="wrote the component",
                rejected="described it in prose",
                evidence=("verified_success",),
                weight=1.0,
            )
        )
        target = work / "pairs.jsonl"
        out = self._run_cli(["--state-dir", str(work), "export-preferences", str(target)])
        # The curator's episode pair AND the rework-table pair both reach the
        # export (the pipeline seam that kept rework pairs out of the gate).
        self.assertEqual(json.loads(out)["exported"], 2)
        rows = [
            json.loads(line) for line in target.read_text(encoding="utf-8").strip().splitlines()
        ]
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["row_hash"])


    @staticmethod
    def _canonical_decision_bytes(value: Any) -> bytes:
        """Serialize decisions without run ids, timestamps, or timings."""

        volatile = {
            "id",
            "event_id",
            "episode_id",
            "run_id",
            "ts",
            "created_at",
            "updated_at",
            "duration_ms",
            "correlation_id",
        }

        def clean(item: Any) -> Any:
            if isinstance(item, dict):
                return {key: clean(child) for key, child in item.items() if key not in volatile}
            if isinstance(item, (list, tuple)):
                return [clean(child) for child in item]
            if isinstance(item, str):
                item = re.sub(r"TASK-\d{14}-[0-9A-F]{6}", "<RUN>", item)
                return re.sub(r"EPI-[a-f0-9]{12}", "<EPISODE>", item)
            return item

        return json.dumps(
            clean(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")

    def test_shadow_on_off_have_identical_report_audit_and_event_decisions(self) -> None:
        from unittest.mock import patch

        orchestrator = self._orchestrator()
        learning = self._learning_store(orchestrator)
        learning.register_model("task_success", "baseline-1", implementation="baseline")
        learning.set_model_status(
            "task_success", "baseline-1", "active", actor="test", reason="fixture"
        )
        qa = {
            "decision": "ACCEPT",
            "summary": "mock QA accepts",
            "acceptance_criteria": [
                {"criterion": "Counter exists", "met": True, "evidence": "mock"}
            ],
            "tests_run": [],
            "findings": [],
        }
        audit = {
            "decision": "APPROVE",
            "summary": "mock auditor approves",
            "findings": [],
            "scope_violations": [],
            "acceptance_blocked": False,
        }

        self.assertFalse(orchestrator.config.shadow_predictions)
        with (
            patch.object(orchestrator.supervisor, "_run_qa", return_value=qa),
            patch.object(orchestrator.supervisor, "_run_auditor", return_value=audit),
        ):
            off = orchestrator.run_task("build a counter", quiet=True)
            self.assertEqual(learning.predictions("task_success"), [])

            # Recreate the same initial filesystem state; otherwise the second
            # run correctly records files.write instead of files.create.
            (self.workspace / "src/components/Counter.tsx").unlink()
            orchestrator.config.shadow_predictions = True
            on = orchestrator.run_task("build a counter", quiet=True)

        rows = learning.predictions("task_success")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].subject, "T1")
        self.assertTrue(rows[0].shadow)
        self.assertEqual(on["run"]["state"], off["run"]["state"])
        self.assertEqual(on["report"]["verdict"], off["report"]["verdict"])
        self.assertEqual(
            json.dumps(on["subtasks"][0]["audit"], sort_keys=True),
            json.dumps(off["subtasks"][0]["audit"], sort_keys=True),
        )
        self.assertEqual(
            self._canonical_decision_bytes(on["report"]),
            self._canonical_decision_bytes(off["report"]),
        )
        self.assertEqual(
            self._canonical_decision_bytes(on["events"]),
            self._canonical_decision_bytes(off["events"]),
        )

    def test_shadow_store_failure_keeps_the_terminal_verdict(self) -> None:
        from unittest.mock import patch

        orchestrator = self._orchestrator()
        learning = self._learning_store(orchestrator)
        learning.register_model("task_success", "baseline-1", implementation="baseline")
        learning.set_model_status(
            "task_success", "baseline-1", "active", actor="test", reason="fixture"
        )
        orchestrator.config.shadow_predictions = True
        qa = {
            "decision": "ACCEPT",
            "summary": "mock QA accepts",
            "acceptance_criteria": [
                {"criterion": "Counter exists", "met": True, "evidence": "mock"}
            ],
            "tests_run": [],
            "findings": [],
        }
        audit = {
            "decision": "APPROVE",
            "summary": "mock auditor approves",
            "findings": [],
            "scope_violations": [],
            "acceptance_blocked": False,
        }

        with (
            patch.object(orchestrator.supervisor, "_run_qa", return_value=qa),
            patch.object(orchestrator.supervisor, "_run_auditor", return_value=audit),
            patch.object(
                LearningStore,
                "insert_prediction",
                side_effect=RuntimeError("shadow store offline"),
            ),
        ):
            result = orchestrator.run_task("build a counter", quiet=True)

        self.assertEqual(result["run"]["state"], "COMPLETED")
        self.assertEqual(result["report"]["verdict"], "verified_success")
        failures = [
            item
            for item in result["events"]
            if item["event"] == "shadow_prediction_failed" and item["level"] == "WARN"
        ]
        self.assertTrue(failures)


if __name__ == "__main__":
    unittest.main()
