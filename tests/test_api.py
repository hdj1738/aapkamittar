"""Tests for the read-only replay HTTP API."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from orchestrator.api import create_server
from orchestrator.store import RunState, Store


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "state.db")
        self.store = Store(self.db_path)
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
        self.store.record_checkpoint(
            self.run_id,
            label="plan accepted",
            state=RunState.READY,
            agent_id="orchestrator",
        )
        self.store.update_run(self.run_id, state=RunState.RUNNING)
        self.store.close()

        self.server = create_server(self.db_path, port=0)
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
        self, path: str, *, token: str = "", raw: bool = False
    ) -> tuple[int, dict, bytes]:
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(self.base + path, headers=headers)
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

    def test_health_route_reports_read_only_service(self):
        status, payload = self.get_json("/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["runs"], 1)

    def test_api_index_lists_routes(self):
        status, payload = self.get_json("/api")
        self.assertEqual(status, 200)
        self.assertTrue(payload["read_only"])
        self.assertIn("GET /api/runs/{run_id}/timeline", payload["routes"])

    def test_runs_listing_and_run_detail(self):
        status, payload = self.get_json("/api/runs")
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["runs"][0]["run_id"], self.run_id)

        status, payload = self.get_json(f"/api/runs/{self.run_id}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["run_id"], self.run_id)
        self.assertEqual(payload["state"], RunState.RUNNING)
        self.assertIn("stats", payload)

    def test_events_endpoint_paginates_and_filters(self):
        status, payload = self.get_json(
            f"/api/runs/{self.run_id}/events?limit=1&offset=0"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 3)
        self.assertEqual(len(payload["events"]), 1)
        self.assertTrue(payload["has_more"])

        status, payload = self.get_json(
            f"/api/runs/{self.run_id}/events?limit=1&offset=2"
        )
        self.assertFalse(payload["has_more"])

        status, payload = self.get_json(
            f"/api/runs/{self.run_id}/events?agent=planner"
        )
        self.assertEqual(len(payload["events"]), 1)
        self.assertEqual(payload["events"][0]["event"], "model_request_completed")

        status, payload = self.get_json(
            f"/api/runs/{self.run_id}/events?errors=1"
        )
        self.assertEqual(len(payload["events"]), 1)
        self.assertEqual(payload["events"][0]["status"], "denied")

    def test_event_detail_route(self):
        status, payload = self.get_json(
            f"/api/runs/{self.run_id}/events"
        )
        event_id = payload["events"][0]["event_id"]
        status, detail = self.get_json(
            f"/api/runs/{self.run_id}/events/{event_id}"
        )
        self.assertEqual(status, 200)
        self.assertEqual(detail["event_id"], event_id)

        status, payload = self.get_json(
            f"/api/runs/{self.run_id}/events/EVT-does-not-exist"
        )
        self.assertEqual(status, 404)

    def test_timeline_checkpoints_agents_models_tools_errors(self):
        status, timeline = self.get_json(f"/api/runs/{self.run_id}/timeline")
        self.assertEqual(status, 200)
        self.assertEqual(len(timeline["events"]), 3)
        self.assertEqual(len(timeline["checkpoints"]), 1)

        status, payload = self.get_json(
            f"/api/runs/{self.run_id}/checkpoints"
        )
        self.assertEqual(len(payload["checkpoints"]), 1)

        status, payload = self.get_json(f"/api/runs/{self.run_id}/agents")
        self.assertEqual(
            {agent["agent_id"] for agent in payload["agents"]},
            {"orchestrator", "planner", "backend_engineer"},
        )

        status, payload = self.get_json(f"/api/runs/{self.run_id}/models")
        self.assertEqual(len(payload["calls"]), 1)
        self.assertEqual(payload["calls"][0]["model_alias"], "moderate-standard")

        status, payload = self.get_json(f"/api/runs/{self.run_id}/tools")
        self.assertTrue(payload["summary"])

        status, payload = self.get_json(f"/api/runs/{self.run_id}/errors")
        self.assertEqual(payload["total"], 1)

    def test_unknown_run_and_route_return_404(self):
        status, payload = self.get_json("/api/runs/TASK-nope")
        self.assertEqual(status, 404)
        self.assertIn("unknown run", payload["error"])

        status, payload = self.get_json("/api/unknown")
        self.assertEqual(status, 404)

        status, payload = self.get_json("/api/runs")
        self.assertEqual(status, 200)

    def test_bearer_token_is_required_when_configured(self):
        server = create_server(self.db_path, port=0, token="s3cret")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address[:2]
        base = f"http://{host}:{port}"
        try:
            request = urllib.request.Request(base + "/health")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=10)
            self.assertEqual(ctx.exception.code, 401)
            ctx.exception.close()

            request = urllib.request.Request(
                base + "/health", headers={"Authorization": "Bearer wrong"}
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=10)
            self.assertEqual(ctx.exception.code, 401)
            ctx.exception.close()

            request = urllib.request.Request(
                base + "/health", headers={"Authorization": "Bearer s3cret"}
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, 200)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_report_download_headers_and_formats(self):
        status, headers, body = self.request(
            f"/api/runs/{self.run_id}/report?format=json&download=1"
        )
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        self.assertTrue(headers.get("Content-Disposition", "").endswith('.json"'))
        bundle = json.loads(body.decode("utf-8"))
        self.assertEqual(bundle["run"]["run_id"], self.run_id)

        status, headers, body = self.request(
            f"/api/runs/{self.run_id}/report?format=markdown&download=1"
        )
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", headers.get("Content-Type", ""))
        self.assertIn(".md", headers.get("Content-Disposition", ""))
        self.assertIn(b"## Execution timeline", body)

        status, payload = self.get_json(
            f"/api/runs/{self.run_id}/report?format=xml"
        )
        self.assertEqual(status, 400)

    def test_payloads_are_sanitized_before_leaving_the_process(self):
        status, _headers, body = self.request(
            f"/api/runs/{self.run_id}/events?detail=redacted"
        )
        self.assertEqual(status, 200)
        self.assertNotIn(b"sk-do-not-leak-123456", body)
        self.assertIn(b"[REDACTED]", body)

    def test_responses_are_cache_safe(self):
        status, headers, _body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")

    def test_api_does_not_modify_the_database(self):
        before = os.stat(self.db_path)
        self.request(f"/api/runs/{self.run_id}/timeline")
        self.request(f"/api/runs/{self.run_id}/report?format=json")
        after = os.stat(self.db_path)
        self.assertEqual(before.st_size, after.st_size)
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)


if __name__ == "__main__":
    unittest.main()
