#!/usr/bin/env python3
"""Tests for the MCP governance proxy launcher daemon.

The launcher uses macOS peer credentials (LOCAL_PEERCRED/LOCAL_PEERPID) and
temporary key material. These tests need no system service users.
"""

import base64
import contextlib
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

import cbor2

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "mcp_governance", "launcher")
)
from credential import generate_keypair, write_keys  # noqa: E402
from daemon import TrustedLauncher  # noqa: E402


class TestLauncherDaemon(unittest.TestCase):
    """Exercise the trusted launcher over a temporary Unix socket."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.socket_path = os.path.join(self.tmpdir.name, "launcher.sock")
        self.key_dir = os.path.join(self.tmpdir.name, "mcp_governance")
        os.makedirs(self.key_dir, exist_ok=True)

        private_bytes, public_bytes = generate_keypair()
        write_keys(self.key_dir, private_bytes, public_bytes)

        self.launcher = TrustedLauncher(
            socket_path=self.socket_path,
            key_dir=self.key_dir,
            uid_role_map={os.getuid(): "orchestrator"},
            default_ttl=900,
        )
        self.launcher_thread = threading.Thread(
            target=self.launcher.run, daemon=True
        )
        self.launcher_thread.start()

        # Wait until the socket ACCEPTS, not merely exists: the daemon binds
        # the file first and calls listen() after its group-ownership step, so
        # connecting in between raises ECONNREFUSED.
        deadline = time.time() + 5
        while time.time() < deadline:
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(1)
            try:
                probe.connect(self.socket_path)
            except OSError:
                probe.close()
                time.sleep(0.02)
                continue
            probe.close()
            return
        self.fail("launcher socket did not accept connections")

    def tearDown(self):
        self.launcher.stop()
        self.launcher_thread.join(timeout=2)
        self.tmpdir.cleanup()

    def _connect(self):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(3)
        client.connect(self.socket_path)
        return client

    def _send(self, client, message):
        payload = cbor2.dumps(message)
        client.sendall(struct.pack(">H", len(payload)) + payload)

    def _recv(self, client):
        length_bytes = client.recv(2)
        self.assertEqual(len(length_bytes), 2)
        length = struct.unpack(">H", length_bytes)[0]
        body = b""
        while len(body) < length:
            chunk = client.recv(length - len(body))
            if not chunk:
                break
            body += chunk
        self.assertEqual(len(body), length)
        return cbor2.loads(body)

    def _credential(self):
        client = self._connect()
        try:
            self._send(client, {"type": "issue_credential", "version": 1})
            response = self._recv(client)
            self.assertEqual(response["type"], "credential")
            self.assertEqual(response["version"], 1)
            self.assertIn("key_id", response)

            encoded = response["credential"]
            padding = 4 - (len(encoded) % 4)
            if padding != 4:
                encoded += "=" * padding
            credential = cbor2.loads(base64.urlsafe_b64decode(encoded))
            return credential
        finally:
            client.close()

    def test_launcher_starts_and_listens(self):
        self.assertTrue(os.path.exists(self.socket_path))
        mode = os.stat(self.socket_path).st_mode & 0o777
        self.assertEqual(mode, 0o660)

    def test_launcher_issues_credential(self):
        credential = self._credential()
        self.assertEqual(credential["role"], "orchestrator")
        self.assertEqual(credential["uid"], os.getuid())
        self.assertEqual(credential["pid"], os.getpid())
        self.assertEqual(len(bytes.fromhex(credential["signature"])), 64)

    def test_launcher_activates_session(self):
        credential = self._credential()
        client = self._connect()
        try:
            self._send(
                client,
                {
                    "type": "activate",
                    "version": 1,
                    "session_id": credential["session_id"],
                    "nonce": credential["nonce"],
                },
            )
            response = self._recv(client)
            self.assertEqual(response["type"], "activated")
        finally:
            client.close()

    def test_launcher_rejects_replay_activation(self):
        credential = self._credential()
        activation = {
            "type": "activate",
            "version": 1,
            "session_id": credential["session_id"],
            "nonce": credential["nonce"],
        }

        first = self._connect()
        try:
            self._send(first, activation)
            self.assertEqual(self._recv(first)["type"], "activated")
        finally:
            first.close()

        second = self._connect()
        try:
            self._send(second, activation)
            response = self._recv(second)
            self.assertEqual(response["type"], "error")
            self.assertEqual(response["code"], "ACTIVATION_FAILED")
        finally:
            second.close()

    def test_launcher_rejects_unknown_uid(self):
        self.launcher.uid_role_map = {}
        client = self._connect()
        try:
            # The daemon may reject and close the socket before the client
            # finishes sending (that IS the rejection); a broken pipe on send
            # is therefore an acceptable outcome, not a test failure.
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self._send(client, {"type": "issue_credential", "version": 1})
            response = self._recv(client)
            self.assertEqual(response["type"], "error")
            self.assertEqual(response["code"], "UNAUTHORIZED")
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
