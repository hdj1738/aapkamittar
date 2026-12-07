"""Optional, trainable torch models behind the advisory learning protocols.

Torch is imported lazily so the baseline learning stack remains usable without
the optional neural dependencies. A trained predictor only returns advisory
probabilities: saving or loading one never registers, promotes, or activates a
model version, and none of these APIs can alter a verdict or permission.
"""

from __future__ import annotations

import importlib
import math
from pathlib import Path
from typing import Any, Dict, Mapping, Sequence, Tuple

from .features import features
from .interfaces import (
    BaselineSuccessPredictor,
    NeuralModel,
    TaskSuccessPredictor,
    _clamp,
    build_baseline_stack,
)
from .memory import MemoryCore
from .models import Episode, Experience, LearningError, ModelVersion

FeatureVector = Mapping[str, float]
TrainingExample = Tuple[FeatureVector, float] | Tuple[Episode, Sequence[Experience], float]

_ARTIFACT_FORMAT = "cat.torch_success_predictor"


def _import_torch() -> Any:
    """Return the optional torch module, or ``None`` when it is unavailable."""

    try:
        return importlib.import_module("torch")
    except (ImportError, OSError):
        return None


def _label(value: Any) -> float:
    if isinstance(value, bool):
        return float(value)
    if not isinstance(value, (int, float)):
        raise LearningError("training labels must be numeric")
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise LearningError("training labels must be finite numbers between 0 and 1")
    return number


def _clean_features(vector: Mapping[str, Any]) -> Dict[str, float]:
    cleaned: Dict[str, float] = {}
    for key, value in vector.items():
        if not isinstance(key, str):
            raise LearningError("feature names must be strings")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise LearningError(f"feature '{key}' must be numeric")
        number = float(value)
        if not math.isfinite(number):
            raise LearningError(f"feature '{key}' must be finite")
        cleaned[key] = number
    return cleaned


def _training_parts(example: TrainingExample) -> Tuple[Dict[str, float], float]:
    if len(example) == 2:
        vector, label = example
        return _clean_features(vector), _label(label)
    episode, experiences, label = example
    if not isinstance(episode, Episode) or not isinstance(experiences, Sequence):
        raise LearningError("episode training examples must contain an episode and experiences")
    return features(episode, experiences), _label(label)


