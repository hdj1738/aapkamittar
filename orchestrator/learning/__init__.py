"""Evidence-based learning for CAT.

Memory stores information; learning changes a later decision. This package
captures a run's recorded facts as observations, proposes lessons from
repeated evidence, validates them, retrieves only validated lessons during
planning, and records whether each application helped.

Run it as::

    python -m orchestrator.learning list --status validated
    python -m orchestrator.learning show LES-...
    python -m orchestrator.learning validate LES-... --actor you
    python -m orchestrator.learning retire LES-... --reason "superseded"
"""

from .engine import LearningEngine  # noqa: F401
from .models import (  # noqa: F401
    Application,
    ApplicationOutcome,
    LearningError,
    Lesson,
    LessonOrigin,
    LessonStatus,
    NotFound,
    Observation,
    TransitionError,
    ValidationError,
    can_transition,
)
from .store import LearningStore, default_db_path  # noqa: F401

__all__ = [
    "Application",
    "ApplicationOutcome",
    "LearningEngine",
    "LearningError",
    "LearningStore",
    "Lesson",
    "LessonOrigin",
    "LessonStatus",
    "NotFound",
    "Observation",
    "TransitionError",
    "ValidationError",
    "can_transition",
    "default_db_path",
]