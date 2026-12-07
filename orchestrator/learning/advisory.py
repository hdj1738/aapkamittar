"""Predictor advisories: select, explain, record, score — advisory only.

Phase 3 puts the phase-1 predictors into the runtime loop behind one config
gate (``off | shadow | live``):

* ``off`` — the phase-2 behaviour, byte for byte: ``advisory_for`` returns
  ``None`` immediately and nothing is written;
* ``shadow`` — advisories are computed, recorded and scored exactly as live,
  but the supervisor never reads them, so the helped/neutral/hurt numbers
  accumulate before anything can shape a prompt;
* ``live`` — the supervisor may append the rendered block, lower the rework
  limit within configured bounds, or add a human-ask pause.

Everything here is advisory: the caller decides what to do with an
:class:`Advisory`, and no method here can change a verdict, a permission, a
capability rule, or a run's outcome.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .evaluation import ModelRegistry
from .interfaces import (
    BaselineAgentToolSelector,
    BaselineConfidenceEstimator,
    SelectionDecision,
)
from .memory import MemoryCore
from .models import ApplicationOutcome, Episode, EpisodeOutcome

#: Config keys read by the engine (the supervisor passes its RuntimeConfig's
#: relevant fields as a mapping; defaults match RuntimeConfig's defaults).
_MODE_KEY = "cognitive_advisory_mode"
_FLOOR_KEY = "cognitive_rework_floor"
_CAP_DEFAULT_KEY = "cognitive_rework_cap_default"
_THRESHOLD_KEY = "cognitive_human_ask_threshold"
_MIN_EPISODES_KEY = "cognitive_min_episodes"
_MAX_REWORK_KEY = "max_rework"


class AdvisoryMode(str, Enum):
    """The three advisory modes; the value is the config string."""

    OFF = "off"
    SHADOW = "shadow"
    LIVE = "live"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class Advisory:
    """One advisory bundle for a task, with the provenance that produced it."""

    signature: str
    success_prediction: float
    confidence: float
    capabilities: Tuple[SelectionDecision, ...]
    rework_cap: Optional[int]
    human_ask: bool
    why: str
    model_name: str
    model_version: str
    samples: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "signature": self.signature,
            "success_prediction": self.success_prediction,
            "confidence": self.confidence,
            "capabilities": [
                {"capability": item.capability, "score": item.score, "reason": item.reason}
                for item in self.capabilities
            ],
            "rework_cap": self.rework_cap,
            "human_ask": self.human_ask,
            "why": self.why,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "samples": self.samples,
        }


class AdvisoryEngine:
    """Compute, render, record and score predictor advisories."""

    def __init__(
        self,
        memory: MemoryCore,
        registry: ModelRegistry,
        config: Mapping[str, Any],
    ) -> None:
        self._memory = memory
        self._registry = registry
        self._config = dict(config)
        self._mode = AdvisoryMode(str(self._config.get(_MODE_KEY, "off")))

    # ------------------------------------------------------------------ gate
    @property
    def mode(self) -> AdvisoryMode:
        return self._mode

    def signature_for(self, text: str) -> str:
        """The episode signature an advisory about *text* keys on.

        Episode signatures are outcome-derived (``run:<verdict>:<family>``),
        so a planning-time or mid-run advisory keys on the failure family the
        text points at — the same space ``signature_outcomes`` answers. No new
        namespace is invented: ``run:failed:<family>`` is a signature a past
        run can already carry.
        """

        from .interfaces import BaselineFailureClassifier

        classified = BaselineFailureClassifier(self._memory).classify(text, {})
        return f"run:failed:{classified.family.value}"

    def advisory_for(
        self,
        task: str,
        *,
        signature: str,
        context: Optional[Mapping[str, Any]] = None,
        run_id: str = "",
    ) -> Optional[Advisory]:
        """The advisory bundle for *task*, or ``None`` when it is withheld.

        Withheld when the mode is ``off``, when live mode has fewer recorded
        episodes than the evidence floor, or when the signature carries no
        recorded episodes at all (no evidence is not advice). Shadow mode
        advises; only the *use* of the advice differs between shadow and live.
        """

        if self._mode is AdvisoryMode.OFF:
            return None
        episodes = self._episodes(signature)
        samples = len(episodes)
        if self._mode is AdvisoryMode.LIVE:
            floor = int(self._config.get(_MIN_EPISODES_KEY, 200) or 0)
            # The maturity gate counts the whole store: it is about how much
            # experience exists at all, not about this signature (the
            # zero-evidence rule below covers a cold signature).
            if self._memory.store.count_episodes() < floor:
                return None
        if samples == 0:
            return None
        advisory = self._bundle(task, signature, episodes, context or {})
        if run_id:
            self._record(advisory, run_id)
        return advisory

    def recorded(self, run_id: str) -> Dict[str, str]:
        """The already-recorded advisory for a run: ``{kind: advised}``."""

        rows = self._memory.store.cognition_applications(run_id=run_id)
        return {str(row["kind"]): str(row["advised"]) for row in rows}

    # ---------------------------------------------------------------- bundle
    def _episodes(self, signature: str) -> List[Episode]:
        return list(self._memory.store.signature_outcomes(signature))

    def _bundle(
        self,
        task: str,
        signature: str,
        episodes: List[Episode],
        context: Mapping[str, Any],
    ) -> Advisory:
        samples = len(episodes)
        successes = sum(1 for item in episodes if item.outcome is EpisodeOutcome.SUCCESS)
        prediction = successes / samples
        confidence = self._calibrate(prediction, samples)
        selector = self._selector()
        capability_context = dict(context)
        capability_context.setdefault("signature", signature)
        candidates = _candidates(signature, successes, samples)
        decisions = selector.select(candidates, capability_context) if candidates else ()
        max_rework = int(self._config.get(_MAX_REWORK_KEY, 2) or 0)
        floor = int(self._config.get(_FLOOR_KEY, 1) or 0)
        cap = self._rework_cap(confidence, floor, max_rework)
        human_ask = confidence < float(self._config.get(_THRESHOLD_KEY, 0.4) or 0.0)
        why = (
            f"signature {signature}: {successes} successes / {samples} episodes;"
            f" calibrated {confidence:.2f} over {samples} samples"
        )
        return Advisory(
            signature=signature,
            success_prediction=round(prediction, 6),
            confidence=round(confidence, 6),
            capabilities=tuple(decisions),
            rework_cap=cap,
            human_ask=human_ask,
            why=why,
            model_name=self._model_name(),
            model_version=self._model_version(),
            samples=samples,
        )

    def _selector(self) -> Any:
        """The tool selector answering today: the deterministic baseline.

        Phase 4 registers trained versions behind the same names; the engine
        then reads the active version here. Until then the registry is asked
        only for provenance (``_model_version``), never for computation — a
        registry row alone never becomes a predictor.
        """

        return BaselineAgentToolSelector(self._memory)

    def _calibrate(self, prediction: float, samples: int) -> float:
        estimator = BaselineConfidenceEstimator(self._memory)
        return float(estimator.calibrate(prediction, {"sample_size": samples}))

    def _model_name(self) -> str:
        return "task_success"

    def _model_version(self) -> str:
        active = self._registry.active("task_success")
        return active.version if active is not None else "baseline-1"

    @staticmethod
    def _rework_cap(confidence: float, floor: int, max_rework: int) -> Optional[int]:
        """``clamp(ceil(confidence * max_rework), floor, max_rework)``.

        A low-confidence signature gets a tighter cap (escalate to a human
        sooner); a floor keeps a cap from dropping below the configured
        minimum; ``max_rework`` is the ceiling the supervisor enforces too.
        """

        if max_rework <= 0:
            return 0 if floor <= 0 else None
        # Intentional inversion: LOW calibrated confidence means "we are
        # uncertain about this signature", so the run escalates to a human
        # sooner rather than burning attempts on a shaky path. High
        # confidence earns the full rework budget.
        raw = math.ceil(confidence * max_rework)
        return max(floor, min(max_rework, raw))

    # --------------------------------------------------------------- record
    def _record(self, advisory: Advisory, run_id: str) -> None:
        subject = f"{advisory.model_name}@{advisory.model_version}"
        store = self._memory.store
        store.insert_cognition_application(
            run_id, subject, "success", f"{advisory.success_prediction:.4f}", advisory.why
        )
        cap = advisory.rework_cap if advisory.rework_cap is not None else "none"
        store.insert_cognition_application(run_id, subject, "rework_cap", str(cap), advisory.why)
        store.insert_cognition_application(
            run_id, subject, "human_ask", "true" if advisory.human_ask else "false", advisory.why
        )

    # ----------------------------------------------------------------- score
    def score_run(
        self,
        run_id: str,
        *,
        state: str,
        rework_total: int,
        human_asked: bool,
    ) -> int:
        """Score this run's advisory applications with the fixed rule.

        The rule is the lesson pipeline's rule, so the two are comparable:
        completed without rework → helped; completed after rework → neutral;
        failed or rejected → hurt; undecidable → unknown. Each kind also gets
        its ``actual``: what the model said, what happened. Idempotent —
        re-scoring rewrites the same rows.
        """

        outcome, note = _outcome_for(state, rework_total=rework_total, rejected=False)
        rows = self._memory.store.cognition_applications(run_id=run_id)
        for row in rows:
            kind = str(row["kind"])
            if kind == "human_ask":
                actual = "asked" if human_asked else "not asked"
            elif kind == "rework_cap":
                actual = f"rework_total={int(rework_total)}"
            else:
                actual = state.lower()
            self._memory.store.set_cognition_application_outcome(
                str(row["application_id"]), actual, outcome, note
            )
        return len(rows)

    # ---------------------------------------------------------------- render
    def render(self, advisory: Advisory, role: str = "planner", *, with_banner: bool = True) -> str:
        """The predictor advisory block — advisory, with provenance.

        *with_banner* drops the "advisory only / never overrides" sentence when
        the caller already rendered a lesson block stating the same contract;
        provenance and numbers always render.
        """

        lines = [f"<{role}_predictor_advisory>"]
        if with_banner:
            lines.append(
                f"This predictor block is advisory only; it never overrides policy,"
                f" permission, or capability rules (model {advisory.model_name}"
                f" v{advisory.model_version})."
            )
        else:
            lines.append(
                f"Predictor advice (model {advisory.model_name}"
                f" v{advisory.model_version}), under the advisory terms above:"
            )
        lines.extend(
            [
                advisory.why,
                f"advisory rework cap:"
                f" {advisory.rework_cap if advisory.rework_cap is not None else 'none'}",
                f"advisory human-ask: {'yes' if advisory.human_ask else 'no'}",
            ]
        )
        if advisory.capabilities:
            lines.append("capability order:")
            for decision in advisory.capabilities:
                lines.append(
                    f"  - {decision.capability} (score {decision.score:.2f}; {decision.reason})"
                )
        lines.append(f"</{role}_predictor_advisory>")
        return "\n".join(lines)


def _candidates(signature: str, successes: int, samples: int) -> List[Any]:
    """Two stable candidates derived from the recorded evidence.

    The capability list itself belongs to the planner; the selector only
    orders what it is given, so the engine supplies the same two evidence-derived
    candidates every time: a history of this signature, and the default.
    """

    from .interfaces import SelectionCandidate

    rate = successes / samples if samples else 0.0
    return [
        SelectionCandidate(
            capability=f"history:{signature}", history_success=rate, history_samples=samples
        ),
        SelectionCandidate(capability="default", history_success=0.0, history_samples=0),
    ]


def _outcome_for(
    state: str, *, rework_total: int = 0, rejected: bool = False
) -> Tuple[ApplicationOutcome, str]:
    """The fixed scoring rule — identical branches to the lesson scorer."""

    if state.upper() == "COMPLETED" and rework_total <= 0:
        return ApplicationOutcome.HELPED, "completed without rework"
    if state.upper() == "COMPLETED":
        return ApplicationOutcome.NEUTRAL, "completed after rework"
    if rejected:
        return ApplicationOutcome.HURT, "work was rejected"
    if state.upper() in ("FAILED", "CANCELLED"):
        return ApplicationOutcome.HURT, f"run ended {state.lower()}"
    return ApplicationOutcome.UNKNOWN, "run state did not decide"


__all__ = [
    "Advisory",
    "AdvisoryEngine",
    "AdvisoryMode",
]
