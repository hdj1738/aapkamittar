"""Classifier tests for acceptance criteria kinds (a), (b), (c).

Kind (a): Mechanically checkable — check_criterion can decide.
Kind (b): Agent-verifiable — auditor can evidence from files.
Kind (c): NOT agent-verifiable — requires human/manual verification.
  These must NEVER set acceptance_blocked or force rework.
"""
from __future__ import annotations

import unittest

from orchestrator.verification import classify_criterion


class TestCriterionClassifier(unittest.TestCase):
    """Unit tests for the criterion classifier phrase list."""

    # ── kind (c) — human-only, never blocking ────────────────────────

    def test_manual_keyword_is_kind_c(self):
        self.assertEqual(
            classify_criterion("manual visual check of the page"),
            "c",
        )

    def test_visual_keyword_is_kind_c(self):
        self.assertEqual(classify_criterion("visual regression test"), "c")

    def test_renders_correctly_in_browser_keyword_is_kind_c(self):
        self.assertEqual(
            classify_criterion("the page renders correctly in a browser"),
            "c",
        )

    def test_user_experience_keyword_is_kind_c(self):
        self.assertEqual(classify_criterion("good user experience"), "c")

    def test_subjective_keyword_is_kind_c(self):
        self.assertEqual(classify_criterion("feels subjective"), "c")

    def test_look_and_feel_keyword_is_kind_c(self):
        self.assertEqual(classify_criterion("look and feel"), "c")

    def test_ux_keyword_is_kind_c(self):
        self.assertEqual(classify_criterion("ux acceptable"), "c")

    def test_display_keyword_is_kind_c(self):
        self.assertEqual(classify_criterion("proper display"), "c")

    # ── kind (a) — mechanically checkable ────────────────────────────

    def test_file_exists_is_kind_a(self):
        self.assertEqual(
            classify_criterion("config.py exists"),
            "a",
        )

    def test_at_least_n_check_is_kind_a(self):
        self.assertEqual(
            classify_criterion("at least 3 functions"),
            "a",
        )

    def test_unique_ids_is_kind_a(self):
        self.assertEqual(classify_criterion("unique component IDs"), "a")

    # ── kind (b) — agent-verifiable ──────────────────────────────────

    def test_footer_contains_is_kind_b(self):
        self.assertEqual(classify_criterion("footer contains copyright 2026"), "b")

    def test_link_points_to_is_kind_b(self):
        self.assertEqual(classify_criterion("nav links point to /about"), "b")

    def test_heading_level_is_kind_b(self):
        self.assertEqual(classify_criterion("h1 heading present"), "b")


if __name__ == "__main__":
    unittest.main()
