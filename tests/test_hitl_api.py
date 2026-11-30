"""Tests for the HITL HTTP API: auth, validation, pagination and lifecycle."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import hitl_test_support as support

from orchestrator.hitl.api import APIConfig, create_server

APPROVER_TOKEN = "approver-token-value-1234"
REQUESTER_TOKEN = "requester-token-value-5678"
STATIC_DIR = "frontend/src/features/approvals"


class APITest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store, self.service, self.clock = support.make_service(
            self.tmpdir.name, approver_allowlist=("alice",)
        )
        config = APIConfig(
            host="127.0.0.1",
            port=0,
            approver_token=APPROVER_TOKEN,
            requester_token=REQUESTER_TOKEN,
            approver_allowlist=("alice",),
            static_dir=STATIC_DIR,
        )
        self.server = create_server(self.service, config)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.store.close()
        self.tmpdir.cleanup()

    # ------------------------------------------------------------------ http
    def call(self, method, path, body=None, token=None, actor=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if actor:
            headers["X-Actor-Id"] = actor
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read()
                payload = json.loads(raw) if raw else None
                return response.status, payload
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            payload = json.loads(raw) if raw else None
            return exc.code, payload

    def create_request(self, **overrides):
        status, payload = self.call(
            "POST",
            "/api/approvals",
            support.request_payload(**overrides),
            token=REQUESTER_TOKEN,
            actor="system_architect",
        )
        self.assertEqual(status, 201, payload)
        return payload["approval"]

    # ----------------------------------------------------------------- tests
    def test_health_is_public_but_reveals_nothing_sensitive(self):
        status, payload = self.call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertNotIn("token", payload)

    def test_reads_require_a_token(self):
        status, payload = self.call("GET", "/api/approvals")
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], "authentication_required")

    def test_invalid_token_is_rejected(self):
        status, _ = self.call("GET", "/api/approvals", token="wrong-token-value")
        self.assertEqual(status, 401)

    def test_actor_identity_is_required(self):
        status, payload = self.call(
            "GET", "/api/approvals", token=APPROVER_TOKEN
        )
        self.assertEqual(status, 401)
        self.assertIn("X-Actor-Id", payload["error"]["message"])

    def test_approver_outside_the_allowlist_is_forbidden(self):
        status, payload = self.call(
            "GET", "/api/approvals", token=APPROVER_TOKEN, actor="mallory"
        )
        self.assertEqual(status, 403)

    def test_request_flow_and_decision(self):
        approval = self.create_request()
        self.assertEqual(approval["status"], "PENDING")

        status, payload = self.call(
            "GET", "/api/approvals/pending", token=APPROVER_TOKEN, actor="alice"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["approval_id"], approval["approval_id"])

        status, payload = self.call(
            "POST",
            f"/api/approvals/{approval['approval_id']}/approve",
            {"reason": "reviewed"},
            token=APPROVER_TOKEN,
            actor="alice",
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["approval"]["status"], "APPROVED")
        self.assertFalse(payload["idempotent"])

    def test_requester_token_cannot_decide(self):
        approval = self.create_request()
        status, payload = self.call(
            "POST",
            f"/api/approvals/{approval['approval_id']}/approve",
            {},
            token=REQUESTER_TOKEN,
            actor="alice",
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "unauthorized")

    def test_repeated_decision_is_idempotent_and_conflicts_are_reported(self):
        approval = self.create_request()
        path = f"/api/approvals/{approval['approval_id']}"
        status, payload = self.call(
            "POST", f"{path}/approve", {}, token=APPROVER_TOKEN, actor="alice"
        )
        self.assertEqual(status, 200)
        self.assertFalse(payload["idempotent"])

        status, payload = self.call(
            "POST", f"{path}/approve", {}, token=APPROVER_TOKEN, actor="alice"
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["idempotent"])

        status, payload = self.call(
            "POST", f"{path}/reject", {}, token=APPROVER_TOKEN, actor="alice"
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"]["code"], "conflict")

    def test_agent_may_not_approve_its_own_request(self):
        approval = self.create_request()
        status, payload = self.call(
            "POST",
            f"/api/approvals/{approval['approval_id']}/approve",
            {},
            token=APPROVER_TOKEN,
            actor="system_architect",
        )
        self.assertEqual(status, 403)

    def test_requester_may_cancel_its_own_request(self):
        approval = self.create_request()
        status, payload = self.call(
            "POST",
            f"/api/approvals/{approval['approval_id']}/cancel",
            {"reason": "no longer needed"},
            token=REQUESTER_TOKEN,
            actor="system_architect",
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["approval"]["status"], "CANCELLED")

    def test_unknown_approval_returns_404(self):
        status, payload = self.call(
            "GET",
            "/api/approvals/APR-20261129T120000Z-NOPE",
            token=APPROVER_TOKEN,
            actor="alice",
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "not_found")

    def test_detail_endpoint_returns_audit_and_pauses(self):
        approval = self.create_request()
        status, payload = self.call(
            "GET",
            f"/api/approvals/{approval['approval_id']}",
            token=APPROVER_TOKEN,
            actor="alice",
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["approval"]["approval_id"], approval["approval_id"])
        self.assertTrue(any(entry["event"] == "APPROVAL_REQUESTED" for entry in payload["audit"]))

    def test_history_endpoint_lists_decided_requests(self):
        approval = self.create_request()
        self.call(
            "POST",
            f"/api/approvals/{approval['approval_id']}/reject",
            {"reason": "no"},
            token=APPROVER_TOKEN,
            actor="alice",
        )
        status, payload = self.call(
            "GET", "/api/approvals/history", token=APPROVER_TOKEN, actor="alice"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["status"], "REJECTED")

    def test_run_filter(self):
        self.create_request()
        status, payload = self.call(
            "GET",
            "/api/approvals/run/TASK-20261129120000-ABCDEF",
            token=APPROVER_TOKEN,
            actor="alice",
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 1)

    def test_pagination_and_validation(self):
        for index in range(3):
            self.create_request(
                run_id=f"TASK-{index}",
                task_id=f"T{index}",
                requested_action={
                    "action": "file.modify",
                    "target": f"src/components/Widget{index}.tsx",
                },
            )
        status, payload = self.call(
            "GET", "/api/approvals?limit=2&offset=0", token=APPROVER_TOKEN, actor="alice"
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["items"]), 2)
        self.assertEqual(payload["total"], 3)
        self.assertTrue(payload["has_more"])

        status, payload = self.call(
            "GET", "/api/approvals?limit=0", token=APPROVER_TOKEN, actor="alice"
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "validation_error")

    def test_invalid_body_is_rejected(self):
        request = urllib.request.Request(
            self.base + "/api/approvals",
            data=b"{not json",
            headers={
                "Authorization": f"Bearer {REQUESTER_TOKEN}",
                "X-Actor-Id": "system_architect",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_expired_request_returns_410(self):
        approval = self.create_request(expires_in=60)
        self.clock.advance(120)
        status, payload = self.call(
            "POST",
            f"/api/approvals/{approval['approval_id']}/approve",
            {},
            token=APPROVER_TOKEN,
            actor="alice",
        )
        self.assertEqual(status, 410)
        self.assertEqual(payload["error"]["code"], "approval_expired")

    def test_request_changes_requires_a_message(self):
        approval = self.create_request()
        path = f"/api/approvals/{approval['approval_id']}/request-changes"
        status, payload = self.call(
            "POST", path, {}, token=APPROVER_TOKEN, actor="alice"
        )
        self.assertEqual(status, 400)

        status, payload = self.call(
            "POST", path, {"message": "which file?"}, token=APPROVER_TOKEN, actor="alice"
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["approval"]["status"], "PENDING")

    def test_static_dashboard_is_served(self):
        request = urllib.request.Request(self.base + "/approvals")
        with urllib.request.urlopen(request, timeout=10) as response:
            body = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
        self.assertIn("Approval Control Plane", body)

    def test_api_never_exposes_arbitrary_execution(self):
        approval = self.create_request()
        status, payload = self.call(
            "POST",
            f"/api/approvals/{approval['approval_id']}/approve",
            {"reason": "ok", "execute": "rm -rf /"},
            token=APPROVER_TOKEN,
            actor="alice",
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["approval"]["status"], "APPROVED")
        # The approval records state only; it contains no execution result.
        self.assertNotIn("stdout", payload)
        self.assertNotIn("executed", payload)


if __name__ == "__main__":
    unittest.main()
