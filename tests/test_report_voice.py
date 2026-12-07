"""Tests for the report voice — closing line honesty and check_line enforcement.

The markdown report's final line (closing line) is produced by
orchestrator.personality.closing_line and MUST pass personality.check_line;
if it does not, the renderer must raise rather than ship a line that overclaims.
"""

from __future__ import annotations

import json
import unittest

from orchestrator.personality import check_line
from orchestrator.run_report import build_report


def _event(name, **data):
    return {
        "event": name,
        "message": data.pop("message", ""),
        "role": data.pop("role", "backend_engineer"),
        "task_id": data.pop("task_id", "T1"),
        "category": data.pop("category", "governance"),
        "data_json": json.dumps(data),
}


class ReportVoiceTests(unittest.TestCase):
    """Voice tests for completed/verified_success runs.

    These tests expect the closing line to be the last line of the markdown.
    """

    def test_success_run_closing_line_passes_check_line(self):
        """A completed/verified_success run's closing line must pass check_line."""
        events = [
            _event(
                "criterion_check",
                checks=[
                    {
                        "criterion": "greeting.py defines greet()",
                        "ok": True,
                        "kind": "met",
                        "evidence": "'greet' is defined",
                        "command": "grep definition greet",
                    },
                ],
            ),
        ]
        run = {
            "run_id": "TEST-001",
            "state": "COMPLETED",
            "task": "build a storefront",
            "workspace": "/tmp/does-not-matter",
            "model_backend": "gateway",
            "created_at": "2026-12-04T10:00:00Z",
            "updated_at": "2026-12-04T10:05:00Z",
        }
        report = build_report(run, subtasks=[], events=events)
        markdown = report["markdown"]
        lines = [line for line in markdown.splitlines() if line.strip()]
        # The last line should be the closing line produced by closing_line()
        closing = lines[-1]
        self.assertIn("completed", closing.lower())
        self.assertEqual(check_line(closing), [])

    def test_success_run_does_not_claim_unverified(self):
        """A successful run should not claim verified_success when criteria are unverified."""
        events = [
            _event(
                "criterion_check",
                checks=[
                    {
                        "criterion": "greeting.py defines greet()",
                        "ok": True,
                        "kind": "met",
                        "evidence": "'greet' is defined",
                        "command": "grep definition greet",
                    },
                    {
                        "criterion": "the tone feels friendly",
                        "ok": None,
                        "kind": "unverified",
                        "evidence": "no deterministic check matches",
                        "command": "none",
                    },
                ],
            ),
        ]
        run = {
            "run_id": "TEST-003",
            "state": "COMPLETED",
            "task": "build a storefront",
            "workspace": "/tmp/does-not-matter",
            "model_backend": "gateway",
            "created_at": "2026-12-04T10:00:00Z",
            "updated_at": "2026-12-04T10:05:00Z",
        }
        report = build_report(run, subtasks=[], events=events)
        markdown = report["markdown"]
        lines = [line for line in markdown.splitlines() if line.strip()]
        closing = lines[-1]
        # Must NOT claim verified_success when criteria are unverified
        self.assertNotIn("verified_success", closing.lower())
        # But the line must still pass check_line
        self.assertEqual(check_line(closing), [])


class FailedRunVoiceTests(unittest.TestCase):
    """Voice tests for failed runs.

    These tests expect the closing line to be the last line of the markdown.
    """

    def test_failed_run_closing_line_passes_check_line(self):
        """A failed run's closing line must pass check_line."""
        events = [
            _event(
                "criterion_check",
                checks=[
                    {
                        "criterion": "greeting.py defines greet()",
                        "ok": False,
                        "kind": "unmet",
                        "evidence": "'greet' not found",
                        "command": "grep definition greet",
                    },
                ],
            ),
        ]
        run = {
            "run_id": "TEST-002",
            "state": "FAILED",
            "task": "build a storefront",
            "workspace": "/tmp/does-not-matter",
            "model_backend": "gateway",
            "created_at": "2026-12-04T10:00:00Z",
            "updated_at": "2026-12-04T10:05:00Z",
        }
        report = build_report(run, subtasks=[], events=events)
        markdown = report["markdown"]
        lines = [line for line in markdown.splitlines() if line.strip()]
        closing = lines[-1]
        self.assertIn("failed", closing.lower())
        self.assertEqual(check_line(closing), [])

    def test_failed_run_honest_no_victory(self):
        """A failed run's closing line must not claim completion as victory."""
        events = [
            _event(
                "criterion_check",
                checks=[
                    {
                        "criterion": "greeting.py defines greet()",
                        "ok": False,
                        "kind": "unmet",
                        "evidence": "'greet' not found",
                        "command": "grep definition greet",
                    },
                ],
            ),
        ]
        run = {
            "run_id": "TEST-007",
            "state": "FAILED",
            "task": "build a storefront",
            "workspace": "/tmp/does-not-matter",
            "model_backend": "gateway",
            "created_at": "2026-12-04T10:00:00Z",
            "updated_at": "2026-12-04T10:05:00Z",
        }
        report = build_report(run, subtasks=[], events=events)
        markdown = report["markdown"]
        lines = [line for line in markdown.splitlines() if line.strip()]
        closing = lines[-1]
        self.assertEqual(check_line(closing), [])
        # Must not claim completion as victory
        self.assertNotIn("completed", closing.lower())


class UnverifiedCriteriaTests(unittest.TestCase):
    def test_unverified_criteria_honesty(self):
        """When criteria are unverified, closing line must not claim completeness."""
        events = [
            _event(
                "criterion_check",
                checks=[
                    {
                        "criterion": "greeting.py defines greet()",
                        "ok": True,
                        "kind": "met",
                        "evidence": "'greet' is defined",
                        "command": "grep definition greet",
                    },
                    {
                        "criterion": "the tone feels friendly",
                        "ok": None,
                        "kind": "unverified",
                        "evidence": "no deterministic check matches",
                        "command": "none",
                    },
                ],
            ),
        ]
        run = {
            "run_id": "TEST-003",
            "state": "COMPLETED",
            "task": "build a storefront",
            "workspace": "/tmp/does-not-matter",
            "model_backend": "gateway",
            "created_at": "2026-12-04T10:00:00Z",
            "updated_at": "2026-12-04T10:05:00Z",
        }
        report = build_report(run, subtasks=[], events=events)
        markdown = report["markdown"]
        lines = [line for line in markdown.splitlines() if line.strip()]
        closing = lines[-1]
        # Must NOT claim verified_success when criteria are unverified
        self.assertNotIn("verified_success", closing.lower())
        # But the line must still pass check_line
        self.assertEqual(check_line(closing), [])


class CheckLineEnforcementTests(unittest.TestCase):
    """Tests that the renderer rejects overclaiming closing lines."""

    def test_check_line_catches_overclaim_words(self):
        """check_line must flag overclaim words as expected."""
        self.assertTrue(check_line("this is guaranteed to work"))
        self.assertTrue(check_line("the result is definitely perfect"))
        self.assertEqual(check_line("run completed; verdict: verified_success"), [])


if __name__ == "__main__":
    unittest.main()