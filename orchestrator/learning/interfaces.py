"""Neural-model interfaces and the deterministic baselines.

Every predictor CAT might one day train implements one of these protocols,
and the contract that keeps the whole system honest is here:

* a predictor **advises** — it can shape a prompt or a plan, and it can never
  pass, block or override a verification check, a permission or a capability
  rule;
* a predictor is **versioned** — versions are registered artefacts, compared
  by benchmark, promoted only on measured improvement (Task 1.6);
* a predictor is **describable** — ``describe()`` states its name, version
  and method, so an advisory note can always carry its provenance.

The baselines ship first on purpose: they are real algorithms over recorded
evidence (base rates, keyword families, lexicographic ranking, shrinkage),
never random, and they define the numbers a trained model has to beat.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .memory import MemoryCore
from .models import (
    EpisodeOutcome,
    ExperienceKind,
    FailureFamily,
)

#: The prior every baseline shrinks toward when evidence is missing.
PRIOR = 0.5

#: Samples each prediction is worth before it fully overrides the prior.
SHRINKAGE_SAMPLES = 5.0


@dataclass(frozen=True)
class FailureClass:
    """A classified failure: its family, how sure, and the evidence."""

    family: FailureFamily
    confidence: float
    evidence: str


@dataclass(frozen=True)
class SelectionCandidate:
    """One candidate the selector ranks (a capability or tool)."""

    capability: str
    history_success: float = 0.0
    history_samples: int = 0
    covers: bool = False
    least_privilege: float = 0.0
    cost: float = 0.0


@dataclass(frozen=True)
class SelectionDecision:
    """The selector's answer for one candidate, with the reason it ranked."""

    capability: str
    score: float
    reason: str


class NeuralModel(ABC):
    """A versioned advisory predictor."""

    #: Stable model name; the registry keys versions by it.
    name: str = "neural_model"
    #: Immutable version string of this implementation.
    version: str = "0"

    @abstractmethod
    def describe(self) -> Dict[str, Any]:
        """Name, version, method and determinism — the provenance note."""


class TaskSuccessPredictor(NeuralModel, ABC):
    """``predict(task, context) -> float``: will this task succeed?"""

    @abstractmethod
    def predict(self, task: str, context: Mapping[str, Any]) -> float: ...


class ActionQualityEstimator(NeuralModel, ABC):
    """``estimate(action, context) -> float``: how good was that action?"""

    @abstractmethod
    def estimate(self, action: str, context: Mapping[str, Any]) -> float: ...


class FailureClassifier(NeuralModel, ABC):
    """``classify(failure, context) -> FailureClass``: which family is it?"""

    @abstractmethod
    def classify(self, failure: str, context: Mapping[str, Any]) -> FailureClass: ...


class AgentToolSelector(NeuralModel, ABC):
    """``select(candidates, context)``: which capability first, and why?"""

    @abstractmethod
    def select(
        self,
        candidates: Sequence[SelectionCandidate],
        context: Mapping[str, Any],
    ) -> Tuple[SelectionDecision, ...]: ...


class ConfidenceEstimator(NeuralModel, ABC):
    """``calibrate(prediction, context) -> float``: how much to trust it?"""

    @abstractmethod
    def calibrate(self, prediction: float, context: Mapping[str, Any]) -> float: ...


def _clamp(value: Any) -> float:
    try:
        number = float(value)
    except TypeError, ValueError:
        return PRIOR
    if number != number:  # NaN
        return PRIOR
    return min(1.0, max(0.0, number))


def _shrink(value: float, samples: Any) -> float:
    count = float(samples) if isinstance(samples, (int, float)) else 0.0
    weight = count / (count + SHRINKAGE_SAMPLES)
    return weight * _clamp(value) + (1.0 - weight) * PRIOR


class BaselineSuccessPredictor(TaskSuccessPredictor):
    """Signature base rate from recorded episodes; 0.5 prior when unknown."""

    name = "task_success"
    version = "baseline-1"

    def __init__(self, memory: MemoryCore) -> None:
        self._memory = memory

    def predict(self, task: str, context: Mapping[str, Any]) -> float:
        signature = str(context.get("signature") or "")
        if not signature:
            return PRIOR
        outcomes = self._memory.store.signature_outcomes(signature)
        if not outcomes:
            return PRIOR
        successes = sum(1 for episode in outcomes if episode.outcome is EpisodeOutcome.SUCCESS)
        return successes / len(outcomes)

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": "task_success_predictor",
            "method": "signature base rate over recorded episodes; 0.5 prior",
            "deterministic": True,
        }


class BaselineActionQualityEstimator(ActionQualityEstimator):
    """SUCCESS-share of the experiences recorded for one signature."""

    name = "action_quality"
    version = "baseline-1"

    def __init__(self, memory: MemoryCore) -> None:
        self._memory = memory

    def estimate(self, action: str, context: Mapping[str, Any]) -> float:
        signature = str(context.get("signature") or "")
        if not signature:
            return PRIOR
        successes = 0
        total = 0
        for episode in self._memory.store.signature_outcomes(signature):
            for experience in self._memory.store.experiences(episode.episode_id):
                if experience.kind is not ExperienceKind.SUCCESS:
                    if experience.kind is ExperienceKind.FAILURE:
                        total += 1
                    continue
                total += 1
                successes += 1
        if not total:
            return PRIOR
        return successes / total

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": "action_quality_estimator",
            "method": "SUCCESS-share of experiences for the signature; 0.5 prior",
            "deterministic": True,
        }


