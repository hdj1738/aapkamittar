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
    BenchmarkResult,
    Episode,
    EpisodeOutcome,
    EvalCase,
    Experience,
    ExperienceKind,
    FailureFamily,
    LearningError,
    Lesson,
    LessonOrigin,
    LessonStatus,
    MemoryKind,
    ModelVersion,
    NotFound,
    Observation,
    PredictionRecord,
    PreferencePair,
    ProceduralStrategy,
    RetrievalResult,
    SemanticFact,
    TransitionError,
    ValidationError,
    can_transition,
    new_benchmark_id,
    new_episode_id,
    new_experience_id,
    new_lesson_id,
    new_observation_id,
    new_prediction_id,
    new_preference_id,
)
from .store import LearningStore, default_db_path  # noqa: F401
from .vector import DurableVectorIndex  # noqa: F401

__all__ = [
    "Application",
    "ApplicationOutcome",
    "BenchmarkResult",
    "Episode",
    "EpisodeOutcome",
    "EvalCase",
    "Experience",
    "ExperienceKind",
    "FailureFamily",
    "LearningEngine",
    "LearningError",
    "LearningStore",
    "Lesson",
    "LessonOrigin",
    "LessonStatus",
    "MemoryKind",
    "ModelVersion",
    "NotFound",
    "Observation",
    "PredictionRecord",
    "PreferencePair",
    "ProceduralStrategy",
    "RetrievalResult",
    "SemanticFact",
    "TransitionError",
    "ValidationError",
    "can_transition",
    "default_db_path",
    "DurableVectorIndex",
    "new_benchmark_id",
    "new_episode_id",
    "new_experience_id",
    "new_lesson_id",
    "new_observation_id",
    "new_prediction_id",
    "new_preference_id",
]
