#!/usr/bin/env python3
"""Tests for MCP governance credential signing and verification.

These tests verify the credential module works correctly with
temporary keys, without requiring any system configuration.
"""

import json
import os
import hashlib
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mcp_governance", "launcher"))
from credential import (
    AgentCredential,
    CredentialManager,
    generate_keypair,
    write_keys,
    compute_key_id,
)


class TestCredentialGeneration(unittest.TestCase):
    """Test Ed25519 keypair generation."""

    def test_generate_keypair_produces_valid_keys(self):
        private_bytes, public_bytes = generate_keypair()
        self.assertEqual(len(private_bytes), 32)
        self.assertEqual(len(public_bytes), 32)

    def test_write_keys_creates_files_with_correct_permissions(self):
        import tempfile
        import stat

        with tempfile.TemporaryDirectory() as tmpdir:
            private_bytes, public_bytes = generate_keypair()
            write_keys(tmpdir, private_bytes, public_bytes)

            private_path = os.path.join(tmpdir, "launcher.key")
            public_path = os.path.join(tmpdir, "launcher.pub")

            self.assertTrue(os.path.exists(private_path))
            self.assertTrue(os.path.exists(public_path))

            private_mode = os.stat(private_path).st_mode & 0o777
            public_mode = os.stat(public_path).st_mode & 0o777
            self.assertEqual(private_mode, 0o600)
            self.assertEqual(public_mode, 0o644)


class TestCredentialCreation(unittest.TestCase):
    """Test credential creation and serialization."""

    def setUp(self):
        self.credential = AgentCredential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session-123",
            nonce=b"\x01" * 32,
            issued_at=1000000,
            expires_at=1000000 + 900,
            key_id="sha256:testkey",
            signature=b"\x02" * 32,
        )

    def test_credential_to_dict(self):
        result = self.credential.to_dict()
        self.assertEqual(result["role"], "orchestrator")
        self.assertEqual(result["uid"], 501)
        self.assertEqual(result["pid"], 12345)
        self.assertEqual(result["session_id"], "test-session-123")
        self.assertEqual(result["nonce"], "01" * 32)
        self.assertEqual(result["issued_at"], 1000000)
        self.assertEqual(result["expires_at"], 1000900)
        self.assertEqual(result["key_id"], "sha256:testkey")
        self.assertEqual(result["signature"], "02" * 32)

    def test_credential_roundtrip(self):
        original = AgentCredential(
            role="frontend_engineer",
            uid=502,
            pid=99999,
            session_id="session-abc",
            nonce=b"\x02" * 32,
            issued_at=1000000,
            expires_at=1000900,
            key_id="sha256:test",
            signature=b"\x02" * 32,
        )
        cbor_bytes = original.to_cbor_with_sig()
        restored = AgentCredential.from_cbor(cbor_bytes)
        self.assertEqual(restored.role, original.role)
        self.assertEqual(restored.uid, original.uid)
        self.assertEqual(restored.pid, original.pid)
        self.assertEqual(restored.session_id, original.session_id)
        self.assertEqual(restored.nonce, original.nonce)
        self.assertEqual(restored.issued_at, original.issued_at)
        self.assertEqual(restored.expires_at, original.expires_at)
        self.assertEqual(restored.key_id, original.key_id)
        self.assertEqual(restored.signature, original.signature)


class TestCredentialManager(unittest.TestCase):
    """Test credential signing and verification."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.private_key_path = os.path.join(self.tmpdir.name, "launcher.key")
        self.public_key_path = os.path.join(self.tmpdir.name, "launcher.pub")

        from credential import generate_keypair, write_keys
        private_bytes, public_bytes = generate_keypair()
        write_keys(self.tmpdir.name, private_bytes, public_bytes)

        self.cm = CredentialManager(
            private_key_path=self.private_key_path,
            public_key_path=self.public_key_path,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_sign_and_verify_credential(self):
        cred = self.cm.create_credential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            ttl=900,
        )
        valid, msg = self.cm.verify_credential_full(cred)
        self.assertTrue(valid, msg)

    def test_verify_wrong_signature_fails(self):
        cred = self.cm.create_credential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            ttl=900,
        )
        # Tamper with signature
        cred.signature = bytes([0] * 64)
        valid, msg = self.cm.verify_credential_full(cred)
        self.assertFalse(valid)
        self.assertEqual(msg, "invalid signature")

    def test_verify_wrong_key_id_fails(self):
        cred = self.cm.create_credential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            ttl=900,
        )
        # Change key_id to something that doesn't match
        cred.key_id = "sha256:wrongkey"
        valid, msg = self.cm.verify_credential_full(cred)
        self.assertFalse(valid)
        self.assertIn("key_id mismatch", msg)

    def test_verify_expired_credential_fails(self):
        cred = self.cm.create_credential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            ttl=-1,  # Already expired
        )
        valid, msg = self.cm.verify_credential_full(cred)
        self.assertFalse(valid)
        self.assertEqual(msg, "credential expired")

    def test_credential_binds_to_uid_and_pid(self):
        cred = self.cm.create_credential(
            role="orchestrator",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            ttl=900,
        )
        valid, _ = self.cm.verify_credential_full(cred)
        self.assertTrue(valid)

        # Change UID - should fail
        cred.uid = 999
        valid, msg = self.cm.verify_credential_full(cred)
        self.assertFalse(valid)

        # Change PID - should fail
        cred.uid = 501
        cred.pid = 99999
        valid, msg = self.cm.verify_credential_full(cred)
        self.assertFalse(valid)

    def test_verify_invalid_role(self):
        cred = self.cm.create_credential(
            role="invalid_role",
            uid=501,
            pid=12345,
            session_id="test-session",
            nonce=b"\x01" * 32,
            ttl=900,
        )
        valid, msg = self.cm.verify_credential_full(cred)
        self.assertFalse(valid)
        self.assertIn("invalid role", msg.lower())


class TestKeyIdComputation(unittest.TestCase):
    """Test key ID computation from public key bytes."""

    def test_compute_key_id_is_deterministic(self):
        key_bytes = b"\x01" * 32
        key_id_1 = compute_key_id(key_bytes)
        key_id_2 = compute_key_id(key_bytes)
        self.assertEqual(key_id_1, key_id_2)
        self.assertEqual(key_id_1, "sha256:" + hashlib.sha256(key_bytes).hexdigest())

    def test_different_keys_have_different_ids(self):
        key1 = b"\x01" * 32
        key2 = b"\x02" * 32
        id1 = compute_key_id(key1)
        id2 = compute_key_id(key2)
        self.assertNotEqual(id1, id2)


if __name__ == "__main__":
    import hashlib
    unittest.main()