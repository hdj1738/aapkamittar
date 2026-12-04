"""Tests for CAT's interaction voice.

Personality is separate from authority: these tests pin the two properties
that matter — the closing line always names the real state and points at the
evidence, and it can never phrase a state as a promise the runtime cannot
keep.
"""

from __future__ import annotations

import unittest

from orchestrator.personality import (
    HARD_RULES,
    VOICE_RULES,
    check_line,
    closing_line,
    describe,
)


class ClosingLineTests(unittest.TestCase):
    def test_every_state_is_named_honestly(self) -> None:
        completed = closing_line("COMPLETED", "verified_success", "RUN-1", "/reports/RUN-1.md")
        self.assertIn("completed", completed)
        self.assertIn("verified_success", completed)
        self.assertIn("/reports/RUN-1.md", completed)

        failed = closing_line("FAILED", "failed", "RUN-2", "/reports/RUN-2.md")
        self.assertIn("failed", failed)
        self.assertNotIn("completed", failed)

        paused = closing_line("PAUSED", "", "RUN-3", "/reports/RUN-3.md")
        self.assertIn("paused", paused)
        self.assertIn("waiting for human input", paused)

        cancelled = closing_line("CANCELLED", "", "RUN-4", "")
        self.assertIn("cancelled", cancelled)

        blocked = closing_line("BLOCKED", "", "RUN-5", "")
        self.assertIn("blocked", blocked)

    def test_an_unknown_state_is_not_claimed_as_success(self) -> None:
        line = closing_line("WEIRD", "", "RUN-6", "")
        self.assertIn("weird", line)
        self.assertNotIn("completed", line)

    def test_the_line_always_points_at_the_report(self) -> None:
        line = closing_line("COMPLETED", "verified_success", "RUN-7", "/state/reports/RUN-7.md")
        self.assertIn("/state/reports/RUN-7.md", line)


class VoiceRuleTests(unittest.TestCase):
    def test_the_contract_is_documented_and_non_trivial(self) -> None:
        self.assertGreaterEqual(len(VOICE_RULES), 4)
        self.assertGreaterEqual(len(HARD_RULES), 4)
        for rule in VOICE_RULES + HARD_RULES:
            self.assertTrue(rule.strip())

    def test_hard_rules_forbid_inventing_evidence(self) -> None:
        joined = " ".join(HARD_RULES).lower()
        self.assertIn("never invent progress", joined)
        self.assertIn("never claim a check ran when it did not", joined)

    def test_overclaiming_words_are_flagged(self) -> None:
        self.assertTrue(check_line("this is guaranteed to work"))
        self.assertTrue(check_line("the result is definitely perfect"))
        self.assertEqual(check_line("run completed; verdict: verified_success"), [])

    def test_describe_is_json_serialisable(self) -> None:
        import json

        json.dumps(describe())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()