#: Failure keywords in priority order; the first match names the family.
_FAILURE_RULES: Tuple[Tuple[FailureFamily, Tuple[str, ...]], ...] = (
    (FailureFamily.VERIFICATION_GAP, ("test", "pytest", "assert", "qa reject")),
    (FailureFamily.PERMISSION_DENIED, ("permission", "denied", "scope", "policy")),
)


class BaselineFailureClassifier(FailureClassifier):
    """Evidence keywords to family; repeated signatures become rework loops."""

    name = "failure_classifier"
    version = "baseline-1"

    def __init__(self, memory: MemoryCore) -> None:
        self._memory = memory

    def classify(self, failure: str, context: Mapping[str, Any]) -> FailureClass:
        text = (failure or "").lower()
        repeats = context.get("repeat_count")
        if isinstance(repeats, int) and not isinstance(repeats, bool) and repeats > 1:
            return FailureClass(
                family=FailureFamily.REWORK_LOOP,
                confidence=min(1.0, repeats / (repeats + 1.0)),
                evidence=f"signature repeated {repeats} times",
            )
        for family, needles in _FAILURE_RULES:
            if any(needle in text for needle in needles):
                return FailureClass(
                    family=family,
                    confidence=1.0,
                    evidence=f"matched '{next(n for n in needles if n in text)}'",
                )
        return FailureClass(
            family=FailureFamily.UNKNOWN,
            confidence=0.0,
            evidence="no keyword matched",
        )

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": "failure_classifier",
            "method": "evidence keywords to family; repeat_count > 1 is a rework loop",
            "deterministic": True,
        }


class BaselineAgentToolSelector(AgentToolSelector):
    """Rank history, then capability coverage, then least privilege, then cost.

    The order is lexicographic — a cheaper capability never overtakes a
    better-tested one — and every decision carries the axis that decided it.
    """

    name = "tool_selector"
    version = "baseline-1"

    def __init__(self, memory: MemoryCore) -> None:
        self._memory = memory

    def select(
        self,
        candidates: Sequence[SelectionCandidate],
        context: Mapping[str, Any],
    ) -> Tuple[SelectionDecision, ...]:
        def rank(candidate: SelectionCandidate) -> Tuple[float, int, float, float, str]:
            return (
                -candidate.history_success,
                0 if candidate.covers else 1,
                candidate.least_privilege,
                candidate.cost,
                candidate.capability,
            )

        ordered = sorted(candidates, key=rank)
        decisions: List[SelectionDecision] = []
        for index, candidate in enumerate(ordered):
            if index > 0 and rank(candidate) == rank(ordered[index - 1]):
                reason = "tie"
            elif index > 0:
                reason = self._reason(ordered[index - 1], candidate)
            else:
                reason = self._reason(None, candidate)
            decisions.append(
                SelectionDecision(
                    capability=candidate.capability,
                    score=round(_clamp(candidate.history_success), 6),
                    reason=reason,
                )
            )
        return tuple(decisions)

    @staticmethod
    def _reason(previous: Optional[SelectionCandidate], candidate: SelectionCandidate) -> str:
        if previous is None or previous.history_success != candidate.history_success:
            return f"history base rate {candidate.history_success:.2f}"
        if previous.covers != candidate.covers:
            return "capability coverage" if candidate.covers else "no capability coverage"
        if previous.least_privilege != candidate.least_privilege:
            return "least privilege"
        return "cost"

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": "agent_tool_selector",
            "method": "history, then coverage, then least privilege, then cost",
            "deterministic": True,
        }


class BaselineConfidenceEstimator(ConfidenceEstimator):
    """Shrink a raw probability toward the prior by sample count."""

    name = "confidence_estimator"
    version = "baseline-1"

    def __init__(self, memory: MemoryCore) -> None:
        self._memory = memory

    def calibrate(self, prediction: float, context: Mapping[str, Any]) -> float:
        return round(_shrink(prediction, context.get("sample_size")), 6)

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": "confidence_estimator",
            "method": f"shrinkage toward {PRIOR} at {SHRINKAGE_SAMPLES} samples",
            "deterministic": True,
        }


def build_baseline_stack(memory: MemoryCore) -> Dict[str, NeuralModel]:
    """The five baseline predictors, keyed by their registry names."""

    stack: Dict[str, NeuralModel] = {
        BaselineSuccessPredictor.name: BaselineSuccessPredictor(memory),
        BaselineActionQualityEstimator.name: BaselineActionQualityEstimator(memory),
        BaselineFailureClassifier.name: BaselineFailureClassifier(memory),
        BaselineAgentToolSelector.name: BaselineAgentToolSelector(memory),
        BaselineConfidenceEstimator.name: BaselineConfidenceEstimator(memory),
    }
    return stack


__all__ = [
    "ActionQualityEstimator",
    "AgentToolSelector",
    "BaselineActionQualityEstimator",
    "BaselineAgentToolSelector",
    "BaselineConfidenceEstimator",
    "BaselineFailureClassifier",
    "BaselineSuccessPredictor",
    "ConfidenceEstimator",
    "FailureClass",
    "FailureClassifier",
    "NeuralModel",
    "SelectionCandidate",
    "SelectionDecision",
    "TaskSuccessPredictor",
    "build_baseline_stack",
]
