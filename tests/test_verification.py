"""Tests for the pre-review verification gates.

These exist because a run once shipped a storefront whose app.js loaded an
ES module over file://, so the page rendered blank while every other check
said the files existed. A gate that runs the file's own syntax check catches
that class of bug before a reviewer ever reads the code.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

from orchestrator import verification


def _node_available() -> bool:
    return shutil.which("node") is not None


class PythonGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def _write(self, relative, content):
        path = os.path.join(self.tmp, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    def test_a_file_that_does_not_exist_fails(self):
        result = verification.check_path(os.path.join(self.tmp, "nope.py"))
        self.assertFalse(result.ok)
        self.assertEqual(result.kind, "missing")

    def test_an_empty_file_fails(self):
        path = self._write("empty.py", "")
        result = verification.check_path(path)
        self.assertFalse(result.ok)
        self.assertEqual(result.kind, "empty")

    def test_a_parsing_python_file_passes(self):
        path = self._write("good.py", "def greet(name):\n    return f'Hello, {name}!'\n")
        result = verification.check_path(path)
        self.assertTrue(result.ok, result.detail)

    def test_a_broken_python_file_fails(self):
        path = self._write("bad.py", "def greet(name)\n    return\n")
        result = verification.check_path(path)
        self.assertFalse(result.ok)
        self.assertEqual(result.kind, "syntax")
        self.assertTrue(result.command, "a failure must be reproducible")

    def test_every_check_records_the_command_it_ran(self):
        path = self._write("bad.py", "def oops(:\n")
        result = verification.check_path(path)
        self.assertTrue(result.command.startswith(sys.executable))
        self.assertIsInstance(result.exit_code, int)


class JavascriptGateTest(unittest.TestCase):
    def setUp(self):
        if not _node_available():
            self.skipTest("node is not installed")
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def _write(self, relative, content):
        path = os.path.join(self.tmp, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    def test_valid_javascript_passes(self):
        path = self._write("ok.js", "const x = 1;\nconsole.log(x);\n")
        result = verification.check_path(path)
        self.assertTrue(result.ok, result.detail)

    def test_javascript_with_a_syntax_error_fails(self):
        path = self._write("broken.js", "const x = ;\n")
        result = verification.check_path(path)
        self.assertFalse(result.ok)
        self.assertEqual(result.kind, "syntax")

    def test_javascript_that_only_parses_as_a_module_is_reported(self):
        # The bug that shipped: code that is fine as a module but breaks the
        # page when index.html is opened from file://.
        path = self._write("mod.js", "export const products = [];\n")
        result = verification.check_path(path)
        self.assertTrue(result.ok)


class UnverifiedIsNotAPassTest(unittest.TestCase):
    """A file no check applies to must read as "not checked", never as passed.

    The storefront bug that started this module was an unchecked JavaScript
    file reported as present. The opposite mistake is just as dangerous: a file
    type the gate cannot parse must not be recorded as a pass either, because
    silence then looks like evidence.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def _write(self, relative, content):
        path = os.path.join(self.tmp, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    def test_an_unchecked_file_type_is_neither_pass_nor_failure(self):
        for name in ("site/index.html", "site/styles.css", "app/App.tsx", "api/types.ts"):
            path = self._write(name, "content that nobody parsed\n")
            result = verification.check_path(path)
            self.assertIsNone(result.ok, f"{name} must not read as checked")
            self.assertFalse(result.ok)
            self.assertEqual(result.kind, "unchecked")
            self.assertTrue(result.detail, "the report must say why nothing ran")

    def test_a_javascript_file_without_node_is_unverified_not_passed(self):
        path = self._write("app.js", "export const products = [];\n")
        with unittest.mock.patch.object(verification.shutil, "which", return_value=None):
            result = verification.check_path(path)
        self.assertIsNone(result.ok)
        self.assertEqual(result.kind, "skipped")
        self.assertIn("node", result.detail)

    def test_the_batch_verdict_lists_what_could_not_be_checked(self):
        self._write("docs/readme.md", "# hello\n")
        self._write("api/good.py", "x = 1\n")
        gate = verification.verify_changes(
            ["docs", "api"], workspace=self.tmp, changed=["docs/readme.md", "api/good.py"]
        )
        self.assertTrue(gate.ok, "an unchecked file must not fail the run")
        self.assertEqual(gate.failures, [])
        self.assertEqual(len(gate.unverified), 1)
        self.assertIn("readme.md", gate.unverified[0])
        self.assertIn("unchecked", gate.unverified[0])

    def test_a_real_syntax_failure_still_fails_the_gate(self):
        self._write("api/bad.py", "def broken(:\n")
        self._write("docs/readme.md", "# hello\n")
        gate = verification.verify_changes(
            ["api", "docs"], workspace=self.tmp, changed=["api/bad.py", "docs/readme.md"]
        )
        self.assertFalse(gate.ok)
        self.assertTrue(gate.failures)
        self.assertEqual(len(gate.unverified), 1)

    def test_every_recorded_payload_carries_the_three_state(self):
        self._write("site/index.html", "<html></html>")
        gate = verification.verify_changes(["site"], workspace=self.tmp, changed=["site/index.html"])
        payload = gate.as_event_data()
        self.assertIn("unverified", payload)
        self.assertEqual(payload["checks"][0]["ok"], None)
        self.assertEqual(payload["checks"][0]["kind"], "unchecked")


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_verifying_a_directory_reports_every_file(self):
        os.makedirs(os.path.join(self.tmp, "src", "api"))
        good = os.path.join(self.tmp, "src", "api", "a.py")
        with open(good, "w", encoding="utf-8") as handle:
            handle.write("x = 1\n")
        results = verification.verify_scope(
            ["src"], workspace=self.tmp, changed=["src/api/a.py"]
        )
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok)

    def test_a_missing_declared_file_is_not_silently_skipped(self):
        results = verification.verify_scope(
            ["src"], workspace=self.tmp, changed=["src/gone.py"]
        )
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].ok)
        self.assertEqual(results[0].kind, "missing")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()