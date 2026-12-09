"""The experience collector: a finished run becomes one episode + facts.

Capture is **read-only** over ``state.db`` (the :class:`RunSource` protocol
is satisfied by the real ``orchestrator.store.Store`` — nothing else in the
runtime is touched) and **fail-soft**: an unknown or non-terminal run yields
``None``, a malformed row is skipped, and nothing here can fail a run.

The verdict vocabulary is ``orchestrator/reporting.py``'s, not a new one:
``verified_success``→SUCCESS, ``implemented_unverified``→UNVERIFIED,
``partial``→PARTIAL, ``failed``/``blocked``/``cancelled`` map directly, so an
episode's outcome can always be traced to the report the user saw.

Preference pairs are captured **after** a new episode is recorded, via the
``PreferenceCurator``. The whole pass is fail-soft and respects the
``ORCHESTRATOR_PREFERENCE_CAPTURE`` kill-switch.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple, runtime_checkable

from ..store import RunState
from .memory import MemoryCore
from .models import (
    Episode,
    EpisodeOutcome,
    Experience,
    ExperienceKind,
)

#: Terminal states a run may be captured from, everything else is not done.
_TERMINAL = frozenset(RunState.TERMINAL)

#: Failure-class keywords, checked in order; the first hit names the class.
_FAILURE_CLASSES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("test", "pytest", "assert"), "tests_failed"),
    (("permission", "denied", "policy", "scope"), "permission_denied"),
    (("timeout", "timed out"), "timeout"),
    (("dependenc",), "dependency"),
)

#: Sources whose events record human approvals.
_APPROVAL_PREFIX = "approval_"

#: A bound on how many experiences one episode carries.
_MAX_EXPERIENCES = 200


@runtime_checkable
class RunSource(Protocol):
    """The read-only view of a run the collector needs — the real ``Store``"""

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        """One run row, or ``None`` when unknown."""
        ...

    def subtasks(self, run_id: str) -> List[Dict[str, Any]]:
        """The run's subtask rows, in a stable order."""
        ...

    def events(self, run_id: str, limit: int = 500) -> List[Dict[str, Any]]:
        """The run's event rows, oldest first."""
        ...


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _int(value: Any) -> int:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0


def _safe(value: Any) -> Any:
    """Coerce a value into something JSON-serialisable; never raise."""

    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    return str(value)


def _dicts(rows: Any) -> List[Dict[str, Any]]:
    if not isinstance(rows, (list, tuple)):
        return []
    return [dict(row) for row in rows if isinstance(row, Mapping)]


def failure_class(text: Any) -> str:
    """Deterministic class for a failure text — evidence, never a guess.

    The classes mirror the baseline classifier's vocabulary (tests failed,
    permission denied, rework loops, unknown) so later phases can correlate
    a captured failure with a prediction.
    """

    lowered = _text(text).lower()
    if not lowered:
        return "unknown"
    for needles, label in _FAILURE_CLASSES:
        if any(needle in lowered for needle in needles):
            return label
    return "unknown"


def run_outcome(run: Mapping[str, Any], subtasks: Sequence[Dict[str, Any]]) -> EpisodeOutcome:
    """The episode outcome for a run, mirroring ``reporting.build_report``."""

    state = _text(run.get("state")) if isinstance(run, Mapping) else ""
    completed = [task for task in subtasks if _text(task.get("state")) == "COMPLETED"]
    if state == RunState.COMPLETED:
        verified = all(
            (task.get("qa") or {}).get("decision") == "ACCEPT"
            and (task.get("audit") or {}).get("decision") == "APPROVE"
            for task in completed
        )
        return EpisodeOutcome.SUCCESS if verified else EpisodeOutcome.UNVERIFIED
    if state == RunState.FAILED:
        return EpisodeOutcome.PARTIAL if completed else EpisodeOutcome.FAILED
    if state == RunState.BLOCKED:
        return EpisodeOutcome.BLOCKED
    if state == RunState.CANCELLED:
        return EpisodeOutcome.CANCELLED
    return EpisodeOutcome.FAILED


