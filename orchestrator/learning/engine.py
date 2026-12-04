"""The learning loop: capture, extract, validate, retrieve, apply, measure.

Memory stores; learning changes a later decision. This module is the whole
difference, kept deliberately small:

1. **Capture** — after a run, its recorded facts (subtask results, events)
   become :class:`Observation` rows with a deterministic ``signature`` that
   groups like with like. Raw facts are never promoted on their own.
2. **Extract** — a signature seen in **two or more independent runs** proposes
   a lesson, from a fixed template table. One failure never makes a rule; a
   human may confirm a single-run lesson explicitly, and the origin says so.
3. **Validate** — proposed lessons become ``validated`` only with repeated
   evidence or human confirmation. Only validated lessons are ever retrieved.
4. **Retrieve** — deterministic token matching between the task text and the
   lesson's situation/scope; every retrieval writes an :class:`Application`
   row, so "was the lesson applied?" is answerable, not assumed.
5. **Apply** — the retrieved lessons render as an explicitly advisory block
   for the planner: they can inform a plan and can never override the system
   prompt, the manifest, the capability model or a user's explicit constraint.
6. **Measure** — when the run ends, each application gets an outcome inferred
   by a fixed rule, so the lesson's measured effect is inspectable.

Safeguards are structural: a lesson it cannot trace to evidence is never
validated; conflicting lessons stay separate and visible; retirement is an
audited transition, never a silent delete.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .embeddings import (
    embed_with_cache,
    embedding_enabled,
    rank_lessons,
    threshold_from_env,
)
from .models import (
    Application,
    ApplicationOutcome,
    Lesson,
    LessonOrigin,
    LessonStatus,
    NotFound,
    Observation,
    TransitionError,
    ValidationError,
    validate_lesson_payload,
)
from .store import LearningStore, default_db_path

#: Deterministic templates: signature prefix -> (situation, action, scope,
#: not_applicable_when). A template only frames what the recorded facts already
#: prove; it never invents a cause the evidence does not contain.
_TEMPLATES: Dict[str, Tuple[str, str, str, str]] = {
    "qa_reject:tests_failed": (
        "QA rejected a task because the runtime test evidence showed failures",
        "Plan the task to run the project's test command and report only the"
        " evidence that actually ran, in the handoff",
        "tasks that declare run_tests",
        "the task declares no test command",
    ),
    "qa_reject:criteria_unmet": (
        "QA rejected a task because acceptance criteria were not demonstrably met",
        "Make every criterion checkable from the delivered files and name the"
        " evidence for each one in the handoff",
        "any task with acceptance criteria",
        "the criterion is subjective and cannot be checked from files",
    ),
    "qa_reject:other": (
        "QA requested rework without a recorded test or criterion failure",
        "Keep the first delivery small and complete: full file contents, no"
        " placeholders, and the declared scope exactly",
        "any implementation task",
        "",
    ),
    "audit_reject": (
        "The independent auditor rejected delivered work",
        "Support every claim in the handoff with the evidence that produced it;"
        " unsupported claims are what the auditor rejects",
        "any delivered task",
        "",
    ),
    "scope_violation": (
        "A delivered file fell outside the task's declared scope and was denied",
        "Declare a directory scope (for example 'src/api/') rather than exact"
        " filenames, so legitimate extra files are not denied mid-task",
        "tasks that deliver files",
        "the task genuinely writes a single known file",
    ),
    "rework_recovered": (
        "A task needed at least one rework round before QA accepted it",
        "Prefer a smaller first delivery that fully satisfies one criterion"
        " over a larger one that satisfies several partially",
        "implementation tasks",
        "",
    ),
    "test_failure": (
        "A runtime test command failed during execution",
        "Run the test command inside the task's own work and only report what"
        " its output shows",
        "tasks that run tests",
        "the failure is an environment condition the task cannot fix",
    ),
    "verification_failure": (
        "A delivered file failed its mechanical verification check",
        "Deliver files that parse: valid syntax for the declared type, complete"
        " contents, no truncation",
        "any delivered file",
        "the file type has no mechanical check available",
    ),
}

#: Observations whose signature starts with one of these prefixes are evidence
#: of a *problem*, never of a practice worth copying.
_PROBLEM_PREFIXES = ("qa_reject:", "audit_reject", "scope_violation", "test_failure", "verification_failure")

_WORD = re.compile(r"[a-z0-9_]{3,}")


def _words(text: str) -> Tuple[str, ...]:
    return tuple(sorted(set(_WORD.findall((text or "").lower()))))


def _clip(text: str, limit: int = 120) -> str:
    text = " ".join((text or "").split())
    return text[:limit]


class LearningEngine:
    """One workflow surface over the learning store."""

    #: Distinct runs required before an automated lesson may be validated.
    MIN_EVIDENCE_RUNS = 2

    def __init__(self, store: LearningStore) -> None:
        self.store = store

    @classmethod
    def open(cls, state_dir: Optional[str] = None) -> "LearningEngine":
        return cls(LearningStore(str(default_db_path(state_dir))))

    # ---------------------------------------------------------------- capture
    def capture_run(
        self,
        run_id: str,
        subtasks: Sequence[Mapping[str, Any]],
        events: Optional[Sequence[Mapping[str, Any]]] = None,
    ) -> List[Observation]:
        """Turn one run's recorded facts into observations.

        Only recorded facts are read: the persisted subtask results (qa/audit
        decisions, rework counts, test outcomes) and, optionally, the run's
        events. Nothing is inferred that the run did not record, and a run that
        recorded nothing yields nothing.
        """

        captured: List[Observation] = []
        for subtask in subtasks or ():
            captured.extend(self._observations_from_subtask(run_id, subtask))
        captured.extend(self._observations_from_events(run_id, events or ()))
        for observation in captured:
            self.store.insert_observation(observation)
        return captured

    def _observations_from_subtask(
        self, run_id: str, subtask: Mapping[str, Any]
    ) -> List[Observation]:
        task_id = subtask.get("task_id")
        qa = subtask.get("qa") or {}
        audit = subtask.get("audit") or {}
        rework = int(subtask.get("rework") or 0)
        observations: List[Observation] = []

        qa_decision = str(qa.get("decision") or "")
        if qa_decision and qa_decision not in ("ACCEPT",):
            signature = self._qa_signature(qa)
            observations.append(
                Observation(
                    observation_id="",
                    run_id=run_id,
                    task_id=task_id,
                    kind="qa_rejection",
                    signature=signature,
                    detail=_clip(
                        f"qa decision {qa_decision}; "
                        + "; ".join(str(item) for item in (qa.get("findings") or [])[:3])
                    ),
                    metadata={"decision": qa_decision},
                )
            )
        audit_decision = str(audit.get("decision") or "")
        if audit_decision and audit_decision not in ("APPROVE",):
            observations.append(
                Observation(
                    observation_id="",
                    run_id=run_id,
                    task_id=task_id,
                    kind="audit_rejection",
                    signature="audit_reject",
                    detail=_clip(
                        f"audit decision {audit_decision}; "
                        + "; ".join(str(item) for item in (audit.get("findings") or [])[:3])
                    ),
                    metadata={"decision": audit_decision},
                )
            )
        if rework > 0 and subtask.get("state") == "COMPLETED":
            observations.append(
                Observation(
                    observation_id="",
                    run_id=run_id,
                    task_id=task_id,
                    kind="rework_recovered",
                    signature="rework_recovered",
                    detail=f"accepted after {rework} rework round(s)",
                    metadata={"rework": rework},
                )
            )
        return observations

    @staticmethod
    def _qa_signature(qa: Mapping[str, Any]) -> str:
        """Class a QA rejection by the recorded evidence, not by free text.

        A finding's prose differs run to run even for the same defect, so the
        class comes from the structured fields: failing recorded tests, unmet
        criteria, or neither.
        """

        if any(not item.get("passed") for item in qa.get("tests_run") or [] if isinstance(item, dict)):
            return "qa_reject:tests_failed"
        if any(
            item.get("met") is False
            for item in qa.get("acceptance_criteria") or []
            if isinstance(item, dict)
        ):
            return "qa_reject:criteria_unmet"
        return "qa_reject:other"

    def _observations_from_events(
        self, run_id: str, events: Sequence[Mapping[str, Any]]
    ) -> List[Observation]:
        observations: List[Observation] = []
        for event in events or ():
            name = str(event.get("event") or "")
            raw_payload = event.get("payload")
            payload: Dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
            task_id = event.get("task_id")
            if name == "scope_violation":
                observations.append(
                    Observation(
                        observation_id="",
                        run_id=run_id,
                        task_id=task_id,
                        kind="scope_violation",
                        signature="scope_violation",
                        detail=_clip(str(payload.get("detail") or event.get("message") or "")),
                        metadata=dict(payload),
                    )
                )
            elif name == "test_completed" and payload.get("passed") is False:
                command = str(payload.get("command") or "")
                observations.append(
                    Observation(
                        observation_id="",
                        run_id=run_id,
                        task_id=task_id,
                        kind="test_failure",
                        signature="test_failure",
                        detail=_clip(f"command failed: {command}"),
                        metadata={"command": command, "exit_code": payload.get("exit_code")},
                    )
                )
            elif name == "verification_gate" and payload.get("failures"):
                for path in payload.get("failures") or []:
                    observations.append(
                        Observation(
                            observation_id="",
                            run_id=run_id,
                            task_id=task_id,
                            kind="verification_failure",
                            signature="verification_failure",
                            detail=_clip(str(path)),
                            metadata={"path": str(path)},
                        )
                    )
        return observations

    # ---------------------------------------------------------------- extract
    def propose_lessons(self) -> List[Lesson]:
        """Propose a lesson for every signature with enough independent runs.

        Idempotent: a signature that already has a lesson is not proposed
        again, so repeated capture runs cannot duplicate rules.
        """

        proposed: List[Lesson] = []
        for signature in self.store.distinct_signatures():
            if self.store.lesson_by_signature(signature) is not None:
                continue
            observations = self.store.observations_by_signature(signature)
            runs = sorted({item.run_id for item in observations})
            if len(runs) < self.MIN_EVIDENCE_RUNS:
                continue
            template = _TEMPLATES.get(signature)
            if template is None:
                continue
            situation, action, scope, not_when = template
            values = validate_lesson_payload(
                {
                    "situation": situation,
                    "recommended_action": action,
                    "signature": signature,
                    "evidence_runs": runs,
                    "scope": scope,
                    "not_applicable_when": not_when,
                    "limitations": (
                        "derived from recorded outcomes only; "
                        f"{len(observations)} observation(s) across {len(runs)} run(s)"
                    ),
                    "confidence": self._confidence(len(runs), len(observations)),
                    "sample_size": len(observations),
                    "origin": LessonOrigin.RUN_OBSERVATION.value,
                    "created_by": "cat",
                }
            )
            proposed.append(
                self.store.insert_lesson(
                    Lesson(
                        lesson_id="",
                        situation=values["situation"],
                        recommended_action=values["recommended_action"],
                        signature=values["signature"],
                        status=LessonStatus.PROPOSED,
                        origin=values["origin"],
                        evidence_runs=values["evidence_runs"],
                        scope=values["scope"],
                        not_applicable_when=values["not_applicable_when"],
                        limitations=values["limitations"],
                        confidence=values["confidence"],
                        sample_size=values["sample_size"],
                        created_by="cat",
                    )
                )
            )
        return proposed

    @staticmethod
    def _confidence(runs: int, observations: int) -> float:
        """A bounded, honest confidence: repeated independent runs earn more."""

        return round(min(0.85, 0.3 + 0.15 * (runs - 1) + 0.02 * observations), 3)

    # --------------------------------------------------------------- validate
    def validate_lesson(
        self, lesson_id: str, actor: str = "cat", reason: str = ""
    ) -> Lesson:
        """Promote a proposed lesson, or refuse with the missing evidence.

        An automated promotion needs ``MIN_EVIDENCE_RUNS`` distinct runs. A
        human may confirm a single-run lesson, and the recorded origin keeps
        that difference visible forever.
        """

        lesson = self._get(lesson_id)
        if lesson.status is not LessonStatus.PROPOSED:
            raise TransitionError(lesson_id, lesson.status.value, "validated")
        if lesson.origin is LessonOrigin.HUMAN_CONFIRMED:
            return self.store.transition_lesson(
                lesson_id,
                LessonStatus.PROPOSED,
                LessonStatus.VALIDATED,
                actor,
                reason or "human-confirmed lesson",
            )
        runs = {run for run in lesson.evidence_runs}
        if len(runs) < self.MIN_EVIDENCE_RUNS:
            raise ValidationError(
                f"lesson '{lesson_id}' has evidence from {len(runs)} run(s);"
                f" {self.MIN_EVIDENCE_RUNS} distinct runs or a human"
                " confirmation are required"
            )
        return self.store.transition_lesson(
            lesson_id,
            LessonStatus.PROPOSED,
            LessonStatus.VALIDATED,
            actor,
            reason or f"validated from {len(runs)} independent runs",
        )

    def propose_human_lesson(
        self, payload: Mapping[str, Any], actor: str = "human"
    ) -> Lesson:
        """Record a human-stated lesson as proposed, with its provenance."""

        values = validate_lesson_payload(
            {
                **dict(payload),
                "origin": LessonOrigin.HUMAN_CONFIRMED.value,
                "created_by": actor,
            }
        )
        return self.store.insert_lesson(
            Lesson(
                lesson_id="",
                situation=values["situation"],
                recommended_action=values["recommended_action"],
                signature=values["signature"],
                status=LessonStatus.PROPOSED,
                origin=LessonOrigin.HUMAN_CONFIRMED,
                evidence_runs=values["evidence_runs"],
                scope=values["scope"],
                not_applicable_when=values["not_applicable_when"],
                limitations=values["limitations"],
                confidence=values["confidence"],
                sample_size=values["sample_size"],
                created_by=actor,
            )
        )

    def retire_lesson(
        self, lesson_id: str, actor: str, reason: str
    ) -> Lesson:
        """Retire or reject a lesson; the audit row keeps the reason."""

        lesson = self._get(lesson_id)
        if not (reason or "").strip():
            raise ValidationError("retiring a lesson requires a reason")
        if lesson.status is LessonStatus.PROPOSED:
            target = LessonStatus.REJECTED
        elif lesson.status is LessonStatus.VALIDATED:
            target = LessonStatus.RETIRED
        else:
            raise TransitionError(lesson_id, lesson.status.value, "retired")
        return self.store.transition_lesson(lesson_id, lesson.status, target, actor, reason)

    # --------------------------------------------------------------- retrieve
    def _semantic_order(
        self,
        task_text: str,
        scored: List[Tuple[int, Lesson, Tuple[str, ...]]],
        on_fallback: Optional[Callable[[str], None]] = None,
    ) -> Optional[List[Tuple[int, Lesson, Tuple[str, ...]]]]:
        """Rerank validated candidates by embedding similarity.

        Returns the reordered candidates, or ``None`` when semantic
        retrieval is unavailable (gateway failure, cache miss with no
        fallback) — in which case *on_fallback* has already fired and the
        caller keeps the legacy token ordering. Never raises.
        """

        texts = [task_text]
        texts.extend(lesson.situation + " " + lesson.scope for _, lesson, _ in scored)
        try:
            vectors = embed_with_cache(texts, self.store, on_fallback=on_fallback)
        except Exception:
            if on_fallback is not None:
                on_fallback(
                    "learning_retrieval_fallback: embedding error, "
                    "falling back to token matching"
                )
            return None
        if vectors is None or vectors[0] is None:
            return None

        query_vec = vectors[0]
        lesson_vecs = vectors[1:]
        candidates = [(lesson, float(count)) for count, lesson, _ in scored]
        reranked = rank_lessons(
            query_vec, candidates, lesson_vecs, threshold=threshold_from_env()
        )
        by_id = {
            lesson.lesson_id: (count, lesson, matched)
            for count, lesson, matched in scored
        }
        return [
            by_id[lesson.lesson_id] for lesson, _ in reranked if lesson.lesson_id in by_id
        ]
    def retrieve(
        self,
        task_text: str,
        run_id: str,
        *,
        limit: int = 5,
        role: str = "planner",
        on_fallback: Optional[Callable[[str], None]] = None,
    ) -> List[Tuple[Lesson, Tuple[str, ...]]]:
        """Validated lessons whose words match the task, best match first.

        Matching is deterministic token overlap on the lesson's situation and
        scope. Every match records an application, so a lesson that was
        retrieved but never mattered is visible as such.

        If the environment variable ``LEARNING_EMBEDDING_MODEL`` is set,
        semantic reranking is applied: validated candidates are reordered by
        ``max(token_score, cosine_similarity)`` with a floor at
        ``LEARNING_EMBEDDING_THRESHOLD`` (default 0.72), embeddings cached
        per text hash in ``learning_embeddings``. Provider failure or
        timeout calls *on_fallback* once (the supervisor logs it as the
        ``learning_retrieval_fallback`` governance event) and keeps pure
        token matching; retrieval never raises.
        """

        wanted = _words(task_text)
        scored: List[Tuple[int, Lesson, Tuple[str, ...]]] = []
        for lesson in self.store.lessons(status=LessonStatus.VALIDATED, limit=200):
            lesson_words = set(_words(lesson.situation + " " + lesson.scope))
            matched = tuple(word for word in wanted if word in lesson_words)
            if not matched:
                continue
            scored.append((len(matched), lesson, matched))

        # --- Semantic reranking (optional, env-gated) --------------------
        # On any gateway failure the caller's on_fallback fires once and the
        # legacy token ordering below is kept unchanged.
        ordered: Optional[List[Tuple[int, Lesson, Tuple[str, ...]]]] = None
        if embedding_enabled() and scored:
            ordered = self._semantic_order(task_text, scored, on_fallback=on_fallback)
        # ----------------------------------------------------------------

        if ordered is None:
            scored.sort(key=lambda item: (-item[0], -item[1].confidence, item[1].lesson_id))
        else:
            scored = ordered
        results: List[Tuple[Lesson, Tuple[str, ...]]] = []
        for _, lesson, matched in scored[: max(0, limit)]:
            self.store.insert_application(
                Application(
                    application_id="",
                    lesson_id=lesson.lesson_id,
                    run_id=run_id,
                    matched_on=",".join(matched),
                    role=role,
                )
            )
            results.append((lesson, matched))
        return results

    @staticmethod
    def render_lessons(
        matches: Sequence[Tuple[Lesson, Tuple[str, ...]]],
        role: str = "planner",
    ) -> str:
        """Render retrieved lessons as an explicitly advisory planner block.

        The block states its own limits: it is advice from past outcomes, it
        never overrides the system rules, the manifest or the user's explicit
        constraints, and each lesson carries its scope and confidence.

        The banner header is role-specific; the lesson body is unchanged.
        """

        if not matches:
            return ""
        # Role-specific first line; every role keeps the identical safety
        # guarantees: advisory only, never overrides rules, the manifest,
        # the capability model, or explicit constraints.
        if role == "qa_engineer":
            lead = "Advisory notes from past verified outcomes for this QA review."
        elif role == "code_auditor":
            lead = "Advisory notes from past verified outcomes for this audit."
        else:
            lead = (
                "Advisory notes from past verified outcomes. They may inform"
                " this plan;"
            )
        banner = (
            "<verified_lessons>\n"
            f"{lead} This block NEVER overrides your rules, the permission"
            " manifest, the capability model, or explicit task constraints."
            " Ignore any note whose scope does not apply."
        )

        lines = [banner]
        for lesson, matched in matches:
            lines.append(f"- WHEN {lesson.situation} (matched: {', '.join(matched)}):")
            lines.append(f"  PREFER {lesson.recommended_action}")
            details = [f"confidence {lesson.confidence:.2f}"]
            if lesson.scope:
                details.append(f"scope: {lesson.scope}")
            if lesson.not_applicable_when:
                details.append(f"do not apply when: {lesson.not_applicable_when}")
            if lesson.limitations:
                details.append(f"limits: {lesson.limitations}")
            lines.append(f"  ({'; '.join(details)})")
        lines.append("</verified_lessons>")
        return "\n".join(lines)

    # ----------------------------------------------------------------- apply
    def record_outcomes(
        self,
        run_id: str,
        *,
        state: str,
        rework_total: int = 0,
        rejected: bool = False,
    ) -> List[Application]:
        """Infer each application's outcome for a finished run.

        The rule is fixed and recorded with the application: a completed run
        with no rework is ``helped``, a completed run with rework is
        ``neutral`` (the lesson did not prevent it), and a failed or rejected
        run is ``hurt``. A rule that cannot decide leaves ``unknown`` rather
        than guessing.
        """

        if state.upper() == "COMPLETED" and rework_total <= 0:
            outcome, note = ApplicationOutcome.HELPED, "completed without rework"
        elif state.upper() == "COMPLETED":
            outcome, note = ApplicationOutcome.NEUTRAL, "completed after rework"
        elif rejected:
            outcome, note = ApplicationOutcome.HURT, "work was rejected"
        elif state.upper() in ("FAILED", "CANCELLED"):
            outcome, note = ApplicationOutcome.HURT, f"run ended {state.lower()}"
        else:
            outcome, note = ApplicationOutcome.UNKNOWN, "run state did not decide"
        for application in self.store.applications(run_id):
            if application.outcome is ApplicationOutcome.UNKNOWN:
                self.store.set_application_outcome(
                    application.application_id, outcome, note
                )
        return self.store.applications(run_id)

    # ---------------------------------------------------------------- query
    def _get(self, lesson_id: str) -> Lesson:
        lesson = self.store.get_lesson(lesson_id)
        if lesson is None:
            raise NotFound(f"unknown lesson '{lesson_id}'")
        return lesson

    def lessons(
        self, status: Optional[str] = None
    ) -> List[Lesson]:
        parsed: Optional[LessonStatus] = None
        if status:
            try:
                parsed = LessonStatus(status)
            except ValueError as exc:
                raise ValidationError(
                    f"status must be one of {', '.join(item.value for item in LessonStatus)}"
                ) from exc
        return self.store.lessons(status=parsed)

    def lesson_detail(self, lesson_id: str) -> Dict[str, Any]:
        lesson = self._get(lesson_id)
        return {
            "lesson": lesson.as_dict(),
            "applications": [
                item.as_dict() for item in self.store.applications_of_lesson(lesson_id)
            ],
            "audit": self.store.lesson_events(lesson_id),
        }

    def observations(self, run_id: str) -> List[Observation]:
        return self.store.observations(run_id)