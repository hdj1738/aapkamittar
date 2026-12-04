"""Tests for the Live Agent Observer: translation, lifecycle, naming, reporting."""

from __future__ import annotations

import os
import tempfile
import unittest
from typing import Optional

from orchestrator import observer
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
        "task_id": "T1",
        "correlation_id": None,
        "message": "moderate-standard (mock) completed",
        "payload": {"model_alias": "moderate-standard"},
        "data": {"model_alias": "moderate-standard"},
    }
    event.update(overrides)
    return event


class DescribeEventTest(unittest.TestCase):
    def test_phrases_do_not_invent_activity(self):
        event = _event(event="agent_started", message="frontend_engineer started T1")
        described = observer.describe_event(event)
        self.assertIn("Started its assigned task", described)
        self.assertIn("T1", described)
        self.assertNotIn("implemented", described)

    def test_unknown_events_are_humanised_not_fabricated(self):
        event = _event(event="totally_new_signal", message="")
        described = observer.describe_event(event)
        self.assertIn("totally new signal", described)
        self.assertEqual(observer.humanise("agent_started"), "agent started")

    def test_failure_status_is_reported(self):
        described = observer.describe_event(
            _event(event="tool_call_failed", status="failed", message="denied")
        )
        self.assertIn("denied", described)

    def test_non_dictionary_events_do_not_crash(self):
        self.assertEqual(observer.describe_event("nonsense"), "unknown activity")
        self.assertEqual(observer.describe_event({}), "unknown activity")


class StatusTest(unittest.TestCase):
    def test_status_comes_from_the_most_recent_meaningful_event(self):
        events = [
            _event(event="plan_ready", sequence=1),
            _event(event="agent_started", sequence=2),
            _event(event="review_decision", sequence=3, agent_id="qa_engineer"),
        ]
        self.assertEqual(observer.status_for_events(events), observer.STATUS_REVIEWING)

    def test_blocked_and_failed_statuses(self):
        self.assertEqual(
            observer.status_for_events([_event(event="agent_blocked")]),
            observer.STATUS_WAITING,
        )
        self.assertEqual(
            observer.status_for_events([_event(event="agent_failed")]),
            observer.STATUS_FAILED,
        )

    def test_no_events_means_not_reported(self):
        self.assertEqual(observer.status_for_events([]), observer.STATUS_UNKNOWN)


