"""Tests for criterion path extraction in verification.py.

These tests verify that _extract_paths extracts full paths (including
snake_case segments) from the original criterion text, not from the
mangled _criterion_text() output which lowercases and replaces "_" with " ".
"""
from __future__ import annotations

import unittest

from orchestrator.verification import _extract_paths


class TestCriterionPathExtraction(unittest.TestCase):
    """Path extraction must preserve the original criterion text's path format."""

    def test_prd_file_multi_segment_snake_path(self):
        """PRD file docs/simon_game_prd.md exists → extracted paths contain docs/simon_game_prd.md (exact)."""
        criterion = "PRD file docs/simon_game_prd.md exists"
        # Extract from original criterion text (not _criterion_text())
        paths = _extract_paths(criterion)
        self.assertIn("docs/simon_game_prd.md", paths)

    def test_snake_single_segment_path(self):
        """snake_game_prd.md exists → contains simon_game_prd.md."""
        criterion = "simon_game_prd.md exists"
        paths = _extract_paths(criterion)
        self.assertIn("simon_game_prd.md", paths)

    def test_exist_keyword_with_original_text(self):
        """Existing behavior: a grep-token criterion still yields its token for contains/grep checks."""
        # "greeting.py contains a farewell function" - no "exist"/"present", 
        # but _extract_paths should still work without breaking
        criterion = "greeting.py contains a farewell function"
        paths = _extract_paths(criterion)
        # greeting.py should be extracted (has .py extension)
        self.assertIn("greeting.py", paths)


if __name__ == "__main__":
    unittest.main()