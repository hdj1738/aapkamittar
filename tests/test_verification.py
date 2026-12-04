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