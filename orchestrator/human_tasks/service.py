"""The Assigned-to-Human workflow: propose, assign, submit, review, accept.

The service owns every rule the workspace promises:

* **Genuine assignments only.** ``why_human`` is mandatory, so a task is never
  offloaded just to look collaborative.
* **Dependencies pause safely.** An assignment whose prerequisites are not
  yet ACCEPTED cannot start, while every independent assignment proceeds.
* **Submissions are never a place for secrets.** Credential-shaped substrings
  are redacted before storage; the workspace never asks for a key.
* **Every change is audited.** Each transition and review is an append-only
  row, so the link between a human contribution and the project outcome can
  be reconstructed exactly.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..models import redact
from .models import (
    Assignment,
    AssignmentStatus,
    NotFound,
    Review,
    ReviewDecision,
    Submission,
    SubmissionKind,
    TransitionError,
    ValidationError,
    to_iso,
    utc_now,
    validate_assignment_payload,
)
from .store import AssignmentStore

#: Statuses in which a human may hand work back.
_SUBMITTABLE = (AssignmentStatus.IN_PROGRESS, AssignmentStatus.NEEDS_REVISION)


class AssignmentService:
    """One workflow surface shared by the CLI, the API and the runtime."""

    def __init__(self, store: AssignmentStore) -> None:
        self.store = store

    # ----------------------------------------------------------- assignment
    def create(self, payload: Dict[str, Any], actor: str = "cat") -> Assignment:
        values = validate_assignment_payload(payload)
        self._check_dependencies(values["dependencies"], None)
        return self.store.insert_assignment(
            Assignment(
                assignment_id="",
                title=values["title"],
                objective=values["objective"],
                why_human=values["why_human"],
                instructions=values["instructions"],
                prerequisites=values["prerequisites"],
                expected_output=values["expected_output"],
                example=values["example"],
                estimated_minutes=values["estimated_minutes"],
                difficulty=values["difficulty"],
                acceptance_criteria=values["acceptance_criteria"],
                learning_value=values["learning_value"],
                priority=values["priority"],
                dependencies=values["dependencies"],
                due_at=values["due_at"],
                linked_run_id=values["linked_run_id"],
                linked_task_id=values["linked_task_id"],
                status=AssignmentStatus.PROPOSED,
                created_by=actor,
            )
        )

    def _check_dependencies(
        self, dependencies: Sequence[str], assignment_id: Optional[str]
    ) -> None:
        known = set(self.store.dependency_ids())
        if assignment_id:
            known.discard(assignment_id)
        for dependency in dependencies:
            if dependency == assignment_id:
                raise ValidationError("an assignment cannot depend on itself")
            if dependency not in known:
                raise ValidationError(f"unknown dependency '{dependency}'")
        if assignment_id and dependencies:
            self._check_cycle(assignment_id, dependencies)

    def _check_cycle(self, assignment_id: str, dependencies: Sequence[str]) -> None:
        seen = set(dependencies)
        frontier = list(dependencies)
        while frontier:
            current = frontier.pop()
            if current == assignment_id:
                raise ValidationError("dependencies must not form a cycle")
            record = self.store.get_assignment(current)
            if record is None:
                continue
            for parent in record.dependencies:
                if parent not in seen:
                    seen.add(parent)
                    frontier.append(parent)

    def assign(self, assignment_id: str, actor: str) -> Assignment:
        assignment = self._get(assignment_id)
        if assignment.status is not AssignmentStatus.PROPOSED:
            raise TransitionError(assignment_id, assignment.status.value, "assigned")
        self.store.assign(assignment_id, actor)
        return self.store.transition(
            assignment_id,
            AssignmentStatus.PROPOSED,
            AssignmentStatus.ASSIGNED,
            actor,
            f"assigned to {actor}",
        )

    def start(self, assignment_id: str, actor: str) -> Assignment:
        assignment = self._get(assignment_id)
        if assignment.status is not AssignmentStatus.ASSIGNED:
            raise TransitionError(assignment_id, assignment.status.value, "in_progress")
        pending = self.pending_dependencies(assignment)
        if pending:
            raise ValidationError(
                "assignment waits on unfinished work: "
                + ", ".join(f"{item.assignment_id} ({item.status.value})" for item in pending)
            )
        return self.store.transition(
            assignment_id,
            AssignmentStatus.ASSIGNED,
            AssignmentStatus.IN_PROGRESS,
            actor,
            "work started",
        )

    def resume_after_revision(self, assignment_id: str, actor: str) -> Assignment:
        """Move a ``needs_revision`` assignment back to ``in_progress``.

    The lifecycle has always allowed this edge; without a method for it a
    human whose work was sent back had no way to continue, which made
    ``needs_revision`` a dead end in practice.
    """

        assignment = self._get(assignment_id)
        if assignment.status is not AssignmentStatus.NEEDS_REVISION:
            raise TransitionError(
                assignment_id, assignment.status.value, "in_progress"
            )
        return self.store.transition(
            assignment_id,
            AssignmentStatus.NEEDS_REVISION,
            AssignmentStatus.IN_PROGRESS,
            actor,
            "continuing after requested revision",
        )

    def block(self, assignment_id: str, actor: str, reason: str) -> Assignment:
        assignment = self._get(assignment_id)
        target = AssignmentStatus.BLOCKED
        return self.store.transition(
            assignment_id, assignment.status, target, actor, reason or "blocked"
        )

    def cancel(self, assignment_id: str, actor: str, reason: str) -> Assignment:
        assignment = self._get(assignment_id)
        return self.store.transition(
            assignment_id,
            assignment.status,
            AssignmentStatus.CANCELLED,
            actor,
            reason or "cancelled",
        )

    # ----------------------------------------------------------- submission
    def submit(
        self,
        assignment_id: str,
        actor: str,
        *,
        kind: str = "text",
        content: str = "",
        evidence: Optional[Sequence[str]] = None,
    ) -> Tuple[Assignment, Submission]:
        assignment = self._get(assignment_id)
        if assignment.status not in _SUBMITTABLE:
            raise TransitionError(assignment_id, assignment.status.value, "submitted")
        try:
            submission_kind = SubmissionKind(kind)
        except ValueError as exc:
            raise ValidationError(
                f"kind must be one of {', '.join(item.value for item in SubmissionKind)}"
            ) from exc
        submission = self.store.insert_submission(
            Submission(
                submission_id="",
                assignment_id=assignment_id,
                kind=submission_kind,
                # Redact before storage: the workspace never keeps a secret,
                # even one pasted into an ordinary field by mistake.
                content=redact(content or "", 8000),
                evidence=tuple(str(item) for item in (evidence or ())),
                actor=actor,
            )
        )
        assignment = self.store.transition(
            assignment_id,
            assignment.status,
            AssignmentStatus.SUBMITTED,
            actor,
            f"submission {submission.submission_id}",
        )
        return assignment, submission

    def begin_review(self, assignment_id: str, actor: str) -> Assignment:
        self._get(assignment_id)
        return self.store.transition(
            assignment_id,
            AssignmentStatus.SUBMITTED,
            AssignmentStatus.REVIEWING,
            actor,
            "review started",
        )

    def decide(
        self,
        assignment_id: str,
        decision: str,
        feedback: str,
        actor: str = "cat",
    ) -> Tuple[Assignment, Review]:
        assignment = self._get(assignment_id)
        if assignment.status is not AssignmentStatus.REVIEWING:
            raise TransitionError(assignment_id, assignment.status.value, "reviewed")
        try:
            verdict = ReviewDecision(decision)
        except ValueError as exc:
            raise ValidationError(
                "decision must be 'accept' or 'needs_revision'"
            ) from exc
        if verdict is ReviewDecision.ACCEPT and not (feedback or "").strip():
            raise ValidationError("an acceptance must carry the reviewer's feedback")
        review = self.store.insert_review(
            Review(
                review_id="",
                assignment_id=assignment_id,
                decision=verdict,
                feedback=(feedback or "").strip(),
                actor=actor,
            )
        )
        target = (
            AssignmentStatus.ACCEPTED
            if verdict is ReviewDecision.ACCEPT
            else AssignmentStatus.NEEDS_REVISION
        )
        assignment = self.store.transition(
            assignment_id,
            AssignmentStatus.REVIEWING,
            target,
            actor,
            f"review {review.review_id}: {verdict.value}",
        )
        return assignment, review

    # -------------------------------------------------------------- expiry
    def expire_due(self, now: Optional[datetime] = None) -> List[Assignment]:
        """Expire assignments whose due date has passed, oldest first."""

        moment = (now or utc_now()).astimezone(timezone.utc)
        expired: List[Assignment] = []
        for assignment in self.store.expirable(to_iso(moment)):
            expired.append(
                self.store.transition(
                    assignment.assignment_id,
                    assignment.status,
                    AssignmentStatus.EXPIRED,
                    "system",
                    f"due date {assignment.due_at} passed",
                )
            )
        return expired

    # -------------------------------------------------------------- queries
    def _get(self, assignment_id: str) -> Assignment:
        assignment = self.store.get_assignment(assignment_id)
        if assignment is None:
            raise NotFound(f"unknown assignment '{assignment_id}'")
        return assignment

    def pending_dependencies(self, assignment: Assignment) -> List[Assignment]:
        """Dependencies that are not ACCEPTED — the work this one waits on."""

        pending: List[Assignment] = []
        for dependency_id in assignment.dependencies:
            dependency = self.store.get_assignment(dependency_id)
            if dependency is None:
                continue
            if dependency.status is not AssignmentStatus.ACCEPTED:
                pending.append(dependency)
        return pending

    def waiting_on(self, run_id: str) -> List[Assignment]:
        """Human work still gating a run: linked, and not yet finished."""

        finished = {
            AssignmentStatus.ACCEPTED,
            AssignmentStatus.CANCELLED,
            AssignmentStatus.EXPIRED,
        }
        return [
            assignment
            for assignment in self.store.list_assignments(
                linked_run_id=run_id, limit=500
            )
            if assignment.status not in finished
        ]

    def outcome(self, assignment_id: str) -> Dict[str, Any]:
        """Everything about one assignment: state, submissions, reviews, audit."""

        assignment = self._get(assignment_id)
        return {
            "assignment": assignment.as_dict(),
            "submissions": [item.as_dict() for item in self.store.submissions(assignment_id)],
            "reviews": [item.as_dict() for item in self.store.reviews(assignment_id)],
            "history": [item.as_dict() for item in self.store.history(assignment_id)],
        }

    def list_assignments(
        self,
        *,
        status: Optional[str] = None,
        linked_run_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[Assignment]:
        parsed: Optional[AssignmentStatus] = None
        if status:
            try:
                parsed = AssignmentStatus(status)
            except ValueError as exc:
                raise ValidationError(
                    f"status must be one of {', '.join(item.value for item in AssignmentStatus)}"
                ) from exc
        return self.store.list_assignments(
            status=parsed, linked_run_id=linked_run_id, limit=limit
        )


def advance(service: AssignmentService, assignment_id: str, actor: str) -> Assignment:
    """Move an assignment one legal step forward, for scripted walkthroughs."""

    assignment = service.store.get_assignment(assignment_id)
    if assignment is None:
        raise NotFound(f"unknown assignment '{assignment_id}'")
    order = (
        AssignmentStatus.PROPOSED,
        AssignmentStatus.ASSIGNED,
        AssignmentStatus.IN_PROGRESS,
        AssignmentStatus.SUBMITTED,
        AssignmentStatus.REVIEWING,
        AssignmentStatus.ACCEPTED,
    )
    if assignment.status not in order or assignment.status is order[-1]:
        raise TransitionError(
            assignment_id, assignment.status.value, "next step"
        )
    if assignment.status is AssignmentStatus.PROPOSED:
        return service.assign(assignment_id, actor)
    if assignment.status is AssignmentStatus.ASSIGNED:
        return service.start(assignment_id, actor)
    if assignment.status is AssignmentStatus.IN_PROGRESS:
        service.submit(assignment_id, actor, kind="text", content="delivered")
        return service.begin_review(assignment_id, actor)
    if assignment.status is AssignmentStatus.SUBMITTED:
        return service.begin_review(assignment_id, actor)
    accepted, _review = service.decide(
        assignment_id, "accept", "accepted by walkthrough", actor
    )
    return accepted