"""Reviewer independence: the reviewer must not be the implementer's model."""

from __future__ import annotations

import os
import unittest

import yaml

from orchestrator.models import routing_module

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "litellm", "config.yaml")
POLICY_PATH = os.path.join(PROJECT_ROOT, "litellm", "routing_policy.yaml")


class ReviewIndependenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.routing = routing_module()
        with open(CONFIG_PATH, encoding="utf-8") as handle:
            cls.config = yaml.safe_load(handle)
        with open(POLICY_PATH, encoding="utf-8") as handle:
            cls.policy = yaml.safe_load(handle)
        cls.models = {
            entry["model_name"]: entry["litellm_params"]["model"]
            for entry in cls.config["model_list"]
        }

    def test_review_at_critical_differs_from_implementation(self):
        result = self.routing.review_independence(
            "backend_engineer", "code_auditor", "moderate", reviewer_complexity="critical"
        )
        self.assertTrue(result["ok"])
        self.assertFalse(result["same_model"])
        self.assertNotEqual(result["reviewer_model"], result["implementer_model"])

    def test_same_alias_is_not_independent(self):
        result = self.routing.review_independence(
            "backend_engineer", "code_auditor", "critical"
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["same_model"])
        self.assertIn("different model", result["reason"])

    def test_same_provider_only_is_degraded(self):
        result = self.routing.review_independence(
            "backend_engineer", "code_auditor", "moderate", reviewer_complexity="critical"
        )
        self.assertTrue(result["ok"])
        self.assertTrue(result["same_provider"])
        self.assertTrue(result["degraded"])
        self.assertIn("human sign-off", result["reason"])

    def test_unknown_role_and_tier(self):
        self.assertEqual(
            self.routing.review_independence("nobody", "code_auditor", "moderate")["reason"],
            "unknown_role",
        )
        self.assertEqual(
            self.routing.review_independence("backend_engineer", "code_auditor", "huge")["reason"],
            "unknown_complexity",
        )
        self.assertFalse(
            self.routing.review_independence("backend_engineer", "code_auditor", "moderate")["ok"]
        )

    def test_model_id_map_matches_config(self):
        self.assertEqual(set(self.routing.MODEL_ID_MAP) - {"nomic-embed"}, set(self.models) - {"nomic-embed"})
        for alias, model_id in self.routing.MODEL_ID_MAP.items():
            self.assertEqual(model_id, self.models[alias], alias)

    def test_policy_declares_independence(self):
        policy = self.policy["review_independence"]
        self.assertTrue(policy["enforced"])
        self.assertEqual(policy["reviewer_roles"], ["code_auditor"])
        self.assertIn("backend_engineer", policy["implementer_roles"])
        self.assertFalse(policy["fallback_to_paid"])


if __name__ == "__main__":
    unittest.main()
