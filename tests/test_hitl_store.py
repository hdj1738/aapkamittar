"""Tests for the durable HITL persistence layer."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import hitl_test_support as support

from orchestrator.hitl.models import (
    ApprovalRequest,
    ApprovalStatus,
    Conflict,
    DecisionKind,
    Expired,
    NotFound,
    RiskLevel,
)
from orchestrator.hitl.store import ApprovalStore, default_db_path


def _request(approval_id: str = "APR-20261129T120000Z-AAAAAAAAAA") -> ApprovalRequest:
    # Timestamps are relative to the real clock: the store compares expiry
    # against the wall clock unless a caller injects ``now``, so hard-coded
    # dates would make these tests expire and fail on any later day.
    now = datetime.now(timezone.utc)
    return ApprovalRequest(
        approval_id=approval_id,
        run_id="TASK-1",
        task_id="T1",
        requesting_agent="system_architect",
        approval_type="file_modification",
        description="change the shared contract",
        requested_action={"action": "file.modify", "target": "src/types/index.ts"},
        risk_level=RiskLevel.HIGH,
        status=ApprovalStatus.PENDING,
        created_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
        policy_key="shared_contract_change",
    )


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "approvals.db")
        self.store = ApprovalStore(self.db_path)

    def tearDown(self):
        try:
            self.store.close()
        except Exception:
            pass
        self.tmpdir.cleanup()

    def test_schema_is_versioned_and_namespaced(self):
        self.assertEqual(self.store.schema_version(), "1")
        with self.store._lock:
            tables = {
                row["name"]
                for row in self.store._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        for table in (
            "hitl_approvals",
            "hitl_decisions",
            "hitl_audit",
            "hitl_pauses",
            "hitl_meta",
        ):
            self.assertIn(table, tables)
        self.assertNotIn("events", tables)
        self.assertNotIn("runs", tables)

    def test_create_and_read_back(self):
        created = self.store.create(_request())
        self.assertEqual(created.status, ApprovalStatus.PENDING)
        loaded = self.store.get(created.approval_id)
        self.assertEqual(loaded.requested_action["target"], "src/types/index.ts")
        self.assertEqual(loaded.policy_key, "shared_contract_change")
        self.assertIsNone(loaded.decision)

    def test_decision_is_recorded_once_and_is_idempotent(self):
        created = self.store.create(_request())
        stored, idempotent = self.store.record_decision(
            created.approval_id,
            DecisionKind.APPROVED,
            actor="alice",
            reason="looks fine",
        )
        self.assertFalse(idempotent)
        self.assertEqual(stored.status, ApprovalStatus.APPROVED)
        self.assertEqual(stored.decision.actor, "alice")

        again, idempotent = self.store.record_decision(
            created.approval_id,
            DecisionKind.APPROVED,
            actor="alice",
        )
        self.assertTrue(idempotent)
        self.assertEqual(again.decision.actor, "alice")

    def test_conflicting_decision_is_rejected(self):
        created = self.store.create(_request())
        self.store.record_decision(
            created.approval_id, DecisionKind.REJECTED, actor="alice"
        )
        with self.assertRaises(Conflict):
            self.store.record_decision(
                created.approval_id, DecisionKind.APPROVED, actor="bob"
            )
        stored = self.store.get(created.approval_id)
        self.assertEqual(stored.status, ApprovalStatus.REJECTED)
        self.assertEqual(stored.decision.actor, "alice")

    def test_unknown_approval_raises_not_found(self):
        with self.assertRaises(NotFound):
            self.store.record_decision(
                "APR-20261129T120000Z-UNKNOWNXXXX", DecisionKind.APPROVED, actor="alice"
            )

    def test_expired_request_cannot_be_approved(self):
        created = self.store.create(_request())
        after_expiry = support.parse_iso(created.expires_at) + timedelta(minutes=1)
        with self.assertRaises(Expired):
            self.store.record_decision(
                created.approval_id,
                DecisionKind.APPROVED,
                actor="alice",
                now=after_expiry,
            )
        stored = self.store.get(created.approval_id)
        self.assertEqual(stored.status, ApprovalStatus.EXPIRED)
        self.assertEqual(stored.decision.actor, "system:expiry")

    def test_expire_due_transitions_pending_requests(self):
        created = self.store.create(_request())
        after_expiry = support.parse_iso(created.expires_at) + timedelta(minutes=1)
        expired = self.store.expire_due(now=after_expiry)
        self.assertEqual(expired, [created.approval_id])
        stored = self.store.get(created.approval_id)
        self.assertEqual(stored.status, ApprovalStatus.EXPIRED)
        events = [entry["event"] for entry in self.store.audit_trail(created.approval_id)]
        self.assertIn("APPROVAL_REQUESTED", events)
        self.assertIn("APPROVAL_EXPIRED", events)

    def test_decision_history_survives_a_restart(self):
        created = self.store.create(_request())
        self.store.record_decision(
            created.approval_id, DecisionKind.APPROVED, actor="alice", reason="ok"
        )
        self.store.close()

        reopened = ApprovalStore(self.db_path)
        try:
            loaded = reopened.get(created.approval_id)
            self.assertEqual(loaded.status, ApprovalStatus.APPROVED)
            self.assertEqual(loaded.decision.reason, "ok")
            audit = reopened.audit_trail(created.approval_id)
            self.assertEqual(
                [entry["event"] for entry in audit],
                ["APPROVAL_REQUESTED", "APPROVAL_APPROVED"],
            )
            history, total = reopened.history()
            self.assertEqual(total, 1)
            self.assertEqual(history[0].approval_id, created.approval_id)
        finally:
            reopened.close()

    def test_failed_decision_write_rolls_back(self):
        created = self.store.create(_request())
        with mock.patch.object(
            self.store,
            "_insert_decision_locked",
            side_effect=RuntimeError("simulated write failure"),
        ):
            with self.assertRaises(RuntimeError):
                self.store.record_decision(
                    created.approval_id, DecisionKind.APPROVED, actor="alice"
                )
        stored = self.store.get(created.approval_id)
        self.assertEqual(stored.status, ApprovalStatus.PENDING)
        self.assertIsNone(stored.decision)
        with self.store._lock:
            count = self.store._conn.execute(
                "SELECT COUNT(*) AS total FROM hitl_decisions"
            ).fetchone()["total"]
        self.assertEqual(count, 0)

    def test_concurrent_decisions_produce_one_winner(self):
        created = self.store.create(_request())
        barrier = threading.Barrier(2)
        outcomes: list = []
        lock = threading.Lock()

        def decide(kind: DecisionKind) -> None:
            barrier.wait()
            try:
                self.store.record_decision(created.approval_id, kind, actor="alice")
                with lock:
                    outcomes.append(("ok", kind))
            except Conflict as exc:
                with lock:
                    outcomes.append(("conflict", kind))
            except Exception as exc:  # pragma: no cover - defensive
                with lock:
                    outcomes.append(("error", kind, str(exc)))

        threads = [
            threading.Thread(target=decide, args=(DecisionKind.APPROVED,)),
            threading.Thread(target=decide, args=(DecisionKind.REJECTED,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        successes = [item for item in outcomes if item[0] == "ok"]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len([item for item in outcomes if item[0] == "conflict"]), 1)
        stored = self.store.get(created.approval_id)
        self.assertIn(stored.status, (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED))
        with self.store._lock:
            count = self.store._conn.execute(
                "SELECT COUNT(*) AS total FROM hitl_decisions WHERE approval_id = ?",
                (created.approval_id,),
            ).fetchone()["total"]
        self.assertEqual(count, 1)

    def test_pending_and_history_filters(self):
        pending_request = self.store.create(_request())
        now = datetime.now(timezone.utc)
        decided_request = self.store.create(
            ApprovalRequest(
                approval_id="APR-20261129T120001Z-BBBBBBBBBB",
                run_id="TASK-1",
                task_id="T2",
                requesting_agent="backend_engineer",
                approval_type="dependency_install",
                description="install",
                requested_action={"action": "dependency.install"},
                risk_level=RiskLevel.MEDIUM,
                status=ApprovalStatus.PENDING,
                created_at=now.isoformat(),
                expires_at=(now + timedelta(minutes=30)).isoformat(),
            )
        )
        self.store.record_decision(
            decided_request.approval_id, DecisionKind.REJECTED, actor="alice"
        )

        pending, pending_total = self.store.pending()
        self.assertEqual(pending_total, 1)
        self.assertEqual(pending[0].approval_id, pending_request.approval_id)

        history, history_total = self.store.history()
        self.assertEqual(history_total, 1)
        self.assertEqual(history[0].approval_id, decided_request.approval_id)

    def test_duplicate_dedupe_detection(self):
        first = self.store.create(_request())
        duplicate = self.store.create(
            _request("APR-20261129T120099Z-CCCCCCCCCC")
        )
        found = self.store.find_pending_by_dedupe(
            first.dedupe_key or "", now=support.parse_iso("2026-11-29T12:10:00+00:00")
        )
        self.assertIsNotNone(found)
        self.assertIn(found.approval_id, (first.approval_id, duplicate.approval_id))

    def test_pause_records_are_durable(self):
        created = self.store.create(_request())
        self.store.create_pause(
            pause_id="PAUSE-1",
            approval_id=created.approval_id,
            run_id="TASK-1",
            task_id="T1",
        )
        self.store.update_pause("PAUSE-1", "RESUMED")
        pause = self.store.get_pause("PAUSE-1")
        self.assertEqual(pause["state"], "RESUMED")
        self.assertEqual(len(self.store.pauses_for_approval(created.approval_id)), 1)


class DefaultPathTest(unittest.TestCase):
    def test_default_db_path_follows_state_dir(self):
        previous = os.environ.get("ORCHESTRATOR_STATE_DIR")
        os.environ["ORCHESTRATOR_STATE_DIR"] = "/tmp/hitl-state"
        try:
            self.assertTrue(default_db_path().endswith("approvals.db"))
        finally:
            if previous is None:
                os.environ.pop("ORCHESTRATOR_STATE_DIR", None)
            else:
                os.environ["ORCHESTRATOR_STATE_DIR"] = previous

    def test_explicit_database_path_is_respected(self):
        previous = os.environ.get("HITL_DB_PATH")
        os.environ["HITL_DB_PATH"] = "/tmp/custom-hitl.db"
        try:
            self.assertEqual(default_db_path(), "/tmp/custom-hitl.db")
        finally:
            if previous is None:
                os.environ.pop("HITL_DB_PATH", None)
            else:
                os.environ["HITL_DB_PATH"] = previous


if __name__ == "__main__":
    unittest.main()
