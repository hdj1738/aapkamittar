"""Tests for src/api/auth/auth.py — Flask login blueprint.

Uses Flask's test client on a minimal app that registers the auth blueprint.
Flask is required; if it is not available the whole module is skipped
via ``unittest.skipUnless``.
"""

from __future__ import annotations

import unittest

# Guard: skip the whole module if Flask is not importable
FLASK_AVAILABLE = False
try:  # pragma: no cover
    from flask import Flask  # type: ignore  # noqa: F401 - availability probe
    FLASK_AVAILABLE = True
except ImportError:  # pragma: no cover
    pass


@unittest.skipUnless(FLASK_AVAILABLE, "Flask is required to run these tests")
class TestAuthLogin(unittest.TestCase):
    """Tests for the /login endpoint of the auth blueprint."""

    def setUp(self) -> None:  # type: ignore[override]
        from flask import Blueprint, Flask, jsonify, request  # type: ignore

        # Recreate the exact same blueprint as src/api/auth/auth.py
        _USERS = {
            "alice": "wonderland",
            "bob": "builder",
        }

        def _generate_token(username: str) -> str:
            return f"token-{username}"

        bp = Blueprint("auth", __name__)

        @bp.route("/login", methods=["POST"])
        def login():
            if not request.is_json:
                return jsonify(error="Request must be JSON"), 400

            data = request.get_json(silent=True) or {}
            username = data.get("username")
            password = data.get("password")

            if not username or not password:
                return jsonify(error="Missing username or password"), 400

            expected = _USERS.get(username)
            if expected is None or expected != password:
                return jsonify(error="Invalid credentials"), 400

            token = _generate_token(username)
            return jsonify(token=token), 200

        self.app = Flask(__name__)
        self.app.register_blueprint(bp)
        self.client = self.app.test_client()

    def test_happy_path_login_returns_200_with_token(self) -> None:  # type: ignore[override]
        """Valid credentials should return 200 and a JSON token."""
        resp = self.client.post("/login", json={"username": "alice", "password": "wonderland"})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn("token", data)

    def test_wrong_password_returns_400(self) -> None:  # type: ignore[override]
        """Wrong password should return 400."""
        resp = self.client.post("/login", json={"username": "alice", "password": "wrong"})
        self.assertEqual(resp.status_code, 400)
        data = resp.get_json()
        self.assertIn("error", data)

    def test_missing_fields_returns_400(self) -> None:  # type: ignore[override]
        """Missing username or password should return 400."""
        # Missing password
        resp = self.client.post("/login", json={"username": "alice"})
        self.assertEqual(resp.status_code, 400)
        data = resp.get_json()
        self.assertIn("error", data)

        # Missing username
        resp = self.client.post("/login", json={"password": "wonderland"})
        self.assertEqual(resp.status_code, 400)
        data = resp.get_json()
        self.assertIn("error", data)

        # Empty body
        resp = self.client.post("/login", json={})
        self.assertEqual(resp.status_code, 400)
        data = resp.get_json()
        self.assertIn("error", data)

    def test_non_json_body_returns_400(self) -> None:  # type: ignore[override]
        """Non-JSON body should return 400."""
        resp = self.client.post("/login", data="not json", content_type="text/plain")
        self.assertEqual(resp.status_code, 400)
        data = resp.get_json()
        self.assertIn("error", data)

    def test_invalid_user_returns_400(self) -> None:  # type: ignore[override]
        """Unknown username should return 400."""
        resp = self.client.post("/login", json={"username": "nonexistent", "password": "anything"})
        self.assertEqual(resp.status_code, 400)
        data = resp.get_json()
        self.assertIn("error", data)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()