#: Episode outcomes back to the report verdict vocabulary, so a signature
#: reads the same as the verdict the user saw (``run:verified_success``).
_VERDICT_NAMES: Dict[EpisodeOutcome, str] = {
    EpisodeOutcome.SUCCESS: "verified_success",
    EpisodeOutcome.UNVERIFIED: "implemented_unverified",
    EpisodeOutcome.PARTIAL: "partial",
    EpisodeOutcome.FAILED: "failed",
    EpisodeOutcome.BLOCKED: "blocked",
    EpisodeOutcome.CANCELLED: "cancelled",
}


def episode_signature(run: Mapping[str, Any], subtasks: Sequence[Dict[str, Any]]) -> str:
    """Short deterministic signature grouping like runs with like.

    ``run:<verdict>`` for non-failures; ``run:<verdict>:<failure class>``
    when a failed or blocked subtask carries an error, so the base rate of
    each failure class is computable from the episode table alone.
    """

    outcome = run_outcome(run, subtasks)
    verdict = _VERDICT_NAMES[outcome]
    if outcome not in (EpisodeOutcome.FAILED, EpisodeOutcome.PARTIAL, EpisodeOutcome.BLOCKED):
        return f"run:{verdict}"
    for task in subtasks:
        if _text(task.get("state")) in ("FAILED", "BLOCKED"):
            return f"run:{verdict}:{failure_class(task.get('last_error'))}"
    return f"run:{verdict}"


