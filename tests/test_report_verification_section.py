"""The kept report must separate executed evidence from a model's word.

Verifying by reading produced false passes and false rejections. This section
makes the split visible in the artifact an operator keeps: which acceptance
criteria were decided by a recorded command, and which rest on an opinion.
"""

from __future__ import annotations

import json
import unittest

from orchestrator.run_report import build_report

RUN = {
    "run_id": "TASK-REPORT-VERIFY",
    "state": "COMPLETED",
    "task": "build a storefront",
    "workspace": "/tmp/does-not-matter",
    "model_backend": "gateway",
    "created_at": "2026-12-04T10:00:00Z",
    "updated_at": "2026-12-04T10:05:00Z",
}


def _event(name, **data):
    return {
        "event": name,
        "message": data.pop("message", ""),
        "role": data.pop("role", "backend_engineer"),
        "task_id": data.pop("task_id", "T1"),
        "category": data.pop("category", "governance"),
        "data_json": json.dumps(data),
    }


class ReportVerificationSectionTest(unittest.TestCase):
    def test_the_report_counts_mechanically_decided_criteria(self):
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
        report = build_report(RUN, subtasks=[], events=events)
        verification = report["verification"]
        self.assertEqual(verification["criteria_total"], 2)
        self.assertEqual(verification["met"], 1)
        self.assertEqual(verification["unmet"], 0)
        self.assertEqual(verification["unverified"], 1)

    def test_the_report_counts_unmet_criteria(self):
        events = [
            _event(
                "criterion_check",
                checks=[
                    {
                        "criterion": "greeting.py contains farewell",
                        "ok": False,
                        "kind": "unmet",
                        "evidence": "'farewell' not found",
                        "command": "grep farewell",
                    }
                ],
            )
        ]
        report = build_report(RUN, subtasks=[], events=events)
        self.assertEqual(report["verification"]["unmet"], 1)

    def test_the_report_counts_file_gates(self):
        events = [
            _event(
                "verification_gate",
                ok=False,
                checks=[
                    {
                        "path": "src/api/greeting.py",
                        "kind": "syntax",
                        "ok": False,
                        "command": "python -m py_compile greeting.py",
                        "exit_code": 1,
                    }
                ],
            )
        ]
        report = build_report(RUN, subtasks=[], events=events)
        self.assertEqual(report["verification"]["file_checks"], 1)
        self.assertEqual(report["verification"]["file_failures"], 1)

    def test_the_markdown_states_what_rests_on_an_opinion(self):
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
            )
        ]
        report = build_report(RUN, subtasks=[], events=events)
        markdown = report["markdown"]
        self.assertIn("## Verification", markdown)
        self.assertIn("1 of 2 acceptance criteria", markdown)
        self.assertIn("the tone feels friendly", markdown)

    def test_the_report_counts_files_no_check_applied_to(self):
        events = [
            _event(
                "verification_gate",
                ok=True,
                checks=[
                    {
                        "path": "src/components/site/index.html",
                        "kind": "unchecked",
                        "ok": None,
                        "command": "",
                        "exit_code": None,
                    },
                    {
                        "path": "src/api/greeting.py",
                        "kind": "parsed",
                        "ok": True,
                        "command": "python -m py_compile greeting.py",
                        "exit_code": 0,
                    },
                ],
            )
        ]
        report = build_report(RUN, subtasks=[], events=events)
        verification = report["verification"]
        self.assertEqual(verification["file_checks"], 2)
        self.assertEqual(verification["file_executed"], 1)
        self.assertEqual(verification["file_passed"], 1)
        self.assertEqual(verification["file_failures"], 0)
        self.assertEqual(verification["file_unverified"], 1)

    def test_the_markdown_names_files_nothing_could_decide(self):
        events = [
            _event(
                "verification_gate",
                ok=True,
                checks=[
                    {
                        "path": "src/components/site/index.html",
                        "kind": "unchecked",
                        "ok": None,
                        "command": "",
                        "exit_code": None,
                    }
                ],
            )
        ]
        report = build_report(RUN, subtasks=[], events=events)
        markdown = report["markdown"]
        self.assertIn("1 could not be checked", markdown)
        self.assertIn("No executed check applies to these files", markdown)
        self.assertIn("index.html", markdown)
        # A file nothing checked must never be rendered as a pass or a failure.
        self.assertNotIn("| src/components/site/index.html | passed |", markdown)
        self.assertIn("not checked", markdown)

    def test_a_failing_file_check_still_counts_as_a_failure(self):
        events = [
            _event(
                "verification_gate",
                ok=False,
                checks=[
                    {
                        "path": "src/api/greeting.py",
                        "kind": "syntax",
                        "ok": False,
                        "command": "python -m py_compile greeting.py",
                        "exit_code": 1,
                    }
                ],
            )
        ]
        report = build_report(RUN, subtasks=[], events=events)
        verification = report["verification"]
        self.assertEqual(verification["file_failures"], 1)
        self.assertEqual(verification["file_unverified"], 0)
        self.assertIn("| src/api/greeting.py | failed |", report["markdown"])

    def test_a_run_with_no_verification_events_still_renders(self):
        report = build_report(RUN, subtasks=[], events=[])
        self.assertEqual(report["verification"]["criteria_total"], 0)
        self.assertIn("no recorded checks", report["markdown"].lower())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()