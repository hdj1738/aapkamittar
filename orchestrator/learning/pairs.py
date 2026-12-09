"""Pure pair-builder: given an accepted and rejected handoff, produce PreferencePair(s)."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple

from orchestrator.learning.models import PreferencePair


def _clip_value(value: Any, limit: int = 2000) -> str:
    """Clip a value to at most *limit* characters, preserving string type."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…[truncated " + str(len(text) - limit) + " characters]"


def _meaningful_fields(handoff: Dict[str, Any]) -> Dict[str, Any]:
    """Extract the fields relevant for preference-pair comparison from a handoff dict.

    The design requires: objective, files_modified, test_results, completion_status.
    We defensively fall back to empty strings/missing keys.
    """
    return {
        "objective": handoff.get("objective", ""),
        "files_modified": handoff.get("files_modified", []),
        "test_results": handoff.get("test_results", []),
        "completion_status": handoff.get("completion_status", ""),
    }


def _clipped_json(handoff: Dict[str, Any], clip: int = 2000) -> str:
    """Clip the meaningful fields of a handoff to JSON, bounded by *clip* chars per field.

    Returns "" when all meaningful fields are empty, so that the pair-skipping
    logic in build_rework_pairs (if not chosen or not rejected) works
    correctly for handoffs with no substantive content.
    """
    fields = _meaningful_fields(handoff)
    # If all meaningful fields are empty/absent, return empty string so the caller
    # can skip the pair via "if not chosen or not rejected".
    all_empty = all(
        not v for v in fields.values()
    )
    if all_empty:
        return ""
    # Build up the chosen JSON object piece by piece to avoid parenthesis issues.
    chosen_obj: Dict[str, Any] = {}
    for key in ("objective", "files_modified", "test_results", "completion_status"):
        chosen_obj[key] = _clip_value(fields.get(key), clip)
    return json.dumps(chosen_obj)


def build_rework_pairs(
    *,
    run_id: str,
    task_id: str,
    role: str,
    accepted_handoff: Dict[str, Any],
    rejected_handoffs: List[Dict[str, Any]],
    clip: int = 2000,
) -> List[PreferencePair]:
    """Build preference pairs from a rework cycle.

    One pair per rejected handoff. The *accepted_handoff* is the ultimately-
    accepted attempt; each entry in *rejected_handoffs* is a previous attempt
    that was rejected for the same task.

    Returns a list of ``PreferencePair`` objects (possibly empty).  Pairs are
    skipped where ``chosen == rejected`` or either is empty after clipping.
    """
    chosen = _clipped_json(accepted_handoff, clip)
    pairs: List[PreferencePair] = []

    for attempt_index, rejected_handoff in enumerate(rejected_handoffs):
        rejected = _clipped_json(rejected_handoff, clip)

        # Skip if chosen == rejected or either is empty
        if not chosen or not rejected or chosen == rejected:
            continue

        evidence: Tuple[str, ...] = (run_id, task_id, role, str(attempt_index))

        pair = PreferencePair(
            pair_id="",           # the store assigns it
            episode_id="",        # not applicable at pair-build time
            target=role,
            chosen=chosen,
            rejected=rejected,
            context={},
            evidence=evidence,
            weight=1.0,
        )
        pairs.append(pair)

    return pairs