class ExperienceCollector:
    """Captures terminal runs into the cognitive core's episodic memory."""

    def __init__(
        self,
        memory: MemoryCore,
        source: RunSource,
        *,
        events_limit: int = 4000,
    ) -> None:
        self.memory = memory
        self.source = source
        self.events_limit = max(1, int(events_limit))

    def capture(self, run_id: str) -> Optional[Episode]:
        """Capture a terminal run, or return ``None`` — never raise.

        ``None`` means: the run is unknown, it has not finished, or the
        source could not be read. A run that is already captured is
        re-captured in place (the episode upsert is idempotent).
        """
        try:
            run = self.source.get_run(run_id)
        except Exception:
            return None
        if not isinstance(run, Mapping) or _text(run.get("state")) not in _TERMINAL:
            return None
        try:
            subtasks = _dicts(self.source.subtasks(run_id))
            events = _dicts(self.source.events(run_id, limit=self.events_limit))
        except Exception:
            return None
        try:
            episode = self._episode(run, run_id, subtasks, events)
            experiences = self._experiences(subtasks, events)
        except Exception:
            return None
        return self.memory.remember(episode, experiences)

    def capture_if_new(self, run_id: str) -> Optional[Episode]:
        """Capture only when this run has no episode yet — resume-safe."""

        if self.memory.episode_for_run(run_id, kind="run") is not None:
            return None
        episode = self.capture(run_id)
        if episode is None:
            return None
        # ------------------------------------------------------------- preference capture
        # Run a bounded, fail-soft preference-pair collection pass after a new
        # episode has been recorded.  The kill-switch ORCHESTRATOR_PREFERENCE_CAPTURE
        # (default True) gates the entire pass; any error is silently swallowed.
        try:
            from orchestrator.config import _env_bool  # local import avoids circulars

            if not _env_bool("ORCHESTRATOR_PREFERENCE_CAPTURE", True):
                return episode

            from orchestrator.learning.curation import PreferenceCurator

            curator = PreferenceCurator(self.memory)
            new_pairs = curator.collect()

            # Build a set of existing evidence tuples for dedupe.
            existing_pairs = self.memory.store.preference_pairs(limit=1000)
            existing_evidence = {tuple(p.evidence) for p in existing_pairs}

            inserted = 0
            for pair in new_pairs:
                evidence_key = tuple(pair.evidence)
                if evidence_key not in existing_evidence:
                    self.memory.store.insert_preference_pair(pair)
                    inserted += 1
            # Log the count so callers can observe it without breaking the contract.
            import logging as _lg
            _lg.debug("preference_capture: inserted=%d new pairs (total now %d)", inserted, len(existing_pairs) + inserted)
        except Exception:  # fail-soft: never let preference capture break episode capture
            pass
        # ------------------------------------------------------------- end preference capture
        return episode

    # ------------------------------------------------------------- construction
    def _episode(
        self,
        run: Mapping[str, Any],
        run_id: str,
        subtasks: Sequence[Dict[str, Any]],
        events: Sequence[Dict[str, Any]],
    ) -> Episode:
        completed = [task for task in subtasks if _text(task.get("state")) == "COMPLETED"]
        failed = [task for task in subtasks if _text(task.get("state")) == "FAILED"]
        blocked = [task for task in subtasks if _text(task.get("state")) == "BLOCKED"]
        files: List[str] = []
        for task in subtasks:
            for path in _safe(task.get("files_modified")) or []:
                if isinstance(path, str) and path not in files:
                    files.append(path)
        events = list(events)
        prompt_tokens = 0
        completion_tokens = 0
        for event in events:
            data = event.get("data")
            if not isinstance(data, Mapping):
                data = event.get("payload")
            if not isinstance(data, Mapping):
                continue
            usage_raw = data.get("usage")
            usage: Mapping[str, Any] = usage_raw if isinstance(usage_raw, Mapping) else {}
            prompt_tokens += _int(usage.get("prompt_tokens"))
            completion_tokens += _int(usage.get("completion_tokens"))
        return Episode(
            episode_id="",
            run_id=run_id,
            task_id=None,
            kind="run",
            outcome=run_outcome(run, subtasks),
            signature=episode_signature(run, subtasks),
            summary=(
                f"{_text(run.get('state'))} run: {len(completed)} completed, {len(failed)} failed"
            )[:2000],
            role="orchestrator",
            model_alias=_text(run.get("model_backend")),
            domain_pack=_text(run.get("domain_pack")),
            request=_text(run.get("task"))[:2000],
            metrics={
                "tasks": len(subtasks),
                "completed": len(completed),
                "failed": len(failed),
                "blocked": len(blocked),
                "rework": sum(_int(task.get("rework")) for task in subtasks),
                "events": len(events),
                "files": len(files),
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
            },
            context={
                "state": _text(run.get("state")),
                "workspace": _text(run.get("workspace")),
                "created_at": _text(run.get("created_at")),
            },
            created_at="",
        )

    def _experiences(
        self, subtasks: Sequence[Mapping[str, Any]], events: Sequence[Mapping[str, Any]]
    ) -> List[Experience]:
        items: List[Experience] = []
        for task in subtasks:
            task_id = _text(task.get("task_id"))
            state = _text(task.get("state"))
            role = _text(task.get("role"))
            if state == "COMPLETED":
                items.append(
                    self._experience(
                        ExperienceKind.SUCCESS,
                        source="subtask",
                        source_ref=task_id,
                        detail=f"{task_id} completed by {role}",
                        payload={
                            "state": state,
                            "files": _safe(task.get("files_modified")),
                            "attempts": _int(task.get("attempts")),
                        },
                    )
                )
                rework = _int(task.get("rework"))
                if rework > 0:
                    items.append(
                        self._experience(
                            ExperienceKind.CORRECTION,
                            source="rework",
                            source_ref=task_id,
                            detail=f"{task_id} needed {rework} rework rounds",
                            payload={"rework": rework, "attempts": _int(task.get("attempts"))},
                        )
                    )
            elif state in ("FAILED", "BLOCKED"):
                klass = failure_class(task.get("last_error"))
                items.append(
                    self._experience(
                        ExperienceKind.FAILURE,
                        source="subtask",
                        source_ref=task_id,
                        detail=f"{task_id} {state.lower()}: {_text(task.get('last_error')) or 'no error recorded'}",
                        payload={
                            "state": state,
                            "signature": klass,
                            "last_error": _text(task.get("last_error")),
                        },
                    )
                )
        items.extend(self._repeated_signature_corrections(subtasks))
        for event in events:
            name = _text(event.get("event"))
            if not name.startswith(_APPROVAL_PREFIX):
                continue
            data = event.get("data")
            if not isinstance(data, Mapping):
                data = {}
            decision = _text(data.get("decision")) or _text(event.get("status"))
            reason = _text(data.get("reason")) or _text(data.get("comment"))
            items.append(
                self._experience(
                    ExperienceKind.FEEDBACK,
                    source=name,
                    source_ref=_text(event.get("task_id")),
                    detail=f"{name} for {_text(event.get('task_id')) or 'the run'}"
                    f" by {_text(event.get('role')) or 'unknown'}",
                    payload={
                        "decision": decision,
                        "reason": reason,
                        "event_id": _text(event.get("event_id")),
                    },
                )
            )
        items.extend(self._evidence(subtasks, events))
        return items[:_MAX_EXPERIENCES]

    def _repeated_signature_corrections(
        self, subtasks: Sequence[Mapping[str, Any]]
    ) -> List[Experience]:
        seen: Dict[str, List[str]] = {}
        for task in subtasks:
            if _text(task.get("state")) in ("FAILED", "BLOCKED"):
                seen.setdefault(failure_class(task.get("last_error")), []).append(
                    _text(task.get("task_id"))
                )
        repeated = [klass for klass, ids in sorted(seen.items()) if len(ids) > 1]
        return [
            self._experience(
                ExperienceKind.CORRECTION,
                source="repeated_signature",
                source_ref=klass,
                detail=f"repeated signature {klass} in {len(seen[klass])} subtasks",
                payload={"signature": klass, "subtasks": seen[klass]},
            )
            for klass in repeated
        ]

    def _evidence(
        self, subtasks: Sequence[Mapping[str, Any]], events: Sequence[Mapping[str, Any]]
    ) -> List[Experience]:
        items: List[Experience] = []
        files: List[str] = []
        for task in subtasks:
            for path in _safe(task.get("files_modified")) or []:
                if isinstance(path, str) and path not in files:
                    files.append(path)
        if files:
            items.append(
                self._experience(
                    ExperienceKind.EVIDENCE,
                    source="files",
                    source_ref="",
                    detail=f"{len(files)} files modified",
                    payload={"files": files},
                )
            )
        for event in events:
            name = _text(event.get("event"))
            data = event.get("data")
            if not isinstance(data, Mapping):
                data = {}
            if name == "test_completed":
                items.append(
                    self._experience(
                        ExperienceKind.EVIDENCE,
                        source="test",
                        source_ref=_text(event.get("task_id")),
                        detail=f"test command {_text(data.get('command')) or 'unknown'}"
                        f" {'passed' if data.get('passed') else 'failed'}",
                        payload={
                            "command": _text(data.get("command")),
                            "passed": bool(data.get("passed")),
                            "denied": bool(data.get("denied")),
                            "error": _text(data.get("error")),
                        },
                    )
                )
            elif "denied" in name or _text(event.get("level")) == "DENIED":
                items.append(
                    self._experience(
                        ExperienceKind.EVIDENCE,
                        source=name,
                        source_ref=_text(event.get("task_id")),
                        detail=f"denied: {_text(event.get('message'))}",
                        payload={
                            "denied": True,
                            "event_id": _text(event.get("event_id")),
                        },
                    )
                )
        return items

    @staticmethod
    def _experience(kind: ExperienceKind, **fields: Any) -> Experience:
        return Experience(
            experience_id="",
            episode_id="",
            kind=kind,
            source=str(fields.get("source") or ""),
            source_ref=str(fields.get("source_ref") or ""),
            detail=str(fields.get("detail") or "")[:2000],
            payload=_safe(fields.get("payload") or {}),
            created_at="",
        )


__all__ = [
    "ExperienceCollector",
    "RunSource",
    "episode_signature",
    "failure_class",
    "run_outcome",
]