class AgentRowsTest(unittest.TestCase):
    def setUp(self):
        self.events = [
            _event(event="run_started", sequence=1, agent_id="orchestrator",
                   task_id=None, category="lifecycle"),
            _event(event="agent_started", sequence=2, task_id="T1",
                   agent_id="frontend_engineer", category="lifecycle"),
            _event(event="agent_completed", sequence=3, task_id="T1",
                   agent_id="frontend_engineer", category="lifecycle"),
            _event(event="run_completed", sequence=4, agent_id="orchestrator",
                   task_id=None, category="lifecycle"),
        ]

    def test_rows_cover_every_agent_and_order_by_first_seen(self):
        rows = observer.agent_rows(self.events)
        self.assertEqual(
            {row["agent"] for row in rows},
            {"orchestrator", "frontend_engineer"},
        )
        staggered = [
            _event(event="run_started", sequence=2, agent_id="orchestrator",
                   ts="2026-11-30T10:00:05+00:00"),
            _event(event="agent_started", sequence=1,
                   agent_id="frontend_engineer", ts="2026-11-30T10:00:01+00:00"),
        ]
        self.assertEqual(
            [row["agent"] for row in observer.agent_rows(staggered)],
            ["frontend_engineer", "orchestrator"],
        )
        by_name = {row["agent"]: row for row in rows}
        self.assertEqual(by_name["frontend_engineer"]["status"], observer.STATUS_COMPLETED)
        self.assertEqual(by_name["frontend_engineer"]["events"], 2)
        self.assertEqual(by_name["orchestrator"]["progress_mode"], "steps")

    def test_subtask_progress_is_used_only_when_subtasks_exist(self):
        subtasks = [
            {"task_id": "T1", "role": "frontend_engineer", "state": "COMPLETED"},
            {"task_id": "T2", "role": "backend_engineer", "state": "PENDING"},
        ]
        rows = observer.agent_rows(self.events, subtasks=subtasks)
        worker = [r for r in rows if r["agent"] == "frontend_engineer"][0]
        self.assertEqual(worker["progress_mode"], "subtasks")
        self.assertEqual(worker["progress_done"], 1)
        self.assertEqual(worker["progress_total"], 2)

    def test_friendly_names_change_the_display_only(self):
        rows = observer.agent_rows(
            self.events, names={"frontend_engineer": "Priya the builder"}
        )
        worker = [r for r in rows if r["agent"] == "frontend_engineer"][0]
        self.assertEqual(worker["display_name"], "Priya the builder")
        self.assertEqual(worker["agent"], "frontend_engineer", "identity is preserved")

    def test_dynamically_delegated_agents_appear(self):
        events = self.events + [
            _event(event="agent_started", sequence=5,
                   agent_id="delegated_reviewer", category="lifecycle"),
        ]
        agents = {row["agent"] for row in observer.agent_rows(events)}
        self.assertIn("delegated_reviewer", agents)

    def test_current_task_and_activity_are_reported_not_guessed(self):
        rows = observer.agent_rows(self.events)
        worker = [r for r in rows if r["agent"] == "frontend_engineer"][0]
        self.assertTrue(worker["activity"].startswith("Finished its assigned task"))
        self.assertIn("T1", worker["activity"])
        self.assertEqual(worker["current_task"], "T1")
        orchestrator = [r for r in rows if r["agent"] == "orchestrator"][0]
        self.assertIsNone(orchestrator["current_task"], "no task was recorded for the orchestrator")

    def test_empty_input_is_safe(self):
        self.assertEqual(observer.agent_rows([]), [])


class RunSummaryTest(unittest.TestCase):
    def test_state_is_taken_from_transitions_and_terminal_events(self):
        events = [
            _event(event="state_transition", message="CREATED -> ANALYZING: start"),
            _event(event="run_completed", message="done"),
        ]
        summary = observer.run_summary(events)
        self.assertEqual(summary["run_state"], "COMPLETED")
        self.assertEqual(summary["events"], 2)

    def test_unknown_run_state_defaults_to_in_progress(self):
        self.assertEqual(observer.run_summary([])["run_state"], "in progress")


class NamingTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmpdir.name, "observer_names.json")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_set_get_and_reset(self):
        naming = observer.AgentNaming(observer.names_path(self.tmpdir.name))
        naming.set("qa_engineer", "Ada")
        self.assertEqual(naming.get("qa_engineer"), "Ada")
        naming.set("qa_engineer", "  ")
        self.assertEqual(naming.get("qa_engineer"), "qa_engineer")

    def test_names_survive_a_new_instance_and_file_is_small(self):
        naming = observer.AgentNaming(observer.names_path(self.tmpdir.name))
        naming.set("planner", "Planner cat")
        reloaded = observer.AgentNaming(observer.names_path(self.tmpdir.name))
        self.assertEqual(reloaded.get("planner"), "Planner cat")
        self.assertLess(os.path.getsize(self.path), 4096)

    def test_a_corrupt_names_file_does_not_crash(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        naming = observer.AgentNaming(observer.names_path(self.tmpdir.name))
        self.assertEqual(naming.get("planner"), "planner")

    def test_names_path_follows_the_state_directory(self):
        self.assertEqual(
            str(observer.names_path("/tmp/x")), "/tmp/x/observer_names.json"
        )


class LifecycleTest(unittest.TestCase):
    """The popup must be single-instance, releasable, and never block a run."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.pid_file = observer.pid_path(self.tmpdir.name)
        self.events: list = []

    def tearDown(self):
        observer.release(self.pid_file)
        self.tmpdir.cleanup()

    def test_claim_and_release(self):
        self.assertTrue(observer.claim(self.pid_file))
        self.assertTrue(observer.is_running(self.pid_file))
        observer.release(self.pid_file)
        self.assertFalse(observer.is_running(self.pid_file))

    def test_second_instance_is_refused_without_killing_the_first(self):
        self.assertTrue(observer.claim(self.pid_file))
        self.assertFalse(observer.claim(self.pid_file))
        self.assertTrue(observer.is_running(self.pid_file))

    def test_a_stale_pid_file_is_reclaimed(self):
        with open(self.pid_file, "w", encoding="utf-8") as handle:
            handle.write("999999")
        self.assertFalse(observer.is_running(self.pid_file))
        self.assertTrue(observer.claim(self.pid_file))

    def test_garbage_pid_file_is_ignored(self):
        with open(self.pid_file, "w", encoding="utf-8") as handle:
            handle.write("not a pid at all")
        self.assertFalse(observer.is_running(self.pid_file))

    def test_launch_never_raises_and_reports_why(self):
        launched, message = observer.launch(
            "/nonexistent/state.db", "TASK-x", state_dir=self.tmpdir.name,
            enabled=False,
        )
        self.assertFalse(launched)
        self.assertIn("disabled", message)

    def test_auto_launch_is_suppressed_inside_a_test_run(self):
        # A suite starts hundreds of runs; each must not pop a real window.
        launched, message = observer.launch(
            os.path.join(self.tmpdir.name, "state.db"),
            "TASK-guard",
            state_dir=self.tmpdir.name,
            popen=lambda *a, **k: self.fail("must not spawn during tests"),
        )
        self.assertFalse(launched)
        self.assertIn("running tests", message)

    def test_launch_with_a_broken_popen_is_not_fatal(self):
        def explode(*args, **kwargs):
            raise OSError("no fork for you")

        launched, message = observer.launch(
            os.path.join(self.tmpdir.name, "state.db"),
            "TASK-y",
            state_dir=self.tmpdir.name,
            enabled=True,
            popen=explode,
        )
        self.assertFalse(launched)
        self.assertIn("OSError", message)

    def test_launch_passes_a_readonly_command(self):
        captured: list = []

        def fake_popen(command, **kwargs):
            captured.append(command)
            return None

        launched, _ = observer.launch(
            os.path.join(self.tmpdir.name, "state.db"),
            "TASK-z",
            workspace="/tmp/ws",
            state_dir=self.tmpdir.name,
            enabled=True,  # explicit: this test checks the command, not auto-launch
            popen=fake_popen,
        )
        self.assertTrue(launched)
        command = captured[0]
        self.assertIn("-m", command)
        self.assertIn("orchestrator", command)
        self.assertIn("observer", command)
        self.assertIn("TASK-z", command)

    def test_the_automatic_popup_asks_the_child_to_retire(self):
        captured: list = []

        def fake_popen(command, **kwargs):
            captured.append(command)
            return None

        launched, _ = observer.launch(
            os.path.join(self.tmpdir.name, "state.db"),
            "TASK-auto",
            state_dir=self.tmpdir.name,
            enabled=True,
            auto_close=True,
            popen=fake_popen,
        )
        self.assertTrue(launched)
        self.assertIn(observer.AUTO_CLOSE_FLAG, captured[0])

    def test_an_operator_popup_is_not_told_to_retire(self):
        captured: list = []

        def fake_popen(command, **kwargs):
            captured.append(command)
            return None

        launched, _ = observer.launch(
            os.path.join(self.tmpdir.name, "state.db"),
            "TASK-operator",
            state_dir=self.tmpdir.name,
            enabled=True,
            popen=fake_popen,
        )
        self.assertTrue(launched)
        self.assertNotIn(observer.AUTO_CLOSE_FLAG, captured[0])


class AutoCloseTrackerTest(unittest.TestCase):
    """The auto-opened popup must not outlive the run it follows."""

    def _tracker(self, **kwargs):
        return observer.AutoCloseTracker(**kwargs)

    def test_an_operator_popup_never_closes_itself(self):
        tracker = self._tracker(enabled=False)
        for _ in range(20):
            self.assertIsNone(
                tracker.observe(db_exists=True, run_state="COMPLETED")
            )

    def test_a_terminal_run_retires_the_popup_after_the_grace_polls(self):
        tracker = self._tracker(grace_polls=3)
        self.assertIsNone(tracker.observe(db_exists=True, run_state="RUNNING"))
        self.assertIsNone(tracker.observe(db_exists=True, run_state="COMPLETED"))
        self.assertIsNone(tracker.observe(db_exists=True, run_state="COMPLETED"))
        reason = tracker.observe(db_exists=True, run_state="COMPLETED")
        self.assertIn("completed", reason)

    def test_a_failed_run_retires_the_popup_too(self):
        tracker = self._tracker(grace_polls=2)
        tracker.observe(db_exists=True, run_state="FAILED")
        reason = tracker.observe(db_exists=True, run_state="FAILED")
        self.assertIn("failed", reason)

    def test_a_cancelled_run_retires_the_popup_too(self):
        tracker = self._tracker(grace_polls=2)
        tracker.observe(db_exists=True, run_state="CANCELLED")
        reason = tracker.observe(db_exists=True, run_state="CANCELLED")
        self.assertIn("cancelled", reason)

    def test_a_resumed_run_resets_the_terminal_count(self):
        # A terminal run can be resumed; the window must wait for the new
        # outcome instead of closing on the old one.
        tracker = self._tracker(grace_polls=2)
        tracker.observe(db_exists=True, run_state="COMPLETED")
        self.assertIsNone(tracker.observe(db_exists=True, run_state="RUNNING"))
        self.assertIsNone(tracker.observe(db_exists=True, run_state="COMPLETED"))
        self.assertIsNotNone(tracker.observe(db_exists=True, run_state="COMPLETED"))

    def test_a_missing_database_retires_the_popup(self):
        # A temporary workspace is cleaned up, taking its database with it.
        tracker = self._tracker(missing_db_polls=2)
        self.assertIsNone(tracker.observe(db_exists=False, run_state="RUNNING"))
        reason = tracker.observe(db_exists=False, run_state="RUNNING")
        self.assertIn("state database is gone", reason)

    def test_a_reappearing_database_resets_the_missing_count(self):
        tracker = self._tracker(missing_db_polls=2)
        tracker.observe(db_exists=False, run_state="RUNNING")
        self.assertIsNone(tracker.observe(db_exists=True, run_state="RUNNING"))
        self.assertIsNone(tracker.observe(db_exists=False, run_state="RUNNING"))
        self.assertIsNotNone(tracker.observe(db_exists=False, run_state="RUNNING"))

    def test_an_unknown_run_state_is_not_terminal(self):
        tracker = self._tracker(grace_polls=2)
        for state in (None, "", "in progress", "REVIEW"):
            for _ in range(5):
                self.assertIsNone(tracker.observe(db_exists=True, run_state=state))


class ObserverPopupTest(unittest.TestCase):
    """Build the real popup and check it stays open until asked to close."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmpdir.name, "state")
        self.workspace = os.path.join(self.tmpdir.name, "ws")
        os.makedirs(self.state_dir)
        os.makedirs(self.workspace)
        self.db = os.path.join(self.state_dir, "state.db")
        self.store = Store(self.db)
        self.run = self.store.create_run(
            "observer fixture", self.workspace, "mcp_governance/manifest.json", "mock"
        )
        for name, agent, task, status, category in (
            ("run_started", "orchestrator", None, "started", "lifecycle"),
            ("analysis_complete", "orchestrator", None, "completed", "lifecycle"),
            ("agent_started", "frontend_engineer", "T1", "started", "lifecycle"),
            ("tool_call_completed", "frontend_engineer", None, "completed", "tool"),
            ("review_decision", "qa_engineer", "T1", "completed", "lifecycle"),
        ):
            self.store.record_event(
                self.run["run_id"], "INFO", name, f"{name} message", role=agent,
                task_id=task, category=category, status=status,
                payload={"method": "files.read", "path": "AGENTS.md"},
            )
        try:
            import tkinter as tk

            self.root = tk.Tk()
            self.root.withdraw()
        except Exception as exc:  # pragma: no cover - platform dependent
            self.skipTest(f"tkinter unavailable: {exc}")
        from tkinter import ttk

        from orchestrator.observer_ui import build_observer

        self.frame = ttk.Frame(self.root)
        self.frame.pack()
        self.handles = build_observer(
            self.root,
            self.db,
            self.run["run_id"],
            state_dir=self.state_dir,
            refresh_ms=100000,
        )
        self._pump()

    def tearDown(self):
        try:
            if getattr(self, "root", None) is not None:
                self.root.destroy()
        except Exception:  # pragma: no cover - defensive
            pass
        try:
            self.store.close()
        except Exception:  # pragma: no cover - defensive
            pass
        self.tmpdir.cleanup()

    def _pump(self):
        for _ in range(4):
            self.root.update()
            self.root.update_idletasks()

    def _tree(self):
        from tkinter import ttk

        found = []

        def walk(widget):
            if isinstance(widget, ttk.Treeview):
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.root)
        return found[0]

    def test_popup_shows_every_agent_with_status_and_plain_english(self):
        tree = self._tree()
        rows = {
            tree.item(i)["values"][0]: tree.item(i)["values"][1]
            for i in tree.get_children()
        }
        self.assertEqual(
            set(rows), {"orchestrator", "frontend_engineer", "qa_engineer"}
        )
        self.assertEqual(rows["qa_engineer"], observer.STATUS_REVIEWING)
        worker = tree.item("frontend_engineer")["values"]
        self.assertIn("Used a tool", worker[2])
        self.assertIn("T1", str(worker[3]))

    def test_popup_does_not_close_itself(self):
        self.handles["state"]["after_id"] = self.root.after(50, lambda: None)
        self._pump()
        self.assertFalse(self.handles["state"]["closed"])
        self.assertTrue(self.root.winfo_exists())

    def test_renaming_touches_display_only(self):
        tree = self._tree()
        tree.selection_set("frontend_engineer")
        entries = []

        def walk(widget):
            if widget.winfo_class() == "TEntry":
                entries.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.root)
        entries[0].delete(0, "end")
        entries[0].insert(0, "Priya")
        buttons = {}

        def bw(widget):
            if widget.winfo_class() == "TButton":
                buttons[widget["text"]] = widget
            for child in widget.winfo_children():
                bw(child)

        bw(self.root)
        buttons["Rename"].invoke()
        self._pump()
        names = self.handles["naming"].all()
        self.assertEqual(names.get("frontend_engineer"), "Priya")
        self.assertEqual(
            self._tree().item("frontend_engineer")["values"][0], "Priya"
        )
        self.assertIn("frontend_engineer", names, "identity is kept")

    def test_details_window_opens_with_the_agent_profile(self):
        tree = self._tree()
        tree.selection_set("qa_engineer")
        buttons = {}

        def bw(widget):
            if widget.winfo_class() == "TButton":
                buttons[widget["text"]] = widget
            for child in widget.winfo_children():
                bw(child)

        bw(self.root)
        buttons["Details"].invoke()
        self._pump()
        windows = [w for w in self.root.winfo_children() if w.winfo_class() == "Toplevel"]
        self.assertTrue(windows, "a detail window should open")
        texts = []

        def tw(widget):
            if widget.winfo_class() == "Text":
                texts.append(widget)
            for child in widget.winfo_children():
                tw(child)

        tw(windows[0])
        content = texts[0].get("1.0", "end")
        self.assertIn("qa_engineer", content)
        self.assertIn("Reviewed the work", content)

    def test_state_file_uses_the_pid_guard(self):
        self.assertEqual(self.handles["state"]["claimed"], True)
        self.assertTrue(os.path.exists(observer.pid_path(self.state_dir)))
        self.handles["close"]()
        self.assertFalse(os.path.exists(observer.pid_path(self.state_dir)))


