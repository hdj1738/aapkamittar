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

    ``file_changes`` content is included (clipped by the caller): the delivered
    content is the actual preference signal — handoff metadata alone is stable
    across rework attempts and would make every chosen/rejected pair identical.
    """
    return {
        "objective": handoff.get("objective", ""),
        "files_modified": handoff.get("files_modified", []),
        "test_results": handoff.get("test_results", []),
        "completion_status": handoff.get("completion_status", ""),
        "file_changes": _clipped_file_changes(handoff.get("file_changes") or []),
    }


def _clipped_file_changes(changes: Any, per_file: int = 500) -> List[Dict[str, Any]]:
    """Path + clipped content per delivered file; unknown shapes pass through."""
    if not isinstance(changes, list):
        return []
    clipped: List[Dict[str, Any]] = []
    for change in changes:
        if not isinstance(change, dict):
            continue
        content = change.get("content")
        if isinstance(content, str) and len(content) > per_file:
            content = content[:per_file] + "…[clipped]"
        clipped.append({"path": change.get("path", ""), "content": content})
    return clipped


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
    for key in ("objective", "files_modified", "test_results", "completion_status", "file_changes"):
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
    source: str = "organic",
) -> List[PreferencePair]:
    """Build preference pairs from a rework cycle.

    One pair per rejected handoff. The *accepted_handoff* is the ultimately-
    accepted attempt; each entry in *rejected_handoffs* is a previous attempt
    that was rejected for the same task.

    The *source* string is stored in each pair's ``context`` under the key
    ``"source"``.  If the caller supplies extra context keys (e.g. ``batch_id``,
    ``criterion``) they are merged in, so the organic default remains
    ``{"source": "organic"}`` while generator-driven runs can tag themselves.

    Returns a list of ``PreferencePair`` objects (possibly empty).  Pairs are
    skipped where ``chosen == rejected`` or either is empty after clipping.
    """
    chosen = _clipped_json(accepted_handoff, clip)
    pairs: List[PreferencePair] = []

    # Build the base context: always include source; merge any extra context
    # the caller passed via the handoff's metadata.  For now the only extra
    # keys the supervisor may supply are ``batch_id`` and ``criterion``.
    base_context: Dict[str, Any] = {"source": source}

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
            context=base_context,
            evidence=evidence,
            weight=1.0,
        )
        pairs.append(pair)

    return pairs
