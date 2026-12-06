"""The curated preference dataset and the gated trainer boundary.

Pairs come from recorded evidence only: applications whose outcome was
measured (``HELPED`` → chosen, ``HURT`` → rejected) and episodes that
succeeded or failed under the same signature. Nothing here invents a
preference.

Export is **redaction-safe** (the orchestrator's existing sanitizer, not a
new one) and **hash-stamped** (a hash per row, a dataset digest beside the
file), so a dataset handed to a trainer is exactly reproducible. The trainer
boundary is enforced now, in code, even though the heavy stack is a phase-5
concern: below the data gate it refuses, and without the packages it names
what is missing.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from ..models import redact
from .memory import MemoryCore
from .models import (
    ApplicationOutcome,
    Episode,
    EpisodeOutcome,
    LearningError,
    Lesson,
    PreferencePair,
)

#: The target every curated pair trains against.
DEFAULT_TARGET = "action_quality"

#: How many episodes/applications one collection pass reads.
SCAN_LIMIT = 1000


class CurationError(LearningError):
    """A curation or training-gate refusal."""


class InsufficientData(CurationError):
    """The dataset is below the configured pair-count gate."""


class TrainingUnavailable(CurationError):
    """The training stack is not installed."""


@dataclass(frozen=True)
class ValidationReport:
    """What validation found — reasons are per-pair and actionable."""

    ok: bool
    reasons: Tuple[str, ...]
    pair_count: int


class PreferenceCurator:
    """Collects, validates and exports preference pairs from memory."""

    def __init__(self, memory: MemoryCore) -> None:
        self.memory = memory

    # ----------------------------------------------------------------- collect
    def collect(self) -> List[PreferencePair]:
        """Every pair the recorded evidence supports — nothing invented."""

        pairs = self._from_episodes()
        pairs.extend(self._from_applications())
        return pairs

    def _from_episodes(self) -> List[PreferencePair]:
        grouped: Dict[str, Dict[str, List[Episode]]] = {}
        for episode in self.memory.store.episodes(limit=SCAN_LIMIT):
            bucket = grouped.setdefault(episode.signature, {"success": [], "failed": []})
            if episode.outcome is EpisodeOutcome.SUCCESS:
                bucket["success"].append(episode)
            elif episode.outcome is EpisodeOutcome.FAILED:
                bucket["failed"].append(episode)
        pairs: List[PreferencePair] = []
        for signature in sorted(grouped):
            successes = sorted(grouped[signature]["success"], key=lambda item: item.run_id)
            failures = sorted(grouped[signature]["failed"], key=lambda item: item.run_id)
            for success, failure in zip(successes, failures, strict=False):
                chosen = success.summary.strip()
                rejected = failure.summary.strip()
                if not chosen or not rejected or chosen == rejected:
                    continue
                pairs.append(
                    PreferencePair(
                        pair_id="",
                        episode_id=success.episode_id,
                        target=DEFAULT_TARGET,
                        chosen=chosen,
                        rejected=rejected,
                        context={"signature": signature},
                        evidence=(signature, success.run_id, failure.run_id),
                        weight=1.0,
                    )
                )
        return pairs

    def _from_applications(self) -> List[PreferencePair]:
        pairs: List[PreferencePair] = []
        lessons: List[Lesson] = sorted(
            self.memory.store.lessons(limit=SCAN_LIMIT), key=lambda item: item.lesson_id
        )
        for lesson in lessons:
            applications = self.memory.store.applications_of_lesson(lesson.lesson_id)
            helped = sorted(
                (item for item in applications if item.outcome is ApplicationOutcome.HELPED),
                key=lambda item: item.run_id,
            )
            hurt = sorted(
                (item for item in applications if item.outcome is ApplicationOutcome.HURT),
                key=lambda item: item.run_id,
            )
            for good, bad in zip(helped, hurt, strict=False):
                chosen = (good.effect_note or good.matched_on).strip()
                rejected = (bad.effect_note or bad.matched_on).strip()
                if not chosen or not rejected or chosen == rejected:
                    continue
                pairs.append(
                    PreferencePair(
                        pair_id="",
                        episode_id=f"APP-{good.application_id}",
                        target=DEFAULT_TARGET,
                        chosen=chosen,
                        rejected=rejected,
                        context={"signature": lesson.signature, "lesson_id": lesson.lesson_id},
                        evidence=(lesson.lesson_id, good.run_id, bad.run_id),
                        weight=1.0,
                    )
                )
        return pairs

    # --------------------------------------------------------------- validation
    def validate(self, pairs: Sequence[PreferencePair]) -> ValidationReport:
        """Reject malformed pairs before they can poison a dataset."""

        reasons: List[str] = []
        for index, pair in enumerate(pairs):
            label = pair.pair_id or f"pair[{index}]"
            if not pair.chosen.strip():
                reasons.append(f"{label}: chosen must not be empty")
            if not pair.rejected.strip():
                reasons.append(f"{label}: rejected must not be empty")
            if pair.chosen.strip() and pair.chosen.strip() == pair.rejected.strip():
                reasons.append(f"{label}: chosen and rejected must differ")
            if not pair.target.strip():
                reasons.append(f"{label}: target must not be empty")
            if not isinstance(pair.weight, (int, float)) or isinstance(pair.weight, bool):
                reasons.append(f"{label}: weight must be a number")
            elif not 0.0 <= float(pair.weight) <= 1.0:
                reasons.append(f"{label}: weight {pair.weight} outside [0, 1]")
            if redact(pair.chosen) != pair.chosen or redact(pair.rejected) != pair.rejected:
                reasons.append(f"{label}: credential-shaped text must be redacted first")
            if not pair.evidence:
                reasons.append(f"{label}: evidence must name the runs that support the pair")
        return ValidationReport(ok=not reasons, reasons=tuple(reasons), pair_count=len(pairs))

    # ------------------------------------------------------------------ export
    def export_jsonl(self, pairs: Sequence[PreferencePair], path: Any) -> int:
        """Write redacted, hash-stamped JSONL; returns the row count.

        Every row carries a ``row_hash`` (sha256 over its canonical form) and
        a sidecar ``<path>.sha256`` carries the dataset digest, so a trainer
        — or an auditor — can prove the file was not edited after export.
        """
        target = Path(str(path))
        lines: List[str] = []
        for index, pair in enumerate(pairs):
            record = {
                "pair_id": pair.pair_id or f"PREF-row-{index}",
                "episode_id": pair.episode_id,
                "target": pair.target,
                "chosen": redact(pair.chosen),
                "rejected": redact(pair.rejected),
                "evidence": [redact(str(item)) for item in pair.evidence],
                "weight": float(pair.weight),
                "row_hash": "",
            }
            record["row_hash"] = hashlib.sha256(
                json.dumps(record, sort_keys=True, ensure_ascii=True).encode("utf-8")
            ).hexdigest()
            lines.append(json.dumps(record, sort_keys=True, ensure_ascii=True))
        payload = "\n".join(lines) + ("\n" if lines else "")
        target.write_text(payload, encoding="utf-8")
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        Path(str(target) + ".sha256").write_text(digest + "\n", encoding="utf-8")
        return len(lines)


class NeuralTrainer:
    """The boundary every trainer implementation satisfies."""

    name: str = "neural_trainer"
    version: str = "0"

    def train(self, pairs: Sequence[PreferencePair], *, out_dir: str) -> Mapping[str, Any]:
        """Train on *pairs*, writing artefacts to *out_dir*."""
        raise NotImplementedError


class PeftPreferenceTrainer(NeuralTrainer):
    """Import-guarded preference trainer; the data gate is enforced first."""

    name = "peft_preference_trainer"
    version = "boundary-1"

    def __init__(
        self,
        *,
        min_pairs: int = 200,
        base_model: str = "Qwen/Qwen2.5-0.5B-Instruct",
    ) -> None:
        self.min_pairs = max(1, int(min_pairs))
        self.base_model = base_model

    def train(self, pairs: Sequence[PreferencePair], *, out_dir: str) -> Mapping[str, Any]:
        if len(pairs) < self.min_pairs:
            raise InsufficientData(
                f"curation gate: {len(pairs)} preference pairs is below the"
                f" {self.min_pairs}-pair minimum; collect more episodes first"
            )
        self._require("torch")
        self._require("trl")
        raise TrainingUnavailable(
            "PeftPreferenceTrainer has its packages but no trained implementation"
            " yet; the PEFT/LoRA + ORPO path is phase 5 (gated on sign-off)"
        )

    @staticmethod
    def _require(package: str) -> Any:
        try:
            return importlib.import_module(package)
        except ImportError as exc:
            raise TrainingUnavailable(
                f"PeftPreferenceTrainer requires the '{package}' package"
                f" (pip install {package}); preference training is deferred"
            ) from exc


__all__ = [
    "InsufficientData",
    "NeuralTrainer",
    "PeftPreferenceTrainer",
    "PreferenceCurator",
    "TrainingUnavailable",
    "ValidationReport",
]
