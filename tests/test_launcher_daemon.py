#!/usr/bin/env python3
"""Tests for the MCP governance proxy launcher daemon.

Tests the launcher's ability to:
- Accept connections over Unix domain socket
- Read peer credentials via LOCAL_PEERCRED/LOCAL_PEERPID
- Issue signed credentials to authenticated agents
- Validate caller identity via UID allowlist
- Handle spoofing attempts gracefully

Tests use temporary Unix sockets and temporary key material.
No system-level privileges or OS user configuration required.
"""

import base64
import cbor2
import json
import os
import secrets
import socket
import struct
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mcp_governance", "launcher"))
from daemon import TrustedLauncher
from credential import generate_keypair, write_keys


class TestLauncherDaemon(unittest.TestCase):
    """Test the trusted launch daemon."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.socket_path = os.path.join(self.tmpdir.name, "launcher.sock")
        self.key_dir = os.path.join(self.tmpdir.name, "mcp_governance")
        os.makedirs(self.key_dir, exist_ok=True)

        # Generate test keypair
        private_bytes, public_bytes = generate_keypair()
        write_keys(self.key_dir, private_bytes, public_bytes)

        # UID->role mapping for test workers
        self.uid_role_map = {
            501: "orchestrator",
            502: "frontend_engineer",
            503: "qa_engineer",
        }

        self.launcher = TrustedLauncher(
            socket_path=self.socket_path,
            key_dir=self.key_dir,
            uid_role_map=self.uid_role_map,
            default_ttl=900,
        )
        # Start launcher in a daemon thread (run() calls setup_socket internally)
        self.launcher_thread = threading.Thread(target=self.launcher.run, daemon=True)
        self.launcher_thread.start()
        import time
        time.sleep(0.2)  # Give the launcher thread time to start accepting

    def tearDown(self):
        self.launcher.stop()
        self.tmpdir.cleanup()

    def test_launcher_starts_and_listens(self):
        """Test that the launcher starts and listens on the socket."""
        self.assertTrue(os.path.exists(self.socket_path))
        import stat
        mode = os.stat(self.socket_path).st_mode & 0o777
        self.assertEqual(mode, 0o660)

    def test_launcher_issues_credential(self):
        """Test that the launcher issues a credential to a connecting client."""
        client_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client_sock.connect(self.socket_path)

        import cbor2
        request = cbor2.dumps({"type": "issue_credential", "version": 1})
        header = struct.pack(">H", len(payload))
        client_sock.sendall(header + payload)

        length_bytes = client_sock.recv(2)
        self.assertTrue(length_bytes)
        length = struct.unpack(">H", length_bytes)[0]
        response_data = b""
        while len(response_data) < length:
            chunk = client_sock.recv(length - len(response_data))
            if not chunk:
                break
            response_data += chunk
        response = cbor2.loads(response_data)

        self.assertEqual(response["type"], "credential")
        self.assertEqual(response["version"], 1)
        self.assertIn("credential", response)
        self.assertIn("key_id", response)

        # Verify credential contents
        cred_b64 = response["credential"]
        padding = 4 - (len(cred_b64) % 4)
        if padding != 4:
            cred_b64 += "=" * padding
        cred_data = base64.urlsafe_b64decode(cred_b64)
        cred = cbor2.loads(cbor_data)

        self.assertEqual(cred["role"], "orchestrator")
        self.assertEqual(cred["uid"], 501)
        self.assertEqual(cred["pid"], client_sock.getsockopt(socket.SOL_LOCAL, 2, 4)[0])
        self.assertEqual(len(cred["signature"]), 64)

        client_sock.close()

    def test_launcher_rejects_unknown_uid(self):
        """Test that the launcher rejects connections from unknown UIDs."""
        self.launcher.setup_socket()
        self.launcher.server_socket.listen(1)

        client_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client_sock.connect(self.socket_path)

        import cbor2
        payload = cbor2.dumps({"type": "issue_credential", "version": 1})
        header = struct.pack(">H", len(payload))
        client_sock.sendall(header + payload)

        length_bytes = client_sock.recv(2)
        length = struct.unpack(">H", length_bytes)[0]
        response_data = b""
        while len(response_data) < length:
            chunk = client_sock.recv(length - len(response_data))
            if not chunk:
                break
            response_data += chunk
        response = cbor2.loads(response_data)

        self.assertEqual(response["type"], "error")
        self.assertEqual(response["code"], "UNAUTHORIZED")

        client_sock.close()

    def test_launcher_activates_session(self):
        """Test that the launcher activates a session after credential issuance."""
        self.launcher.setup_socket()
        self.launcher.server_socket.listen(1)

        client_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client_sock.connect(self.socket_path)

        import cbor2
        import base64

        # Request credential
        payload = cbor2.dumps({"type": "issue_credential", "version": 1})
        header = struct.pack(">H", len(payload))
        client_sock.sendall(header + payload)

        length_bytes = client_sock.recv(2)
        length = struct.unpack(">H", length_bytes)[0]
        response_data = b""
        while len(response_data) < length:
            chunk = client_sock.recv(length - len(response_data))
            if not chunk:
                break
            response_data += chunk
        response = cbor2.loads(response_data)
        self.assertEqual(response["type"], "credential")

        cred_b64 = response["credential"]
        padding = 4 - (len(cred_b64) % 4)
        if padding != 4:
            cred_b64 += "=" * padding
        cred_data = base64.urlsafe_b64decode(cred_b64)
        cred = cbor2.loads(cbor_data)

        # Activate session
        activate_request = {
            "type": "activate",
            "version": 1,
            "session_id": cred["session_id"],
            "nonce": cred["nonce"],
        }
        activate_payload = cbor2.dumps(activate_request)
        activate_header = struct.pack(">H", len(activate_payload))
        client_sock.sendall(activate_header + activate_payload)

        length_bytes = client_sock.recv(2)
        length = struct.unpack(">H", length_bytes)[0]
        resp_data = b""
        while len(resp_data) < length:
            chunk = client_sock.recv(length - len(resp_data))
            if not chunk:
                break
            resp_data += chunk
        resp = cbor2.loads(resp_data)

        self.assertEqual(resp["type"], "activated")

        client_sock.close()

    def test_launcher_rejects_replay_activation(self):
        """Test that the launcher rejects replayed activation attempts."""
        self.launcher.setup_socket()
        self.launcher.server_socket.listen(1)

        client_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client_sock.connect(self.socket_path)

        import cbor2
        import base64

        # Issue credential
        payload = cbor2.dumps({"type": "issue_credential", "version": 1})
        header = struct.pack(">H", len(payload))
        client_sock.sendall(header + payload)

        length_bytes = client_sock.recv(2)
        length = struct.unpack(">H", length_bytes)[0]
        response_data = b""
        while len(response_data) < length:
            chunk = client_sock.recv(length - len(response_data))
            if not chunk:
                break
            response_data += chunk
        response = cbor2.loads(response_data)
        self.assertEqual(response["type"], "credential")

        cred_b64 = response["credential"]
        padding = 4 - (len(cred_b64) % 4)
        if padding != 4:
            cred_b64 += "=" * padding
        cbor_data = base64.urlsafe_b64decode(cred_b64)
        cred = cbor2.loads(cbor_data)

        # First activation should succeed
        activate_request = {
            "type": "activate",
            "version": 1,
            "session_id": cred["session_id"],
            "nonce": cred["nonce"],
        }
        activate_payload = cbor2.dumps(activate_request)
        activate_header = struct.pack(">H", len(activate_payload))
        client_sock.sendall(activate_header + activate_payload)

        length_bytes = client_sock.recv(2)
        length = struct.unpack(">H", length_bytes)[0]
        resp_data = b""
        while len(resp_data) < length:
            chunk = client_sock.recv(length - len(resp_data))
            if not chunk:
                break
            resp_data += chunk
        resp = cbor2.loads(resp_data)
        self.assertEqual(resp["type"], "activated")

        # Second activation with same nonce should fail
        client_sock.sendall(activate_header + activate_payload)
        length_bytes = client_sock.recv(2)
        length = struct.unpack(">H", length_bytes)[0]
        resp_data = b""
        while len(resp_data) < length:
            chunk = client_sock.recv(length - len(resp_data))
            if not chunk:
                break
            resp_data += chunk
        resp = cbor2.loads(resp_data)
        self.assertEqual(resp["type"], "error")
        self.assertEqual(resp["code"], "ACTIVATION_FAILED")

        client_sock.close()

    def test_launcher_rejects_unknown_uid(self):
        """Test that the launcher rejects connections from unknown UIDs."""
        self.launcher.setup_socket()
        self.launcher.server_socket.listen(1)

        client_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client_sock.connect(self.socket_path)

        import cbor2
        payload = cbor2.dumps({"type": "issue_credential", "version": 1})
        header = struct.pack(">H", len(payload))
        client_sock.sendall(header + payload)

        length_bytes = client_sock.recv(2)
        length = struct.unpack(">H", length_bytes)[0]
        response_data = b""
        while len(response_data) < length:
            chunk = client_sock.recv(length - len(response_data))
            if not chunk:
                break
            response_data += chunk
        response = cbor2.loads(response_data)

        self.assertEqual(response["type"], "error")
        self.assertEqual(response["code"], "UNAUTHORIZED")

        client_sock.close()


if __name__ == "__main__":
    unittest.main()