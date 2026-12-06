"""Derived, explainable feature vectors — the training surface.

A predictor trains on these numbers, so every key is:

* **stable** — the same input episode and experiences always produce the same
  dict, and the key set never changes silently (phase 3 freezes it);
* **explainable** — a human can read the key name and know what it counts
  (``failure_experience_count`` is the number of FAILURE experiences, nothing
  more clever);
* **pure** — no I/O, no clock, no randomness.

Nothing here judges an outcome; these are the inputs a model consumes, and
the model's advice stays advisory by the same invariants as everything else.
"""

from __future__ import annotations

from typing import Any, Dict, Sequence

from .models import Episode, EpisodeOutcome, Experience, ExperienceKind

#: Outcome one-hots, in a fixed order so the vector is stable.
_OUTCOMES: Dict[str, EpisodeOutcome] = {
    "outcome_success": EpisodeOutcome.SUCCESS,
    "outcome_unverified": EpisodeOutcome.UNVERIFIED,
    "outcome_partial": EpisodeOutcome.PARTIAL,
    "outcome_failed": EpisodeOutcome.FAILED,
    "outcome_blocked": EpisodeOutcome.BLOCKED,
    "outcome_cancelled": EpisodeOutcome.CANCELLED,
}

#: Experience-kind counts, in a fixed order.
_KINDS: Dict[str, ExperienceKind] = {
    "success_experience_count": ExperienceKind.SUCCESS,
    "failure_experience_count": ExperienceKind.FAILURE,
    "correction_experience_count": ExperienceKind.CORRECTION,
    "feedback_experience_count": ExperienceKind.FEEDBACK,
    "evidence_experience_count": ExperienceKind.EVIDENCE,
}

#: Episode metrics mirrored as floats, when numeric.
_METRICS = ("tasks", "attempts", "rework", "files")


def _number(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return 0.0


def features(episode: Episode, experiences: Sequence[Experience]) -> Dict[str, float]:
    """Build the feature vector for one episode and its experiences."""

    counts = {key: 0.0 for key in _KINDS}
    for item in experiences:
        for key, kind in _KINDS.items():
            if item.kind is kind:
                counts[key] += 1.0
    total = float(len(experiences))

    vector: Dict[str, float] = {}
    for key, outcome in _OUTCOMES.items():
        vector[key] = 1.0 if episode.outcome is outcome else 0.0
    vector.update(counts)
    vector["experience_total"] = total
    denominator = total if total else 1.0
    vector["success_experience_ratio"] = counts["success_experience_count"] / denominator
    vector["failure_experience_ratio"] = counts["failure_experience_count"] / denominator
    vector["correction_experience_ratio"] = counts["correction_experience_count"] / denominator
    vector["feedback_experience_ratio"] = counts["feedback_experience_count"] / denominator
    vector["evidence_experience_ratio"] = counts["evidence_experience_count"] / denominator
    vector["has_failure"] = 1.0 if counts["failure_experience_count"] else 0.0
    vector["has_rework"] = 1.0 if counts["correction_experience_count"] else 0.0
    for name in _METRICS:
        vector[f"{name}_from_metrics"] = _number(episode.metrics.get(name, 0))
    vector["request_word_count"] = float(len((episode.request or "").split()))
    vector["summary_word_count"] = float(len((episode.summary or "").split()))
    vector["role_is_orchestrator"] = 1.0 if episode.role == "orchestrator" else 0.0
    vector["role_is_qa"] = 1.0 if episode.role == "qa_engineer" else 0.0
    vector["domain_pack_is_software"] = 1.0 if episode.domain_pack == "software" else 0.0
    vector["base_rate_hint"] = counts["success_experience_count"] / (
        counts["success_experience_count"] + counts["failure_experience_count"] or 1.0
    )
    return vector


__all__ = ["features"]
