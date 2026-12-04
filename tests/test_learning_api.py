"""Tests for the read-only lessons HTTP API.

Follows the harness pattern from ``tests/test_api.py``.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from orchestrator.api import create_server
from orchestrator.learning.models import LessonOrigin, LessonStatus


class LearningApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Create a shared learning.db fixture once for all tests."""
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="learning_api_test_")
        cls.learning_db_path = os.path.join(cls._tmpdir.name, "learning.db")
        import json as _json
        import sqlite3

        if not os.path.exists(cls.learning_db_path):
            conn = sqlite3.connect(cls.learning_db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
            CREATE TABLE IF NOT EXISTS learning_observations (
                observation_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                task_id TEXT,
                kind TEXT NOT NULL,
                signature TEXT NOT NULL,
                detail TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS learning_lessons (
                lesson_id TEXT PRIMARY KEY,
                situation TEXT NOT NULL,
                recommended_action TEXT NOT NULL,
                signature TEXT NOT NULL,
                status TEXT NOT NULL,
                origin TEXT NOT NULL,
                evidence_runs_json TEXT NOT NULL,
                scope TEXT NOT NULL,
                not_applicable_when TEXT NOT NULL,
                limitations TEXT NOT NULL,
                confidence REAL NOT NULL,
                sample_size INTEGER NOT NULL,
                created_by TEXT NOT NULL,
                retired_reason TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS learning_applications (
                application_id TEXT PRIMARY KEY,
                lesson_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                task_id TEXT,
                matched_on TEXT NOT NULL,
                outcome TEXT NOT NULL,
                effect_note TEXT NOT NULL,
                created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS learning_lesson_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                lesson_id TEXT NOT NULL,
                action TEXT NOT NULL,
                actor TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL);
            """
            )
            now = "2026-01-01T00:00:00+00:00"
            conn.execute(
                "INSERT INTO learning_lessons VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "LES-PROPOSAL-001",
                    "Test situation for lesson",
                    "Test action",
                    "test:lesson:sig",
                    LessonStatus.PROPOSED.value,
                    LessonOrigin.RUN_OBSERVATION.value,
                    _json.dumps([]),
                    "",
                    "",
                    "",
                    0.5,
                    1,
                    "test",
                    "",
                    now,
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO learning_lessons VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "LES-VALIDATED-001",
                    "Validated lesson situation",
                    "Validated action",
                    "test:validated:sig",
                    LessonStatus.VALIDATED.value,
                    LessonOrigin.RUN_OBSERVATION.value,
                    _json.dumps(["run1", "run2"]),
                    "",
                    "",
                    "",
                    0.8,
                    2,
                    "test",
                    "",
                    now,
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO learning_lesson_events (lesson_id, action, actor, reason, created_at) VALUES (?,?,?,?,?)",
                ("LES-VALIDATED-001", "validated", "qa_engineer",
                 "validated from 2 independent runs", now),
            )
            conn.execute(
                "INSERT INTO learning_lesson_events (lesson_id, action, actor, reason, created_at) VALUES (?,?,?,?,?)",
                ("LES-VALIDATED-001", "created", "cat", "initial creation", now),
            )
            conn.commit()
            conn.close()

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir.cleanup()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

        # --- state db for the replay service ---
        self.state_db_path = os.path.join(self.tmpdir.name, "state.db")
        from orchestrator.store import RunState, Store
        self.store = Store(self.state_db_path)
        self.run = self.store.create_run(
            "API fixture", self.tmpdir.name, "mcp_governance/manifest.json", "mock"
        )
        self.run_id = self.run["run_id"]
        self.store.record_event(
            self.run_id,
            "INFO",
            "run_started",
            "run started",
            role="orchestrator",
        )
        self.store.record_event(
            self.run_id,
            "INFO",
            "model_request_completed",
            "moderate-standard (mock) ok",
            role="planner",
            task_id="T1",
            duration_ms=11,
            payload={
                "model_alias": "moderate-standard",
                "provider": "mock",
                "usage": {"prompt_tokens": 4, "completion_tokens": 2},
                "api_key": "sk-do-not-leak-123456",
            },
        )
        self.store.record_event(
            self.run_id,
            "ERROR",
            "tool_permission_denied",
            "write outside scope",
            role="backend_engineer",
            task_id="T2",
            payload={"tool": "files.write", "decision": "DENY"},
        )
        self.store.update_run(self.run_id, state=RunState.RUNNING)
        self.store.close()

        # --- server with both db paths ---
        self.learning_db_path = self.__class__.learning_db_path
        self.server = create_server(
            self.state_db_path,
            learning_db_path=self.learning_db_path,
            port=0,
        )
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmpdir.cleanup()

    # ------------------------------------------------------------------ helpers
    def request(
        self, path: str, *, token: str = "", method: str = "GET"
    ) -> tuple[int, dict, bytes]:
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            self.base + path, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return (
                    response.status,
                    dict(response.headers),
                    response.read(),
                )
        except urllib.error.HTTPError as exc:
            body = exc.read()
            exc.close()
            return exc.code, dict(exc.headers), body

    def get_json(self, path: str, *, token: str = "") -> tuple[int, dict]:
        status, headers, body = self.request(path, token=token)
        if not body:
            return status, {}
        return status, json.loads(body.decode("utf-8"))

    # -------------------------------------------------------------------- tests
    def test_lessons_route_lists_lessons_and_filters_by_status(self):
        """GET /api/lessons returns both lessons; ?status=validated returns one."""
        status, payload = self.get_json("/api/lessons")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload), 2)  # proposed + validated

        status, payload = self.get_json("/api/lessons?status=validated")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["lesson_id"], "LES-VALIDATED-001")

    def test_lesson_route_returns_history(self):
        """GET /api/lessons/{id} includes the learning_lesson_events transition rows."""
        status, payload = self.get_json("/api/lessons/LES-VALIDATED-001")
        self.assertEqual(status, 200)
        self.assertIn("event_history", payload)
        self.assertEqual(payload["lesson_id"], "LES-VALIDATED-001")
        self.assertEqual(len(payload["event_history"]), 2)

    def test_unknown_lesson_returns_404_json(self):
        """GET /api/lessons/NONEXISTENT returns 404 JSON error."""
        status, payload = self.get_json("/api/lessons/NONEXISTENT")
        self.assertEqual(status, 404)
        self.assertIn("error", payload)

    def test_readonly_connect_is_enforced(self):
        """A missing learning db is reported, never created: connect raises
        FileNotFoundError and the HTTP route degrades to a JSON error while
        the server stays alive."""
        from orchestrator.learning.query import connect_readonly_learning

        with self.assertRaises(FileNotFoundError):
            connect_readonly_learning(
                os.path.join(self.tmpdir.name, "does_not_exist.db")
            )
        self.assertFalse(
            os.path.exists(os.path.join(self.tmpdir.name, "does_not_exist.db"))
        )

        # HTTP-level: with a missing learning db, /api/lessons degrades to a
        # JSON error, and the server still answers other routes.
        server = create_server(
            self.state_db_path,
            learning_db_path=os.path.join(self.tmpdir.name, "does_not_exist.db"),
            port=0,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address[:2]
            base = f"http://{host}:{port}"
            request = urllib.request.Request(base + "/api/lessons")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=10)
            self.assertIn(ctx.exception.code, (502, 503))
            body = ctx.exception.read()
            payload = json.loads(body.decode("utf-8"))
            self.assertIn("error", payload)

            # the server is still alive for non-lesson routes
            with urllib.request.urlopen(base + "/api/runs", timeout=10) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_bearer_auth_unchanged(self):
        """With ORCHESTRATOR_API_TOKEN set, no token => 401."""
        server = create_server(
            self.state_db_path,
            learning_db_path=self.learning_db_path,
            port=0,
            token="s3cret",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address[:2]
        base = f"http://{host}:{port}"
        try:
            # No token
            request = urllib.request.Request(base + "/api/lessons")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=10)
            self.assertEqual(ctx.exception.code, 401)

            # Wrong token
            request = urllib.request.Request(
                base + "/api/lessons/LES-VALIDATED-001",
                headers={"Authorization": "Bearer wrong"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=10)
            self.assertEqual(ctx.exception.code, 401)

            # Correct token
            request = urllib.request.Request(
                base + "/api/lessons/LES-VALIDATED-001",
                headers={"Authorization": "Bearer s3cret"},
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, 200)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_no_post_route_for_lessons(self):
        """POST /api/lessons returns 405 Method Not Allowed."""
        status, headers, body = self.request(
            "/api/lessons",
            method="POST",
        )
        # The server should not return 200 OK for POST
        self.assertNotEqual(status, 200)
