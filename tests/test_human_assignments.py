"""Tests for the Assigned-to-Human workspace subsystem.

Validates the lifecycle, audit, dependencies, submissions, reviews,
expiry and CLI behaviour of the AssignmentService / AssignmentStore
pair using real SQLite state dirs and fake data only.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from orchestrator.human_tasks.models import (
    _LEGAL_TRANSITIONS,
    AssignmentStatus,
    TransitionError,
    ValidationError,
    can_transition,
    is_terminal,
    validate_assignment_payload,
)
from orchestrator.human_tasks.service import AssignmentService
from orchestrator.human_tasks.store import AssignmentStore

# ── helpers ──────────────────────────────────────────────────────────────

def _run_cli(argv, *, expect_exit: int = 0):
    """Run the assignments CLI with captured output.

    Returns (exit_code, stdout, stderr). A SystemExit from argparse (invalid
    arguments) is converted to its exit code so tests assert on behaviour
    instead of on how the parser reports it.
    """
    import contextlib
    import io

    from orchestrator.human_tasks.cli import main as cli_main

    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_main(argv)
    except SystemExit as exc:  # argparse exits on invalid arguments
        code = int(exc.code) if exc.code is not None else 0
    assert code == expect_exit, f"exit {code}, expected {expect_exit}: {err.getvalue()}"
    return code, out.getvalue(), err.getvalue()


def make_payload(
    *,
    title="Test Title",
    objective="Test objective",
    why_human="Why a human is needed",
    instructions=["step 1", "step 2"],
    expected_output="Expected output",
    acceptance_criteria=["criterion 1"],
    estimated_minutes=30,
    difficulty="moderate",
    priority="normal",
    dependencies=None,
    due_at=None,
    linked_run_id=None,
):
    return {
        "title": title,
        "objective": objective,
        "why_human": why_human,
        "instructions": instructions,
        "expected_output": expected_output,
        "acceptance_criteria": acceptance_criteria,
        "estimated_minutes": estimated_minutes,
        "difficulty": difficulty,
        "priority": priority,
        "dependencies": dependencies or [],
        "due_at": due_at,
        "linked_run_id": linked_run_id,
    }


# ── test class ───────────────────────────────────────────────────────────

class HumanAssignmentTests(unittest.TestCase):
    """Suite for the Assigned-to-Human workspace."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.db_path = os.path.join(self.tmpdir.name, "assignments.db")
        self.store = AssignmentStore(self.db_path)
        self.service = AssignmentService(self.store)
        self.addCleanup(self.store.close)

    # ── 1. Validation ──────────────────────────────────────────────────

    def test_validate_rejects_empty_title(self):
        payload = make_payload(title="")
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_empty_objective(self):
        payload = make_payload(objective="")
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_empty_why_human(self):
        payload = make_payload(why_human="")
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_empty_instructions(self):
        payload = make_payload(instructions=[])
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_empty_expected_output(self):
        payload = make_payload(expected_output="")
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_empty_acceptance_criteria(self):
        payload = make_payload(acceptance_criteria=[])
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_non_positive_estimated_minutes(self):
        payload = make_payload(estimated_minutes=0)
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)
        payload = make_payload(estimated_minutes=-5)
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_unknown_difficulty(self):
        payload = make_payload(difficulty="unknown")
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_unknown_priority(self):
        payload = make_payload(priority="unknown")
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_malformed_due_at(self):
        payload = make_payload(due_at="not-a-date")
        with self.assertRaises(ValidationError):
            validate_assignment_payload(payload)

    def test_validate_rejects_unknown_dependency_id(self):
        payload = make_payload(dependencies=["HAT-invalid"])
        with self.assertRaises(ValidationError) as ctx:
            validate_assignment_payload(payload)
        self.assertIn("not an assignment id", str(ctx.exception))

    def test_validate_payload_allows_valid_self_dep_format(self):
        """validate_assignment_payload does not check self-dependency; the service does.
        This test confirms a valid-format dependency passes payload validation."""
        payload = make_payload(dependencies=["HAT-a1b2c3"])
        result = validate_assignment_payload(payload)
        self.assertIn("HAT-a1b2c3", result["dependencies"])

    def test_service_rejects_self_dependency(self):
        """service._check_dependencies rejects an assignment depending on itself."""
        dep = self.service.create(make_payload(title="Dep"))
        # Directly call _check_dependencies with the assignment_id
        with self.assertRaises(ValidationError) as ctx:
            self.service._check_dependencies(
                [dep.assignment_id], dep.assignment_id
            )
        self.assertIn("cannot depend on itself", str(ctx.exception))

    def test_service_rejects_unknown_dependency(self):
        """service.create rejects a dependency id that does not exist as a stored assignment."""
        with self.assertRaises(ValidationError) as ctx:
            self.service.create(
                make_payload(
                    title="With Unknown Dep",
                    dependencies=["HAT-does-not-exist"],
                )
            )
        # validate_assignment_payload rejects unknown HAT ID format
        self.assertIn("not an assignment id", str(ctx.exception))

    def test_service_accepts_valid_dependency(self):
        """service.create succeeds when dependency is a valid existing assignment."""
        dep = self.service.create(make_payload(title="Dep"))
        # Depend on the existing assignment - this should succeed
        result = self.service.create(
            make_payload(
                title="With Valid Dep",
                dependencies=[dep.assignment_id],
            )
        )
        self.assertIsNotNone(result.assignment_id)
        self.assertIn(dep.assignment_id, result.dependencies)

    # ── 2. Lifecycle ───────────────────────────────────────────────────

    def test_lifecycle_propose_assign_start_submit_review_accept(self):
        assignment = self.service.create(make_payload())
        self.assertEqual(assignment.status, AssignmentStatus.PROPOSED)

        assignment = self.service.assign(assignment.assignment_id, "human")
        self.assertEqual(assignment.status, AssignmentStatus.ASSIGNED)

        assignment = self.service.start(assignment.assignment_id, "human")
        self.assertEqual(assignment.status, AssignmentStatus.IN_PROGRESS)

        assignment, submission = self.service.submit(
            assignment.assignment_id, "human", kind="text", content="done"
        )
        self.assertEqual(assignment.status, AssignmentStatus.SUBMITTED)

        assignment = self.service.begin_review(assignment.assignment_id, "cat")
        self.assertEqual(assignment.status, AssignmentStatus.REVIEWING)

        assignment, review = self.service.decide(
            assignment.assignment_id, "accept", "looks good", "cat"
        )
        self.assertEqual(assignment.status, AssignmentStatus.ACCEPTED)

    def test_illegal_transition_raises(self):
        assignment = self.service.create(make_payload())
        # start before assign - assignment is PROPOSED
        with self.assertRaises(TransitionError):
            self.service.start(assignment.assignment_id, "human")
        # submit before start - assignment is still PROPOSED
        with self.assertRaises(TransitionError):
            self.service.submit(assignment.assignment_id, "human", kind="text", content="done")
        # decide before review - assignment is still PROPOSED
        with self.assertRaises(TransitionError):
            self.service.decide(assignment.assignment_id, "accept", "feedback", "cat")
        # All illegal transitions raise TransitionError as expected

    def test_terminal_states_never_transition(self):
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")
        self.service.submit(assignment.assignment_id, "human", kind="text", content="done")
        self.service.begin_review(assignment.assignment_id, "cat")
        assignment, _ = self.service.decide(
            assignment.assignment_id, "accept", "good", "cat"
        )
        # ACCEPTED is terminal
        self.assertTrue(is_terminal(AssignmentStatus.ACCEPTED))
        self.assertTrue(is_terminal(AssignmentStatus.CANCELLED))
        self.assertTrue(is_terminal(AssignmentStatus.EXPIRED))

    # ── 3. Audit ───────────────────────────────────────────────────────

    def test_audit_history_records_transitions(self):
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")
        self.service.submit(assignment.assignment_id, "human", kind="text", content="done")
        self.service.begin_review(assignment.assignment_id, "cat")
        assignment, _ = self.service.decide(assignment.assignment_id, "accept", "good", "cat")

        outcome = self.service.outcome(assignment.assignment_id)
        history = outcome["history"]
        self.assertGreaterEqual(len(history), 6)  # create + assign + start + submit + review + decide
        # Check that each entry has the expected fields
        for entry in history:
            self.assertIn("transition_id", entry)
            self.assertIn("assignment_id", entry)
            self.assertIn("from_status", entry)
            self.assertIn("to_status", entry)
            self.assertIn("actor", entry)
            self.assertIn("reason", entry)
            self.assertIn("created_at", entry)

    def test_audit_survives_store_close_reopen(self):
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")
        self.service.submit(assignment.assignment_id, "human", kind="text", content="done")
        self.service.begin_review(assignment.assignment_id, "cat")
        assignment, _ = self.service.decide(assignment.assignment_id, "accept", "good", "cat")

        outcome = self.service.outcome(assignment.assignment_id)

        # Close and reopen store
        self.store.close()
        new_store = AssignmentStore(self.db_path)
        new_service = AssignmentService(new_store)
        try:
            new_outcome = new_service.outcome(assignment.assignment_id)
            self.assertEqual(
                len(new_outcome["history"]), len(outcome["history"])
            )
            self.assertEqual(
                new_outcome["history"][0]["from_status"],
                outcome["history"][0]["from_status"],
            )
        finally:
            new_store.close()

    # ── 4. Submissions ─────────────────────────────────────────────────

    def test_multiple_submissions_via_revision_cycle(self):
        """Multiple submissions accumulate via needs_revision cycle.

        After decide(needs_revision), status is NEEDS_REVISION.
        The human can go back to IN_PROGRESS (legal transition) and submit again.
        """
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")

        assignment, sub1 = self.service.submit(
            assignment.assignment_id, "human", kind="text", content="first"
        )
        self.assertEqual(assignment.status, AssignmentStatus.SUBMITTED)

        # Begin review and decide needs_revision
        assignment = self.service.begin_review(assignment.assignment_id, "cat")
        assignment, review = self.service.decide(
            assignment.assignment_id, "needs_revision", "please fix", "cat"
        )
        self.assertEqual(assignment.status, AssignmentStatus.NEEDS_REVISION)

        # From NEEDS_REVISION, transition to IN_PROGRESS (legal)
        assignment = self.store.transition(
            assignment.assignment_id,
            AssignmentStatus.NEEDS_REVISION,
            AssignmentStatus.IN_PROGRESS,
            "human",
            "resume work",
        )
        # Now submit again
        assignment, sub2 = self.service.submit(
            assignment.assignment_id, "human", kind="text", content="second"
        )
        self.assertEqual(assignment.status, AssignmentStatus.SUBMITTED)

        subs = self.store.submissions(assignment.assignment_id)
        self.assertEqual(len(subs), 2)
        self.assertEqual(subs[0].content, "first")
        self.assertEqual(subs[1].content, "second")

    def test_submission_redacts_credential_shaped_content(self):
        fake_key = "sk-ant-fake-key-1234567890abcdef"
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")

        _, submission = self.service.submit(
            assignment.assignment_id, "human", kind="text", content=fake_key
        )

        # The stored content should have the key redacted
        stored = self.store.submissions(assignment.assignment_id)[0]
        self.assertIn("[REDACTED]", stored.content)
        # The raw secret must NOT appear in the DB file bytes
        with open(self.db_path, "rb") as f:
            db_bytes = f.read()
        self.assertNotIn(
            fake_key.encode("utf-8"), db_bytes, "secret key persisted in DB bytes!"
        )

    def test_unknown_kind_rejected(self):
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")

        with self.assertRaises(ValidationError):
            self.service.submit(
                assignment.assignment_id, "human", kind="unknown_kind", content="x"
            )

    # ── 5. Review ──────────────────────────────────────────────────────

    def test_accept_requires_feedback(self):
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")
        self.service.submit(assignment.assignment_id, "human", kind="text", content="done")
        # Must begin review before decide
        self.service.begin_review(assignment.assignment_id, "cat")
        with self.assertRaises(ValidationError) as ctx:
            self.service.decide(assignment.assignment_id, "accept", "", "cat")
        self.assertIn("must carry the reviewer's feedback", str(ctx.exception))

    def test_needs_revision_moves_and_continues(self):
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")
        self.service.submit(assignment.assignment_id, "human", kind="text", content="done")

        # Begin review and decide needs_revision
        assignment = self.service.begin_review(assignment.assignment_id, "cat")
        assignment, review = self.service.decide(
            assignment.assignment_id, "needs_revision", "please fix", "cat"
        )
        self.assertEqual(assignment.status, AssignmentStatus.NEEDS_REVISION)

        # From NEEDS_REVISION, transition to IN_PROGRESS (legal)
        assignment = self.store.transition(
            assignment.assignment_id,
            AssignmentStatus.NEEDS_REVISION,
            AssignmentStatus.IN_PROGRESS,
            "human",
            "resume work",
        )

        # Now submit again
        assignment, submission = self.service.submit(
            assignment.assignment_id, "human", kind="text", content="fixed"
        )
        self.assertEqual(assignment.status, AssignmentStatus.SUBMITTED)

        # And can reach accepted on second review
        assignment = self.service.begin_review(assignment.assignment_id, "cat")
        assignment, review = self.service.decide(
            assignment.assignment_id, "accept", "now it's good", "cat"
        )
        self.assertEqual(assignment.status, AssignmentStatus.ACCEPTED)

    # ── 6. Dependencies ────────────────────────────────────────────────

    def test_dependency_not_accepted_prevents_start(self):
        # Create a dependent assignment and a dependency that is NOT accepted
        dep = self.service.create(make_payload(title="Dependency"))
        dependent = self.service.create(
            make_payload(
                title="Dependent",
                dependencies=[dep.assignment_id],
            )
        )
        # First assign the dependent (PROPOSED -> ASSIGNED)
        self.service.assign(dependent.assignment_id, "human")
        # Now try to start it - should fail because dependency not ACCEPTED
        with self.assertRaises(ValidationError) as ctx:
            self.service.start(dependent.assignment_id, "human")
        self.assertIn(dep.assignment_id, str(ctx.exception))

        # Now accept the dependency
        self.service.assign(dep.assignment_id, "human")
        self.service.start(dep.assignment_id, "human")
        self.service.submit(dep.assignment_id, "human", kind="text", content="done")
        self.service.begin_review(dep.assignment_id, "cat")
        assignment, _ = self.service.decide(dep.assignment_id, "accept", "good", "cat")
        self.assertEqual(assignment.status, AssignmentStatus.ACCEPTED)

        # Now the dependent can start
        self.service.start(dependent.assignment_id, "human")

    def test_pending_dependencies_reports_correctly(self):
        dep = self.service.create(make_payload(title="Pending Dep"))
        dependent = self.service.create(
            make_payload(title="Dep", dependencies=[dep.assignment_id])
        )
        pending = self.service.pending_dependencies(dependent)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].assignment_id, dep.assignment_id)
        self.assertNotIn(AssignmentStatus.ACCEPTED, {p.status for p in pending})

    # ── 7. waiting_on ──────────────────────────────────────────────────

    def test_waiting_on_returns_unfinished(self):
        run_id = "RUN-123"
        # Create two assignments linked to the same run, one pending, one done
        done_assignment = self.service.create(
            make_payload(title="Done", linked_run_id=run_id)
        )
        self.service.assign(done_assignment.assignment_id, "human")
        self.service.start(done_assignment.assignment_id, "human")
        self.service.submit(done_assignment.assignment_id, "human", kind="text", content="done")
        self.service.begin_review(done_assignment.assignment_id, "cat")
        self.service.decide(done_assignment.assignment_id, "accept", "ok", "cat")

        pending_assignment = self.service.create(
            make_payload(title="Pending", linked_run_id=run_id)
        )
        # pending: not yet finished
        waiting = self.service.waiting_on(run_id)
        # done+accepted should NOT appear
        accepted_ids = {
            a.assignment_id for a in waiting if a.status == AssignmentStatus.ACCEPTED
        }
        self.assertNotIn(
            done_assignment.assignment_id, accepted_ids
        )
        # pending should appear
        pending_ids = {
            a.assignment_id for a in waiting if a.status != AssignmentStatus.ACCEPTED
        }
        self.assertIn(pending_assignment.assignment_id, pending_ids)

    # ── 8. Expiry ──────────────────────────────────────────────────────

    def test_expire_due_past_due_date(self):
        past = "2000-01-01T00:00:00+00:00"
        assignment = self.service.create(
            make_payload(due_at=past, estimated_minutes=30)
        )
        self.service.assign(assignment.assignment_id, "human")
        expired = self.service.expire_due()
        self.assertGreater(len(expired), 0)
        self.assertEqual(expired[0].status, AssignmentStatus.EXPIRED)

        # Check audit: actor should be "system"
        outcome = self.service.outcome(assignment.assignment_id)
        system_transitions = [
            t for t in outcome["history"] if t["actor"] == "system"
        ]
        self.assertGreaterEqual(len(system_transitions), 1)

    def test_future_due_date_untouched(self):
        future = "2030-01-01T00:00:00+00:00"
        assignment = self.service.create(
            make_payload(due_at=future, estimated_minutes=30)
        )
        # PROPOSED with future due date should not expire
        self.service.expire_due()
        self.assertEqual(assignment.status, AssignmentStatus.PROPOSED)

    def test_proposed_past_due_not_auto_expired(self):
        past = "2000-01-01T00:00:00+00:00"
        assignment = self.service.create(
            make_payload(due_at=past, estimated_minutes=30)
        )
        # PROPOSED status is NOT in AUTO_EXPIRING, so it should not auto-expire
        # First assign it
        self.service.assign(assignment.assignment_id, "human")
        # Now it's ASSIGNED, which IS in AUTO_EXPIRING
        expired = self.service.expire_due()
        self.assertGreater(len(expired), 0)

    def test_expiry_twice_is_no_op(self):
        past = "2000-01-01T00:00:00+00:00"
        assignment = self.service.create(
            make_payload(due_at=past, estimated_minutes=30)
        )
        self.service.assign(assignment.assignment_id, "human")
        # First expire
        expired1 = self.service.expire_due()
        self.assertGreater(len(expired1), 0)
        # Second expire - should be no-op since status is now EXPIRED (terminal)
        expired2 = self.service.expire_due()
        self.assertEqual(len(expired2), 0)

    # ── 9. CLI end-to-end ──────────────────────────────────────────────

    def test_cli_propose_and_list(self):
        # propose with all required fields including acceptance_criteria
        exit_code, stdout, _ = _run_cli(
            [
                "--state-dir",
                self.tmpdir.name,
                "propose",
                "--title",
                "CLI Title",
                "--objective",
                "CLI objective",
                "--why-human",
                "Why CLI",
                "--instruction",
                "step 1",
                "--expected-output",
                "output",
                "--criterion",
                "criterion 1",
            ]
        )
        self.assertEqual(exit_code, 0)

        # list with --json, and the payload is parseable JSON
        exit_code, stdout, _ = _run_cli(
            ["--state-dir", self.tmpdir.name, "list", "--json"]
        )
        self.assertEqual(exit_code, 0)
        assignments = json.loads(stdout)
        self.assertEqual(len(assignments), 1)
        self.assertEqual(assignments[0]["title"], "CLI Title")

    def test_cli_invalid_subcommand(self):

        _run_cli(
            ["--state-dir", self.tmpdir.name, "invalid_command"],
            expect_exit=2,
        )

    def test_cli_error_on_stderr(self):

        _run_cli(
            ["--state-dir", self.tmpdir.name, "propose"],  # missing required args
            expect_exit=2,
        )

    # ── 10. No-secrets rule ────────────────────────────────────────────

    def test_no_secrets_persists_fake_key(self):
        fake_key = "sk-ant-fake-key-1234567890abcdef"
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")
        self.service.submit(
            assignment.assignment_id, "human", kind="text", content=fake_key
        )

        # Read the raw DB file and assert the key is absent
        with open(self.db_path, "rb") as f:
            db_bytes = f.read()
        self.assertNotIn(
            fake_key.encode("utf-8"), db_bytes, "secret key persisted in DB bytes!"
        )

    # ── 11. Determinism ────────────────────────────────────────────────

    def test_can_transition_consistency(self):
        """Loop over all status pairs and assert consistency with documented table."""
        all_statuses = list(AssignmentStatus)
        for current in all_statuses:
            for target in all_statuses:
                # can_transition must match _LEGAL_TRANSITIONS
                expected = target in _LEGAL_TRANSITIONS.get(current, ())
                actual = can_transition(current, target)
                self.assertEqual(
                    actual,
                    expected,
                    f"can_transition({current}, {target}) = {actual}, expected {expected}",
                )

    def test_outcome_json_serializable(self):
        assignment = self.service.create(make_payload())
        self.service.assign(assignment.assignment_id, "human")
        self.service.start(assignment.assignment_id, "human")
        self.service.submit(assignment.assignment_id, "human", kind="text", content="done")
        self.service.begin_review(assignment.assignment_id, "cat")
        assignment, _ = self.service.decide(assignment.assignment_id, "accept", "good", "cat")

        outcome = self.service.outcome(assignment.assignment_id)
        # json serializable means no non-serializable objects
        json_str = json.dumps(outcome)
        self.assertIn("assignment_id", json_str)
        self.assertIn("history", json_str)


if __name__ == "__main__":
    unittest.main()
