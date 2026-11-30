"""Integration tests for the pause/resume adapter and the approval gate."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest

import hitl_test_support as support

from orchestrator.hitl.adapter import AdapterError, ApprovalGate, RecordingAdapter
from orchestrator.hitl.events import CallbackEventEmitter


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.emitter = CallbackEventEmitter()
        self.store, self.service, self.clock = support.make_service(
            self.tmpdir.name, emitter=self.emitter
        )
        self.agent = support.agent("system_architect")
        self.human = support.approver("alice")

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()

    def _run_gate(self, gate, timeout=5.0):
        box: dict = {}

        def target():
            try:
                box["result"] = gate.request_and_wait(
                    support.request_payload(), self.agent, timeout=timeout
                )
            except Exception as exc:  # noqa: BLE001 - captured for assertions
                box["error"] = exc

        thread = threading.Thread(target=target)
        thread.start()
        return thread, box

    def _wait_for_pause(self, adapter, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline and not adapter.paused:
            time.sleep(0.01)
        self.assertTrue(adapter.paused, "the orchestrator adapter was never paused")

    def test_agent_request_pauses_then_resumes_after_approval(self):
        adapter = RecordingAdapter()
        gate = ApprovalGate(self.service, adapter, poll_interval=0.01)
        thread, box = self._run_gate(gate)

        self._wait_for_pause(adapter)
        approval_id = adapter.paused[0].approval_id
        self.service.approve(approval_id, self.human, reason="ok")

        thread.join(5)
        self.assertNotIn("error", box)
        result = box["result"]
        self.assertTrue(result.paused)
        self.assertTrue(result.resumed)
        self.assertEqual(result.outcome, "RESUMED")
        self.assertEqual(len(adapter.resumed), 1)
        self.assertEqual(len(adapter.aborted), 0)

        event_types = [event.event_type for event in self.emitter.events]
        self.assertIn("APPROVAL_REQUESTED", event_types)
        self.assertIn("APPROVAL_APPROVED", event_types)
        self.assertIn("EXECUTION_PAUSED", event_types)
        self.assertIn("EXECUTION_RESUMED", event_types)

    def test_rejection_aborts_and_never_resumes(self):
        adapter = RecordingAdapter()
        gate = ApprovalGate(self.service, adapter, poll_interval=0.01)
        thread, box = self._run_gate(gate)

        self._wait_for_pause(adapter)
        self.service.reject(adapter.paused[0].approval_id, self.human, reason="no")

        thread.join(5)
        result = box["result"]
        self.assertFalse(result.resumed)
        self.assertEqual(result.outcome, "REJECTED")
        self.assertEqual(len(adapter.resumed), 0)
        self.assertEqual(len(adapter.aborted), 1)
        self.assertIn("EXECUTION_ABORTED", [event.event_type for event in self.emitter.events])

    def test_expired_approval_aborts_the_workflow(self):
        adapter = RecordingAdapter()
        gate = ApprovalGate(self.service, adapter, poll_interval=0.01)
        thread, box = self._run_gate(gate)

        self._wait_for_pause(adapter)
        self.clock.advance(3600)

        thread.join(5)
        result = box["result"]
        self.assertFalse(result.resumed)
        self.assertEqual(result.outcome, "EXPIRED")
        self.assertEqual(len(adapter.resumed), 0)
        self.assertEqual(len(adapter.aborted), 1)

    def test_failed_resume_is_reported_and_not_retried(self):
        adapter = RecordingAdapter(fail_resume=True)
        gate = ApprovalGate(self.service, adapter, poll_interval=0.01)
        thread, box = self._run_gate(gate)

        self._wait_for_pause(adapter)
        self.service.approve(adapter.paused[0].approval_id, self.human)

        thread.join(5)
        result = box["result"]
        self.assertFalse(result.resumed)
        self.assertEqual(result.outcome, "RESUME_FAILED")
        self.assertFalse(result.resume_result.accepted)
        self.assertIn(
            "EXECUTION_RESUME_FAILED",
            [event.event_type for event in self.emitter.events],
        )

    def test_pause_failure_is_surfaced(self):
        adapter = RecordingAdapter(fail_pause=True)
        gate = ApprovalGate(self.service, adapter, poll_interval=0.01)
        thread, box = self._run_gate(gate)
        thread.join(5)
        self.assertIsInstance(box.get("error"), AdapterError)

    def test_governance_is_still_required_after_an_approval(self):
        adapter = RecordingAdapter()
        gate = ApprovalGate(self.service, adapter, poll_interval=0.01)
        thread, box = self._run_gate(gate)

        self._wait_for_pause(adapter)
        approval_id = adapter.paused[0].approval_id
        self.service.approve(approval_id, self.human)
        thread.join(5)

        authorization = self.service.authorize_execution(
            approval_id=approval_id,
            action="file.modify",
            target="src/types/index.ts",
            category="file",
            agent="system_architect",
            run_id="TASK-20261129120000-ABCDEF",
            task_id="T1",
        )
        self.assertTrue(authorization.allowed)
        self.assertTrue(authorization.governance_required)
        self.assertTrue(authorization.approval_satisfied)

    def test_pause_state_is_persisted_for_audit(self):
        adapter = RecordingAdapter()
        gate = ApprovalGate(self.service, adapter, poll_interval=0.01)
        thread, box = self._run_gate(gate)

        self._wait_for_pause(adapter)
        approval_id = adapter.paused[0].approval_id
        self.service.approve(approval_id, self.human)
        thread.join(5)

        pauses = self.store.pauses_for_approval(approval_id)
        self.assertEqual(len(pauses), 1)
        self.assertEqual(pauses[0]["state"], "RESUMED")

        audit_events = [entry["event"] for entry in self.service.audit(approval_id, self.human)]
        self.assertIn("EXECUTION_PAUSED", audit_events)
        self.assertIn("EXECUTION_RESUMED", audit_events)


if __name__ == "__main__":
    unittest.main()
