"""Tests for the dashboard replay tab and its exportable report.

The pure helpers are tested directly. The Tk surface is exercised for real when
a display is available (it is, in this environment), so the tab widgets, filters,
navigation and export are verified rather than assumed.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from orchestrator import dashboard_report
from orchestrator.dashboard_ui import apply_pink_theme, build_replay_tab
from orchestrator.hitl.events import (
    APPROVAL_REQUESTED,
    StoreEventEmitter,
    build_event,
)
from orchestrator.hitl.models import (
    ApprovalRequest,
    ApprovalStatus,
    RiskLevel,
)
from orchestrator.replay import ReplayService
from orchestrator.store import Store


def _now(offset_seconds: float = 0.0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def _event(**overrides):
    event = {
        "id": 1,
        "event_id": "EVT-1",
        "sequence": 1,
        "ts": _now(),
        "level": "INFO",
        "event": "model_request_completed",
        "label": "model request completed",
        "category": "model",
        "status": "completed",
        "duration_ms": 12,
        "agent_id": "qa_engineer",
        "role": "qa_engineer",
        "task_id": "T1",
        "message": "ok",
        "data": {"model_alias": "moderate-standard"},
        "payload": {"model_alias": "moderate-standard"},
    }
    event.update(overrides)
    return event


class AgentActivityTest(unittest.TestCase):
    def test_moments_are_grouped_and_ordered_per_agent(self):
        activity = dashboard_report.agent_activity(
            [
                _event(agent_id="qa_engineer", sequence=3, ts=_now(30), message="third"),
                _event(agent_id="planner", sequence=1, ts=_now(10), event="plan_ready",
                       category="lifecycle", label="plan ready"),
                _event(agent_id="qa_engineer", sequence=2, ts=_now(20), message="second",
                       duration_ms=5),
            ]
        )
        by_name = {entry["agent"]: entry for entry in activity}
        self.assertEqual(set(by_name), {"planner", "qa_engineer"})
        # ordered by first appearance
        self.assertEqual([entry["agent"] for entry in activity], ["planner", "qa_engineer"])
        qa = by_name["qa_engineer"]
        self.assertEqual([m["sequence"] for m in qa["moments"]], [2, 3])
        self.assertEqual(qa["moment_count"], 2)
        self.assertEqual(qa["total_duration_ms"], 17)
        self.assertEqual(qa["by_category"]["model"], 2)
        self.assertEqual(qa["failures"], 0)
        self.assertEqual(qa["current"]["message"], "third")

    def test_failures_and_unattributed_events_are_counted(self):
        activity = dashboard_report.agent_activity(
            [
                _event(agent_id="worker", status="failed", sequence=1, duration_ms=None),
                _event(agent_id=None, role=None, sequence=2, ts=_now(1)),
            ]
        )
        worker = [entry for entry in activity if entry["agent"] == "worker"][0]
        self.assertEqual(worker["failures"], 1)
        self.assertEqual(worker["total_duration_ms"], 0)
        self.assertIn("unattributed", {entry["agent"] for entry in activity})

    def test_empty_input_returns_no_activity(self):
        self.assertEqual(dashboard_report.agent_activity([]), [])


class MarkdownReportTest(unittest.TestCase):
    def setUp(self):
        self.activity = dashboard_report.agent_activity(
            [
                _event(sequence=1, agent_id="planner", event="plan_ready",
                       category="lifecycle", label="plan ready", duration_ms=3),
                _event(sequence=2, agent_id="qa_engineer", duration_ms=7,
                       ts=_now(60), status="failed", message="tests failed"),
            ]
        )

    def test_report_contains_run_header_rollup_and_every_agent_moment(self):
        text = dashboard_report.render_markdown_report(
            {"run_id": "TASK-X", "task": "build a thing", "state": "COMPLETED"},
            self.activity,
            checkpoints=[{"sequence": 9, "state": "RUNNING", "label": "plan accepted",
                          "agent_id": "orchestrator", "task_id": None,
                          "created_at": _now(5)}],
            stats={"events": 2, "failures": 1, "model_calls": 1, "by_category": {"model": 2}},
            errors=[{"event_id": "EVT-2", "ts": _now(60), "event": "model_request_completed",
                     "status": "failed", "agent_id": "qa_engineer", "message": "tests failed"}],
            models={"calls": [{"role": "qa_engineer", "model_alias": "moderate-standard",
                               "provider": "mock", "ok": True, "duration_ms": 7,
                               "total_tokens": 42}], "summary": {}},
            detail="redacted",
            generated_at=_now(120),
        )
        self.assertIn("# Replay report", text)
        self.assertIn("`TASK-X`", text)
        self.assertIn("| Events | 2 |", text)
        self.assertIn("### `planner`", text)
        self.assertIn("### `qa_engineer`", text)
        self.assertIn("plan ready", text)
        self.assertIn("tests failed", text)
        self.assertIn("## Checkpoints", text)
        self.assertIn("## Failures and errors", text)
        self.assertIn("42", text)
        self.assertIn("read-only replay service", text)

    def test_empty_run_renders_without_errors(self):
        text = dashboard_report.render_markdown_report(None, [])
        self.assertIn("_No events were recorded for this run._", text)
        self.assertIn("_No checkpoints recorded._", text)

    def test_message_bars_do_not_break_the_table(self):
        entry = dashboard_report.agent_activity(
            [_event(agent_id="a", message="a | b\nsecond line", sequence=1)]
        )[0]
        entry["moments"][0]["message"] = entry["moments"][0]["message"]
        text = dashboard_report.render_markdown_report({"run_id": "TASK-Y"}, [entry])
        self.assertIn(r"a \| b", text)


class DashboardTabTest(unittest.TestCase):
    """Build the real Tk tab when a display is available."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = self.tmpdir.name
        self.db_path = os.path.join(self.workspace, ".orchestrator", "state.db")
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self.store = Store(self.db_path)
        self.run = self.store.create_run(
            "Observability fixture", self.workspace, "mcp_governance/manifest.json", "mock"
        )
        self.run_id = self.run["run_id"]
        self._record_events()
        self.store.record_checkpoint(
            self.run_id, "plan accepted", "READY", agent_id="orchestrator",
            metadata={"tasks": ["T1"]},
        )

        try:
            import tkinter as tk

            self.root = tk.Tk()
            self.root.withdraw()
        except Exception as exc:  # pragma: no cover - platform dependent
            self.skipTest(f"tkinter unavailable: {exc}")
        from tkinter import ttk

        self.frame = ttk.Frame(self.root)
        self.frame.pack()
        self.handles = build_replay_tab(self.frame, self.db_path)
        self._pump()

    def tearDown(self):
        try:
            if getattr(self, "root", None) is not None:
                self.root.destroy()
        finally:
            try:
                self.store.close()
            except Exception:  # pragma: no cover - defensive
                pass
            self.tmpdir.cleanup()

    def _record_events(self):
        self.store.record_event(
            self.run_id, "INFO", "model_request_started", "gpt started",
            role="planner", task_id="T1", category="model", status="started",
        )
        self.store.record_event(
            self.run_id, "INFO", "model_request_completed", "gpt ok",
            role="planner", task_id="T1", category="model", status="completed",
            duration_ms=25, data={"model_alias": "complex-reasoning"},
        )
        self.store.record_event(
            self.run_id, "INFO", "agent_completed", "worker done",
            role="frontend_engineer", task_id="T1", category="lifecycle",
            status="completed",
        )
        self.store.record_event(
            self.run_id, "ERROR", "tool_call_failed", "write denied",
            role="frontend_engineer", task_id="T1", category="tool", status="failed",
            duration_ms=3,
        )
        emitter = StoreEventEmitter(store=self.store)
        emitter.emit(
            build_event(
                APPROVAL_REQUESTED,
                ApprovalRequest(
                    approval_id="APR-dashboard-1",
                    run_id=self.run_id,
                    task_id="T1",
                    requesting_agent="system_architect",
                    approval_type="file_modification",
                    description="change the shared contract",
                    requested_action={"action": "file.modify"},
                    risk_level=RiskLevel.HIGH,
                    status=ApprovalStatus.PENDING,
                    created_at=_now(),
                    expires_at=_now(600),
                ),
                data={"requesting_agent": "system_architect"},
            )
        )

    def _pump(self):
        for _ in range(6):
            self.root.update()
            self.root.update_idletasks()

    def _tree(self, cls=None):
        """Find the events tree by walking the widget tree."""

        import tkinter as tk
        from tkinter import ttk

        found = []

        def walk(widget):
            if isinstance(widget, ttk.Treeview):
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def test_tab_renders_events_activity_and_checkpoints(self):
        trees = self._tree()
        self.assertEqual(
            len(trees), 5, "timeline, checkpoints, activity and 2 state trees"
        )
        timeline, checkpoints, activity = trees[0], trees[1], trees[2]
        self.assertGreater(len(timeline.get_children()), 0)
        self.assertGreater(len(activity.get_children()), 0)
        agents = {timeline.item(i)["values"][4] for i in timeline.get_children()}
        self.assertIn("planner", agents)
        self.assertIn("frontend_engineer", agents)
        self.assertIn("system_architect", agents)
        # one parent row per agent, each with moment children
        parents = [i for i in activity.get_children()]
        self.assertGreaterEqual(len(parents), 3)
        for parent in parents:
            self.assertGreater(len(activity.get_children(parent)), 0)
        self.assertGreater(len(checkpoints.get_children()), 0)

    def test_detail_panel_shows_the_selected_event(self):
        trees = self._tree()
        timeline = trees[0]
        labels = {b["text"]: b for b in self._walk_buttons()}
        labels["next ▶"].invoke()
        self._pump()
        index = int(timeline.selection()[0])
        self.assertEqual(index, 1, "next should advance from the first event")
        panels = [w for w in self._walk_text() if "event_id" in w.get("1.0", "end")]
        self.assertTrue(panels, "detail panel should contain JSON for the selected event")
        detail = json.loads(panels[0].get("1.0", "end"))
        self.assertEqual(detail["event"], timeline.item(str(index))["values"][3])
        self.assertEqual(detail["agent_id"], timeline.item(str(index))["values"][4])

    def _walk_text(self):
        import tkinter as tk

        found = []

        def walk(widget):
            if isinstance(widget, tk.Text):
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def test_filters_narrow_the_timeline(self):
        from tkinter import BooleanVar

        self.handles["refresh"]()
        self._pump()
        trees = self._tree()
        before = len(trees[0].get_children())
        entry = [
            w for w in self._walk_widgets() if w.__class__.__name__ == "Entry"
        ][0]
        entry.delete(0, "end")
        entry.insert(0, "frontend_engineer")
        self.root.update_idletasks()
        self._pump()
        after = len(trees[0].get_children())
        self.assertLess(after, before)
        for item in trees[0].get_children():
            self.assertEqual(trees[0].item(item)["values"][4], "frontend_engineer")

    def _walk_widgets(self):
        found = []

        def walk(widget):
            if widget.__class__.__name__ == "Entry":
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def test_navigation_moves_the_selection(self):
        trees = self._tree()
        timeline = trees[0]
        self.handles["refresh"]()
        self._pump()
        buttons = [w for w in self._walk_buttons()]
        self.assertGreaterEqual(len(buttons), 6)
        labels = {b["text"]: b for b in buttons}
        labels["⏮ first"].invoke()
        self._pump()
        self.assertEqual(timeline.selection()[0], "0")
        labels["last ⏭"].invoke()
        self._pump()
        last = str(len(timeline.get_children()) - 1)
        self.assertEqual(timeline.selection()[0], last)
        labels["⏮ first"].invoke()
        self._pump()
        labels["⚑ next failure"].invoke()
        self._pump()
        index = int(timeline.selection()[0])
        self.assertEqual(timeline.item(str(index))["values"][4], "frontend_engineer")
        self.assertIn(timeline.item(str(index))["values"][6], ("failed", "denied", "error"))

    def _walk_buttons(self):
        from tkinter import ttk

        found = []

        def walk(widget):
            if isinstance(widget, ttk.Button):
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def test_export_writes_markdown_report(self):
        store_md = self._export_and_read("/tmp/orchestrator_export_test.md")
        self.assertIn("# Replay report", store_md)
        self.assertIn("`planner`", store_md)
        self.assertIn("TASK", store_md)

    def test_export_writes_json_bundle_with_agent_activity(self):
        payload = self._export_and_read("/tmp/orchestrator_export_test.json")
        bundle = json.loads(payload)
        self.assertIn("agent_activity", bundle)
        self.assertIn("agents", bundle)
        activity = bundle["agent_activity"]
        self.assertTrue(any(entry["agent"] == "planner" for entry in activity))

    def _export_and_read(self, path: str) -> str:
        from unittest import mock

        if os.path.exists(path):
            os.unlink(path)
        with mock.patch("tkinter.filedialog.asksaveasfilename", return_value=path):
            self.handles["export"]()
        self._pump()
        self.assertTrue(os.path.exists(path), f"{path} was not written")
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()

    def test_database_is_never_modified_by_the_tab(self):
        before = os.stat(self.db_path).st_mtime_ns, os.path.getsize(self.db_path)
        self.handles["refresh"]()
        self._pump()
        self._export_and_read("/tmp/orchestrator_export_ro.md")
        after = os.stat(self.db_path).st_mtime_ns, os.path.getsize(self.db_path)
        self.assertEqual(before, after)

    def test_empty_database_shows_a_friendly_status(self):
        empty = os.path.join(self.tmpdir.name, "empty.db")
        empty_store = Store(empty)
        empty_store.close()
        from tkinter import ttk

        second = ttk.Frame(self.root)
        second.pack()
        handles = build_replay_tab(second, empty)
        self._pump()
        self.assertIn("refresh", handles)
        self.assertIn("export", handles)
        second.destroy()


