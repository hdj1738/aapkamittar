"""Tests for the Agent Flow graph, the File Activity explorer and the run report."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest

from orchestrator import agent_flow, file_activity
from orchestrator.run_report import build_report, report_path, write_report
from orchestrator.store import Store


def _event(**overrides):
    event = {
        "id": 1,
        "event_id": "EVT-1",
        "sequence": 1,
        "ts": "2026-11-30T10:00:00+00:00",
        "level": "INFO",
        "event": "model_request_completed",
        "label": "model request completed",
        "category": "model",
        "status": "completed",
        "duration_ms": 12,
        "agent_id": "qa_engineer",
        "role": "qa_engineer",
        "task_id": None,
        "correlation_id": None,
        "message": "done",
        "payload": {},
        "data": {},
    }
    event.update(overrides)
    return event


# --------------------------------------------------------------------- graph data


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.events = [
            _event(id=1, event_id="EVT-1", sequence=1, event="run_started",
                   category="lifecycle", agent_id="orchestrator"),
            _event(id=2, event_id="EVT-2", sequence=2, event="agent_started",
                   category="lifecycle", agent_id="frontend_engineer", task_id="T1"),
            _event(id=3, event_id="EVT-3", sequence=3, event="agent_completed",
                   category="lifecycle", agent_id="frontend_engineer", task_id="T1"),
            _event(id=4, event_id="EVT-4", sequence=4, event="worker_handoff",
                   category="lifecycle", agent_id="frontend_engineer", task_id="T1"),
            _event(id=5, event_id="EVT-5", sequence=5, event="review_decision",
                   category="lifecycle", agent_id="qa_engineer", task_id="T1",
                   message="review received for qa_engineer"),
            _event(id=6, event_id="EVT-6", sequence=6, event="run_completed",
                   category="lifecycle", agent_id="orchestrator"),
        ]
        self.subtasks = [
            {
                "task_id": "T1",
                "role": "frontend_engineer",
                "state": "COMPLETED",
                "attempts": 1,
                "rework": 0,
                "decision": "ACCEPT",
                "scope": ["src/components"],
                "acceptance_criteria": ["Counter.tsx exists"],
                "dependencies": [],
            },
            {
                "task_id": "T2",
                "role": "backend_engineer",
                "state": "FAILED",
                "attempts": 2,
                "rework": 1,
                "decision": None,
                "scope": ["src/api"],
                "acceptance_criteria": [],
                "dependencies": ["T1"],
            },
        ]

    def test_nodes_cover_agents_and_subtasks(self):
        graph = agent_flow.build_graph(self.events, subtasks=self.subtasks)
        kinds = {(node["kind"], node["key"]) for node in graph["nodes"]}
        self.assertIn(("agent", "qa_engineer"), kinds)
        self.assertIn(("agent", "frontend_engineer"), kinds)
        self.assertIn(("task", "T1"), kinds)
        self.assertIn(("task", "T2"), kinds)
        self.assertEqual(graph["stats"]["agents"], 4)
        self.assertEqual(graph["stats"]["tasks"], 2)
        self.assertEqual(graph["stats"]["completed_tasks"], 1)
        self.assertEqual(graph["stats"]["failed_tasks"], 1)

    def test_dependencies_and_ownership_edges_are_recorded(self):
        graph = agent_flow.build_graph(self.events, subtasks=self.subtasks)
        relations = sorted(edge["relation"] for edge in graph["edges"])
        self.assertIn("depends on", relations)
        self.assertIn("owns", relations)
        depends = [
            edge for edge in graph["edges"] if edge["relation"] == "depends on"
        ][0]
        self.assertEqual(depends["source"], "task:T1")
        self.assertEqual(depends["target"], "task:T2")

    def test_agent_to_task_edges_come_from_events(self):
        graph = agent_flow.build_graph(self.events)
        started = [
            edge for edge in graph["edges"]
            if edge["relation"] == "started"
        ]
        self.assertEqual(started[0]["source"], "agent:frontend_engineer")
        self.assertEqual(started[0]["target"], "task:T1")
        self.assertEqual(started[0]["event"], "agent_started")

    def test_no_relationship_means_no_edge(self):
        graph = agent_flow.build_graph(
            [_event(event="run_started", agent_id="orchestrator")]
        )
        self.assertEqual(graph["edges"], [])
        self.assertEqual(graph["stats"]["agents"], 1)
        self.assertEqual(graph["stats"]["tasks"], 0)

    def test_missing_subtasks_do_not_crash(self):
        graph = agent_flow.build_graph(self.events, subtasks=[])
        self.assertTrue(graph["nodes"])
        self.assertEqual(graph["stats"]["tasks"], 1)

    def test_friendly_names_change_labels_only(self):
        graph = agent_flow.build_graph(
            self.events, names={"frontend_engineer": "Priya"}
        )
        node = [n for n in graph["nodes"] if n["key"] == "frontend_engineer"][0]
        self.assertEqual(node["label"], "Priya")
        self.assertEqual(node["id"], "agent:frontend_engineer")

    def test_graph_rows_are_renderable(self):
        graph = agent_flow.build_graph(self.events, subtasks=self.subtasks)
        rows = agent_flow.graph_rows(graph)
        self.assertGreaterEqual(len(rows), 5)
        self.assertTrue(all(len(row) == 4 for row in rows))


# ------------------------------------------------------------------ file activity


class FileActivityEventsTest(unittest.TestCase):
    def test_file_actions_come_from_recorded_events(self):
        events = [
            _event(id=1, event_id="EVT-1", sequence=1, event="permission_check",
                   category="governance", agent_id="frontend_engineer",
                   payload={"method": "files.read", "path": "AGENTS.md"}),
            _event(id=2, event_id="EVT-2", sequence=2, event="tool_call_started",
                   category="tool", agent_id="frontend_engineer",
                   payload={"method": "files.create",
                            "path": "src/components/Counter.tsx"}),
            _event(id=3, event_id="EVT-3", sequence=3, event="tool_call_completed",
                   category="tool", agent_id="frontend_engineer",
                   payload={"method": "files.create",
                            "path": "src/components/Counter.tsx", "bytes": 40,
                            "created": True}),
            _event(id=4, event_id="EVT-4", sequence=4, event="tool_call_failed",
                   category="tool", agent_id="frontend_engineer", status="denied",
                   payload={"method": "files.write", "path": "src/api/x.ts",
                            "reason": "role may not write there"}),
            _event(id=5, event_id="EVT-5", sequence=5,
                   event="model_request_completed", payload={"model_alias": "x"}),
        ]
        rows = file_activity.from_events(events)
        self.assertEqual(len(rows), 4)
        by_action = {row["action"]: row for row in rows}
        self.assertIn("read", by_action)
        self.assertIn("created", by_action)
        denied = [row for row in rows if row["status"] == "denied"]
        self.assertEqual(len(denied), 1)
        self.assertEqual(denied[0]["path"], "src/api/x.ts")
        self.assertIn("role may not write there", str(denied[0]["reason"]))
        self.assertTrue(all(row["source"] == file_activity.RECORDED for row in rows))

    def test_events_without_paths_are_not_file_activity(self):
        rows = file_activity.from_events(
            [
                _event(event="tool_call_completed", payload={"tool": "run_tests",
                                                             "command": "ls"}),
                _event(event="permission_check", payload={"method": "tests.run"}),
            ]
        )
        self.assertEqual(rows, [])

    def test_path_filter_counts_as_filtering_not_invention(self):
        events = [
            _event(id=1, event_id="EVT-1", sequence=1, event="tool_call_started",
                   payload={"path": "src/components/Counter.tsx"}),
            _event(id=2, event_id="EVT-2", sequence=2, event="tool_call_started",
                   payload={"path": "README.md"}),
        ]
        rows = file_activity.from_events(events, path_prefix="src/")
        self.assertEqual([row["path"] for row in rows], ["src/components/Counter.tsx"])

    def test_subtask_files_modified_are_labelled_as_recorded(self):
        rows = file_activity.from_subtasks(
            [
                {"task_id": "T1", "role": "frontend_engineer",
                 "files_modified": ["src/components/Counter.tsx"],
                 "updated_at": "2026-11-30T10:00:00+00:00"},
                {"task_id": "T2", "role": "backend_engineer"},
            ]
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], file_activity.RECORDED)
        self.assertEqual(rows[0]["agent"], "frontend_engineer")

    def test_summary_counts_actions_agents_and_paths(self):
        rows = file_activity.from_events(
            [
                _event(id=1, event_id="EVT-1", sequence=1, event="tool_call_started",
                       agent_id="a", payload={"method": "files.create",
                                              "path": "src/a.ts"}),
                _event(id=2, event_id="EVT-2", sequence=2, event="tool_call_started",
                       agent_id="a", status="denied",
                       payload={"method": "files.write", "path": "src/b.ts"}),
                _event(id=3, event_id="EVT-3", sequence=3, event="tool_call_started",
                       agent_id="b", payload={"method": "files.create",
                                              "path": "src/c.ts"}),
            ]
        )
        summary = file_activity.summarise(rows)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["denied"], 1)
        self.assertEqual(summary["agents"]["a"], 2)
        self.assertEqual(len(summary["paths"]), 3)


class FileActivityGitTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmpdir.name, "repo")
        os.makedirs(self.repo)
        commands = [
            ["git", "init", "-q"],
            ["git", "config", "user.email", "t@example.invalid"],
            ["git", "config", "user.name", "tester"],
        ]
        for command in commands:
            subprocess.run(command, cwd=self.repo, check=False,
                           capture_output=True)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write(self, path: str, content: str, message: str) -> None:
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as handle:
            handle.write(content)
        subprocess.run(["git", "add", "--", path], cwd=self.repo, check=False,
                       capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", message], cwd=self.repo,
                       check=False, capture_output=True)

    def test_repository_detection(self):
        self.assertTrue(file_activity.is_repository(self.repo))
        self.assertFalse(file_activity.is_repository(self.tmpdir.name))
        self.assertFalse(file_activity.is_repository(None))

    def test_commits_for_paths_are_labelled_as_git(self):
        self._write("src/app.ts", "console.log(1)\n", "first")
        self._write("src/app.ts", "console.log(2)\n", "second")
        rows = file_activity.commits_for_paths(["src/app.ts"], workspace=self.repo)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["source"] == file_activity.GIT for row in rows))
        self.assertIn("second", rows[0]["subject"])

    def test_unknown_path_has_no_commit_rows(self):
        self._write("src/app.ts", "x\n", "only")
        rows = file_activity.commits_for_paths(["nope.ts"], workspace=self.repo)
        self.assertEqual(rows, [])

    def test_diff_for_a_changed_file_is_available(self):
        self._write("src/app.ts", "one\n", "first")
        self._write("src/app.ts", "two\n", "second")
        with open(os.path.join(self.repo, "src/app.ts"), "w", encoding="utf-8") as handle:
            handle.write("three\n")
        diff = file_activity.diff_for_path("src/app.ts", workspace=self.repo)
        self.assertTrue(diff["available"])
        self.assertIn("three", diff["diff"])

    def test_diff_for_an_unchanged_file_says_so(self):
        self._write("src/app.ts", "one\n", "first")
        diff = file_activity.diff_for_path("src/app.ts", workspace=self.repo)
        self.assertFalse(diff["available"])
        self.assertIn("no uncommitted changes", diff["reason"])

    def test_no_repository_returns_a_reason_not_a_crash(self):
        diff = file_activity.diff_for_path("x.ts", workspace=self.tmpdir.name)
        self.assertFalse(diff["available"])
        self.assertEqual(diff["reason"], "no repository")
        self.assertEqual(
            file_activity.commits_for_paths(["x.ts"], workspace=self.tmpdir.name), []
        )


# ------------------------------------------------------------------- run report


class RunReportTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmpdir.name, "state")
        self.workspace = os.path.join(self.tmpdir.name, "ws")
        os.makedirs(self.state_dir)
        os.makedirs(self.workspace)
        self.db = os.path.join(self.state_dir, "state.db")
        self.store = Store(self.db)
        self.run = self.store.create_run(
            "Build a small cat website with two agents and a footer cat",
            self.workspace,
            "mcp_governance/manifest.json",
            "mock",
        )
        for name, agent, task, status, category in (
            ("run_started", "orchestrator", None, "started", "lifecycle"),
            ("analysis_complete", "orchestrator", None, "completed", "lifecycle"),
            ("model_request_started", "task_planner", None, "started", "model"),
            ("model_request_completed", "task_planner", None, "completed", "model"),
            ("agent_started", "frontend_engineer", "T1", "started", "lifecycle"),
            ("tool_call_started", "frontend_engineer", None, "started", "tool"),
            ("tool_call_completed", "frontend_engineer", None, "completed", "tool"),
            ("review_decision", "qa_engineer", "T1", "completed", "lifecycle"),
            ("agent_completed", "frontend_engineer", "T1", "completed", "lifecycle"),
            ("tool_call_failed", "backend_engineer", None, "failed", "tool"),
            ("run_completed", "orchestrator", None, "completed", "lifecycle"),
        ):
            self.store.record_event(
                self.run["run_id"], "INFO", name, f"{name} message", role=agent,
                task_id=task, category=category, status=status,
                payload={"method": "files.create",
                         "path": "src/components/cat.html", "bytes": 128},
            )
        self.store.record_checkpoint(
            self.run["run_id"], "plan accepted", "READY", agent_id="orchestrator"
        )

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()

    def _sections(self):
        run = self.store.get_run(self.run["run_id"])
        return build_report(
            run,
            subtasks=self.store.subtasks(self.run["run_id"]),
            events=self.store.events(self.run["run_id"], limit=100000),
            task_report={},
            workspace=self.workspace,
        )

    def test_report_contains_every_required_section(self):
        report = self._sections()
        for key in (
            "run", "agents", "flow", "files", "commits", "tests", "errors",
            "retries", "deliverables", "summary", "markdown",
        ):
            self.assertIn(key, report)
        markdown = report["markdown"]
        for heading in (
            "# Run report",
            "## In plain English",
            "## Agents",
            "## What each agent was assigned",
            "## Activity timeline",
            "## Agent flow",
            "## Files",
            "## Commits",
            "## Tests",
            "## Errors",
            "## Retries and recovery",
            "## Deliverables",
        ):
            self.assertIn(heading, markdown, heading)
        self.assertIn("Build a small cat website", markdown)
        self.assertIn("frontend_engineer", markdown)
        self.assertIn("src/components/cat.html", markdown)

    def test_file_rows_are_labelled_recorded(self):
        report = self._sections()
        self.assertTrue(report["files"])
        self.assertTrue(all(row["source"] == "recorded" for row in report["files"]))
        paths = {row["path"] for row in report["files"]}
        self.assertIn("src/components/cat.html", paths)
        agents = {row["agent"] for row in report["files"]}
        self.assertIn("frontend_engineer", agents)

    def test_missing_commits_are_stated_not_implied(self):
        report = self._sections()
        self.assertEqual(report["commits"], [])
        self.assertIn("No commit information was available", report["markdown"])

    def test_plain_english_summary_uses_recorded_numbers_only(self):
        report = self._sections()
        text = "\n".join(report["summary"])
        self.assertIn("You asked for: Build a small cat website", text)
        self.assertIn("agent(s) took part", text)
        self.assertNotIn("probably", text.lower())

    def test_report_is_written_to_the_state_directory(self):
        report = self._sections()
        path = write_report(report, self.state_dir)
        self.assertIsNotNone(path)
        expected = report_path(self.state_dir, self.run["run_id"])
        self.assertEqual(str(path), str(expected))
        self.assertTrue(path.exists())
        written = path.read_text(encoding="utf-8")
        self.assertIn("# Run report", written)
        self.assertIn("frontend_engineer", written)

    def test_friendly_names_appear_without_changing_identity(self):
        run = self.store.get_run(self.run["run_id"])
        with open(os.path.join(self.state_dir, "observer_names.json"), "w",
                  encoding="utf-8") as handle:
            json.dump({"frontend_engineer": "Priya the builder"}, handle)
        report = build_report(
            run,
            subtasks=[],
            events=self.store.events(self.run["run_id"], limit=1000),
            names={"frontend_engineer": "Priya the builder"},
            workspace=self.workspace,
        )
        self.assertIn("Priya the builder", report["markdown"])
        self.assertIn("frontend_engineer", report["markdown"])

    def test_errors_and_retries_are_listed(self):
        report = self._sections()
        self.assertTrue(report["errors"])
        self.assertTrue(
            any(entry["event"] == "tool_call_failed" for entry in report["errors"])
        )

    def test_no_persistence_of_observer_sessions(self):
        before = {name for name in os.listdir(self.state_dir)}
        self._sections()
        write_report(self._sections(), self.state_dir)
        after = {name for name in os.listdir(self.state_dir)}
        new = after - before
        # only the report directory may appear: no observer database file
        self.assertEqual(new, {"reports"}, new)

    def test_unknown_run_id_returns_no_path(self):
        sections = {"run": {"run_id": None}, "markdown": ""}
        self.assertIsNone(write_report(sections, self.state_dir))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()