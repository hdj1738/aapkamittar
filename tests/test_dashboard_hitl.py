"""Tests for the dashboard's human-in-the-loop tab.

The read paths are tested directly; the tab itself is built with real Tk (it
works headless here) and driven through a decision, which must go through the
merged HITL subsystem so its guarantees (self-approval refused, expiry enforced,
append-only audit) still hold from the dashboard.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from orchestrator import dashboard_hitl
from orchestrator.hitl.models import Principal
from orchestrator.hitl.service import ApprovalService
from orchestrator.hitl.store import ApprovalStore


def _approver(actor: str = "alice") -> Principal:
    return Principal(actor=actor, role="approver", authenticated=True, source="test")


def _requester(actor: str = "system_architect") -> Principal:
    return Principal(actor=actor, role="agent", authenticated=True, source="test")


class HitlFixture(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmpdir.name, "hitl.db")
        store = ApprovalStore(self.db)
        self.service = ApprovalService(store)
        self.pending_id = self.service.create_request(
            {
                "run_id": "TASK-20261130080000-HITL01",
                "task_id": "T1",
                "requesting_agent": "system_architect",
                "approval_type": "file_modification",
                "description": "the shared contract must change",
                "requested_action": {"action": "file.modify",
                                     "target": "src/types/index.ts"},
                "risk_level": "high",
            },
            _requester("system_architect"),
        ).approval.approval_id
        self.decided_id = self.service.create_request(
            {
                "run_id": "TASK-20261130080000-HITL02",
                "task_id": "T2",
                "requesting_agent": "backend_engineer",
                "approval_type": "dependency_install",
                "description": "install a dependency",
                "requested_action": {"action": "dependency.install"},
                "risk_level": "medium",
            },
            _requester("backend_engineer"),
        ).approval.approval_id
        self.service.reject(self.decided_id, _approver(), reason="not needed")
        self.store = store

    def tearDown(self):
        try:
            self.store.close()
        except Exception:  # pragma: no cover - defensive
            pass
        self.tmpdir.cleanup()


class SnapshotTest(HitlFixture):
    def test_pending_and_history_are_separated(self):
        data = dashboard_hitl.snapshot(self.db)
        self.assertTrue(data["available"])
        self.assertIsNone(data["error"])
        pending = {item["approval_id"] for item in data["pending"]}
        history = {item["approval_id"] for item in data["history"]}
        self.assertEqual(pending, {self.pending_id})
        self.assertEqual(history, {self.decided_id})

    def test_decision_and_escalation_are_visible(self):
        data = dashboard_hitl.snapshot(self.db)
        self.assertIn(
            self.decided_id, {item["approval_id"] for item in data["history"]}
        )
        decided = data["history"][0]
        self.assertEqual(decided["status"], "REJECTED")
        self.assertEqual(decided["decision"]["actor"], "alice")
        self.assertEqual(decided["decision"]["reason"], "not needed")
        pending = data["pending"][0]
        self.assertIn("shared_contract", dashboard_hitl.escalation_reason(pending))
        self.assertIn("shared contract", dashboard_hitl.escalation_reason(pending).lower())

    def test_counters_and_time_left(self):
        data = dashboard_hitl.snapshot(self.db)
        counters = dashboard_hitl.summarise(data["pending"], data["history"])
        self.assertEqual(counters["pending"], 1)
        self.assertEqual(counters["history"], 1)
        self.assertEqual(counters["by_risk"].get("high"), 1)
        self.assertEqual(dashboard_hitl.time_left(None), "-")
        self.assertEqual(dashboard_hitl.time_left("not-a-date"), "not-a-date")
        self.assertIn("left", dashboard_hitl.time_left("2099-01-01T00:00:00+00:00"))
        self.assertEqual(dashboard_hitl.time_left("2000-01-01T00:00:00+00:00"), "expired")

    def test_missing_database_is_not_an_error(self):
        data = dashboard_hitl.snapshot(os.path.join(self.tmpdir.name, "absent.db"))
        self.assertFalse(data["available"])
        self.assertEqual(data["pending"], [])
        self.assertIn("no approval database", data["error"])

    def test_empty_database_is_not_an_error(self):
        empty = os.path.join(self.tmpdir.name, "empty.db")
        open(empty, "wb").close()
        data = dashboard_hitl.snapshot(empty)
        self.assertFalse(data["available"])
        self.assertEqual(data["error"], "no approvals recorded in this database")

    def test_resolve_db_path_follows_the_state_directory(self):
        self.assertEqual(
            dashboard_hitl.resolve_db_path(None, "/tmp/some-state"),
            "/tmp/some-state/hitl.db",
        )
        self.assertTrue(
            dashboard_hitl.resolve_db_path("/x/state.db").endswith("hitl.db")
        )

    def test_audit_trail_records_request_and_decision(self):
        trail = dashboard_hitl.audit_trail(self.db, self.decided_id)
        self.assertTrue(trail)
        kinds = {str(entry.get("event")) for entry in trail}
        self.assertIn("alice", {str(entry.get("actor")) for entry in trail})
        self.assertTrue(any(entry.get("message") for entry in trail))
        self.assertTrue(kinds, f"expected audit records, got {trail}")
        self.assertIn("APPROVAL_REQUESTED", kinds)
        self.assertIn("APPROVAL_REJECTED", kinds)


class DecideTest(HitlFixture):
    def test_approving_through_the_dashboard_updates_the_run(self):
        ok, message = dashboard_hitl.decide(
            self.db, self.pending_id, "approve",
            actor="alice", role="approver", reason="reviewed in the dashboard",
        )
        self.assertTrue(ok, message)
        data = dashboard_hitl.snapshot(self.db)
        self.assertEqual([item["approval_id"] for item in data["pending"]], [])
        decided = [
            item for item in data["history"]
            if item["approval_id"] == self.pending_id
        ][0]
        self.assertEqual(decided["status"], "APPROVED")
        self.assertEqual(decided["decision"]["reason"], "reviewed in the dashboard")

    def test_self_approval_is_refused(self):
        ok, message = dashboard_hitl.decide(
            self.db, self.pending_id, "approve", actor="system_architect"
        )
        self.assertFalse(ok)
        self.assertIn("own request", message)
        data = dashboard_hitl.snapshot(self.db)
        self.assertEqual(len(data["pending"]), 1, "a refused decision must not change state")

    def test_rejects_request_changes_and_cancel(self):
        # request-changes keeps the request PENDING with a recorded decision;
        # the other three end it. Each is asserted where it actually lands.
        expectations = (
            ("reject", "REJECTED"),
            ("request-changes", "PENDING"),
            ("cancel", "CANCELLED"),
        )
        for kind, expected in expectations:
            with self.subTest(kind=kind):
                created = self.service.create_request(
                    {
                        "run_id": "TASK-DECIDE",
                        "task_id": "T9",
                        "requesting_agent": "system_architect",
                        "approval_type": "file_modification",
                        "description": "message",
                        "requested_action": {"action": "file.modify"},
                        "risk_level": "low",
                    },
                    _requester("system_architect"),
                ).approval.approval_id
                ok, message = dashboard_hitl.decide(
                    self.db, created, kind, actor="alice", reason="because"
                )
                self.assertTrue(ok, message)
                data = dashboard_hitl.snapshot(self.db)
                everywhere = data["pending"] + data["history"]
                match = [
                    item for item in everywhere if item["approval_id"] == created
                ]
                self.assertEqual(match[0]["status"], expected)
                if kind != "request-changes":
                    self.assertEqual(match[0]["decision"]["kind"], expected)

    def test_request_changes_leaves_the_request_pending(self):
        ok, message = dashboard_hitl.decide(
            self.db, self.pending_id, "request-changes", actor="alice",
            reason="please justify the contract change",
        )
        self.assertTrue(ok, message)
        data = dashboard_hitl.snapshot(self.db)
        pending = [
            item for item in data["pending"] if item["approval_id"] == self.pending_id
        ]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["status"], "PENDING")
        trail = dashboard_hitl.audit_trail(self.db, self.pending_id)
        self.assertIn("APPROVAL_CHANGES_REQUESTED",
                      {str(entry.get("event")) for entry in trail})

    def test_unknown_kind_and_unknown_approval_are_friendly(self):
        ok, message = dashboard_hitl.decide(self.db, self.pending_id, "nonsense", actor="alice")
        self.assertFalse(ok)
        self.assertIn("unknown decision", message)
        ok, message = dashboard_hitl.decide(
            self.db, "APR-does-not-exist", "approve", actor="alice"
        )
        self.assertFalse(ok)
        self.assertTrue(message)


class HitlTabTest(HitlFixture):
    """Build the tab with real Tk and drive a decision from it."""

    def setUp(self):
        HitlFixture.setUp(self)
        try:
            import tkinter as tk

            self.root = tk.Tk()
            self.root.withdraw()
        except Exception as exc:  # pragma: no cover - platform dependent
            self.skipTest(f"tkinter unavailable: {exc}")
        from tkinter import ttk

        from orchestrator.dashboard_hitl_ui import build_hitl_tab

        self.frame = ttk.Frame(self.root)
        self.frame.pack()
        self.handles = build_hitl_tab(self.frame, self.db)
        self._pump()

    def tearDown(self):
        try:
            if getattr(self, "root", None) is not None:
                self.root.destroy()
        except Exception:  # pragma: no cover - defensive
            pass
        HitlFixture.tearDown(self)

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

    def test_tab_lists_pending_and_decided_approvals(self):
        trees = self._trees()
        self.assertGreaterEqual(len(trees), 3)
        pending, _audit, history = trees[0], trees[1], trees[2]
        pending_ids = {pending.item(i)["values"][0] for i in pending.get_children()}
        self.assertIn(self.pending_id, pending_ids)
        history_ids = {history.item(i)["values"][0] for i in history.get_children()}
        self.assertIn(self.decided_id, history_ids)
        summary = self.root.getvar(str(self._summary_var()))
        self.assertIn("1 waiting", summary)

    def _summary_var(self, frame=None):
        from tkinter import ttk

        for widget in self._labels(frame):
            if widget.cget("style") == "Title.TLabel":
                return widget["textvariable"]
        return None

    def _labels(self, frame=None):
        from tkinter import ttk

        found = []

        def walk(widget):
            if isinstance(widget, ttk.Label):
                found.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(frame if frame is not None else self.frame)
        return found

    def _message_text(self):
        for widget in self._labels():
            if str(widget.cget("width")) == "46":
                return str(self.root.getvar(str(widget["textvariable"])))
        return ""

    def test_approving_from_the_dashboard_writes_through_the_subsystem(self):
        trees = self._trees()
        pending = trees[0]
        pending.selection_set(str(self.pending_id))
        pending.focus(str(self.pending_id))
        pending.event_generate("<<TreeviewSelect>>")
        self._pump()
        buttons = {b["text"]: b for b in self._buttons()}
        buttons["✓ Approve"].invoke()
        self._pump()
        data = dashboard_hitl.snapshot(self.db)
        self.assertEqual([item["approval_id"] for item in data["pending"]], [])
        approved = [
            item for item in data["history"]
            if item["approval_id"] == self.pending_id
        ][0]
        self.assertEqual(approved["status"], "APPROVED")
        self.assertIn("approve recorded", self._message_text())

    def test_self_approval_from_the_dashboard_is_refused(self):
        entries = []

        def walk(widget):
            if widget.winfo_class() == "TEntry":
                entries.append(widget)
            for child in widget.winfo_children():
                walk(child)

        walk(self.frame)
        actor_entry = entries[0]
        actor_entry.delete(0, "end")
        actor_entry.insert(0, "system_architect")
        self._pump()
        trees = self._trees()
        trees[0].selection_set(str(self.pending_id))
        trees[0].event_generate("<<TreeviewSelect>>")
        self._pump()
        buttons = {b["text"]: b for b in self._buttons()}
        buttons["✓ Approve"].invoke()
        self._pump()
        self.assertIn("own request", self._message_text())
        data = dashboard_hitl.snapshot(self.db)
        self.assertEqual(len(data["pending"]), 1, "refused decisions must not persist")

    def test_empty_database_renders_without_error(self):
        empty = os.path.join(self.tmpdir.name, "nobody.db")
        from tkinter import ttk

        from orchestrator.dashboard_hitl_ui import build_hitl_tab

        frame = ttk.Frame(self.root)
        frame.pack()
        handles = build_hitl_tab(frame, empty, hitl_db=empty)
        self._pump()
        self.assertIn("reload", handles)
        summary = str(self.root.getvar(str(self._summary_var(frame))))
        self.assertIn("no approval database", summary)
        frame.destroy()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()