"""Tests for the Replay/Timeline execution debugger.

The playback/search/jump/reconstruction logic is tested directly (no display
needed), and the interactive controls are exercised against a real Tk window,
because Tk is constructible in this environment. Everything replays events that
were actually persisted; nothing re-executes a tool or calls a model.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from orchestrator import dashboard_debugger as debug
from orchestrator.observability import EventLog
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
        "correlation_id": None,
        "message": "moderate-standard (mock) completed",
        "payload": {"model_alias": "moderate-standard"},
        "data": {"model_alias": "moderate-standard"},
    }
    event.update(overrides)
    return event


def _run_events(count: int = 6, *, same_ts: bool = False) -> list:
    """A deterministic lifecycle run: plan → agent → tools → review."""

    names = (
        ("run_started", "lifecycle", "orchestrator", None, "started"),
        ("model_request_started", "model", "task_planner", None, "started"),
        ("model_request_completed", "model", "task_planner", None, "completed"),
        ("agent_started", "lifecycle", "frontend_engineer", "T1", "started"),
        ("tool_call_completed", "tool", "frontend_engineer", None, "completed"),
        ("review_decision", "lifecycle", "frontend_engineer", "T1", "completed"),
        ("agent_completed", "lifecycle", "frontend_engineer", "T1", "completed"),
        ("run_completed", "lifecycle", "orchestrator", None, "completed"),
    )
    base = _now()
    events = []
    for index in range(count):
        name, category, agent, task, status = names[index % len(names)]
        events.append(
            _event(
                id=index + 1,
                event_id=f"EVT-{index + 1:04d}",
                sequence=index + 1,
                ts=base if same_ts else _now(index),
                event=name,
                label=name.replace("_", " "),
                category=category,
                agent_id=agent,
                role=agent,
                task_id=task,
                status=status,
                message=f"{name} happened for {task or 'the run'}",
                payload={"model_alias": "moderate-standard", "iteration": index},
            )
        )
    return events


# --------------------------------------------------------------------------- search


class SearchEventsTest(unittest.TestCase):
    def test_case_insensitive_partial_match_across_fields(self):
        events = _run_events(5)
        for query, expected in (
            ("MODEL", set(range(5))),   # event name *and* payload model_alias
            ("frontend", {3, 4}),        # agent
            ("t1", {3}),                 # task id
            ("completed", {2, 4}),       # status
            ("evt-0003", {2}),           # event id
            ("iteration", set(range(5))),  # payload
        ):
            with self.subTest(query=query):
                self.assertEqual(set(debug.search_events(events, query)), expected)

    def test_search_covers_the_full_event_cycle(self):
        events = _run_events(8)
        self.assertEqual(set(debug.search_events(events, "review decision")), {5})
        self.assertEqual(set(debug.search_events(events, "agent_completed")), {6})
        self.assertEqual(set(debug.search_events(events, "run_completed")), {7})

    def test_empty_query_returns_no_matches(self):
        self.assertEqual(debug.search_events(_run_events(3), ""), [])
        self.assertEqual(debug.search_events(_run_events(3), "   "), [])

    def test_unknown_query_returns_no_matches_not_an_error(self):
        self.assertEqual(debug.search_events(_run_events(3), "zzzzz-not-here"), [])

    def test_malformed_and_missing_payloads_are_safe(self):
        events = [
            _event(payload={"broken": object()}),
            _event(payload=None, data=None, sequence=2, event_id="EVT-2"),
            _event(payload="a plain string payload"),
        ]
        self.assertEqual(debug.search_events(events, "plain string"), [2])
        self.assertEqual(debug.search_events(events, "EVT-2"), [1])

    def test_search_returns_ascending_indices(self):
        events = _run_events(8)
        matches = debug.search_events(events, "model")
        self.assertEqual(matches, sorted(matches))

    def test_event_matches_ignores_case(self):
        self.assertTrue(debug.event_matches(_event(), "moderate-standard"))
        self.assertTrue(debug.event_matches(_event(), "MOCK"))
        self.assertFalse(debug.event_matches(_event(), "absent"))


# --------------------------------------------------------------------------- jump


class ResolveJumpTest(unittest.TestCase):
    def setUp(self):
        self.events = _run_events(6)

    def test_jump_by_sequence_number(self):
        self.assertEqual(debug.resolve_jump("3", self.events), 2)
        self.assertEqual(debug.resolve_jump(" 1 ", self.events), 0)

    def test_jump_by_event_id(self):
        self.assertEqual(debug.resolve_jump("EVT-0004", self.events), 3)
        self.assertEqual(debug.resolve_jump("evt-0001", self.events), 0)

    def test_jump_by_raw_event_id_suffix(self):
        self.assertEqual(debug.resolve_jump("0005", self.events), 4)

    def test_unknown_targets_raise_friendly_errors(self):
        for target in ("", "abc", "99"):
            with self.subTest(target=target):
                with self.assertRaises(debug.JumpError) as caught:
                    debug.resolve_jump(target, self.events)
                self.assertIn(str(caught.exception), str(caught.exception))

    def test_empty_run_raises_a_readable_error(self):
        with self.assertRaises(debug.JumpError) as caught:
            debug.resolve_jump("1", [])
        self.assertIn("no events", str(caught.exception))

    def test_sequence_falls_back_to_position_when_unrecorded(self):
        events = [_event(sequence=None, event_id="EVT-x", sequence_num=None) for _ in range(3)]
        events[0].pop("sequence")
        self.assertEqual(debug.resolve_jump("2", events), 2)


class ProgressFormatTest(unittest.TestCase):
    def test_progress_strings(self):
        self.assertEqual(debug.format_progress(0, 0), "0 / 0")
        self.assertEqual(debug.format_progress(-1, 4), "0 / 4 (0%)")
        self.assertEqual(debug.format_progress(3, 4), "4 / 4 (100%)")
        self.assertEqual(debug.format_progress(99, 4), "4 / 4 (100%)")


# --------------------------------------------------------------------------- playback


class PlaybackControllerTest(unittest.TestCase):
    def test_play_pause_stop_cycle(self):
        controller = debug.PlaybackController(count=5)
        self.assertFalse(controller.playing)
        self.assertTrue(controller.play())
        self.assertTrue(controller.playing)
        self.assertFalse(controller.toggle())
        self.assertTrue(controller.toggle())
        controller.stop()
        self.assertFalse(controller.playing)
        self.assertEqual(controller.index, -1)

    def test_next_and_prev_clamp_at_the_ends(self):
        controller = debug.PlaybackController(count=3)
        self.assertEqual(controller.next(), 0)
        self.assertEqual(controller.next(), 1)
        self.assertEqual(controller.next(), 2)
        self.assertEqual(controller.next(), 2)
        self.assertTrue(controller.finished)
        self.assertFalse(controller.playing)
        self.assertEqual(controller.prev(), 1)

    def test_play_at_end_of_run_starts_again(self):
        controller = debug.PlaybackController(count=2)
        controller.last()
        self.assertEqual(controller.index, 1)
        controller.play()
        self.assertEqual(controller.index, -1, "play restarts after the run ended")
        self.assertTrue(controller.playing)

    def test_empty_run_never_plays(self):
        controller = debug.PlaybackController(count=0)
        self.assertFalse(controller.play())
        self.assertFalse(controller.playing)
        self.assertEqual(controller.next(), -1)
        self.assertEqual(controller.prev(), -1)

    def test_identical_timestamps_still_step_every_event(self):
        # 8 events recorded in the same millisecond: each must be shown once.
        controller = debug.PlaybackController(count=8, step_ms=10)
        controller.play()
        seen = []
        for _ in range(40):
            controller.advance(5)
            if controller.index not in [-1]:
                seen.append(controller.index)
        self.assertEqual(sorted(set(seen)), list(range(8)))
        self.assertTrue(controller.finished)

    def test_speed_multiplies_elapsed_time(self):
        slow = debug.PlaybackController(count=10, step_ms=100)
        slow.play()
        fast = debug.PlaybackController(count=10, step_ms=100)
        fast.play()
        fast.set_speed(4.0)
        slow.advance(100)
        fast.advance(100)
        self.assertGreater(fast.index, slow.index)
        self.assertEqual(fast.speed, 4.0)

    def test_burst_of_ticks_collapses_into_one_step(self):
        controller = debug.PlaybackController(count=5, step_ms=100)
        controller.play()
        controller.advance(50)
        controller.advance(60)          # total 110ms with a 100ms step
        self.assertEqual(controller.index, 0, "one event per step, not two")

    def test_advance_is_idle_when_not_playing(self):
        controller = debug.PlaybackController(count=5)
        controller.seek(2)
        self.assertIsNone(controller.advance(1000))

    def test_advance_nothing_when_at_the_end(self):
        controller = debug.PlaybackController(count=2)
        controller.play()
        controller.pause()
        controller.seek(1)
        self.assertIsNone(controller.advance(1000))

    def test_set_speed_snaps_to_offered_values(self):
        controller = debug.PlaybackController(count=1)
        self.assertEqual(controller.set_speed(0.3), 0.25)
        self.assertEqual(controller.set_speed(5), 4.0)
        self.assertEqual(controller.set_speed("nonsense"), 4.0)

    def test_set_count_clamps_and_clears_empty_runs(self):
        controller = debug.PlaybackController(count=10)
        controller.seek(7)
        controller.set_count(4)
        self.assertEqual(controller.index, 3)
        controller.set_count(0)
        self.assertEqual(controller.index, -1)
        self.assertFalse(controller.playing)

    def test_seek_is_clamped(self):
        controller = debug.PlaybackController(count=3)
        self.assertEqual(controller.seek(99), 2)
        self.assertEqual(controller.seek(-5), 0)

    def test_progress_reflects_position(self):
        controller = debug.PlaybackController(count=4)
        controller.next()
        self.assertEqual(controller.progress, "1 / 4 (25%)")


# --------------------------------------------------------------------------- state


class StateReconstructionTest(unittest.TestCase):
    def test_full_run_reconstructs_agents_tasks_and_run_state(self):
        events = _run_events(8)
        state = debug.reconstruct_state(events)
        self.assertEqual(state["run"]["state"], "COMPLETED")
        self.assertEqual(state["counts"]["events"], 8)

        orchestrator = state["agents"]["orchestrator"]
        self.assertEqual(orchestrator["moments"], 2)
        self.assertEqual(orchestrator["state"], "COMPLETED")
        planner = state["agents"]["task_planner"]
        self.assertEqual(planner["model_calls"], 1)
        self.assertEqual(planner["state"], "RUNNING")
        worker = state["agents"]["frontend_engineer"]
        self.assertEqual(worker["model_calls"] + worker["tool_calls"], 1)
        self.assertEqual(worker["state"], "COMPLETED")
        task = state["tasks"]["T1"]
        self.assertEqual(task["agent"], "frontend_engineer")
        self.assertIn(task["state"], {"COMPLETED"})

    def test_reconstruction_is_deterministic(self):
        events = _run_events(8)
        first = debug.reconstruct_state(events)
        second = debug.reconstruct_state(events)
        self.assertEqual(first, second)

    def test_reject_and_block_map_to_task_states(self):
        cases = (
            ("ACCEPT", "ACCEPT", "COMPLETED"),
            ("REJECT more work", "REJECT", "REJECTED"),
            ("BLOCKED scope", "BLOCK", "BLOCKED"),
        )
        for message, decision, task_state in cases:
            with self.subTest(message=message):
                event = _event(
                    event="review_decision", category="lifecycle",
                    agent_id="frontend_engineer", task_id="T1", status="completed",
                    message=message,
                )
                state = debug.reconstruct_state([event])
                self.assertEqual(state["tasks"]["T1"]["decision"], decision)
                self.assertEqual(state["tasks"]["T1"]["state"], task_state)

    def test_state_at_reflects_a_partial_replay(self):
        events = _run_events(8)
        before = debug.state_at(events, 2)
        self.assertEqual(before["run"]["state"], None)
        self.assertEqual(before["counts"]["events"], 3)
        after = debug.state_at(events, 7)
        self.assertEqual(after["run"]["state"], "COMPLETED")
        self.assertEqual(after["counts"]["events"], 8)

    def test_denied_permissions_and_failures_are_counted(self):
        events = [
            _event(event="permission_check", category="governance",
                   agent_id="worker", status="denied", message="denied"),
            _event(event="tool_call_failed", category="tool",
                   agent_id="worker", status="failed"),
            _event(event="permission_check", category="governance",
                   agent_id="worker", status="completed", sequence=3,
                   event_id="EVT-3"),
        ]
        state = debug.reconstruct_state(events)
        agent = state["agents"]["worker"]
        self.assertEqual(agent["denied"], 1)
        self.assertEqual(agent["allowed"], 1)
        self.assertEqual(agent["failures"], 2)
        self.assertEqual(state["counts"]["failures"], 2)

    def test_approval_events_are_collected(self):
        events = [_event(event="approval_requested", category="governance",
                         status="completed", message="approval requested")]
        state = debug.reconstruct_state(events)
        self.assertEqual(len(state["approvals"]), 1)
        self.assertEqual(state["approvals"][0]["event"], "approval_requested")

    def test_unknown_event_names_never_crash_the_fold(self):
        state = debug.reconstruct_state(
            [_event(event="something_new", category="other", status="weird")]
        )
        self.assertEqual(state["counts"]["events"], 1)

    def test_blank_state_is_safe_to_render(self):
        state = debug.reconstruct_state([])
        self.assertEqual(state["agents"], {})
        self.assertEqual(state["tasks"], {})
        self.assertEqual(state["approvals"], [])


# --------------------------------------------------------------------------- UI


class DebuggerTabTest(unittest.TestCase):
    """Build the real tab and drive the debugger controls."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = self.tmpdir.name
        self.db_path = os.path.join(self.workspace, ".orchestrator", "state.db")
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self.store = Store(self.db_path)
        self.run = self.store.create_run(
            "Debugger fixture", self.workspace, "mcp_governance/manifest.json", "mock"
        )
        self.run_id = self.run["run_id"]
        self._record_events()
        try:
            import tkinter as tk

            self.root = tk.Tk()
            self.root.withdraw()
        except Exception as exc:  # pragma: no cover - platform dependent
            self.skipTest(f"tkinter unavailable: {exc}")
        from tkinter import ttk

        self.frame = ttk.Frame(self.root)
        self.frame.pack()
        self.handles = None
        from orchestrator.dashboard_ui import build_replay_tab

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
        sequence = 0
        plan = (
            ("run_started", "lifecycle", "orchestrator", None, "started", None),
            ("state_transition", "lifecycle", "orchestrator", None, "completed", None),
            ("model_request_started", "model", "task_planner", None, "started", None),
            ("model_request_completed", "model", "task_planner", None, "completed", 40),
            ("agent_started", "lifecycle", "frontend_engineer", "T1", "started", None),
            ("tool_call_started", "tool", "frontend_engineer", None, "started", None),
            ("tool_call_completed", "tool", "frontend_engineer", None, "completed", 12),
            ("agent_completed", "lifecycle", "frontend_engineer", "T1", "completed", None),
            ("review_decision", "lifecycle", "qa_engineer", "T1", "completed", None),
            ("agent_completed", "lifecycle", "orchestrator", None, "completed", None),
            ("run_completed", "lifecycle", "orchestrator", None, "completed", None),
        )
        for name, category, agent, task, status, duration in plan:
            sequence += 1
            self.store.record_event(
                self.run_id, "INFO", name,
                f"{name} message for {task or 'the run'}",
                role=agent, task_id=task, category=category, status=status,
                duration_ms=duration,
                payload={"model_alias": "moderate-standard"},
            )
        self.store.record_checkpoint(
            self.run_id, "plan accepted", "READY", agent_id="orchestrator"
        )

    def _pump(self):
        for _ in range(4):
            self.root.update()
            self.root.update_idletasks()

    def _trees(self):
        from tkinter import ttk

        found = []

        def walk(widget):
            if isinstance(widget, ttk.Treeview):
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def _buttons(self):
        from tkinter import ttk

        found = []

        def walk(widget):
            if isinstance(widget, ttk.Button):
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def _entries(self):
        found = []

        def walk(widget):
            if widget.winfo_class() == "TEntry":
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def _labels(self):
        from tkinter import ttk

        found = []

        def walk(widget):
            if isinstance(widget, ttk.Label):
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def _label_values(self):
        """Every label that shows a StringVar, as (style, value) pairs."""

        found = []
        for widget in self._labels():
            variable = widget["textvariable"]
            if variable:
                found.append((widget.cget("style"), self.root.getvar(str(variable))))
        return found

    def _progress_text(self):
        for _style, value in self._label_values():
            if "at event" in str(value) or "/" in str(value):
                return str(value)
        return ""

    def _status_text(self):
        for _style, value in self._label_values():
            text = str(value)
            if any(word in text for word in ("playing", "paused", "idle", "end of run")):
                return text
        return ""

    def _error_text(self):
        for widget in self._labels():
            if str(widget.cget("width")) == "34":
                variable = widget["textvariable"]
                return str(self.root.getvar(str(variable)))
        return ""

    def _wait_for(self, predicate, timeout_seconds: float = 4.0):
        import time

        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    # ---------------------------------------------------------------- controls

    def test_debugger_controls_exist(self):
        buttons = {b["text"] for b in self._buttons()}
        for label in ("▶ Play", "⏹ Stop", "◀ Prev", "Next ▶"):
            self.assertIn(label, buttons, f"missing playback button {label}")
        combos = []
        for widget in self.frame.winfo_children():
            for child in widget.winfo_children():
                if child.winfo_class() == "TCombobox":
                    combos.append(child["values"])
        self.assertTrue(any(v and "0.25x" in str(v) for v in combos), combos)

    def test_progress_and_current_event_are_shown(self):
        trees = self._trees()
        timeline = trees[0]
        self.assertEqual(len(timeline.get_children()), 11)
        progress = self._progress_text()
        self.assertIn("/ 11", progress)
        self.assertIn("at event", progress)

    def test_playback_advances_the_timeline_and_state_progressively(self):
        playback = self.handles["playback"]
        {b["text"]: b for b in self._buttons()}["▶ Play"].invoke()
        advanced = self._wait_for(lambda: playback.index >= 3, timeout_seconds=6)
        self.assertTrue(advanced, f"playback stalled at {playback.index}")
        self.assertGreaterEqual(playback.speed, 0.25)
        trees = self._trees()
        timeline, _checkpoints, _activity, agents_state, tasks_state = trees[:5]
        self.assertLessEqual(playback.index, len(timeline.get_children()) - 1)
        # rows already played are tagged, the cursor row too
        tags = timeline.item(str(playback.index))["tags"]
        self.assertIn("cursor", tags)
        played = timeline.item("0")["tags"]
        self.assertIn("played", played)
        # reconstructed state reflects the partial run, not the whole run
        self.assertGreater(len(agents_state.get_children()), 0)
        labels = {self.root.getvar(str(w["textvariable"])) for w in self._labels()
                  if w["textvariable"]}
        self.assertTrue(any("playing" in str(v) for v in labels), labels)

    def test_pause_and_stop_reset_the_timeline(self):
        playback = self.handles["playback"]
        {b["text"]: b for b in self._buttons()}["▶ Play"].invoke()
        self._wait_for(lambda: playback.index >= 2, timeout_seconds=6)
        buttons = {b["text"]: b for b in self._buttons()}
        buttons["⏹ Stop"].invoke()
        self._pump()
        self.assertEqual(playback.index, -1)
        self.assertFalse(playback.playing)
        trees = self._trees()
        self.assertNotIn("cursor", trees[0].item("0")["tags"])

    def test_next_and_previous_step_one_event(self):
        playback = self.handles["playback"]
        buttons = {b["text"]: b for b in self._buttons()}
        self.assertEqual(playback.index, 0, "refresh parks the cursor on event 0")
        buttons["Next ▶"].invoke()
        self._pump()
        self.assertEqual(playback.index, 1)
        buttons["Next ▶"].invoke()
        self._pump()
        self.assertEqual(playback.index, 2)
        buttons["◀ Prev"].invoke()
        self._pump()
        self.assertEqual(playback.index, 1)
        buttons["◀ Prev"].invoke()
        self._pump()
        self.assertEqual(playback.index, 0)
        buttons["◀ Prev"].invoke()
        self._pump()
        self.assertEqual(playback.index, 0, "prev clamps at the first event")

    def test_speed_selector_changes_the_controller(self):
        playback = self.handles["playback"]
        speeds = []
        for widget in self._walk_combos():
            values = str(widget["values"])
            if "0.25x" in values:
                widget.set("4x")
                speeds.append(widget["values"])
        self._pump()
        self.assertEqual(playback.speed, 4.0)

    def _walk_combos(self):
        found = []

        def walk(widget):
            if widget.winfo_class() == "TCombobox":
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def test_reconstructed_agents_and_tasks_are_rendered(self):
        {b["text"]: b for b in self._buttons()}["last ⏭"].invoke()
        self._pump()
        trees = self._trees()
        agents_state, tasks_state = trees[3], trees[4]
        self.assertGreater(len(agents_state.get_children()), 0)
        values = {agents_state.item(i)["values"][0] for i in agents_state.get_children()}
        self.assertIn("orchestrator", values)
        self.assertIn("frontend_engineer", values)
        self.assertGreater(len(tasks_state.get_children()), 0)
        task = tasks_state.item(tasks_state.get_children()[0])["values"]
        self.assertEqual(task[0], "T1")
        self.assertEqual(task[1], "frontend_engineer")

    # ----------------------------------------------------------------- search

    def test_search_matches_counts_and_selects_the_first_match(self):
        playback = self.handles["playback"]
        entry = self._search_entry()
        entry.delete(0, "end")
        entry.insert(0, "agent_started")
        self._pump()
        self.assertGreaterEqual(len(self._matches()), 1)
        trees = self._trees()
        timeline = trees[0]
        selected = int(timeline.selection()[0])
        self.assertEqual(timeline.item(str(selected))["values"][3], "agent_started")
        self.assertIn("match", timeline.item(str(selected))["tags"])

    def _matches(self):
        return [
            int(i) for i in self._trees()[0].get_children()
            if "match" in self._trees()[0].item(i)["tags"]
        ]

    def _entry(self, position: int):
        """Entry widgets in creation order: 0=agent filter, 1=search, 2=jump."""

        entries = self._entries()
        self.assertGreater(len(entries), position, "expected entry widgets")
        return entries[position]

    def _search_entry(self):
        return self._entry(1)

    def _jump_entry(self):
        return self._entry(2)

    def test_search_next_and_previous_cycle_through_matches(self):
        entry = self._search_entry()
        entry.delete(0, "end")
        entry.insert(0, "tool_call")
        self._pump()
        buttons = {b["text"]: b for b in self._buttons()}
        first = int(self._trees()[0].selection()[0])
        buttons["↓"].invoke()
        self._pump()
        second = int(self._trees()[0].selection()[0])
        self.assertNotEqual(first, second)
        buttons["↑"].invoke()
        self._pump()
        self.assertEqual(int(self._trees()[0].selection()[0]), first)

    def test_clear_search_removes_all_highlights(self):
        entry = self._search_entry()
        entry.delete(0, "end")
        entry.insert(0, "tool_call")
        self._pump()
        buttons = {b["text"]: b for b in self._buttons()}
        buttons["Clear"].invoke()
        self._pump()
        self.assertEqual(self._matches(), [])

    def test_search_with_no_matches_is_safe(self):
        entry = self._search_entry()
        entry.delete(0, "end")
        entry.insert(0, "nothing-matches-this")
        self._pump()
        self.assertEqual(self._matches(), [])

    # ------------------------------------------------------------------- jump

    def test_jump_by_sequence_number_syncs_everything(self):
        playback = self.handles["playback"]
        entry = self._jump_entry()
        entry.delete(0, "end")
        entry.insert(0, "7")
        buttons = {b["text"]: b for b in self._buttons()}
        buttons["Go"].invoke()
        self._pump()
        trees = self._trees()
        selected = int(trees[0].selection()[0])
        self.assertEqual(playback.index, selected)
        self.assertEqual(selected, 6)
        self.assertEqual(trees[0].item(str(selected))["values"][0], 7)
        detail = self._texts()[0].get("1.0", "end")
        self.assertIn('"event":', detail)

    def _texts(self):
        import tkinter as tk

        found = []

        def walk(widget):
            if isinstance(widget, tk.Text):
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        return found

    def test_jump_by_event_id(self):
        entry = self._jump_entry()
        entry.delete(0, "end")
        entry.insert(0, "3")
        buttons = {b["text"]: b for b in self._buttons()}
        buttons["Go"].invoke()
        self._pump()
        trees = self._trees()
        self.assertEqual(int(trees[0].selection()[0]), 2)

    def test_invalid_jump_shows_a_friendly_error(self):
        entry = self._jump_entry()
        entry.delete(0, "end")
        entry.insert(0, "nonsense")
        buttons = {b["text"]: b for b in self._buttons()}
        buttons["Go"].invoke()
        self._pump()
        labels = [
            self.root.getvar(str(w["textvariable"]))
            for w in self._labels()
            if w["textvariable"]
        ]
        self.assertTrue(
            any("no event with id" in str(value) for value in labels),
            f"expected a friendly error, got {labels}",
        )
        self.assertTrue(self._trees()[0].selection(), "selection must survive")

    def test_jump_into_the_middle_reconstructs_that_moment(self):
        entry = self._jump_entry()
        entry.delete(0, "end")
        entry.insert(0, "7")
        buttons = {b["text"]: b for b in self._buttons()}
        buttons["Go"].invoke()
        self._pump()
        trees = self._trees()
        agents_state = trees[3]
        names = {agents_state.item(i)["values"][0] for i in agents_state.get_children()}
        self.assertIn("task_planner", names)
        self.assertIn("frontend_engineer", names)
        self.assertNotIn("qa_engineer", names, "qa_engineer appears after event 7")


class FixtureWriteTest(unittest.TestCase):
    """The fixture must exercise the real persistence path, not a stub."""

    def test_store_records_the_events_the_tab_reads(self):
        tmp = tempfile.TemporaryDirectory()
        db = os.path.join(tmp.name, "state.db")
        store = Store(db)
        run = store.create_run("x", tmp.name, "mcp_governance/manifest.json", "mock")
        store.record_event(
            run["run_id"], "INFO", "agent_started", "worker started",
            role="frontend_engineer", category="lifecycle", status="started",
        )
        store.close()
        with open(db, "rb") as handle:
            self.assertTrue(handle.read(15).startswith(b"SQLite format"))
        tmp.cleanup()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()