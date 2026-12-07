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
import importlib.metadata
import importlib.util
import json
import math
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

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

#: Revision pin for the default base model. Reproducibility is a gate
#: requirement ("the benchmark pins seed + dataset hash + code version"), and
#: an unpinned hub download would make "better" depend on whatever the hub
#: serves that day. Override per trainer instance when a new model is
#: deliberately adopted.
DEFAULT_MODEL_REVISION = "7ae557604adf67be50417f59c2c2f167def9a775"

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

    def __init__(self, memory: Optional[MemoryCore]) -> None:
        # Optional because the export path needs no memory: the gate and
        # the redaction are pure functions of the pairs.
        self.memory = memory

    # ----------------------------------------------------------------- collect
    def collect(self) -> List[PreferencePair]:
        """Every pair the recorded evidence supports — nothing invented."""

        pairs = self._from_episodes()
        pairs.extend(self._from_applications())
        return pairs

    def _from_episodes(self) -> List[PreferencePair]:
        if self.memory is None:
            raise CurationError(
                "collecting pairs requires a memory; the export path does not"
            )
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
        if self.memory is None:
            raise CurationError(
                "collecting pairs requires a memory; the export path does not"
            )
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
    def export_jsonl(
        self,
        pairs: Sequence[PreferencePair],
        path: Any,
        *,
        gate: bool = False,
    ) -> int:
        """Write redacted, hash-stamped JSONL; returns the row count.

        With ``gate=True`` (the training path) the statistical pair gate is
        enforced first and a failing gate raises ``CurationError`` naming the
        reasons, so un-gated data never reaches a trainer. The default
        ``gate=False`` keeps audit/redaction/CLI exports of small sample sets
        working: those exports exist to inspect and hash data, not to train.

        Every row carries a ``row_hash`` (sha256 over its canonical form) and
        a sidecar ``<path>.sha256`` carries the dataset digest, so a trainer
        — or an auditor — can prove the file was not edited after export.
        """
        if gate:
            result = pair_gate(pairs)
            if not result.passed:
                raise CurationError(
                    f"pair gate refusal: {'; '.join(result.reasons)}"
                )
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
        revision: str = DEFAULT_MODEL_REVISION,
    ) -> None:
        self.min_pairs = max(1, int(min_pairs))
        self.base_model = base_model
        self.revision = revision

    @staticmethod
    def _mps_config() -> Dict[str, Any]:
        """MPS‑safe ORPO configuration — one test‑pinable place for all constraints.

        Constraints encoded (all checked by test_learning_trainer.py):
          - fp16 (never bf16)
          - attn_implementation="sdpa"
          - PYTORCH_ENABLE_MPS_FALLBACK=1
          - PYTORCH_MPS_HIGH_WATERMARK_RATIO=0.0  and  PYTORCH_MPS_LOW_WATERMARK_RATIO=0.0
          - num_workers=0
          - pin_memory=False
          - No bitsandbytes / QLoRA
        """
        return {
            "fp16": True,
            "bf16": False,
            "attn_implementation": "sdpa",
            "PYTORCH_ENABLE_MPS_FALLBACK": "1",
            "PYTORCH_MPS_HIGH_WATERMARK_RATIO": "0.0",
            "PYTORCH_MPS_LOW_WATERMARK_RATIO": "0.0",
            "num_workers": 0,
            "pin_memory": False,
        }

    def train(
        self,
        pairs: Sequence[PreferencePair],
        *,
        out_dir: str,
        execute_training: bool = False,
        max_steps: int = 8,
    ) -> Mapping[str, Any]:
        """Train on *pairs*, writing artefacts to *out_dir*.

        Order:
          1. pair_gate(pairs) — refuses with existing typed errors if it fails
          2. _require packages — returns {"status": "unavailable", "reason": ...}
               if any package is missing (never raises, never writes files)
          3. export_jsonl(..., gate=True) — writes pairs+sha256 sidecar
          4. without ``execute_training`` the run STOPS at a prepared dataset:
               status "prepared", ``trained: False`` — pair statistics are
               reported as ``data_*`` and never as a trained policy's metrics
          5. with ``execute_training``: a time-boxed ORPO/LoRA run over the
               MPS-safe config, then the holdout is scored under the trained
               policy (and the base model, for the KL proxy)
          6. every measurement names what it measured
        """
        # --- step 1: pair gate first ---
        # The trainer's own configured minimum is the binding one: a 15-pair
        # dataset passes the statistical gate's floor of 10 but must still be
        # refused by a trainer that requires 200.
        gate_result = pair_gate(pairs, min_pairs=self.min_pairs)
        if not gate_result.passed:
            raise CurationError(
                f"pair gate refusal: {'; '.join(gate_result.reasons)}"
            )

        # --- step 2: require packages (lazy import guard) ---
        try:
            self._require("torch")
            self._require("trl")
            self._require("peft")
        except TrainingUnavailable as e:
            return {"status": "unavailable", "reason": str(e)}

        # --- step 3: export pairs via export_jsonl(..., gate=True) ---
        curator = PreferenceCurator(None)  # type: ignore[reportArgumentType]  # export_jsonl does not use self.memory
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        curator.export_jsonl(pairs, out_path / "pairs.jsonl", gate=True)

        # --- step 4: deterministic 10% holdout split ---
        # Ordered by a stable hash of the pair id, not a tail slice: pairs
        # arrive ordered by episode, and a tail slice would measure a biased
        # fold while looking deterministic. The hash is stable across
        # processes (no PYTHONHASHSEED dependence) and uses no randomness.
        holdout_size = max(1, int(len(pairs) * 0.1))
        ordered = sorted(
            pairs,
            key=lambda pair: hashlib.sha256(
                (pair.pair_id or "").encode("utf-8")
            ).hexdigest(),
        )
        holdout_pairs = ordered[:holdout_size]

        # --- step 5: without execute_training this is a prepared dataset ---
        if not execute_training:
            valid_holdout = sum(
                1 for p in holdout_pairs if p.chosen.strip() and p.rejected.strip()
            )
            data_win_rate = (
                valid_holdout / len(holdout_pairs) if holdout_pairs else 0.0
            )
            return {
                "status": "prepared",
                "trained": False,
                "data_win_rate": data_win_rate,
                "wilson_lower_bound": gate_result.wilson_lower_bound,
                "paths": {
                    "pairs_jsonl": str(out_path / "pairs.jsonl"),
                    "sha256": str(out_path / "pairs.jsonl.sha256"),
                },
                "gate_verdict": gate_result.passed,
            }

        # --- step 5b: the real, time-boxed ORPO run ---
        measured = self._orpo_run(
            pairs, holdout_pairs, out_path, max_steps=max_steps
        )
        win_rate = measured["win_rate"]
        kl = measured["kl_estimate"]
        return {
            "status": "trained" if measured["ran"] else "prepared",
            "trained": measured["ran"],
            "reason": measured.get("reason", ""),
            "win_rate": win_rate,
            "wilson_lower_bound": gate_result.wilson_lower_bound,
            "kl": kl,
            "kl_within_limit": kl is not None and kl <= 0.5,
            "base_model": self.base_model,
            "max_steps": max_steps,
            "paths": {
                "pairs_jsonl": str(out_path / "pairs.jsonl"),
                "sha256": str(out_path / "pairs.jsonl.sha256"),
                "metrics": str(out_path / "training_metrics.json"),
            },
            "gate_verdict": gate_result.passed,
            "gate_after_training": {
                "win_rate": win_rate,
                "wilson_lower_bound": measured["wilson_lower_bound"],
                "kl": kl,
                "kl_within_limit": kl is not None and kl <= 0.5,
            },
        }

    # ------------------------------------------------------------------ orpo
    def _orpo_run(
        self,
        pairs: Sequence[PreferencePair],
        holdout_pairs: Sequence[PreferencePair],
        out_path: Path,
        *,
        max_steps: int,
    ) -> Dict[str, Any]:
        """Time-boxed ORPO/LoRA run; returns measured holdout numbers.

        Any infrastructure failure (the installed TRL shipping no ORPO API, a
        missing model download, OOM, interruption) returns ``ran: False`` with
        the reason, so a caller can report "TRAINING BLOCKED: <reason>"
        instead of inventing metrics. Numbers only ever come from two real
        models: the trained policy and the base model.
        """

        not_ran: Dict[str, Any] = {
            "ran": False,
            "win_rate": None,
            "kl_estimate": None,
            "wilson_lower_bound": None,
            "reason": "",
        }
        missing = [
            package
            for package in ("datasets", "peft", "transformers", "trl")
            if importlib.util.find_spec(package) is None
        ]
        if missing:
            return dict(not_ran, reason=f"missing package: {', '.join(missing)}")
        try:
            # TRL 1.19 ships ORPO only under trl.experimental (the top-level
            # import was removed in 0.29); older/newer layouts are tried too.
            try:
                from trl.experimental.orpo import ORPOConfig, ORPOTrainer  # type: ignore[attr-defined]  # noqa: F401
            except ImportError:
                from trl import ORPOConfig, ORPOTrainer  # type: ignore[attr-defined]  # noqa: F401
        except Exception as exc:  # a broken install is not a training run
            return dict(not_ran, reason=f"no ORPO API in the installed trl: {exc}")

        try:
            mps = self._mps_config()
            # The experimental-API warning is silenced for the duration too;
            # _mps_environment restores every value it sets.
            with _mps_environment({**mps, "TRL_EXPERIMENTAL_SILENCE": "1"}):
                return self._orpo_run_locked(
                    pairs, holdout_pairs, out_path, mps=mps, max_steps=max_steps
                )
        except Exception as exc:  # infrastructure failure, never fabricated
            return dict(not_ran, reason=f"{type(exc).__name__}: {exc}")

    def _orpo_run_locked(
        self,
        pairs: Sequence[PreferencePair],
        holdout_pairs: Sequence[PreferencePair],
        out_path: Path,
        *,
        mps: Mapping[str, Any],
        max_steps: int,
    ) -> Dict[str, Any]:
        """The training body; the caller scopes the MPS environment around it."""

        import json as _json

        not_ran: Dict[str, Any] = {
            "ran": False,
            "win_rate": None,
            "kl_estimate": None,
            "wilson_lower_bound": None,
            "reason": "",
        }
        try:
            from datasets import Dataset
            from peft import LoraConfig
            from transformers import AutoModelForCausalLM, AutoTokenizer
            try:
                from trl.experimental.orpo import ORPOConfig, ORPOTrainer  # type: ignore[attr-defined]
            except ImportError:
                from trl import ORPOConfig, ORPOTrainer  # type: ignore[attr-defined]

            tokenizer = AutoTokenizer.from_pretrained(
                self.base_model, revision=self.revision
            )
            if tokenizer.pad_token is None:
                tokenizer.pad_token = tokenizer.eos_token
            dtype = "float16" if mps["fp16"] else "auto"
            try:
                model = AutoModelForCausalLM.from_pretrained(
                    self.base_model,
                    revision=self.revision,
                    dtype=dtype,
                    attn_implementation=mps["attn_implementation"],
                )
            except TypeError:  # older transformers spell it torch_dtype
                model = AutoModelForCausalLM.from_pretrained(
                    self.base_model,
                    revision=self.revision,
                    torch_dtype=dtype,
                    attn_implementation=mps["attn_implementation"],
                )
            rows = [
                {
                    "prompt": f"Pick the better {pair.target} option.",
                    "chosen": pair.chosen,
                    "rejected": pair.rejected,
                }
                for pair in pairs
                if pair.chosen.strip() and pair.rejected.strip()
            ]
            if len(rows) < 2:
                return dict(not_ran, reason="fewer than 2 trainable pairs")
            config = ORPOConfig(
                output_dir=str(out_path / "orpo"),
                max_steps=max_steps,
                per_device_train_batch_size=1,
                gradient_accumulation_steps=1,
                learning_rate=5e-5,
                fp16=mps["fp16"],
                bf16=mps["bf16"],
                report_to=[],
                save_strategy="no",
                logging_steps=1,
                dataloader_pin_memory=False,
                remove_unused_columns=False,
            )
            trainer_kwargs: Dict[str, Any] = {
                "model": model,
                "args": config,
                "train_dataset": Dataset.from_list(rows),
                "peft_config": LoraConfig(r=8, lora_alpha=16, task_type="CAUSAL_LM"),
            }
            try:  # transformers 5 renamed the trainer's tokenizer parameter
                trainer = ORPOTrainer(processing_class=tokenizer, **trainer_kwargs)
            except TypeError:  # older trainers still take tokenizer=
                trainer = ORPOTrainer(tokenizer=tokenizer, **trainer_kwargs)  # type: ignore[call-arg]
            trainer.train()
            (out_path / "training_metrics.json").write_text(
                _json.dumps(
                    {
                        "base_model": self.base_model,
                        "revision": self.revision,
                        "steps": max_steps,
                        "pairs": len(rows),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            try:
                base = AutoModelForCausalLM.from_pretrained(
                    self.base_model,
                    revision=self.revision,
                    dtype=dtype,
                    attn_implementation=mps["attn_implementation"],
                )
            except TypeError:
                base = AutoModelForCausalLM.from_pretrained(
                    self.base_model,
                    revision=self.revision,
                    torch_dtype=dtype,
                    attn_implementation=mps["attn_implementation"],
                )
            policy = trainer.model
            if policy is None:  # caught below as an infrastructure failure
                raise RuntimeError("the trainer exposed no policy model")
            policy.eval()
            base.eval()
            import torch

            wins = 0
            drift = 0.0
            scored = 0
            with torch.no_grad():
                for pair in holdout_pairs:
                    if not (pair.chosen.strip() and pair.rejected.strip()):
                        continue
                    scored += 1
                    chosen_p = _text_logprob(policy, tokenizer, pair.chosen)
                    rejected_p = _text_logprob(policy, tokenizer, pair.rejected)
                    chosen_b = _text_logprob(base, tokenizer, pair.chosen)
                    wins += int(chosen_p > rejected_p)
                    drift += abs(chosen_p - chosen_b)
            del trainer, model, policy, base
        except Exception as exc:  # infrastructure failure, never fabricated
            return dict(not_ran, reason=f"{type(exc).__name__}: {exc}")

        if not scored:
            return dict(not_ran, reason="holdout held no scoreable pair")
        win_rate = wins / scored
        return {
            "ran": True,
            "win_rate": win_rate,
            "kl_estimate": min(drift / scored, 1.0),
            "wilson_lower_bound": _wilson_lower_bound(wins, scored),
        }

    @staticmethod
    def _require(package: str) -> Any:
        """Import-guard for the optional neural packages."""

        try:
            return importlib.import_module(package)
        except ImportError as exc:
            raise TrainingUnavailable(
                f"PeftPreferenceTrainer requires the '{package}' package"
                f" (pip install {package}); preference training is deferred"
            ) from exc


def _text_logprob(model: Any, tokenizer: Any, text: str) -> float:
    """Mean per-token log-probability of *text* under *model*.

    A real measurement used to score holdout pairs: no model, no number.
    Returns ``-inf`` when the text encodes to fewer than two tokens.
    """

    import torch

    device = next(model.parameters()).device
    encoded = tokenizer(text, return_tensors="pt", truncation=True, max_length=128)
    encoded = {key: value.to(device) for key, value in encoded.items()}
    if encoded["input_ids"].shape[-1] < 2:
        return float("-inf")
    logits = model(**encoded).logits[:, :-1]
    targets = encoded["input_ids"][:, 1:]
    logprobs = torch.log_softmax(logits.float(), dim=-1)
    picked = logprobs.gather(-1, targets.unsqueeze(-1)).squeeze(-1)
    return float(picked.mean().item())


@dataclass(frozen=True)
class GateResult:
    """Result of a statistical pair gate evaluation.

    Deterministic Wilson score interval using stdlib ``math`` only.
    KL=0.5 is recorded in GateResult but not used for gating (measured
    after training in a later phase).
    """

    passed: bool
    reasons: Tuple[str, ...]
    pair_count: int
    observed_win_rate: float
    wilson_lower_bound: float
    holdout: float = 0.10
    min_pairs: int = 10


def _wilson_lower_bound(k: int, n: int, confidence: float = 0.95) -> float:
    """Wilson score lower bound for a binomial proportion.

    Uses only stdlib ``math``; deterministic for given inputs.

    ``k`` = number of "successes" (valid preference pairs)
    ``n`` = total number of pairs
    ``confidence`` = interval confidence level (default 0.95 → z≈1.96)
    """
    if n <= 0:
        return 0.0
    z = 1.96  # 95% confidence, hardcoded for determinism
    p_hat = k / n
    center = (p_hat + z * z / (2 * n)) / (1 + z * z / n)
    margin = z * math.sqrt(p_hat * (1 - p_hat) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return center - margin


@contextmanager
def _mps_environment(config: Mapping[str, Any]):
    """Apply the MPS constraints to this process for the duration only.

    ``os.environ`` is process-global: a concurrent training run would
    otherwise clobber (or inherit) another's constraints, and a failed run
    would leave them behind. Values are restored on exit, in order.
    """

    keys = [key for key, value in config.items() if isinstance(value, str)]
    saved = {key: os.environ.get(key) for key in keys}
    for key, value in config.items():
        if isinstance(value, str):
            os.environ[key] = value
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def pair_gate(
    pairs: Sequence[PreferencePair],
    *,
    min_pairs: int = 10,
    holdout: float = 0.10,
    win_rate: float = 0.55,
    kl: float = 0.5,
) -> GateResult:
    """Statistical gate before any training export.

    Checks (in order):
      1. ``len(pairs) >= min_pairs`` — otherwise "insufficient evidence"
      2. Wilson score lower bound for the observed win-rate > 0.50
      3. No unredacted credential-shaped text in any pair

    The ``win_rate=0.55`` and ``kl=0.5`` parameters are recorded thresholds
    carried in ``GateResult``; they are not used for the gate decision KL is
    only measurable after training (a later task enforces it).  The Wilson
    interval uses only stdlib ``math`` and is deterministic for given inputs.

    Returns ``GateResult`` with counts and reasons; ``export_jsonl`` refuses
    when the gate fails by raising ``CurationError`` with the same reasons.
    """
    reasons: List[str] = []
    pair_count = len(pairs)

    # --- check 1: minimum pairs ---
    if pair_count < min_pairs:
        reasons.append(
            f"insufficient evidence: {pair_count} pairs (need>={min_pairs})"
        )
        return GateResult(
            passed=False,
            reasons=tuple(reasons),
            pair_count=pair_count,
            observed_win_rate=0.0,
            wilson_lower_bound=0.0,
            holdout=holdout,
            min_pairs=min_pairs,
        )

    # --- compute observed win-rate ---
    # A pair is "valid" (a "win") if both chosen and rejected are non-empty
    # after stripping whitespace.
    valid = 0
    has_credential = False
    for index, pair in enumerate(pairs):
        label = pair.pair_id or f"pair[{index}]"
        chosen_stripped = pair.chosen.strip()
        rejected_stripped = pair.rejected.strip()

        if not chosen_stripped or not rejected_stripped:
            # pair is not a "win" — it fails the basic validity check
            pass
        else:
            valid += 1

        # credential-shaped text check (reuse existing redaction)
        if redact(pair.chosen) != pair.chosen or redact(pair.rejected) != pair.rejected:
            has_credential = True
            reasons.append(
                f"{label}: credential-shaped text must be redacted first"
            )

    observed_win_rate = valid / pair_count if pair_count > 0 else 0.0

    # --- check 2: Wilson score lower bound > 0.50 ---
    wilson_lower = _wilson_lower_bound(valid, pair_count)

    if wilson_lower <= 0.50:
        reasons.append(
            f"win-rate {observed_win_rate:.2f} Wilson lower bound {wilson_lower:.3f} <= 0.50"
        )

    # --- check 3: credential text ---
    if has_credential:
        reasons.append(
            "credential-shaped text must be redacted first"
        )

    # Gate passes only when Wilson lower bound > 0.50 AND no credential issues
    passed = wilson_lower > 0.50 and not has_credential

    return GateResult(
        passed=passed,
        reasons=tuple(reasons),
        pair_count=pair_count,
        observed_win_rate=observed_win_rate,
        wilson_lower_bound=wilson_lower,
        holdout=holdout,
        min_pairs=min_pairs,
    )





__all__ = [
    "InsufficientData",
    "NeuralTrainer",
    "PeftPreferenceTrainer",
    "PreferenceCurator",
    "TrainingUnavailable",
    "ValidationReport",
    "GateResult",
    "pair_gate",
]
