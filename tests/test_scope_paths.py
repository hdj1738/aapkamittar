"""The scope gate's path normalisation.

Regression from a live run on 2026-12-07: the worker prompt's own example
showed ``"path": "workspace/relative/path"``, the model obeyed, and the scope
gate blocked every attempt because ``workspace/.agent_tasks/notes/haiku.txt``
did not match the declared scope ``.agent_tasks/notes/``. The prompt example
is fixed; this test pins the normalisation so a stray prefix cannot deadlock
a run again, while traversal and out-of-scope paths stay rejected.
"""

from __future__ import annotations

import unittest

from orchestrator.supervisor import _path_in_scope


class ScopePathNormalisationTest(unittest.TestCase):
    def test_a_workspace_prefixed_path_matches_its_scope(self) -> None:
        self.assertTrue(
            _path_in_scope("workspace/.agent_tasks/notes/haiku.txt", [".agent_tasks/notes/"])
        )

    def test_plain_and_dot_prefixed_paths_still_match(self) -> None:
        for candidate in (
            ".agent_tasks/notes/haiku.txt",
            "./.agent_tasks/notes/haiku.txt",
        ):
            self.assertTrue(
                _path_in_scope(candidate, [".agent_tasks/notes/"]), candidate
            )

    def test_traversal_is_not_laundered_by_the_prefix_strip(self) -> None:
        self.assertFalse(
            _path_in_scope("workspace/../secrets.txt", [".agent_tasks/"])
        )
        self.assertFalse(_path_in_scope("../src/api/x.ts", ["src/api/"]))

    def test_an_unrelated_path_is_still_rejected(self) -> None:
        self.assertFalse(
            _path_in_scope("workspace/src/components/App.tsx", [".agent_tasks/notes/"])
        )


if __name__ == "__main__":
    unittest.main()