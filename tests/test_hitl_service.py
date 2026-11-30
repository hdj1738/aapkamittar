"""Tests for the approval service: lifecycle, authorization and idempotency."""

from __future__ import annotations

import tempfile
import unittest

import hitl_test_support as support

from orchestrator.hitl.events import CallbackEventEmitter
from orchestrator.hitl.models import (
    AuthenticationError,
    Conflict,
    Expired,
    NotFound,
    Unauthorized,
    ValidationError,
)


class ServiceLifecycleTest(unittest.TestCase):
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

    def _create(self, **overrides):
        payload = support.request_payload(**overrides)
        principal = self.agent
        agent_name = payload.get("requesting_agent")
        if agent_name and agent_name != self.agent.actor:
            principal = support.agent(agent_name)
        return self.service.create_request(payload, principal)

    def test_create_request_records_pending_state_and_event(self):
        created = self._create()
        self.assertEqual(created.approval.status.value, "PENDING")
        self.assertEqual(created.approval.requesting_agent, "system_architect")
        self.assertEqual(created.approval.policy_key, "shared_contract_change")
        self.assertFalse(created.deduplicated)
        self.assertEqual(len(self.emitter.of_type("APPROVAL_REQUESTED")), 1)
        audit = self.service.audit(created.approval.approval_id, self.human)
        self.assertEqual(audit[0]["event"], "APPROVAL_REQUESTED")

    def test_approval_moves_to_approved_and_is_auditable(self):
        created = self._create()
        result = self.service.approve(
            created.approval.approval_id, self.human, reason="reviewed"
        )
        self.assertEqual(result.approval.status.value, "APPROVED")
        self.assertEqual(result.approval.decision.actor, "alice")
        self.assertFalse(result.idempotent)
        self.assertEqual(len(self.emitter.of_type("APPROVAL_APPROVED")), 1)
        events = [entry["event"] for entry in self.service.audit(created.approval.approval_id, self.human)]
        self.assertEqual(events, ["APPROVAL_REQUESTED", "APPROVAL_APPROVED"])

    def test_rejection_is_recorded(self):
        created = self._create()
        result = self.service.reject(created.approval.approval_id, self.human, reason="no")
        self.assertEqual(result.approval.status.value, "REJECTED")
        self.assertEqual(result.approval.decision.reason, "no")

    def test_cancellation_by_the_requester_is_allowed(self):
        created = self._create()
        result = self.service.cancel(created.approval.approval_id, self.agent)
        self.assertEqual(result.approval.status.value, "CANCELLED")
        self.assertEqual(len(self.emitter.of_type("APPROVAL_CANCELLED")), 1)

    def test_expiry_is_deterministic(self):
        created = self._create(expires_in=60)
        self.clock.advance(120)
        expired = self.service.expire_due()
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0].status.value, "EXPIRED")
        self.assertEqual(expired[0].decision.actor, "system:expiry")
        self.assertEqual(len(self.emitter.of_type("APPROVAL_EXPIRED")), 1)

    def test_expired_request_cannot_be_approved(self):
        created = self._create(expires_in=60)
        self.clock.advance(120)
        with self.assertRaises(Expired):
            self.service.approve(created.approval.approval_id, self.human)
        stored = self.service.get(created.approval.approval_id, self.human)
        self.assertEqual(stored.status.value, "EXPIRED")

    def test_invalid_transition_is_rejected(self):
        created = self._create()
        self.service.reject(created.approval.approval_id, self.human)
        with self.assertRaises(Conflict):
            self.service.approve(created.approval.approval_id, self.human)
        stored = self.service.get(created.approval.approval_id, self.human)
        self.assertEqual(stored.status.value, "REJECTED")
        self.assertEqual(stored.decision.actor, "alice")

    def test_repeated_identical_decision_is_idempotent(self):
        created = self._create()
        first = self.service.approve(created.approval.approval_id, self.human, reason="ok")
        second = self.service.approve(created.approval.approval_id, self.human, reason="ok")
        self.assertFalse(first.idempotent)
        self.assertTrue(second.idempotent)
        self.assertEqual(
            first.approval.decision.decision_id, second.approval.decision.decision_id
        )
        self.assertEqual(len(self.emitter.of_type("APPROVAL_APPROVED")), 1)

    def test_duplicate_requests_are_deduplicated(self):
        first = self._create()
        second = self._create()
        self.assertTrue(second.deduplicated)
        self.assertEqual(first.approval.approval_id, second.approval.approval_id)

    def test_duplicate_requests_can_be_disabled(self):
        first = self._create()
        payload = support.request_payload(dedupe=False)
        second = self.service.create_request(payload, self.agent)
        self.assertFalse(second.deduplicated)
        self.assertNotEqual(first.approval.approval_id, second.approval.approval_id)

    def test_clarification_keeps_the_request_pending_and_is_audited(self):
        created = self._create()
        updated = self.service.request_changes(
            created.approval.approval_id, self.human, message="which file exactly?"
        )
        self.assertEqual(updated.status.value, "PENDING")
        events = [entry["event"] for entry in self.service.audit(created.approval.approval_id, self.human)]
        self.assertIn("APPROVAL_CHANGES_REQUESTED", events)
        self.assertEqual(len(self.emitter.of_type("APPROVAL_CHANGES_REQUESTED")), 1)

    def test_clarification_requires_a_message(self):
        created = self._create()
        with self.assertRaises(ValidationError):
            self.service.request_changes(created.approval.approval_id, self.human, message="  ")

    def test_history_and_pending_views(self):
        pending_request = self._create()
        decided = self._create(
            run_id="TASK-2",
            task_id="T2",
            requesting_agent="backend_engineer",
            requested_action={"action": "dependency.install", "target": "pip install x"},
        )
        self.service.approve(decided.approval.approval_id, self.human)

        pending, pending_total = self.service.pending(self.human)
        history, history_total = self.service.history(self.human)
        self.assertEqual(pending_total, 1)
        self.assertEqual(pending[0].approval_id, pending_request.approval.approval_id)
        self.assertEqual(history_total, 1)
        self.assertEqual(history[0].approval_id, decided.approval.approval_id)

    def test_requests_can_be_listed_per_run(self):
        self._create()
        items, total = self.service.for_run("TASK-20261129120000-ABCDEF", self.human)
        self.assertEqual(total, 1)
        self.assertEqual(items[0].run_id, "TASK-20261129120000-ABCDEF")

    def test_wait_for_decision_times_out_without_authorizing(self):
        created = self._create()
        request = self.service.wait_for_decision(
            created.approval.approval_id, timeout=0.05, poll_interval=0.01
        )
        self.assertEqual(request.status.value, "PENDING")


class AuthorizationTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store, self.service, self.clock = support.make_service(
            self.tmpdir.name, approver_allowlist=("alice",)
        )
        self.agent = support.agent("system_architect")
        self.human = support.approver("alice")

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()

    def _create(self):
        return self.service.create_request(support.request_payload(), self.agent)

    def test_missing_identity_is_rejected(self):
        with self.assertRaises(AuthenticationError):
            self.service.create_request(support.request_payload(), support.anonymous())
        created = self._create()
        with self.assertRaises(AuthenticationError):
            self.service.get(created.approval.approval_id, support.anonymous())

    def test_agent_may_not_decide(self):
        created = self._create()
        with self.assertRaises(Unauthorized):
            self.service.approve(created.approval.approval_id, self.agent)

    def test_agent_may_not_approve_its_own_request(self):
        created = self._create()
        with self.assertRaises(Unauthorized):
            self.service.approve(
                created.approval.approval_id, support.approver("system_architect")
            )

    def test_approver_outside_the_allowlist_is_rejected(self):
        created = self._create()
        with self.assertRaises(Unauthorized):
            self.service.approve(created.approval.approval_id, support.approver("mallory"))

    def test_caller_may_not_request_for_another_agent(self):
        with self.assertRaises(Unauthorized):
            self.service.create_request(
                support.request_payload(requesting_agent="someone_else"), self.agent
            )

    def test_unknown_approval_id_raises_not_found(self):
        with self.assertRaises(NotFound):
            self.service.approve("APR-20261129T120000Z-NOPE", self.human)

    def test_invalid_approval_id_format_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.get("not-an-id", self.human)


if __name__ == "__main__":
    unittest.main()