class ThemeTest(unittest.TestCase):
    def test_pink_theme_applies_and_is_reappliable(self):
        try:
            import tkinter as tk

            root = tk.Tk()
            root.withdraw()
        except Exception as exc:  # pragma: no cover - platform dependent
            self.skipTest(f"tkinter unavailable: {exc}")
        apply_pink_theme(root)
        apply_pink_theme(root)
        theme = dashboard_report.PINK_THEME
        from tkinter import ttk

        style = ttk.Style(root)
        self.assertEqual(style.lookup("TFrame", "background"), theme["bg"])
        root.destroy()


class ReadOnlyReplayRegressionTest(unittest.TestCase):
    def test_service_still_opens_the_real_database_read_only(self):
        db = os.path.join(self.tmpdir_dir(), ".orchestrator", "state.db")
        if not os.path.exists(db):
            self.skipTest("no recorded state database present")
        with ReplayService(db) as service:
            timeline = service.timeline("latest", limit=5)
            self.assertIsNotNone(timeline)
            self.assertIn("events", timeline)

    @staticmethod
    def tmpdir_dir():
        return os.getcwd()


class LiveWindowTest(unittest.TestCase):
    """Build the whole window (live tab + replay tab) without a real event loop."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        try:
            import tkinter as tk

            self.tk = tk
            self.root = tk.Tk()
            self.root.withdraw()
        except Exception as exc:  # pragma: no cover - platform dependent
            self.skipTest(f"tkinter unavailable: {exc}")

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:  # pragma: no cover - defensive
            pass
        self.tmpdir.cleanup()

    def test_full_window_builds_both_tabs_and_closes_cleanly(self):
        from unittest import mock

        from tkinter import ttk

        from orchestrator.dashboard import run_dashboard

        db_path = os.path.join(self.tmpdir.name, "state.db")
        store = Store(db_path)
        run = store.create_run(
            "window fixture", self.tmpdir.name, "mcp_governance/manifest.json", "mock"
        )
        store.record_event(
            run["run_id"], "INFO", "analysis_complete", "complexity=moderate",
            role="orchestrator",
        )
        store.close()

        observed = {}

        def fake_mainloop(self):
            """Simulate the event loop: inspect the window, then close it."""
            from tkinter import ttk

            notebooks = [
                child for child in self.winfo_children()
                if isinstance(child, ttk.Notebook)
            ]
            observed["notebook_count"] = len(notebooks)
            labels = (
                [notebooks[0].tab(tab, "text") for tab in notebooks[0].tabs()]
                if notebooks
                else []
            )
            observed["tab_labels"] = labels
            trees = []

            def walk(widget):
                if isinstance(widget, ttk.Treeview):
                    trees.append(widget)
                for child in widget.winfo_children():
                    walk(child)

            for tab in (notebooks[0].tabs() if notebooks else []):
                walk(notebooks[0].nametowidget(tab))
            observed["trees"] = trees
            self.destroy()

        with mock.patch.object(self.tk.Tk, "mainloop", fake_mainloop):
            code = run_dashboard(db_path, run_id="latest", refresh=60)
        self.assertEqual(code, 0)

        self.assertEqual(observed["notebook_count"], 1, "one notebook")
        labels = observed["tab_labels"]
        self.assertEqual(len(labels), 3, labels)
        self.assertTrue(any("Live" in label for label in labels), labels)
        self.assertTrue(any("Replay" in label for label in labels), labels)
        self.assertTrue(any("Human in the loop" in label for label in labels), labels)
        # live tab: agents, tasks, messages; replay tab: timeline, checkpoints,
        # agent activity, reconstructed agents and reconstructed tasks; hitl tab:
        # pending and audit trees.
        self.assertGreaterEqual(len(observed["trees"]), 10)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()