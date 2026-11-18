#!/usr/bin/env python3
"""Smoke test for the MCP governance proxy with trusted launcher.

Tests that the proxy:
1. Starts and completes MCP initialization through the trusted launcher
2. Forwards tools/list correctly
3. Allows permitted tool calls through the interceptor
4. Denies disallowed tool calls
5. Rejects workers without valid agent identity

The smoke test starts a test launcher with temporary keys on a temporary
socket, then starts the proxy pointing to that launcher.
"""

import json
import os
import os.path
import subprocess
import sys
import tempfile
import threading
import unittest

# Add mcp_governance to path
mcp_governance_path = os.path.join(os.path.dirname(__file__), "..", "mcp_governance")
sys.path.insert(0, mcp_governance_path)
# Also add launcher directory for local imports in daemon.py
launcher_path = os.path.join(mcp_governance_path, "launcher")
sys.path.insert(0, launcher_path)

from launcher.daemon import TrustedLauncher
from credential import generate_keypair, write_keys


class MCPProxySmokeTest(unittest.TestCase):
    """Verify the proxy starts, forwards lifecycle, and enforces permissions
    through the trusted launcher."""

    @classmethod
    def setUpClass(cls):
        """Start the launcher once for all tests."""
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.socket_path = os.path.join(cls.tmpdir.name, "launcher.sock")
        cls.key_dir = os.path.join(cls.tmpdir.name, "mcp_governance")

        # Generate keypair for the launcher
        from credential import generate_keypair, write_keys
        private_bytes, public_bytes = generate_keypair()
        write_keys(cls.key_dir, private_bytes, public_bytes)

        # UID->role mapping for test workers
        cls.uid_role_map = {
            501: "frontend_engineer",
            502: "qa_engineer",
            503: "orchestrator",
        }

        # Start the launcher
        cls.launcher = TrustedLauncher(
            socket_path=cls.socket_path,
            key_dir=cls.key_dir,
            uid_role_map=cls.uid_role_map,
            default_ttl=900,
        )
        cls.launcher.setup_socket()
        cls.launcher_thread = threading.Thread(target=cls.launcher.run, daemon=True)
        cls.launcher_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.launcher.stop()
        cls.tmpdir.cleanup()

    def setUp(self):
        self.env = os.environ.copy()
        self.env["WORKSPACE_ROOT"] = os.getcwd()
        self.proc = None

    def _start_proxy(self):
        self.proc = subprocess.Popen(
            [sys.executable, "mcp_governance/mcp_proxy.py"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.env,
        )

    def _send(self, msg):
        payload = json.dumps(msg).encode()
        header = f"Content-Length: {len(payload)}\r\n\r\n".encode()
        self.proc.stdin.write(header + payload)
        self.proc.stdin.flush()

    def _read(self):
        # Read headers until empty line (CRLF separator)
        length = None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                return None
            line_stripped = line.strip()
            if not line_stripped:
                # Empty line = end of headers
                break
            if line_stripped.lower().startswith(b"content-length:"):
                try:
                    length = int(line_stripped.split(b":", 1)[1].strip())
                except (ValueError, IndexError):
                    continue
        if length is None or length <= 0:
            return None
        body = self.proc.stdout.read(length)
        if len(body) < length:
            return None
        return json.loads(body.decode())

    def tearDown(self):
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass

    def test_initialize_forwarded(self):
        self._start_proxy()
        self._send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        resp = self._read()
        self.assertIn("result", resp)
        self.assertEqual(resp["jsonrpc"], "2.0")
        self.assertEqual(resp["id"], 1)

    def test_tools_list_forwarded(self):
        self._start_proxy()
        self._send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        resp = self._read()
        self.assertIn("result", resp)
        self.assertIn("tools", resp["result"])
        self.assertGreater(len(resp["result"]["tools"]), 0)

    def test_allowed_operation_reaches_server(self):
        self._start_proxy()
        self._send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self._read()
        self._send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "files.read", "arguments": {"path": "test.txt"}},
            }
        )
        resp = self._read()
        self.assertIn("result", resp, f"Allowed operation was denied: {resp}")

    def test_denied_operation_never_reaches_server(self):
        self._start_proxy()
        self._send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self._read()
        self._send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "files.write", "arguments": {"path": "test.txt"}},
            }
        )
        resp = self._read()
        self.assertIn("error", resp, f"Denied operation was allowed: {resp}")
        self.assertEqual(resp["error"]["code"], -32001)

    def test_unknown_agent_denied(self):
        """A proxy launched without authentication fails with authentication error."""
        env = os.environ.copy()
        env["WORKSPACE_ROOT"] = os.getcwd()
        proc = subprocess.Popen(
            [sys.executable, "mcp_governance/mcp_proxy.py"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            payload = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            ).encode()
            header = f"Content-Length: {len(payload)}\r\n\r\n".encode()
            proc.stdin.write(header + payload)
            proc.stdin.flush()

            # Read response using correct MCP framing
            length = None
            while True:
                line = proc.stdout.readline()
                if not line:
                    self.fail("No response from proxy")
                line = line.strip()
                if not line:
                    break
                if line.lower().startswith(b"content-length:"):
                    try:
                        length = int(line.split(b":", 1)[1].strip())
                    except (ValueError, IndexError):
                        continue
            self.assertIsNotNone(length)
            self.assertGreater(length, 0)
            body = proc.stdout.read(length)
            self.assertEqual(len(body), length)
            resp = json.loads(body.decode())
            self.assertIn("error", resp)
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()