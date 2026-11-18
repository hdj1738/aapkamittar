#!/usr/bin/env python3
"""Tests for proxy-side authentication (tests/test_proxy_auth.py).

Tests that the proxy correctly authenticates with the trusted launcher,
validates credentials, and rejects spoofing attempts.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mcp_governance"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mcp_governance", "launcher"))
from credential import CredentialManager, generate_keypair, write_keys, AgentCredential
from proxy.auth import ProxyAuth


class TestCredentialClass(unittest.TestCase):
    """Test the AgentCredential dataclass."""

    def test_credential_serialization(self):
        cred = AgentCredential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            issued_at=1000000,
            expires_at=1000900,
            key_id="sha256:test",
            signature=b"\x02" * 32,
        )
        cbor_bytes = cred.to_cbor_with_sig()
        restored = AgentCredential.from_cbor(cbor_bytes)
        self.assertEqual(restored.role, cred.role)
        self.assertEqual(restored.uid, cred.uid)
        self.assertEqual(restored.pid, cred.pid)
        self.assertEqual(restored.session_id, cred.session_id)
        self.assertEqual(restored.nonce, cred.nonce)
        self.assertEqual(restored.issued_at, cred.issued_at)
        self.assertEqual(restored.expires_at, cred.expires_at)
        self.assertEqual(restored.key_id, cred.key_id)
        self.assertEqual(restored.signature, cred.signature)

    def test_credential_to_dict(self):
        cred = AgentCredential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            issued_at=1000000,
            expires_at=1000900,
            key_id="sha256:test",
            signature=b"\x02" * 32,
        )
        result = cred.to_dict()
        self.assertEqual(result["role"], "orchestrator")
        self.assertEqual(result["uid"], 501)
        self.assertEqual(result["pid"], 12345)
        self.assertEqual(result["session_id"], "test-session")
        self.assertEqual(result["nonce"], "01" * 32)


class TestProxyAuth(unittest.TestCase):
    """Test proxy-side authentication."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmpdir_path = self.tmpdir.name
        self.key_dir = os.path.join(self.tmpdir.name, "mcp_governance")
        os.makedirs(self.key_dir, exist_ok=True)

        self.private_key_path = os.path.join(self.key_dir, "launcher.key")
        self.public_key_path = os.path.join(self.key_dir, "launcher.pub")

        private_bytes, public_bytes = generate_keypair()
        write_keys(self.key_dir, private_bytes, public_bytes)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_proxy_auth_loads_public_key(self):
        auth = ProxyAuth(
            launcher_socket="/tmp/test.sock",
            public_key_path=self.public_key_path,
        )
        self.assertIsNotNone(auth.public_key)

    def test_proxy_auth_raises_on_missing_public_key(self):
        auth = ProxyAuth(
            launcher_socket="/tmp/test.sock",
            public_key_path="/nonexistent/path/launcher.pub",
        )
        with self.assertRaises(RuntimeError):
            auth.authenticate()

    def test_credential_manager_sign_and_verify(self):
        cm = CredentialManager(
            private_key_path=self.private_key_path,
            public_key_path=self.public_key_path,
        )

        cred = cm.create_credential(
            role="frontend_engineer",
            uid=502,
            pid=99999,
            session_id="test-session-123",
            nonce=b"\x02" * 32,
            ttl=900,
        )

        valid, msg = cm.verify_credential_full(cred)
        self.assertTrue(valid, msg)

    def test_credential_manager_rejects_wrong_key(self):
        cm = CredentialManager(
            private_key_path=self.private_key_path,
            public_key_path=self.public_key_path,
        )

        cred = cm.create_credential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            ttl=900,
        )

        cred.role = "qa_engineer"
        valid, msg = cm.verify_credential_full(cred)
        self.assertFalse(valid)
        self.assertIn("invalid signature", msg.lower())

    def test_credential_manager_rejects_expired(self):
        cm = CredentialManager(
            private_key_path=self.private_key_path,
            public_key_path=self.public_key_path,
        )

        cred = cm.create_credential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            ttl=-1,
        )
        valid, msg = cm.verify_credential_full(cred)
        self.assertFalse(valid)
        self.assertEqual(msg, "credential expired")


if __name__ == "__main__":
    unittest.main()