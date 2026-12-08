"""Authentication API module.

This module provides a simple Flask Blueprint that exposes a `/login`
endpoint.  The endpoint accepts a JSON payload containing a
`username` and `password`, validates the credentials against a
hard‑coded user store, and returns a JSON response.

The implementation is intentionally minimal – it is sufficient for
unit tests that exercise the happy path and the failure path.
"""

from __future__ import annotations

from flask import Blueprint, jsonify, request

# A very small in‑memory user store.  In a real application this
# would be replaced by a database or an external authentication
# provider.
_USERS = {
    "alice": "wonderland",
    "bob": "builder",
}

# A simple token generator – in production you would use JWT or
# another secure mechanism.
def _generate_token(username: str) -> str:
    return f"token-{username}"  # pragma: no cover

bp = Blueprint("auth", __name__)

@bp.route("/login", methods=["POST"])
def login():
    """Authenticate a user.

    Expected JSON body:
        {
            "username": "<string>",
            "password": "<string>"
        }

    Returns:
        200 OK with a JSON body containing a ``token`` key on success.
        400 Bad Request with an ``error`` key on failure.
    """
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
