"""Tests for the statistical pair gate (win-rate + CI + KL)."""

from __future__ import annotations

import os
import tempfile
import unittest

from orchestrator.learning.curation import (
    CurationError,
    GateResult,
    PreferenceCurator,
    PreferencePair,
    pair_gate,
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


class TestPairGateBasics(unittest.TestCase):
    """Basic gate behavior tests."""

    def test_win_rate_062_passes(self):
        """Synthetic pairs with observed win-rate 0.62 → gate passes (lower bound > 0.50)."""
        # 62 valid pairs out of 100, 38 with empty chosen/rejected
        n = 100
        k = 62
        pairs = []
        for i in range(n):
            if i < k:
                pairs.append(_make_pair(chosen="preferred option A", rejected="option B"))
            else:
                pairs.append(_make_pair(chosen="", rejected=""))  # invalid pair
        result: GateResult = pair_gate(pairs)
        self.assertTrue(result.passed)
        # Wilson lower bound should be > 0.50
        self.assertGreater(result.wilson_lower_bound, 0.50)

    def test_win_rate_052_refused(self):
        """Synthetic pairs with observed win-rate 0.52 → refused with CI printed."""
        # 52 valid pairs out of 100 pairs → observed win-rate 0.52
        n = 100
        k = 52
        pairs = []
        for i in range(n):
            if i < k:
                pairs.append(_make_pair(chosen="preferred option A", rejected="option B"))
            else:
                pairs.append(_make_pair(chosen="", rejected=""))  # invalid pair
        result: GateResult = pair_gate(pairs)
        self.assertFalse(result.passed)
        # CI should be in reasons
        ci_reasons = [r for r in result.reasons if "Wilson" in r or "lower bound" in r]
        self.assertTrue(len(ci_reasons) > 0, f"Expected CI reason in: {result.reasons}")


class TestPairGateMinPairs(unittest.TestCase):
    """Minimum pair count gate."""

    def test_insufficient_pairs_refused(self):
        """<10 pairs → refused with 'insufficient evidence'."""
        pairs = [_make_pair(chosen="A", rejected="B") for _ in range(5)]
        result: GateResult = pair_gate(pairs)
        self.assertFalse(result.passed)
        insufficient = [r for r in result.reasons if "insufficient" in r.lower()]
        self.assertTrue(len(insufficient) > 0, f"Expected 'insufficient evidence' in: {result.reasons}")


class TestPairGateCreditionalRedaction(unittest.TestCase):
    """Credential-shaped text refusal - needs 10+ pairs."""

    def test_credential_text_refused(self):
        """Any credential-shaped string in a pair → refused before export."""
        # 10 pairs, one with API key pattern
        pairs = [
            _make_pair(chosen="sk-api-key-1234567890abcdef", rejected="normal text")
        ] + [_make_pair(chosen="preferred option A", rejected="option B") for _ in range(9)]
        result: GateResult = pair_gate(pairs)
        self.assertFalse(result.passed)
        cred_reasons = [r for r in result.reasons if "credential" in r.lower()]
        self.assertTrue(len(cred_reasons) > 0, f"Expected credential reason in: {result.reasons}")


class TestPairGateIntegration(unittest.TestCase):
    """Integration: PreferenceCurator.export_jsonl refuses when gate fails."""

    def test_export_jsonl_refuses_when_gate_fails_insufficient(self):
        """export_jsonl raises CurationError when pair_gate fails (insufficient pairs)."""
        pairs = [_make_pair(chosen="A", rejected="B") for _ in range(3)]  # insufficient pairs
        with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            with self.assertRaises(CurationError):
                from orchestrator.learning.curation import PreferenceCurator

                curator = PreferenceCurator(None)  # type: ignore[arg-type]
                curator.export_jsonl(pairs, tmp_path, gate=True)
        finally:
            os.unlink(tmp_path)

    def test_export_jsonl_passes_when_gate_succeeds(self):
        """export_jsonl succeeds when pair_gate passes."""
        # 100 pairs with valid chosen/rejected, no credential text
        pairs = [_make_pair(chosen="preferred option A", rejected="option B") for _ in range(100)]
        with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            from orchestrator.learning.curation import PreferenceCurator

            curator = PreferenceCurator(None)  # type: ignore[arg-type]
            count = curator.export_jsonl(pairs, tmp_path)
            self.assertEqual(count, 100)
        finally:
            os.unlink(tmp_path)


if __name__ == "__main__":
    unittest.main()

class ExportGateScopeTest(unittest.TestCase):
    """The pair gate guards the training export, not audit exports."""

    def test_small_export_without_the_gate_still_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            curator = PreferenceCurator.__new__(PreferenceCurator)
            pairs = [
                PreferencePair(
                    pair_id=f"PREF-{i}",
                    episode_id=f"EPI-{i}",
                    target="action_quality",
                    chosen="a",
                    rejected="b",
                )
                for i in range(2)
            ]
            target = os.path.join(tmp, "pairs.jsonl")
            self.assertEqual(curator.export_jsonl(pairs, target), 2)
            self.assertTrue(os.path.isfile(target))

    def test_gated_export_refuses_a_too_small_dataset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            curator = PreferenceCurator.__new__(PreferenceCurator)
            pairs = [
                PreferencePair(
                    pair_id=f"PREF-{i}",
                    episode_id=f"EPI-{i}",
                    target="action_quality",
                    chosen="a",
                    rejected="b",
                )
                for i in range(2)
            ]
            target = os.path.join(tmp, "pairs.jsonl")
            with self.assertRaises(CurationError) as caught:
                curator.export_jsonl(pairs, target, gate=True)
            self.assertIn("insufficient evidence", str(caught.exception))
            self.assertFalse(os.path.exists(target))
