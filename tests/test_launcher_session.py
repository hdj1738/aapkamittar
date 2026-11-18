#!/usr/bin/env python3
"""Tests for the session registry module.

Tests session creation, authentication, consumption, revocation,
expiry, and concurrent access.
"""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mcp_governance"))
from launcher.session import SessionRegistry, Session


class TestSessionCreation(unittest.TestCase):
    """Test session creation."""

    def test_create_session_returns_session_id_nonce_issued_expires(self):
        registry = SessionRegistry()
        session_id, nonce, issued_at, expires_at = registry.create_session(
            uid=501, pid=12345, role="orchestrator", key_id="test-key"
        )
        self.assertIsInstance(session_id, str)
        self.assertEqual(len(session_id), 36)  # UUID4 format
        self.assertEqual(len(nonce), 32)
        self.assertIsInstance(issued_at, float)
        self.assertIsInstance(expires_at, float)
        self.assertGreater(expires_at, issued_at)

    def test_create_session_with_custom_ttl(self):
        registry = SessionRegistry(default_ttl=60.0)
        session_id, nonce, issued_at, expires_at = registry.create_session(
            uid=501, pid=12345, role="frontend_engineer", key_id="test-key", ttl=300.0
        )
        self.assertAlmostEqual(expires_at - issued_at, 300.0, delta=0.1)

    def test_create_session_creates_distinct_session_ids(self):
        registry = SessionRegistry()
        id1, _, _, _ = registry.create_session(uid=501, pid=12345, role="orchestrator", key_id="k1")
        session_id2, _, _, _ = registry.create_session(uid=502, pid=12346, role="qa_engineer", key_id="k2")
        self.assertNotEqual(id1, session_id2)


class TestSessionActivation(unittest.TestCase):
    """Test session activation (nonce consumption)."""

    def test_activate_session_success(self):
        registry = SessionRegistry()
        session_id, nonce, _, _ = registry.create_session(
            uid=501, pid=12345, role="orchestrator", key_id="test-key"
        )
        success, msg = registry.activate_session(
            session_id=session_id,
            presented_nonce=nonce,
            presented_uid=501,
            presented_pid=12345,
        )
        self.assertTrue(success)
        self.assertEqual(msg, "success")

    def test_activate_session_wrong_nonce(self):
        registry = SessionRegistry()
        session_id, nonce, _, _ = registry.create_session(
            uid=501, pid=12345, role="orchestrator", key_id="test-key"
        )
        success, msg = registry.activate_session(
            session_id=session_id,
            presented_nonce=b"\x02" * 32,
            presented_uid=501,
            presented_pid=12345,
        )
        self.assertFalse(success)
        self.assertEqual(msg, "nonce mismatch")

    def test_activate_session_wrong_uid(self):
        registry = SessionRegistry()
        session_id, nonce, _, _ = registry.create_session(
            uid=501, pid=12345, role="orchestrator", key_id="test-key"
        )
        success, msg = registry.activate_session(
            session_id=session_id,
            presented_nonce=nonce,
            presented_uid=999,
            presented_pid=12345,
        )
        self.assertFalse(success)
        self.assertEqual(msg, "UID/PID mismatch")

    def test_activate_session_wrong_pid(self):
        registry = SessionRegistry()
        session_id, nonce, _, _ = registry.create_session(
            uid=501, pid=12345, role="orchestrator", key_id="test-key"
        )
        success, msg = registry.activate_session(
            session_id=session_id,
            presented_nonce=nonce,
            presented_uid=501,
            presented_pid=99999,
        )
        self.assertFalse(success)
        self.assertEqual(msg, "UID/PID mismatch")

    def test_activate_session_nonexistent_session(self):
        registry = SessionRegistry()
        success, msg = registry.activate_session(
            session_id="nonexistent-session",
            presented_nonce=b"\x01" * 32,
            presented_uid=501,
            presented_pid=12345,
        )
        self.assertFalse(success)
        self.assertEqual(msg, "invalid or unknown session")

    def test_activate_session_single_use(self):
        registry = SessionRegistry()
        session_id, nonce, _, _ = registry.create_session(
            uid=501, pid=12345, role="orchestrator", key_id="test-key"
        )
        # First activation succeeds
        success1, msg1 = registry.activate_session(
            session_id=session_id, presented_nonce=nonce, presented_uid=501, presented_pid=12345
        )
        self.assertTrue(success1)
        # Second activation with same nonce fails
        success2, msg2 = registry.activate_session(
            session_id=session_id,
            presented_nonce=nonce,
            presented_uid=501,
            presented_pid=12345,
        )
        self.assertFalse(success2)
        self.assertEqual(msg2, "nonce already consumed")

    def test_expired_session(self):
        registry = SessionRegistry(default_ttl=-1)  # Already expired
        session_id, nonce, _, _ = registry.create_session(
            uid=501, pid=12345, role="orchestrator", key_id="test-key"
        )
        success, msg = registry.activate_session(
            session_id=session_id,
            presented_nonce=nonce,
            presented_uid=501,
            presented_pid=12345,
        )
        self.assertFalse(success)
        self.assertEqual(msg, "session expired")

    def test_concurrent_activation_single_success(self):
        import threading

        registry = SessionRegistry()
        session_id, nonce, _, _ = registry.create_session(
            uid=501, pid=12345, role="orchestrator", key_id="test-key"
        )

        results = []
        errors = []

        def attempt_activation():
            try:
                success, msg = registry.activate_session(
                    session_id=session_id,
                    presented_nonce=nonce,
                    presented_uid=501,
                    presented_pid=12345,
                )
                results.append((success, msg))
            except Exception as e:
                errors.append(str(e))

        threads = [threading.Thread(target=attempt_activation) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        successes = sum(1 for s, _ in results if s)
        failures = sum(1 for s, _ in results if not s)
        self.assertEqual(successes, 1, f"Expected exactly 1 success, got {successes}")
        self.assertEqual(failures, 9, f"Expected exactly 9 failures, got {failures}")
        self.assertEqual(len(errors), 0, f"Unexpected errors: {errors}")


class TestSessionRevocation(unittest.TestCase):
    """Test session revocation."""

    def test_revoke_session(self):
        registry = SessionRegistry()
        session_id, nonce, _, _ = registry.create_session(
            uid=501, pid=12345, role="orchestrator", key_id="test-key"
        )
        # Session is active before revocation
        success, _ = registry.activate_session(
            session_id=session_id, presented_nonce=nonce, presented_uid=501, presented_pid=12345
        )
        self.assertTrue(success)

        # Revoke it
        revoked = registry.revoke_session(session_id)
        self.assertTrue(revoked)

        # Revoked session cannot be activated
        success, msg = registry.activate_session(
            session_id=session_id, presented_nonce=nonce, presented_uid=501, presented_pid=12345
        )
        self.assertFalse(success)
        self.assertEqual(msg, "nonce already consumed")


if __name__ == "__main__":
    unittest.main()