"""Tests for the MPS-safe ORPO/LoRA preference trainer (Task 3.2)."""

from __future__ import annotations

import os
import tempfile
import unittest

from orchestrator.learning.curation import (
    CurationError,
    PeftPreferenceTrainer,
    PreferencePair,
)


def _make_pair(
    chosen: str,
    rejected: str,
    episode_id: str = "EPS-1",
    pair_id: str = "",
    context: dict | None = None,
) -> PreferencePair:
    """Helper to create a PreferencePair with given chosen/rejected."""
    return PreferencePair(
        pair_id=pair_id or "",
        episode_id=episode_id,
        target="action_quality",
        chosen=chosen,
        rejected=rejected,
        context=context or {},
        evidence=("run-1", "run-2"),
        weight=1.0,
    )


class TestMpsConfig(unittest.TestCase):
    """_pin_ every value from PeftPreferenceTrainer._mps_config()."""

    def test_mps_config_all_constraints(self) -> None:
        config = PeftPreferenceTrainer._mps_config()
        # fp16 (never bf16)
        self.assertTrue(config["fp16"])
        self.assertFalse(config["bf16"])
        # attn implementation
        self.assertEqual(config["attn_implementation"], "sdpa")
        # MPS fallback env var
        self.assertEqual(config["PYTORCH_ENABLE_MPS_FALLBACK"], "1")
        # watermark ratios both zero
        self.assertEqual(config["PYTORCH_MPS_HIGH_WATERMARK_RATIO"], "0.0")
        self.assertEqual(config["PYTORCH_MPS_LOW_WATERMARK_RATIO"], "0.0")
        # no bitsandbytes/QLoRA
        self.assertNotIn("bnb_4bit", str(config))
        self.assertNotIn("quantization", str(config).lower())
        # workers and pin_memory
        self.assertEqual(config["num_workers"], 0)
        self.assertFalse(config["pin_memory"])


class TestTrainerUnavailableDeps(unittest.TestCase):
    """Monkeypatch the import guard so train() returns {'status': 'unavailable', 'reason': ...}."""

    def test_train_returns_unavailable_when_torch_missing(self) -> None:
        """torch import failure → unavailable dict, no files written."""
        import importlib

        # Patch importlib.import_module so that "torch" raises ImportError
        original = importlib.import_module

        def failing_import(name: str, *args, **kwargs):
            if name == "torch":
                raise ImportError("no torch")
            return original(name, *args, **kwargs)

        importlib.import_module = failing_import  # type: ignore[assignment]

        try:
            pairs = [_make_pair(chosen="A", rejected="B") for _ in range(50)]

            with tempfile.TemporaryDirectory() as tmp:
                trainer = PeftPreferenceTrainer(min_pairs=10)
                result = trainer.train(pairs, out_dir=tmp)

            self.assertEqual(result["status"], "unavailable")
            self.assertIn("reason", result)
            # No file should have been created
            self.assertFalse(os.path.exists(os.path.join(tmp, "pairs.jsonl")))
        finally:
            importlib.import_module = original


class TestTrainerGateRefusal(unittest.TestCase):
    """pair_gate failure should abort train() with CurationError."""

    def test_train_raises_when_gate_fails_insufficient_pairs(self) -> None:
        """Fewer than min_pairs → CurationError from pair_gate."""
        pairs = [_make_pair(chosen="A", rejected="B") for _ in range(3)]

        with tempfile.TemporaryDirectory() as tmp:
            trainer = PeftPreferenceTrainer()
            with self.assertRaises(CurationError) as ctx:
                trainer.train(pairs, out_dir=tmp)
            self.assertIn("insufficient evidence", str(ctx.exception))

    def test_train_raises_when_gate_fails_low_win_rate(self) -> None:
        """Wilson lower bound <= 0.50 → CurationError from pair_gate."""
        # 52 valid out of 100 → win-rate 0.52, but Wilson lower bound may be <= 0.50
        pairs = [
            _make_pair(chosen="preferred option A", rejected="option B")
            if i < 52
            else _make_pair(chosen="", rejected="")
            for i in range(100)
        ]

        with tempfile.TemporaryDirectory() as tmp:
            trainer = PeftPreferenceTrainer(min_pairs=10)
            with self.assertRaises(CurationError) as ctx:
                trainer.train(pairs, out_dir=tmp)
            # CI reason should be present
            self.assertIn("Wilson", str(ctx.exception))


class TestTrainerExportedFile(unittest.TestCase):
    """When gate passes and deps available, export_jsonl writes pairs.jsonl + sha256."""

    def test_train_writes_export_files(self) -> None:
        """Success case: gate passes, deps present → files written."""
        # 100 pairs with valid chosen/rejected, no credential text
        pairs = [_make_pair(chosen="preferred option A", rejected="option B") for _ in range(100)]

        with tempfile.TemporaryDirectory() as tmp:
            trainer = PeftPreferenceTrainer(min_pairs=10)
            result = trainer.train(pairs, out_dir=tmp)

            self.assertEqual(result["status"], "success")
            self.assertIn("win_rate", result)
            self.assertIn("wilson_lower_bound", result)
            self.assertIn("kl", result)
            self.assertIn("kl_within_limit", result)
            self.assertIn("paths", result)
            self.assertIn("gate_verdict", result)
            # pairs.jsonl should exist
            pairs_path = os.path.join(tmp, "pairs.jsonl")
            self.assertTrue(os.path.isfile(pairs_path), f"{pairs_path} does not exist")
            # sha256 sidecar should exist
            sha_path = os.path.join(tmp, "pairs.jsonl.sha256")
            self.assertTrue(os.path.isfile(sha_path), f"{sha_path} does not exist")


if __name__ == "__main__":
    unittest.main()
