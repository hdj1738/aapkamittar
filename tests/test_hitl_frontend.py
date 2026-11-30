"""Runs the approval dashboard's Node test-suite from the Python test runner.

The dashboard is a standalone ES-module feature with no build step, so its
behaviour is verified with the Node.js built-in test runner.  The test is
skipped when Node is unavailable.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(REPO_ROOT, "frontend", "src", "features", "approvals")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class FrontendLogicTest(unittest.TestCase):
    def test_node_test_suite_passes(self):
        result = subprocess.run(
            ["node", "--test", FRONTEND_DIR],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"node test suite failed:\n{result.stdout}\n{result.stderr}",
        )
        self.assertIn("fail 0", result.stdout + result.stderr)

    def test_expected_frontend_files_exist(self):
        for name in (
            "index.html",
            "approvals.css",
            "approvals.mjs",
            "api.mjs",
            "logic.mjs",
            "render.mjs",
        ):
            self.assertTrue(
                os.path.isfile(os.path.join(FRONTEND_DIR, name)),
                f"missing dashboard file {name}",
            )

    def test_dashboard_does_not_embed_fabricated_records(self):
        with open(os.path.join(FRONTEND_DIR, "approvals.mjs"), "r", encoding="utf-8") as handle:
            source = handle.read()
        for marker in ("MOCK_APPROVALS", "fakeApprovals", "sampleApprovals"):
            self.assertNotIn(marker, source)


if __name__ == "__main__":
    unittest.main()
