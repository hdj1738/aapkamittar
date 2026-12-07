"""The curated preference dataset and the gated trainer boundary.

The gates this file enforces: pairs come from recorded evidence only (helped
and hurt applications, success and failure episodes), a malformed pair is
rejected before export, the export is redaction-safe and hash-stamped, and
the trainer refuses small datasets and missing heavy dependencies.
"""

from __future__ import annotations

import contextlib
import importlib.abc
import json
import sys
import tempfile
import unittest
from pathlib import Path

from orchestrator.learning.curation import (
    CurationError,
    NeuralTrainer,
    PeftPreferenceTrainer,
    PreferenceCurator,
    ValidationReport,
)
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import (
    Application,
    ApplicationOutcome,
    Episode,
    EpisodeOutcome,
    Lesson,
    LessonStatus,
    PreferencePair,
    new_lesson_id,
)
from orchestrator.learning.store import LearningStore


@contextlib.contextmanager
def _packages_hidden(*packages: str):
    """Simulate packages that are not installed.

    Hiding them from ``sys.modules`` and inserting a meta-path finder that
    refuses them is the only honest way to test the missing-dependency path
    now that the optional neural stack is actually installed: asserting on
    the environment's package list made this suite pass or fail with the
    venv, not with the code.
    """
    roots = tuple(packages)
    prefixes = tuple(p + "." for p in roots)

    class _Hider(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            root = fullname.split(".")[0]
            if root in roots:
                raise ImportError(f"no module named {root!r} (hidden by test)")
            return None

    hider = _Hider()
    sys.meta_path.insert(0, hider)
    saved = {
        name: sys.modules.pop(name)
        for name in list(sys.modules)
        if name in roots or name.startswith(prefixes)
    }
    try:
        yield
    finally:
        sys.meta_path.remove(hider)
        for name in [
            n for n in list(sys.modules) if n in roots or n.startswith(prefixes)
        ]:
            del sys.modules[name]
        sys.modules.update(saved)


def _episode(**kwargs) -> Episode:
    base = dict(
        episode_id="",
        run_id="TASK-20261206000000-AAAAAA",
        task_id=None,
        kind="run",
        outcome=EpisodeOutcome.SUCCESS,
        signature="run:verified_success",
        summary="wrote the component",
        role="frontend_engineer",
        model_alias="moderate-standard",
        domain_pack="software",
        request="fix the failing tests",
        metrics={"tasks": 1},
        context={},
        created_at="",
    )
    base.update(kwargs)
    return Episode(**base)  # type: ignore[arg-type]


class CurationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.addCleanup(self.store.close)
        self.memory = MemoryCore(self.store)
        self.curator = PreferenceCurator(self.memory)

    # ------------------------------------------------------------------- pairs
    def test_pairs_come_from_helped_and_hurt_applications(self) -> None:
        lesson_id = new_lesson_id()
        self.store.insert_lesson(
            Lesson(
                lesson_id=lesson_id,
                situation="split the task first",
                recommended_action="split it",
                signature="plan_rework",
                status=LessonStatus.VALIDATED,
                evidence_runs=("TASK-1",),
                confidence=0.5,
                sample_size=1,
            )
        )
        self.store.insert_application(
            Application(
                application_id="",
                lesson_id=lesson_id,
                run_id="TASK-GOOD",
                matched_on="split the task first",
                outcome=ApplicationOutcome.HELPED,
                effect_note="fewer rework rounds",
            )
        )
        self.store.insert_application(
            Application(
                application_id="",
                lesson_id=lesson_id,
                run_id="TASK-BAD",
                matched_on="split the task first",
                outcome=ApplicationOutcome.HURT,
                effect_note="split too fine, integration broke",
            )
        )
        pairs = self.curator.collect()
        self.assertEqual(len(pairs), 1)
        pair = pairs[0]
        self.assertEqual(pair.chosen, "fewer rework rounds")
        self.assertEqual(pair.rejected, "split too fine, integration broke")
        self.assertEqual(pair.target, "action_quality")
        self.assertIn(lesson_id, pair.evidence)

    def test_pairs_come_from_success_and_failure_episodes(self) -> None:
        self.store.upsert_episode(_episode(run_id="TASK-OK", outcome=EpisodeOutcome.SUCCESS))
        self.store.upsert_episode(
            _episode(
                run_id="TASK-BAD",
                outcome=EpisodeOutcome.FAILED,
                summary="tests failed after the change",
            )
        )
        pairs = self.curator.collect()
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0].chosen, "wrote the component")
        self.assertEqual(pairs[0].rejected, "tests failed after the change")
        self.assertIn("TASK-OK", pairs[0].evidence)
        self.assertIn("TASK-BAD", pairs[0].evidence)

    # -------------------------------------------------------------- validation
    def test_validation_rejects_malformed_pairs(self) -> None:
        good = PreferencePair(
            pair_id="PREF-1",
            episode_id="EPI-1",
            target="action_quality",
            chosen="wrote the component",
            rejected="described it in prose",
            evidence=("evidence",),
            weight=1.0,
        )
        report = self.curator.validate([good])
        self.assertIsInstance(report, ValidationReport)
        self.assertTrue(report.ok, report.reasons)
        bad = [
            good,
            PreferencePair(
                pair_id="PREF-2",
                episode_id="EPI-1",
                target="action_quality",
                chosen="",
                rejected="x",
            ),
            PreferencePair(
                pair_id="PREF-3",
                episode_id="EPI-1",
                target="action_quality",
                chosen="same",
                rejected="same",
            ),
            PreferencePair(
                pair_id="PREF-4",
                episode_id="EPI-1",
                target="action_quality",
                chosen="ok",
                rejected="no",
                weight=5.0,
            ),
            PreferencePair(
                pair_id="PREF-5",
                episode_id="EPI-1",
                target="action_quality",
                chosen="token sk-abcdef1234567890",
                rejected="prose",
            ),
        ]
        failed = self.curator.validate(bad)
        self.assertFalse(failed.ok)
        self.assertGreaterEqual(len(failed.reasons), 4)

    # ------------------------------------------------------------------ export
    def test_export_jsonl_round_trips(self) -> None:
        pairs = [
            PreferencePair(
                pair_id="",
                episode_id="EPI-1",
                target="action_quality",
                chosen="wrote the component",
                rejected="described it in prose",
                evidence=("verified_success",),
                weight=1.0,
            ),
            PreferencePair(
                pair_id="",
                episode_id="EPI-2",
                target="action_quality",
                chosen="used the real store",
                rejected="used a fake store",
                evidence=("verified_success",),
                weight=0.5,
            ),
        ]
        path = Path(self._dir.name) / "pairs.jsonl"
        count = self.curator.export_jsonl(pairs, path)
        self.assertEqual(count, 2)
        lines = path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)
        rows = [json.loads(line) for line in lines]
        self.assertEqual(
            [row["pair_id"] for row in rows],
            ["PREF-row-0", "PREF-row-1"],
        )
        for row, pair in zip(rows, pairs, strict=False):
            self.assertEqual(row["chosen"], pair.chosen)
            self.assertEqual(row["evidence"], list(pair.evidence))
            self.assertTrue(row["row_hash"], "every exported row is hash-stamped")
        digest = path.with_suffix(path.suffix + ".sha256")
        self.assertTrue(digest.exists(), "the export is stamped with a dataset hash")
        self.assertEqual(len(digest.read_text(encoding="utf-8").strip()), 64)

    def test_export_is_redaction_safe(self) -> None:
        pairs = [
            PreferencePair(
                pair_id="PREF-1",
                episode_id="EPI-1",
                target="action_quality",
                chosen="ran with api_key=SUPERSECRET123",
                rejected="ran with Bearer sk-abcdef1234567890",
            )
        ]
        path = Path(self._dir.name) / "secret.jsonl"
        self.curator.export_jsonl(pairs, path)
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("SUPERSECRET123", text)
        self.assertNotIn("sk-abcdef1234567890", text)
        self.assertIn("[REDACTED]", text)

    # ----------------------------------------------------------------- trainer
    def test_data_gate_blocks_small_datasets(self) -> None:
        trainer = PeftPreferenceTrainer(min_pairs=200)
        self.assertIsInstance(trainer, NeuralTrainer)
        pairs = [
            PreferencePair(
                pair_id=f"PREF-{index}",
                episode_id="EPI-1",
                target="action_quality",
                chosen="a",
                rejected="b",
            )
            for index in range(5)
        ]
        # The pair gate is the trainer's first step (bad data is refused
        # before anything heavy is imported), so the failure it raises is the
        # gate's CurationError naming the reason, not the old boundary stub.
        with self.assertRaises(CurationError) as caught:
            trainer.train(pairs, out_dir=str(Path(self._dir.name) / "out"))
        self.assertIn("insufficient evidence", str(caught.exception))
        self.assertIn("200", str(caught.exception))

    def test_trainer_reports_training_unavailable_without_torch(self) -> None:
        # Enough valid pairs to pass the pair gate, so the behaviour under
        # test is the missing-dependency path. Per the trainer contract a
        # missing package is a typed RESULT, not an exception: nothing is
        # written and the reason names the package.
        trainer = PeftPreferenceTrainer(min_pairs=10)
        pairs = [
            PreferencePair(
                pair_id=f"PREF-{index}",
                episode_id="EPI-1",
                target="action_quality",
                chosen="a",
                rejected="b",
            )
            for index in range(10)
        ]
        out_dir = Path(self._dir.name) / "out"
        with _packages_hidden("torch", "trl", "peft"):
            result = trainer.train(pairs, out_dir=str(out_dir))
        self.assertEqual(result["status"], "unavailable")
        message = str(result.get("reason", ""))
        self.assertTrue(
            "torch" in message or "trl" in message,
            f"the reason must name the missing package: {message}",
        )
        self.assertFalse(
            out_dir.exists() and any(out_dir.iterdir()),
            "an unavailable trainer must write no artifacts",
        )


if __name__ == "__main__":
    unittest.main()