class TorchSuccessPredictor(TaskSuccessPredictor):
    """A deterministic, full-batch logistic model over explainable features.

    Training examples are either ``(feature_mapping, label)`` pairs or
    ``(episode, experiences, label)`` triples. Prediction accepts the same
    protocol shape as :class:`BaselineSuccessPredictor`; its context contains
    either ``features`` or an ``episode`` plus optional ``experiences``.
    """

    name = BaselineSuccessPredictor.name
    version = "torch-logistic-1"

    def __init__(self) -> None:
        try:
            torch = _import_torch()
        except (ImportError, OSError) as exc:
            raise LearningError("torch not installed") from exc
        if torch is None:
            raise LearningError("torch not installed")
        self._torch = torch
        self._model: Any = None
        self._feature_names: Tuple[str, ...] = ()
        self._metrics: Dict[str, Any] = {}

    def _new_model(self, feature_count: int) -> Any:
        # CPU full-batch training avoids device-dependent reductions; the fixed
        # seed makes weight initialisation repeatable across instances.
        self._torch.manual_seed(0)
        return self._torch.nn.Sequential(
            self._torch.nn.Linear(feature_count, 1),
            self._torch.nn.Sigmoid(),
        )

    @staticmethod
    def _row(vector: Mapping[str, float], names: Sequence[str]) -> list[float]:
        missing = [name for name in names if name not in vector]
        if missing:
            raise LearningError(f"feature vector is missing keys: {', '.join(missing)}")
        return [vector[name] for name in names]

    def train(
        self,
        dataset: Sequence[TrainingExample],
        *,
        epochs: int = 300,
        learning_rate: float = 0.05,
    ) -> Dict[str, Any]:
        """Fit BCE logistic loss and return the final training measurements."""

        if not dataset:
            raise LearningError("training dataset must not be empty")
        if isinstance(epochs, bool) or not isinstance(epochs, int) or epochs < 1:
            raise LearningError("epochs must be a positive integer")
        if (
            isinstance(learning_rate, bool)
            or not isinstance(learning_rate, (int, float))
            or not math.isfinite(learning_rate)
            or learning_rate <= 0
        ):
            raise LearningError("learning_rate must be a positive finite number")

        examples = [_training_parts(example) for example in dataset]
        feature_names = tuple(sorted(examples[0][0]))
        if not feature_names:
            raise LearningError("training features must not be empty")
        expected_keys = set(feature_names)
        rows: list[list[float]] = []
        labels: list[float] = []
        for vector, label in examples:
            if set(vector) != expected_keys:
                raise LearningError("every training example must have the same feature keys")
            rows.append(self._row(vector, feature_names))
            labels.append(label)

        torch = self._torch
        inputs = torch.tensor(rows, dtype=torch.float32, device="cpu")
        targets = torch.tensor(labels, dtype=torch.float32, device="cpu").reshape(-1, 1)
        model = self._new_model(len(feature_names))
        optimizer = torch.optim.Adam(model.parameters(), lr=float(learning_rate))
        criterion = torch.nn.BCELoss()
        model.train()
        loss: Any = None
        for _ in range(epochs):
            optimizer.zero_grad()
            predicted = model(inputs)
            loss = criterion(predicted, targets)
            loss.backward()
            optimizer.step()
        model.eval()

        self._model = model
        self._feature_names = feature_names
        self._metrics = {
            "loss": float(loss.detach().cpu().item()),
            "samples": len(examples),
            "epochs": epochs,
        }
        return dict(self._metrics)

    def _context_features(self, context: Mapping[str, Any]) -> Dict[str, float]:
        vector = context.get("features")
        if vector is not None:
            if not isinstance(vector, Mapping):
                raise LearningError("context features must be a mapping")
            return _clean_features(vector)
        episode = context.get("episode")
        if isinstance(episode, Episode):
            experiences = context.get("experiences", ())
            if not isinstance(experiences, Sequence):
                raise LearningError("context experiences must be a sequence")
            return features(episode, experiences)
        raise LearningError("predict context requires features or an episode")

    def predict(self, task: str, context: Mapping[str, Any]) -> float:
        """Return one clamped success probability, exactly like the baseline."""

        del task  # The task text is represented by the derived feature vector.
        model = self._model
        if model is None or not self._feature_names:
            raise LearningError("torch predictor must be trained or loaded before prediction")
        vector = self._context_features(context)
        row = self._row(vector, self._feature_names)
        inputs = self._torch.tensor([row], dtype=self._torch.float32, device="cpu")
        model.eval()
        with self._torch.no_grad():
            probability = model(inputs)[0, 0].detach().cpu().item()
        return float(_clamp(probability))

    def _model_version(self, path: str | Path) -> ModelVersion:
        return ModelVersion(
            model_name=self.name,
            version=self.version,
            implementation="deterministic torch logistic regression with BCE loss",
            artifact={
                "format": _ARTIFACT_FORMAT,
                "path": str(path),
                "feature_names": list(self._feature_names),
            },
            metrics=dict(self._metrics),
        )

    def save(self, path: str | Path) -> ModelVersion:
        """Save weights and feature schema; return unregistered version metadata."""

        if self._model is None or not self._feature_names:
            raise LearningError("torch predictor must be trained before saving")
        checkpoint = {
            "format": _ARTIFACT_FORMAT,
            "version": self.version,
            "feature_names": list(self._feature_names),
            "metrics": dict(self._metrics),
            "state_dict": self._model.state_dict(),
        }
        self._torch.save(checkpoint, str(path))
        return self._model_version(path)

    def load(self, path: str | Path) -> ModelVersion:
        """Restore a state-dict round trip without changing registry status."""

        try:
            checkpoint = self._torch.load(str(path), map_location="cpu", weights_only=True)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise LearningError(f"could not load torch predictor: {exc}") from exc
        if not isinstance(checkpoint, dict) or checkpoint.get("format") != _ARTIFACT_FORMAT:
            raise LearningError("invalid torch predictor artifact")
        if checkpoint.get("version") != self.version:
            raise LearningError("torch predictor artifact version does not match")
        raw_names = checkpoint.get("feature_names")
        if (
            not isinstance(raw_names, (list, tuple))
            or not raw_names
            or not all(isinstance(name, str) and name for name in raw_names)
        ):
            raise LearningError("torch predictor artifact has invalid feature names")
        state_dict = checkpoint.get("state_dict")
        if not isinstance(state_dict, Mapping):
            raise LearningError("torch predictor artifact has no state dict")

        feature_names = tuple(raw_names)
        model = self._new_model(len(feature_names))
        try:
            model.load_state_dict(state_dict)
        except (RuntimeError, TypeError, ValueError) as exc:
            raise LearningError(f"invalid torch predictor state dict: {exc}") from exc
        model.eval()
        raw_metrics = checkpoint.get("metrics", {})
        self._metrics = dict(raw_metrics) if isinstance(raw_metrics, Mapping) else {}
        self._feature_names = feature_names
        self._model = model
        return self._model_version(path)

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": "task_success_predictor",
            "method": "deterministic logistic regression over derived features; BCE loss",
            "deterministic": True,
            "trained": self._model is not None,
            "feature_count": len(self._feature_names),
        }


def build_stack(memory: MemoryCore, prefer_torch: bool = False) -> Dict[str, NeuralModel]:
    """Build the untouched baseline stack, optionally replacing task success.

    Any unavailable-torch path retains the baseline predictor. No artifact is
    loaded or promoted here: callers must explicitly train and benchmark first.
    """

    stack = build_baseline_stack(memory)
    if not prefer_torch:
        return stack
    try:
        predictor = TorchSuccessPredictor()
    except (LearningError, ImportError, OSError):
        return stack
    stack[BaselineSuccessPredictor.name] = predictor
    return stack


__all__ = ["TorchSuccessPredictor", "build_stack"]
