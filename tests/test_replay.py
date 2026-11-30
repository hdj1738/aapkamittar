"""Tests for structured event persistence and the read-only replay service."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest

from orchestrator.contracts import Plan, PlannedTask
from orchestrator.eventtypes import CATEGORIES, categorize, label_for, status_for
from orchestrator.observability import EventLog
from orchestrator.replay import (
    DETAIL_LEVELS,
    ReplayService,
    export_filename,
    replay_snapshot,
)
from orchestrator.store import RunState, Store


class ReplayFixture(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "state.db")
        self.store = Store(self.db_path)
        self.run = self.store.create_run(
            "Replay fixture task",
            self.tmpdir.name,
            "mcp_governance/manifest.json",
            "mock",
        )
        self.run_id = self.run["run_id"]

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()

    # ------------------------------------------------------------------ helpers
    def seed_events(self) -> None:
        self.store.record_event(
            self.run_id,
            "INFO",
            "run_started",
            "run started",
            role="orchestrator",
            category="lifecycle",
        )
        self.store.record_event(
            self.run_id,
            "INFO",
            "model_request_completed",
            "moderate-standard (mock) ok",
            role="planner",
            task_id="T1",
            duration_ms=12,
            payload={
                "model_alias": "moderate-standard",
                "provider": "mock",
                "purpose": "plan",
                "duration_ms": 12,
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            },
        )
        self.store.record_event(
            self.run_id,
            "INFO",
            "tool_call_completed",
            "files.read ok",
            role="frontend_engineer",
            task_id="T1",
            duration_ms=3,
            payload={
                "tool": "files.read",
                "invocation_id": "tool-1",
                "decision": "ALLOW",
                "duration_ms": 3,
            },
        )
        self.store.record_event(
            self.run_id,
            "ERROR",
            "tool_permission_denied",
            "write outside scope",
            role="backend_engineer",
            task_id="T2",
            status="denied",
            payload={
                "tool": "files.write",
                "invocation_id": "tool-2",
                "decision": "DENY",
                "reason": "path is outside the declared scope",
            },
        )
        self.store.record_event(
            self.run_id,
            "WARN",
            "model_retry",
            "retrying alias",
            role="planner",
            task_id="T1",
            status="warning",
            payload={"model_alias": "moderate-standard", "attempt": 2},
        )
        self.store.record_checkpoint(
            self.run_id,
            label="plan accepted",
            state=RunState.READY,
            agent_id="orchestrator",
            metadata={"tasks": 2},
        )
        self.store.record_checkpoint(
            self.run_id,
            label="T1 completed",
            state=RunState.RUNNING,
            agent_id="frontend_engineer",
            task_id="T1",
        )

    def plan(self) -> Plan:
        return Plan(
            tasks=(
                PlannedTask(
                    task_id="T1",
                    description="Counter component",
                    role="frontend_engineer",
                    scope=("src/components",),
                    acceptance_criteria=("Counter exists",),
                    expected_output=("src/components/Counter.tsx",),
                ),
            ),
            notes="replay plan",
        )


class EventPersistenceTest(ReplayFixture):
    def test_events_have_stable_ids_and_per_run_sequence(self):
        self.seed_events()
        events = self.store.events(self.run_id)
        self.assertEqual(len(events), 5)
        self.assertEqual([event["sequence"] for event in events], [1, 2, 3, 4, 5])
        ids = [event["event_id"] for event in events]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(ids))
        # Sequence is per run, so a second run starts again at 1.
        other = self.store.create_run("other", self.tmpdir.name, "m", "mock")
        self.store.record_event(other["run_id"], "INFO", "run_started", "go")
        other_events = self.store.events(other["run_id"])
        self.assertEqual([event["sequence"] for event in other_events], [1])

    def test_category_and_status_are_derived_when_not_supplied(self):
        self.store.record_event(
            self.run_id, "ERROR", "tool_denied", "denied"
        )
        event = self.store.events(self.run_id)[0]
        self.assertEqual(event["category"], "tool")
        self.assertEqual(event["status"], "denied")
        self.assertEqual(categorize("model_call"), "model")
        self.assertEqual(status_for("run_failed"), "failed")
        self.assertEqual(label_for("run_failed"), "run failed")

    def test_legacy_record_event_shape_still_works(self):
        self.store.record_event(
            self.run_id,
            "INFO",
            "model_call",
            "legacy",
            role="planner",
            data={"ok": True},
        )
        event = self.store.events(self.run_id)[0]
        self.assertEqual(event["role"], "planner")
        self.assertEqual(event["agent_id"], "planner")
        self.assertEqual(event["data"], {"ok": True})
        self.assertEqual(event["payload"], {"ok": True})

    def test_credentials_are_redacted_before_persistence(self):
        log = EventLog(self.store, self.run_id, quiet=True)
        log.record(
            "model_request_completed",
            "calling with Authorization: Bearer super-secret-token",
            role="planner",
            payload={
                "api_key": "sk-1234567890abcdef",
                "nested": {"password": "hunter2", "note": "safe"},
                "prompt": "use token=abc123",
            },
        )
        raw = sqlite3.connect(self.db_path)
        try:
            row = raw.execute(
                "SELECT message, payload_json, data_json FROM events"
            ).fetchone()
        finally:
            raw.close()
        blob = json.dumps(row)
        for secret in ("super-secret-token", "sk-1234567890abcdef", "hunter2", "abc123"):
            self.assertNotIn(secret, blob)
        self.assertIn("[REDACTED]", blob)
        self.assertIn("safe", blob)

    def test_query_events_filters_and_paginates(self):
        self.seed_events()
        page = self.store.query_events(
            self.run_id, category="model", include_payload=False
        )
        self.assertEqual(
            {event["event"] for event in page},
            {"model_request_completed", "model_retry"},
        )
        self.assertTrue(all(event["payload"] is None for event in page))

        errors = self.store.query_events(self.run_id, errors_only=True)
        self.assertEqual([event["event"] for event in errors], ["tool_permission_denied"])
        self.assertEqual(self.store.count_events(self.run_id, errors_only=True), 1)

        first = self.store.query_events(self.run_id, limit=2, offset=0)
        second = self.store.query_events(self.run_id, limit=2, offset=2)
        self.assertEqual([event["sequence"] for event in first], [1, 2])
        self.assertEqual([event["sequence"] for event in second], [3, 4])


class ReplayServiceTest(ReplayFixture):
    def test_timeline_orders_events_and_reports_pagination(self):
        self.seed_events()
        with ReplayService(self.db_path) as service:
            timeline = service.timeline(self.run_id, limit=2)
        self.assertIsNotNone(timeline)
        self.assertEqual(timeline["run"]["run_id"], self.run_id)
        self.assertEqual(
            [event["sequence"] for event in timeline["events"]], [1, 2]
        )
        self.assertEqual(timeline["pagination"]["total"], 5)
        self.assertTrue(timeline["pagination"]["has_more"])

        with ReplayService(self.db_path) as service:
            last = service.timeline(self.run_id, limit=2, offset=4)
        self.assertEqual([event["sequence"] for event in last["events"]], [5])
        self.assertFalse(last["pagination"]["has_more"])

    def test_metadata_detail_omits_payloads(self):
        self.seed_events()
        with ReplayService(self.db_path) as service:
            page = service.events(self.run_id)
        model = next(
            event
            for event in page["events"]
            if event["event"] == "model_request_completed"
        )
        self.assertIsNone(model["payload"])
        self.assertTrue(model["has_payload"])
        self.assertIn("usage", model["payload_keys"])
        self.assertIn("redacted", DETAIL_LEVELS)

        with ReplayService(self.db_path) as service:
            detailed = service.events(self.run_id, detail="redacted")
        model = next(
            event
            for event in detailed["events"]
            if event["event"] == "model_request_completed"
        )
        self.assertEqual(model["payload"]["usage"]["prompt_tokens"], 10)

    def test_filters_agent_category_status_and_errors(self):
        self.seed_events()
        with ReplayService(self.db_path) as service:
            by_agent = service.events(self.run_id, agent="backend_engineer")
            self.assertEqual(len(by_agent["events"]), 1)
            self.assertEqual(by_agent["events"][0]["event"], "tool_permission_denied")

            by_category = service.events(self.run_id, category="tool")
            self.assertEqual(len(by_category["events"]), 1)
            governance = service.events(self.run_id, category="governance")
            self.assertEqual(
                [event["event"] for event in governance["events"]],
                ["tool_permission_denied"],
            )

            by_type = service.events(
                self.run_id, event_type="model_request_completed"
            )
            self.assertEqual(len(by_type["events"]), 1)

            by_status = service.events(self.run_id, status="denied")
            self.assertEqual(len(by_status["events"]), 1)

            errors = service.errors(self.run_id)
            self.assertEqual(errors["total"], 1)
            self.assertEqual(errors["errors"][0]["status"], "denied")

    def test_agents_models_and_tools_aggregates(self):
        self.seed_events()
        with ReplayService(self.db_path) as service:
            agents = service.agents(self.run_id)
            models = service.models(self.run_id)
            tools = service.tools(self.run_id)
        by_agent = {agent["agent_id"]: agent for agent in agents}
        self.assertIn("planner", by_agent)
        self.assertEqual(by_agent["planner"]["model_calls"], 1)
        self.assertEqual(by_agent["backend_engineer"]["failures"], 1)
        self.assertIn("T1", by_agent["frontend_engineer"]["tasks"])

        self.assertEqual(len(models["calls"]), 1)
        summary = models["summary"][0]
        self.assertEqual(summary["model_alias"], "moderate-standard")
        self.assertEqual(summary["total_tokens"], 15)

        tools_summary = {entry["tool"]: entry for entry in tools["summary"]}
        self.assertEqual(tools_summary["files.read"]["completed"], 1)
        self.assertEqual(tools_summary["files.write"]["denied"], 1)

    def test_checkpoints_are_ordered_and_typed(self):
        self.seed_events()
        with ReplayService(self.db_path) as service:
            checkpoints = service.checkpoints(self.run_id)
        self.assertEqual(
            [checkpoint["label"] for checkpoint in checkpoints],
            ["plan accepted", "T1 completed"],
        )
        self.assertEqual(checkpoints[0]["metadata"], {"tasks": 2})
        # Checkpoints are anchored to the event stream; they sort after the five
        # recorded events and keep insertion order.
        self.assertGreater(checkpoints[0]["sequence"], 5)
        self.assertLessEqual(
            checkpoints[0]["sequence"], checkpoints[1]["sequence"]
        )

    def test_stats_counts_categories_failures_and_agents(self):
        self.seed_events()
        with ReplayService(self.db_path) as service:
            stats = service.stats(self.run_id)
        self.assertEqual(stats["events"], 5)
        self.assertEqual(stats["failures"], 1)
        self.assertEqual(stats["model_calls"], 1)
        self.assertEqual(stats["tool_calls"], 1)
        self.assertEqual(stats["agent_count"], 4)
        self.assertEqual(set(stats["by_category"]), set(CATEGORIES))
        self.assertEqual(stats["by_category"]["lifecycle"], 1)

    def test_unknown_and_empty_runs_are_reported_not_invented(self):
        with ReplayService(self.db_path) as service:
            self.assertIsNone(service.timeline("TASK-does-not-exist"))
        snapshot = replay_snapshot(self.db_path, "TASK-does-not-exist")
        self.assertIn("no matching run", snapshot["error"])
        self.assertIsNone(snapshot["timeline"])

        empty = self.store.create_run("empty", self.tmpdir.name, "m", "mock")
        with ReplayService(self.db_path) as service:
            timeline = service.timeline(empty["run_id"])
        self.assertEqual(timeline["events"], [])
        self.assertEqual(timeline["stats"]["events"], 0)
        self.assertEqual(timeline["checkpoints"], [])

    def test_replay_is_read_only_and_never_creates_a_database(self):
        self.seed_events()
        before = os.stat(self.db_path)
        with ReplayService(self.db_path) as service:
            service.timeline(self.run_id)
            service.agents(self.run_id)
            service.models(self.run_id)
            service.tools(self.run_id)
            service.errors(self.run_id)
            service.export_bundle(self.run_id)
        after = os.stat(self.db_path)
        self.assertEqual(before.st_size, after.st_size)
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
        self.assertEqual(self.store.count_events(self.run_id), 5)

        missing = os.path.join(self.tmpdir.name, "missing.db")
        with self.assertRaises(FileNotFoundError):
            ReplayService(missing).runs()
        self.assertFalse(os.path.exists(missing))

    def test_interrupted_run_is_replayable(self):
        self.store.record_event(
            self.run_id, "INFO", "run_started", "started", role="orchestrator"
        )
        self.store.update_run(self.run_id, state=RunState.RUNNING)
        with ReplayService(self.db_path) as service:
            bundle = service.export_bundle(self.run_id)
        self.assertEqual(bundle["run"]["state"], RunState.RUNNING)
        self.assertFalse(bundle["run"]["is_terminal"])
        self.assertEqual(bundle["summary"]["events"], 1)

    def test_export_bundle_contains_sanitized_sections(self):
        self.store.save_plan(self.run_id, self.plan())
        self.seed_events()
        self.store.update_run(self.run_id, state=RunState.RUNNING)
        with ReplayService(self.db_path) as service:
            bundle = service.export_bundle(self.run_id, detail="redacted")
        for key in (
            "bundle_version",
            "generator",
            "generated_at",
            "redaction",
            "run",
            "summary",
            "agents",
            "models",
            "tools",
            "errors",
            "checkpoints",
            "transitions",
            "tasks",
            "events",
            "report",
        ):
            self.assertIn(key, bundle)
        self.assertEqual(bundle["run"]["run_id"], self.run_id)
        self.assertEqual(bundle["redaction"]["payloads"], "included")
        self.assertEqual(len(bundle["tasks"]), 1)
        self.assertEqual(len(bundle["checkpoints"]), 2)
        self.assertTrue(bundle["events"])
        self.assertTrue(bundle["report"]["verdict"])

        with ReplayService(self.db_path) as service:
            metadata = service.export_bundle(self.run_id, detail="metadata")
        self.assertEqual(metadata["redaction"]["detail_level"], "metadata")
        self.assertTrue(
            all(event["payload"] is None for event in metadata["events"])
        )

    def test_export_markdown_and_file(self):
        self.store.save_plan(self.run_id, self.plan())
        self.seed_events()
        with ReplayService(self.db_path) as service:
            markdown = service.export_markdown(self.run_id)
            json_path = os.path.join(self.tmpdir.name, "bundle.json")
            md_path = os.path.join(self.tmpdir.name, "bundle.md")
            written_json = service.export_to_file(self.run_id, json_path)
            written_md = service.export_to_file(
                self.run_id, md_path, fmt="markdown"
            )
        self.assertIn("## Execution timeline", markdown)
        self.assertIn("plan accepted", markdown)
        self.assertIn("tool_permission_denied", markdown)
        self.assertEqual(written_json, json_path)
        self.assertEqual(written_md, md_path)
        with open(json_path, encoding="utf-8") as handle:
            loaded = json.load(handle)
        self.assertEqual(loaded["run"]["run_id"], self.run_id)
        with open(md_path, encoding="utf-8") as handle:
            self.assertIn("## Checkpoints", handle.read())

        with self.assertRaises(ValueError):
            with ReplayService(self.db_path) as service:
                service.export_to_file(self.run_id, json_path, fmt="xml")

    def test_export_filename_is_sanitized(self):
        name = export_filename("TASK-1/../weird id", "md")
        self.assertTrue(name.startswith("aapkamittar-"))
        self.assertTrue(name.endswith(".md"))
        self.assertNotIn("/", name)
        self.assertNotIn(" ", name)


class LegacyDatabaseTest(unittest.TestCase):
    """A schema-v1 database must remain readable before migration runs."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "legacy.db")
        connection = sqlite3.connect(self.db_path)
        connection.executescript(
            """
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                task TEXT NOT NULL,
                workspace TEXT NOT NULL,
                manifest_path TEXT NOT NULL,
                model_backend TEXT NOT NULL,
                state TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                analysis_json TEXT,
                plan_json TEXT,
                context_json TEXT,
                final_report TEXT,
                error_json TEXT,
                round INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                level TEXT NOT NULL,
                event TEXT NOT NULL,
                role TEXT,
                task_id TEXT,
                message TEXT NOT NULL,
                data_json TEXT
            );
            INSERT INTO runs VALUES (
                'TASK-LEGACY', 'old task', '/tmp', 'manifest.json', 'mock',
                'COMPLETED', '2026-01-01T00:00:00+00:00',
                '2026-01-01T00:01:00+00:00', 0, NULL, NULL, NULL, NULL, NULL, 0
            );
            INSERT INTO events(run_id, ts, level, event, role, task_id, message, data_json)
            VALUES
                ('TASK-LEGACY', '2026-01-01T00:00:01+00:00', 'INFO', 'run_started',
                 'orchestrator', NULL, 'started', NULL),
                ('TASK-LEGACY', '2026-01-01T00:00:02+00:00', 'INFO', 'model_call',
                 'planner', 'T1', 'called', '{"ok": true, "model_alias": "mock"}'),
                ('TASK-LEGACY', '2026-01-01T00:00:03+00:00', 'ERROR', 'tool_denied',
                 'backend_engineer', 'T2', 'denied', NULL);
            """
        )
        connection.commit()
        connection.close()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_legacy_rows_are_classified_and_ordered(self):
        with ReplayService(self.db_path) as service:
            timeline = service.timeline("TASK-LEGACY")
            detailed = service.events(
                "TASK-LEGACY", detail="redacted"
            )
        self.assertIsNotNone(timeline)
        events = timeline["events"]
        self.assertEqual([event["id"] for event in events], [1, 2, 3])
        self.assertEqual(
            [event["category"] for event in events],
            ["lifecycle", "model", "tool"],
        )
        self.assertEqual(events[2]["status"], "denied")
        # The timeline is metadata-only by default; payloads are opt-in.
        self.assertIsNone(events[1]["payload"])
        self.assertEqual(
            detailed["events"][1]["payload"]["model_alias"], "mock"
        )
        self.assertEqual(timeline["checkpoints"], [])

    def test_legacy_errors_and_models_aggregate(self):
        with ReplayService(self.db_path) as service:
            errors = service.errors("TASK-LEGACY")
            models = service.models("TASK-LEGACY")
            stats = service.stats("TASK-LEGACY")
        self.assertEqual(errors["total"], 1)
        self.assertEqual(models["calls"][0]["model_alias"], "mock")
        self.assertEqual(stats["model_calls"], 1)
        self.assertEqual(stats["failures"], 1)

    def test_legacy_filters_use_python_fallback(self):
        with ReplayService(self.db_path) as service:
            page = service.events("TASK-LEGACY", agent="planner")
            filtered = service.events("TASK-LEGACY", errors_only=True)
        self.assertEqual([event["event"] for event in page["events"]], ["model_call"])
        self.assertEqual(
            [event["event"] for event in filtered["events"]], ["tool_denied"]
        )


if __name__ == "__main__":
    unittest.main()