class AutoClosePopupTest(unittest.TestCase):
    """The real popup retires itself only when it was opened automatically.

    An operator who runs ``orchestrator observe`` gets the documented window:
    it closes when they close it, even if the run finished or the workspace
    vanished. The automatic popup gets ``--auto-close`` instead.
    """

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmpdir.name, "state")
        self.workspace = os.path.join(self.tmpdir.name, "ws")
        os.makedirs(self.state_dir)
        os.makedirs(self.workspace)
        self.db = os.path.join(self.state_dir, "state.db")
        self.store = Store(self.db)
        self.run = self.store.create_run(
            "auto-close fixture", self.workspace, "mcp_governance/manifest.json", "mock"
        )
        self._terminal(self.run["run_id"], observer_status=None)
        try:
            import tkinter as tk

            self.root = tk.Tk()
            self.root.withdraw()
        except Exception as exc:  # pragma: no cover - platform dependent
            self.skipTest(f"tkinter unavailable: {exc}")

        self.addCleanup(self._teardown)

    def _teardown(self):
        try:
            if getattr(self, "root", None) is not None:
                self.root.destroy()
        except Exception:  # pragma: no cover - defensive
            pass
        try:
            self.store.close()
        except Exception:  # pragma: no cover - defensive
            pass
        self.tmpdir.cleanup()

    def _terminal(self, run_id: str, observer_status):
        from orchestrator.store import RunState

        for target in (
            RunState.ANALYZING,
            RunState.PLANNING,
            RunState.READY,
            RunState.RUNNING,
            RunState.REVIEW,
        ):
            self.store.set_state(run_id, target, "fixture")
        self.store.set_state(run_id, RunState.COMPLETED, "fixture")

    def _build(self, auto_close: bool, db_path: Optional[str] = None):
        from orchestrator.observer_ui import build_observer as _build_window

        return _build_window(
            self.root,
            db_path or self.db,
            self.run["run_id"],
            state_dir=self.state_dir,
            refresh_ms=100000,
            auto_close=auto_close,
        )

    def _pump(self, times=3):
        for _ in range(times):
            self.root.update()
            self.root.update_idletasks()

    def _window_gone(self) -> bool:
        # Tk raises once the window is destroyed, which is itself the proof.
        try:
            return not self.root.winfo_exists()
        except Exception:  # pragma: no cover - Tk's destroy path
            return True

    def _drive_to_close(self, handles):
        # Each poll is one hand-driven tick, so the test never waits on the
        # window's own timer.
        for _ in range(observer.TERMINAL_GRACE_POLLS + 2):
            handles["tick"]()

    def test_an_automatic_popup_closes_when_its_run_is_completed(self):
        handles = self._build(auto_close=True)
        self._pump()
        self.assertFalse(handles["state"]["closed"])
        self._drive_to_close(handles)
        self.assertTrue(handles["state"]["closed"])
        self.assertTrue(self._window_gone())

    def test_an_automatic_popup_closes_when_its_database_is_gone(self):
        handles = self._build(auto_close=True, db_path=os.path.join(self.tmpdir.name, "gone", "state.db"))
        self._pump()
        for _ in range(observer.MISSING_DB_POLLS + 2):
            handles["tick"]()
        self.assertTrue(handles["state"]["closed"])
        self.assertTrue(self._window_gone())

    def test_an_operator_popup_stays_open_on_a_completed_run(self):
        handles = self._build(auto_close=False)
        self._pump()
        for _ in range(10):
            handles["tick"]()
        self.assertFalse(handles["state"]["closed"])
        self.assertFalse(self._window_gone())

    def test_an_operator_popup_stays_open_without_its_database(self):
        handles = self._build(
            auto_close=False, db_path=os.path.join(self.tmpdir.name, "gone", "state.db")
        )
        self._pump()
        for _ in range(6):
            handles["tick"]()
        self.assertFalse(handles["state"]["closed"])
        self.assertFalse(self._window_gone())

    def test_an_automatic_popup_does_not_close_a_live_run(self):
        handles = self._build(auto_close=True)
        self._pump()
        self.assertEqual(handles["state"]["run_state"], "COMPLETED")

    def test_the_pid_lock_is_released_when_an_automatic_popup_retires(self):
        pid_file = observer.pid_path(self.state_dir)
        handles = self._build(auto_close=True)
        self._pump()
        self.assertTrue(observer.is_running(pid_file))
        self._drive_to_close(handles)
        self._pump()
        self.assertFalse(observer.is_running(pid_file))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()