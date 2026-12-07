"""Tests for the detached-run path (``orchestrator run --detach``).

The run used to execute synchronously in the CLI process, so a parent shell
exiting could kill a live run. ``--detach`` hands execution to a child process in
its own session, writing a log file and a pid file, so the run survives. These
tests cover the log/pid helpers, the actual detached spawn, and the ``_cmd_run``
branch that wires it to ``resume``.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import List

from orchestrator import cli
from orchestrator.models import MockBackend  # noqa: F401  (documented import path)


class RunLogsTest(unittest.TestCase):
    def test_run_logs_creates_dir_and_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = str(Path(tmp) / ".orchestrator")
            log_path, pid_path = cli._run_logs(state_dir, "TASK-TEST-1")
            self.assertTrue(str(Path(log_path).parent).endswith("runs"))
            self.assertTrue(Path(log_path).parent.is_dir())
            self.assertTrue(log_path.endswith("TASK-TEST-1.log"))
            self.assertTrue(pid_path.endswith("TASK-TEST-1.pid"))


class SpawnDetachedTest(unittest.TestCase):
    def test_spawn_detached_writes_pidfile_and_returns_pid(self):

        with tempfile.TemporaryDirectory() as tmp:
            pid_path = str(Path(tmp) / "x.pid")
            log_path = str(Path(tmp) / "x.log")
            # ``--version`` prints and exits immediately; the spawner returns
            # without waiting, which is exactly the non-blocking contract.
            pid = cli._spawn_detached(
                ["--version"], log_path=log_path, pid_path=pid_path
            )
            self.assertIsInstance(pid, int)
            self.assertGreater(pid, 0)
            recorded = Path(pid_path).read_text(encoding="utf-8").strip()
            self.assertEqual(recorded, str(pid))


class CmdRunDetachTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmpdir.name)
        for relative in ("src/components", "src/api", "src/types"):
            (self.workspace / relative).mkdir(parents=True, exist_ok=True)
        (self.workspace / "AGENTS.md").write_text("# Test\n", encoding="utf-8")

    def tearDown(self):
        self.tmpdir.cleanup()

    def _args(self, detach: bool):
        argv = [
            "run",
            "build something",
            "--workspace",
            str(self.workspace),
            "--state-dir",
            str(self.workspace / ".orchestrator"),
        ]
        if detach:
            argv.append("--detach")
        return cli._parser().parse_args(argv)

    def test_parser_has_detach_flag(self):
        # The gap-closing flag must exist.
        self.assertTrue(hasattr(self._args(True), "detach"))
        self.assertTrue(self._args(True).detach)
        self.assertFalse(getattr(self._args(False), "detach", False))

    def test_cmd_run_detach_spawns_resume_and_does_not_block(self):
        spawned: List[List[str]] = []

        def fake_spawn(child_argv, *, log_path, pid_path):  # noqa: ANN001
            spawned.append(list(child_argv))
            Path(pid_path).write_text("4242\n", encoding="utf-8")
            return 4242

        args = self._args(detach=True)
        out, err = io.StringIO(), io.StringIO()
        original_spawn = cli._spawn_detached
        cli._spawn_detached = fake_spawn
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cli._cmd_run(args)
        finally:
            cli._spawn_detached = original_spawn

        self.assertEqual(code, 0)
        self.assertEqual(len(spawned), 1)
        child_argv = spawned[0]
        self.assertEqual(child_argv[0], "resume")
        run_id = child_argv[1]
        self.assertIn(run_id, err.getvalue())
        self.assertIn("--quiet", child_argv)
        self.assertIn(str(self.workspace), child_argv)
        self.assertIn(str(self.workspace / ".orchestrator"), child_argv)
        # The run was created before detaching (so resume has a real run id).
        db = self.workspace / ".orchestrator" / "state.db"
        self.assertTrue(db.is_file())


if __name__ == "__main__":
    unittest.main()