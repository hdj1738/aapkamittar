"""Salvage-pass tests for request_structured.

TDD: failing tests FIRST.
"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("ORCHESTRATOR_ENABLE_MOCK_BACKEND", "1")

from orchestrator.models import StructuredResult, _salvage_field  # noqa: E402


class TestSalvageField(unittest.TestCase):
    """Low-level _salvage_field / _derive_payload_from_errors tests."""

    def test_salvage_summary_only(self):
        """All errors are 'summary must be a non-empty string' → salvage."""
        payload = {
            "decision": "ACCEPT",
            "acceptance_criteria": [
                {"criterion": "test", "met": True, "evidence": "present"}
            ],
            "findings": [],
        }
        errors = ["QA 'summary' must be a non-empty string"]
        result = _salvage_field(payload, errors)
        self.assertIsNotNone(result)
        new_payload, notes = result
        self.assertIn("summary", new_payload)
        self.assertTrue(new_payload["summary"].startswith("[derived]"))
        self.assertTrue(any("salvaged" in n for n in notes))

    def test_salvage_audit_summary(self):
        """All errors are 'audit 'summary' must be a non-empty string' → salvage."""
        payload = {
            "decision": "APPROVE",
            "findings": [],
            "scope_violations": [],
        }
        errors = ["audit 'summary' must be a non-empty string"]
        result = _salvage_field(payload, errors)
        self.assertIsNotNone(result)
        new_payload, notes = result
        self.assertIn("summary", new_payload)
        self.assertTrue(new_payload["summary"].startswith("[derived]"))

    def test_no_salvage_mixed_errors(self):
        """If there's a non-salvage error, no salvage occurs."""
        payload = {
            "decision": "MAYBE",  # invalid decision
            "summary": "",
        }
        errors = [
            "QA 'decision' must be one of ACCEPT, REJECT, REQUEST_REWORK, BLOCK",
            "QA 'summary' must be a non-empty string",
        ]
        result = _salvage_field(payload, errors)
        self.assertIsNone(result)

    def test_no_salvage_non_summary_error(self):
        """If the only error is about a non-summary field, no salvage."""
        payload = {
            "decision": "ACCEPT",
        }
        errors = ["QA 'acceptance_criteria' must be a list"]
        result = _salvage_field(payload, errors)
        self.assertIsNone(result)

    def test_non_dict_payload_no_salvage(self):
        """Non-dict payload cannot be salvaged."""
        errors = ["QA 'summary' must be a non-empty string"]
        result = _salvage_field("not a dict", errors)
        self.assertIsNone(result)

    def test_salvage_with_decision_and_evidence(self):
        """Derived summary includes decision and evidence snippets."""
        payload = {
            "decision": "REJECT",
            "acceptance_criteria": [
                {"criterion": "criterion A", "met": False, "evidence": "missing feature X"}
            ],
            "findings": ["findings about user impact"],
        }
        errors = ["QA 'summary' must be a non-empty string"]
        result = _salvage_field(payload, errors)
        self.assertIsNotNone(result)
        new_payload, notes = result
        self.assertIn("summary", new_payload)
        # Should be labelled as derived and include decision + evidence
        self.assertTrue(new_payload["summary"].startswith("[derived]"))
        self.assertIn("REJECT", new_payload["summary"])
        self.assertIn("missing feature X", new_payload["summary"])
        self.assertIn("findings about user impact", new_payload["summary"])


class TestStructuredResultBackwardCompat(unittest.TestCase):
    """Backward compatibility: StructuredResult fields unchanged for non-salvage path."""

    def test_payload_attempts_raw_unaffected(self):
        """When salvage is not applicable, StructuredResult fields are as expected."""
        sr = StructuredResult(payload={"decision": "ACCEPT"}, attempts=1, raw_responses=["raw"])
        self.assertEqual(sr.payload, {"decision": "ACCEPT"})
        self.assertEqual(sr.attempts, 1)
        self.assertEqual(sr.raw_responses, ["raw"])
        # salvaged defaults to None for backward compatibility
        self.assertIsNone(sr.salvaged)

    def test_salvaged_recorded_when_derived(self):
        """When salvage happens, salvaged field records the derivation."""
        # Simulate a salvaged StructuredResult
        sr = StructuredResult(
            payload={"decision": "ACCEPT", "summary": "[derived] ACCEPT: present"},
            attempts=1,
            raw_responses=["raw"],
            salvaged=["salvaged summary from decision='ACCEPT' and 1 evidence snippet(s)"],
        )
        self.assertIsNotNone(sr.salvaged)
        self.assertIn("salvaged", sr.salvaged[0])


if __name__ == "__main__":
    unittest.main()