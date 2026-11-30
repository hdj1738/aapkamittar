"""Tests for the HITL contracts, validation and the approval state machine."""

from __future__ import annotations

import unittest

import hitl_test_support as support  # noqa: F401  (path bootstrap)

from orchestrator.hitl.models import (
    ApprovalStatus,
    DecisionKind,
    Expired,
    InvalidTransition,
    RiskLevel,
    ValidationError,
    can_transition,
    compute_dedupe_key,
    highest_risk,
    new_approval_id,
    normalize_create_payload,
    parse_iso,
    require_transition,
    validate_approval_id,
)


class StateMachineTest(unittest.TestCase):
    def test_pending_can_only_reach_terminal_states(self):
        self.assertTrue(can_transition(ApprovalStatus.PENDING, ApprovalStatus.APPROVED))
        self.assertTrue(can_transition(ApprovalStatus.PENDING, ApprovalStatus.REJECTED))
        self.assertTrue(can_transition(ApprovalStatus.PENDING, ApprovalStatus.CANCELLED))
        self.assertTrue(can_transition(ApprovalStatus.PENDING, ApprovalStatus.EXPIRED))

    def test_terminal_states_never_transition(self):
        for status in (
            ApprovalStatus.APPROVED,
            ApprovalStatus.REJECTED,
            ApprovalStatus.CANCELLED,
            ApprovalStatus.EXPIRED,
        ):
            for target in ApprovalStatus:
                if target == status:
                    # Re-applying the same decision is handled as an idempotent
                    # no-op by the store, not as a state transition.
                    continue
                self.assertFalse(
                    can_transition(status, target),
                    f"{status.value} -> {target.value} must be rejected",
                )

    def test_require_transition_raises_for_invalid_moves(self):
        with self.assertRaises(InvalidTransition):
            require_transition(ApprovalStatus.APPROVED, ApprovalStatus.REJECTED)
        require_transition(ApprovalStatus.PENDING, ApprovalStatus.APPROVED)

    def test_decision_kind_parsing_is_case_insensitive(self):
        self.assertEqual(DecisionKind.parse("approved"), DecisionKind.APPROVED)
        with self.assertRaises(ValidationError):
            DecisionKind.parse("maybe")

    def test_risk_ordering(self):
        self.assertEqual(
            highest_risk(RiskLevel.LOW, RiskLevel.CRITICAL, RiskLevel.MEDIUM),
            RiskLevel.CRITICAL,
        )


class ValidationTest(unittest.TestCase):
    def test_minimal_payload_is_normalised(self):
        normalized = normalize_create_payload(
            {
                "run_id": "TASK-1",
                "requesting_agent": "agent-1",
                "approval_type": "file_modification",
                "description": "needs a human",
                "requested_action": {"action": "file.modify"},
            }
        )
        self.assertEqual(normalized.risk_level, RiskLevel.MEDIUM)
        self.assertEqual(normalized.task_id, None)
        self.assertTrue(normalized.expires_at > normalized.created_at)
        self.assertTrue(normalized.dedupe_key)

    def test_required_fields_are_enforced(self):
        base = {
            "run_id": "TASK-1",
            "requesting_agent": "agent-1",
            "approval_type": "file_modification",
            "description": "needs a human",
            "requested_action": {"action": "file.modify"},
        }
        for field in ("run_id", "requesting_agent", "approval_type", "description"):
            payload = dict(base)
            payload.pop(field)
            with self.assertRaises(ValidationError):
                normalize_create_payload(payload)

    def test_requested_action_must_not_be_empty(self):
        with self.assertRaises(ValidationError):
            normalize_create_payload(
                {
                    "run_id": "TASK-1",
                    "requesting_agent": "agent-1",
                    "approval_type": "file_modification",
                    "description": "needs a human",
                    "requested_action": {},
                }
            )

    def test_expiry_must_be_in_the_future_and_bounded(self):
        base = {
            "run_id": "TASK-1",
            "requesting_agent": "agent-1",
            "approval_type": "file_modification",
            "description": "needs a human",
            "requested_action": {"action": "file.modify"},
        }
        with self.assertRaises(ValidationError):
            normalize_create_payload({**base, "expires_in": 0})
        with self.assertRaises(ValidationError):
            normalize_create_payload({**base, "expires_in": 10**9})
        with self.assertRaises(ValidationError):
            normalize_create_payload(
                {**base, "expires_at": "2000-01-01T00:00:00+00:00"}
            )

    def test_invalid_identifiers_are_rejected(self):
        with self.assertRaises(ValidationError):
            validate_approval_id("not-an-approval")
        with self.assertRaises(ValidationError):
            validate_approval_id("")
        self.assertTrue(validate_approval_id(new_approval_id()))

    def test_dedupe_key_is_stable_for_equivalent_requests(self):
        action = {"action": "file.modify", "target": "src/types/index.ts"}
        first = compute_dedupe_key(
            run_id="TASK-1",
            task_id="T1",
            requesting_agent="agent-1",
            approval_type="file_modification",
            requested_action=action,
        )
        second = compute_dedupe_key(
            run_id="TASK-1",
            task_id="T1",
            requesting_agent="agent-1",
            approval_type="file_modification",
            requested_action=dict(reversed(list(action.items()))),
        )
        self.assertEqual(first, second)

    def test_non_serialisable_payload_is_rejected(self):
        with self.assertRaises(ValidationError):
            normalize_create_payload(
                {
                    "run_id": "TASK-1",
                    "requesting_agent": "agent-1",
                    "approval_type": "file_modification",
                    "description": "needs a human",
                    "requested_action": {"action": "file.modify"},
                    "metadata": {"bad": object()},
                }
            )

    def test_parse_iso_handles_zulu_and_naive_values(self):
        self.assertEqual(parse_iso("2026-01-01T00:00:00Z").hour, 0)
        self.assertIsNotNone(parse_iso("2026-01-01T00:00:00").tzinfo)


if __name__ == "__main__":
    unittest.main()
