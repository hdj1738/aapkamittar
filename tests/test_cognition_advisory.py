"""The advisory engine: modes, withholding, provenance, and the fixed rule.

Advisories are config-gated (``off|shadow|live``), advisory-only, and recorded
with provenance. The engine computes real bundles from real recorded episodes
and the real baseline stack — no mocked predictors.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

from orchestrator.learning.advisory import AdvisoryEngine
from orchestrator.learning.evaluation import ModelRegistry
from orchestrator.learning.interfaces import build_baseline_stack
from orchestrator.learning.memory import MemoryCore
from orchestrator.learning.models import (
    Episode,
    EpisodeOutcome,
    EvalCase,
    new_episode_id,
)
from orchestrator.learning.store import LearningStore


def _config(**overrides: Any) -> Dict[str, Any]:
    base = {
        "cognitive_advisory_mode": "shadow",
        "cognitive_rework_floor": 1,
        "cognitive_rework_cap_default": 2,
        "cognitive_human_ask_threshold": 0.4,
        "cognitive_min_episodes": 200,
        "max_rework": 2,
    }
    base.update(overrides)
    return base


def _episode(signature: str, run_id: str, outcome: EpisodeOutcome) -> Episode:
    return Episode(
        episode_id=new_episode_id(),
        run_id=run_id,
        task_id=None,
        kind="run",
        outcome=outcome,
        signature=signature,
        summary="one task",
        role="frontend_engineer",
        model_alias="simple-fast",
        domain_pack="software",
        request="counter component",
        metrics={},
        context={},
        created_at="",
    )


class AdvisoryEngineTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.memory = MemoryCore(self.store)
        self.registry = ModelRegistry(self.store)

    def tearDown(self) -> None:
        self.store.close()

    def _episodes(self, signature: str, successes: int, failures: int) -> None:
        for index in range(successes):
            self.store.upsert_episode(
                _episode(signature, f"{signature}-S{index}", EpisodeOutcome.SUCCESS)
            )
        for index in range(failures):
            self.store.upsert_episode(
                _episode(signature, f"{signature}-F{index}", EpisodeOutcome.FAILED)
            )

    def test_off_mode_withholds_everything(self) -> None:
        self._episodes("sig:a", 3, 1)
        engine = AdvisoryEngine(self.memory, self.registry, _config(cognitive_advisory_mode="off"))
        self.assertIsNone(
            engine.advisory_for("counter component", signature="sig:a", run_id="RUN-1")
        )
        self.assertEqual(self.store.cognition_applications(run_id="RUN-1"), [])

    def test_live_mode_withholds_below_the_evidence_floor(self) -> None:
        self._episodes("sig:a", 6, 4)
        engine = AdvisoryEngine(
            self.memory,
            self.registry,
            _config(cognitive_advisory_mode="live", cognitive_min_episodes=200),
        )
        self.assertIsNone(engine.advisory_for("counter component", signature="sig:a"))
        self.assertEqual(self.store.cognition_applications(run_id=""), [])

    def test_cold_signature_is_withheld_in_live_mode(self) -> None:
        self._episodes("sig:other", 25, 0)
        engine = AdvisoryEngine(
            self.memory,
            self.registry,
            _config(cognitive_advisory_mode="live", cognitive_min_episodes=5),
        )
        self.assertIsNone(engine.advisory_for("counter component", signature="sig:cold"))
        self.assertEqual(self.store.cognition_applications(run_id="RUN-9"), [])

    def test_shadow_mode_advises_and_records(self) -> None:
        self._episodes("sig:a", 3, 0)
        engine = AdvisoryEngine(
            self.memory, self.registry, _config(cognitive_advisory_mode="shadow")
        )
        advisory = engine.advisory_for("counter component", signature="sig:a", run_id="RUN-1")
        self.assertIsNotNone(advisory)
        assert advisory is not None
        self.assertEqual(advisory.samples, 3)
        self.assertEqual(advisory.signature, "sig:a")
        self.assertEqual(advisory.model_name, "task_success")
        self.assertEqual(advisory.model_version, "baseline-1")
        self.assertAlmostEqual(advisory.success_prediction, 1.0)
        recorded = engine.recorded("RUN-1")
        self.assertEqual(set(recorded), {"success", "rework_cap", "human_ask"})

    def test_advisory_without_run_id_records_nothing(self) -> None:
        self._episodes("sig:a", 3, 0)
        engine = AdvisoryEngine(
            self.memory, self.registry, _config(cognitive_advisory_mode="shadow")
        )
        advisory = engine.advisory_for("counter component", signature="sig:a")
        self.assertIsNotNone(advisory)
        self.assertEqual(self.store.cognition_applications(run_id=""), [])

    def test_registry_active_version_beats_the_baseline(self) -> None:
        self._episodes("sig:a", 3, 0)
        engine = AdvisoryEngine(
            self.memory, self.registry, _config(cognitive_advisory_mode="shadow")
        )
        self.registry.register(
            "task_success", "1.0.0", implementation="test-baseline", metrics={"accuracy": 1.0}
        )
        model = build_baseline_stack(self.memory)["task_success"]
        cases = [
            EvalCase(
                case_id="CASE-1",
                episode_id=self.store.episodes(limit=1)[0].episode_id,
                target="task_success",
                subject="counter component",
                context={"signature": "sig:a"},
                expected=1.0,
            )
        ]
        self.registry.benchmark("task_success", "1.0.0", model, cases)
        self.registry.promote("task_success", "1.0.0", actor="test")
        advisory = engine.advisory_for("counter component", signature="sig:a")
        self.assertIsNotNone(advisory)
        assert advisory is not None
        self.assertEqual(advisory.model_version, "1.0.0")

    def test_human_ask_needs_evidence_and_low_confidence(self) -> None:
        engine = AdvisoryEngine(
            self.memory, self.registry, _config(cognitive_advisory_mode="shadow")
        )
        self._episodes("sig:bad", 0, 2)
        advisory = engine.advisory_for("counter component", signature="sig:bad")
        self.assertIsNotNone(advisory)
        assert advisory is not None
        self.assertTrue(advisory.human_ask)

        self._episodes("sig:good", 3, 0)
        good = engine.advisory_for("counter component", signature="sig:good")
        self.assertIsNotNone(good)
        assert good is not None
        self.assertFalse(good.human_ask)

        self.assertIsNone(engine.advisory_for("counter component", signature="sig:cold"))

    def test_rework_cap_stays_within_configured_bounds(self) -> None:
        self._episodes("sig:a", 2, 6)
        engine = AdvisoryEngine(
            self.memory,
            self.registry,
            _config(mode="shadow", cognitive_rework_floor=1, max_rework=2),
        )
        advisory = engine.advisory_for("counter component", signature="sig:a")
        self.assertIsNotNone(advisory)
        assert advisory is not None
        # calibrated confidence 0.346 → ceil(0.346 * 2) = 1, above the floor.
        self.assertEqual(advisory.rework_cap, 1)

        floored = AdvisoryEngine(
            self.memory,
            self.registry,
            _config(mode="shadow", cognitive_rework_floor=2, max_rework=2),
        )
        raised = floored.advisory_for("counter component", signature="sig:a")
        self.assertIsNotNone(raised)
        assert raised is not None
        self.assertEqual(raised.rework_cap, 2)

        strong = AdvisoryEngine(
            self.memory,
            self.registry,
            _config(mode="shadow", cognitive_rework_floor=1, max_rework=2),
        )
        self._episodes("sig:strong", 8, 0)
        best = strong.advisory_for("counter component", signature="sig:strong")
        self.assertIsNotNone(best)
        assert best is not None
        self.assertEqual(best.rework_cap, 2)

    def test_scoring_rule_table(self) -> None:
        engine = AdvisoryEngine(
            self.memory, self.registry, _config(cognitive_advisory_mode="shadow")
        )
        self._episodes("sig:a", 3, 0)
        engine.advisory_for("counter component", signature="sig:a", run_id="RUN-1")

        def outcomes() -> List[Dict[str, Any]]:
            return self.store.cognition_applications(run_id="RUN-1")

        engine.score_run("RUN-1", state="COMPLETED", rework_total=0, human_asked=False)
        self.assertEqual({row["kind"]: row["outcome"] for row in outcomes()}["success"], "helped")
        engine.score_run("RUN-1", state="COMPLETED", rework_total=2, human_asked=True)
        self.assertEqual({row["kind"]: row["outcome"] for row in outcomes()}["success"], "neutral")
        engine.score_run("RUN-1", state="FAILED", rework_total=0, human_asked=False)
        self.assertEqual({row["kind"]: row["outcome"] for row in outcomes()}["success"], "hurt")
        engine.score_run("RUN-1", state="REVIEW", rework_total=0, human_asked=False)
        self.assertEqual({row["kind"]: row["outcome"] for row in outcomes()}["success"], "unknown")

    def test_rescoring_is_idempotent(self) -> None:
        engine = AdvisoryEngine(
            self.memory, self.registry, _config(cognitive_advisory_mode="shadow")
        )
        self._episodes("sig:a", 3, 0)
        engine.advisory_for("counter component", signature="sig:a", run_id="RUN-1")
        first = engine.score_run("RUN-1", state="COMPLETED", rework_total=0, human_asked=False)
        rows = self.store.cognition_applications(run_id="RUN-1")
        second = engine.score_run("RUN-1", state="COMPLETED", rework_total=0, human_asked=False)
        self.assertEqual(first, 3)
        self.assertEqual(second, 3)
        self.assertEqual(len(self.store.cognition_applications(run_id="RUN-1")), 3)
        self.assertEqual(
            [(row["kind"], row["outcome"]) for row in rows],
            [
                (row["kind"], row["outcome"])
                for row in self.store.cognition_applications(run_id="RUN-1")
            ],
        )

    def test_live_floor_does_not_depend_on_fetching_episodes(self) -> None:
        # The maturity gate counts the store; it must not fetch rows (and must
        # not break if listing episodes is unavailable).
        self._episodes("sig:a", 5, 0)
        engine = AdvisoryEngine(
            self.memory,
            self.registry,
            _config(cognitive_advisory_mode="live", cognitive_min_episodes=5),
        )

        def exploding(*args: Any, **kwargs: Any) -> List[Episode]:
            raise RuntimeError("episode listing is broken")

        original = self.memory.episodes
        self.memory.episodes = exploding  # type: ignore[method-assign]
        try:
            advisory = engine.advisory_for("counter component", signature="sig:a")
        finally:
            self.memory.episodes = original  # type: ignore[method-assign]
        self.assertIsNotNone(advisory)

    def test_applications_are_listed_newest_first(self) -> None:
        engine = AdvisoryEngine(self.memory, self.registry, _config(mode="shadow"))
        self._episodes("sig:a", 1, 0)
        engine.advisory_for("first task", signature="sig:a", run_id="RUN-1")
        engine.advisory_for("second task", signature="sig:a", run_id="RUN-2")
        rows = self.store.cognition_applications(limit=10)
        self.assertEqual(rows[0]["run_id"], "RUN-2")
        self.assertEqual(rows[-1]["run_id"], "RUN-1")

    def test_render_is_advisory_and_carries_provenance(self) -> None:
        self._episodes("sig:a", 2, 6)
        engine = AdvisoryEngine(
            self.memory, self.registry, _config(cognitive_advisory_mode="shadow")
        )
        advisory = engine.advisory_for("counter component", signature="sig:a")
        self.assertIsNotNone(advisory)
        assert advisory is not None
        text = engine.render(advisory, role="planner")
        self.assertIn("advisory", text.lower())
        self.assertIn("never overrides", text)
        self.assertIn("task_success", text)
        self.assertIn("baseline-1", text)
        self.assertIn("sig:a", text)
        self.assertIn("rework", text.lower())


if __name__ == "__main__":
    unittest.main()
