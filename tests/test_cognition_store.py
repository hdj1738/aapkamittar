"""The episodic store: idempotent episodes, granular experiences, model versions.

Every test opens its own ``learning.db`` in a temporary directory, so the
tests never touch the developer's runtime databases.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from orchestrator.learning.models import (
    Episode,
    EpisodeOutcome,
    Experience,
    ExperienceKind,
    Lesson,
    LessonStatus,
    PredictionRecord,
    PreferencePair,
    new_lesson_id,
)
from orchestrator.learning.store import LearningStore


def _episode(**kwargs) -> Episode:
    base = dict(
        episode_id="",
        run_id="TASK-20261206000000-AAAAAA",
        task_id=None,
        kind="run",
        outcome=EpisodeOutcome.SUCCESS,
        signature="run:verified_success",
        summary="one task, verified",
        role="orchestrator",
        model_alias="moderate-standard",
        domain_pack="software",
        request="Create a counter component",
        metrics={"tasks": 1, "attempts": 1, "rework": 0, "files": 3},
        context={"roles": ["frontend_engineer"]},
        created_at="",
    )
    base.update(kwargs)
    return Episode(**base)  # type: ignore[arg-type]


class CognitionStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = LearningStore(str(Path(self._dir.name) / "learning.db"))

    # ------------------------------------------------------------- episodes
    def test_upsert_episode_is_idempotent_on_run_task_and_kind(self) -> None:
        first, created = self.store.upsert_episode(_episode())
        self.assertTrue(created)
        second, created_again = self.store.upsert_episode(_episode(summary="changed"))
        self.assertFalse(created_again)
        self.assertEqual(first.episode_id, second.episode_id)
        self.assertEqual(second.summary, "changed")
        self.assertEqual(len(self.store.episodes()), 1)

    def test_different_kind_or_task_is_a_new_episode(self) -> None:
        self.store.upsert_episode(_episode())
        self.store.upsert_episode(_episode(kind="rework"))
        self.store.upsert_episode(_episode(task_id="T1"))
        self.assertEqual(len(self.store.episodes()), 3)

    def test_empty_task_id_is_the_same_identity_as_no_task_id(self) -> None:
        """The UNIQUE index normalizes NULL task_id to '', so the SELECT must too.

        Without the agreement the re-capture insert crashes with IntegrityError
        instead of updating the existing run-level episode.
        """
        first, _ = self.store.upsert_episode(_episode())
        second, created = self.store.upsert_episode(_episode(task_id="", summary="renamed"))
        self.assertFalse(created)
        self.assertEqual(second.episode_id, first.episode_id)
        self.assertEqual(second.summary, "renamed")
        self.assertEqual(len(self.store.episodes()), 1)

    def test_episodes_filters_by_outcome_and_signature(self) -> None:
        self.store.upsert_episode(_episode())
        self.store.upsert_episode(
            _episode(
                run_id="TASK-20261206000001-BBBBBB",
                outcome=EpisodeOutcome.FAILED,
                signature="qa_reject:tests_failed",
            )
        )
        failed = self.store.episodes(outcome=EpisodeOutcome.FAILED)
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].signature, "qa_reject:tests_failed")
        self.assertEqual(len(self.store.episodes(signature="run:verified_success")), 1)

    def test_episode_for_run_and_episode_by_id_round_trip(self) -> None:
        stored, _ = self.store.upsert_episode(_episode())
        self.assertEqual(self.store.episode_for_run(stored.run_id).episode_id, stored.episode_id)
        self.assertEqual(self.store.episode(stored.episode_id).run_id, stored.run_id)
        self.assertIsNone(self.store.episode("EPI-does-not-exist"))

    def test_signature_outcomes_report_the_evidence(self) -> None:
        for index in range(3):
            self.store.upsert_episode(
                _episode(run_id=f"TASK-{index}", outcome=EpisodeOutcome.SUCCESS)
            )
        self.store.upsert_episode(
            _episode(run_id="TASK-9", outcome=EpisodeOutcome.FAILED, signature="rework_limit")
        )
        outcomes = self.store.signature_outcomes("run:verified_success")
        self.assertEqual(len(outcomes), 3)
        self.assertTrue(all(item.outcome is EpisodeOutcome.SUCCESS for item in outcomes))
        self.assertEqual(len(self.store.signature_outcomes("rework_limit")), 1)

    # ----------------------------------------------------------- experiences
    def test_experiences_round_trip_and_filter_by_kind(self) -> None:
        episode, _ = self.store.upsert_episode(_episode())
        self.store.insert_experience(
            Experience(
                experience_id="",
                episode_id=episode.episode_id,
                kind=ExperienceKind.FAILURE,
                source="subtask",
                source_ref="T1",
                detail="tests failed",
                payload={"signature": "test_failure"},
                created_at="",
            )
        )
        self.store.insert_experience(
            Experience(
                experience_id="",
                episode_id=episode.episode_id,
                kind=ExperienceKind.CORRECTION,
                source="subtask",
                source_ref="T1",
                detail="rework 1",
                payload={},
                created_at="",
            )
        )
        all_items = self.store.experiences(episode.episode_id)
        self.assertEqual(len(all_items), 2)
        self.assertEqual([item.kind for item in all_items][0], ExperienceKind.FAILURE)
        failures = self.store.experiences(episode.episode_id, kind=ExperienceKind.FAILURE)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].detail, "tests failed")
        self.assertEqual(failures[0].payload["signature"], "test_failure")

    # -------------------------------------------------------- model versions
    def test_model_versions_and_active_selection(self) -> None:
        self.store.register_model("task_success", "1.0.0", implementation="baseline")
        self.store.register_model("task_success", "1.1.0", implementation="torch")
        active = self.store.active_model("task_success")
        self.assertIsNone(active)
        promoted = self.store.set_model_status(
            "task_success", "1.0.0", "active", actor="you", reason="baseline ships first"
        )
        self.assertEqual(promoted.status, "active")
        self.assertEqual(self.store.active_model("task_success").version, "1.0.0")
        self.assertEqual(len(self.store.models("task_success")), 2)
        self.assertIsNone(self.store.active_model("never_registered"))

    def test_registering_the_same_version_again_does_not_clobber_artifacts(self) -> None:
        self.store.register_model(
            "failure_class", "1.0.0", implementation="baseline", artifact={"weights": "a.bin"}
        )
        self.store.register_model(
            "failure_class", "1.0.0", implementation="torch", artifact={"weights": "b.bin"}
        )
        versions = [item for item in self.store.models("failure_class") if item.version == "1.0.0"]
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0].artifact["weights"], "a.bin")

    # ------------------------------------------------------------ predictions
    def test_prediction_records_round_trip_and_score_later(self) -> None:
        episode, _ = self.store.upsert_episode(_episode())
        self.store.insert_prediction(
            PredictionRecord(
                prediction_id="",
                episode_id=episode.episode_id,
                model_name="task_success",
                version="1.0.0",
                target="task_success",
                subject="T1",
                predicted=0.75,
                actual=None,
                created_at="",
            )
        )
        rows = self.store.predictions("task_success")
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0].predicted, 0.75)
        self.assertIsNone(rows[0].actual)

    def test_preference_pairs_round_trip_and_count(self) -> None:
        episode, _ = self.store.upsert_episode(_episode())
        self.store.insert_preference_pair(
            PreferencePair(
                pair_id="",
                episode_id=episode.episode_id,
                target="action_quality",
                context={"role": "frontend_engineer"},
                chosen="wrote the component",
                rejected="described it in prose",
                evidence=("verified_success",),
                weight=1.0,
                created_at="",
            )
        )
        self.assertEqual(self.store.count_preference_pairs(), 1)
        pair = self.store.preference_pairs()[0]
        self.assertEqual(pair.chosen, "wrote the component")
        self.assertEqual(pair.evidence, ("verified_success",))

    # -------------------------------------------------------------- migration
    def test_cognition_tables_survive_a_reopen(self) -> None:
        episode, _ = self.store.upsert_episode(_episode())
        self.store.close()
        reopened = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.addCleanup(reopened.close)
        self.assertEqual(len(reopened.episodes()), 1)
        self.assertEqual(reopened.episode(episode.episode_id).signature, "run:verified_success")

    def test_existing_learning_rows_are_untouched_by_the_cognition_schema(self) -> None:
        self.store.insert_lesson(
            Lesson(
                lesson_id=new_lesson_id(),
                situation="a plan that needed rework",
                recommended_action="split the task",
                signature="plan_rework",
                status=LessonStatus.VALIDATED,
                evidence_runs=("TASK-1", "TASK-2"),
                confidence=0.5,
                sample_size=2,
            )
        )
        self.store.close()
        reopened = LearningStore(str(Path(self._dir.name) / "learning.db"))
        self.addCleanup(reopened.close)
        lessons = reopened.lessons(LessonStatus.VALIDATED)
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0].signature, "plan_rework")


if __name__ == "__main__":
    unittest.main()
