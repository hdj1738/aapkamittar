"""The Assigned-to-Human workspace.

Work CAT cannot or should not do alone — decisions, account actions, real-world
steps, taste — is handed to the human here, with instructions, expected output,
acceptance criteria and a follow-up review, and every step is audited.

Run it as::

    python -m orchestrator.human_tasks propose --title ... --instructions ...
    python -m orchestrator.human_tasks list
    python -m orchestrator.human_tasks submit HAT-... --kind decision --content ...
    python -m orchestrator.human_tasks decide HAT-... accept --feedback "..."
"""

from .models import (  # noqa: F401
    Assignment,
    AssignmentStatus,
    Difficulty,
    HumanTaskError,
    NotFound,
    PersistenceError,
    Priority,
    Review,
    ReviewDecision,
    Submission,
    SubmissionKind,
    Transition,
    TransitionError,
    ValidationError,
    can_transition,
    next_statuses,
)
from .service import AssignmentService  # noqa: F401
from .store import AssignmentStore, default_db_path  # noqa: F401

__all__ = [
    "Assignment",
    "AssignmentService",
    "AssignmentStatus",
    "AssignmentStore",
    "Difficulty",
    "HumanTaskError",
    "NotFound",
    "PersistenceError",
    "Priority",
    "Review",
    "ReviewDecision",
    "Submission",
    "SubmissionKind",
    "Transition",
    "TransitionError",
    "ValidationError",
    "can_transition",
    "default_db_path",
    "next_statuses",
]