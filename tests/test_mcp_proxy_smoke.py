#!/usr/bin/env python3
"""Smoke tests for the MCP governance proxy with the trusted launcher."""

import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MCP_GOVERNANCE = os.path.join(PROJECT_ROOT, "mcp_governance")
LAUNCHER = os.path.join(MCP_GOVERNANCE, "launcher")
PROXY = os.path.join(MCP_GOVERNANCE, "mcp_proxy.py")

sys.path.insert(0, MCP_GOVERNANCE)
sys.path.insert(0, LAUNCHER)

from credential import generate_keypair, write_keys  # noqa: E402
from daemon import TrustedLauncher  # noqa: E402


class MCPProxySmokeTest(unittest.TestCase):
    """Verify the proxy starts, forwards lifecycle, and enforces permissions."""

    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.socket_path = os.path.join(cls.tmpdir.name, "launcher.sock")
        cls.key_dir = os.path.join(cls.tmpdir.name, "mcp_governance")
        os.makedirs(cls.key_dir, exist_ok=True)

        private_bytes, public_bytes = generate_keypair()
        write_keys(cls.key_dir, private_bytes, public_bytes)

        cls.launcher = TrustedLauncher(
            socket_path=cls.socket_path,
            key_dir=cls.key_dir,
            uid_role_map={os.getuid(): "frontend_engineer"},
            default_ttl=900,
        )
        cls.launcher_thread = threading.Thread(
            target=cls.launcher.run, daemon=True
        )
        cls.launcher_thread.start()

        # Wait until the socket ACCEPTS, not merely exists: the daemon binds
        # the file first and calls listen() after its group-ownership step, so
        # connecting in between raises ECONNREFUSED.
        deadline = time.time() + 5
        while time.time() < deadline:
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(1)
            try:
                probe.connect(cls.socket_path)
            except OSError:
                probe.close()
                time.sleep(0.02)
                continue
            probe.close()
            return
        raise RuntimeError("launcher socket did not accept connections")

    @classmethod
    def tearDownClass(cls):
        cls.launcher.stop()
        cls.launcher_thread.join(timeout=2)
        cls.tmpdir.cleanup()

    def setUp(self):
        self.env = os.environ.copy()
        self.env.pop("MCP_TEST_MODE", None)
        self.env["WORKSPACE_ROOT"] = PROJECT_ROOT
        self.env["MCP_LAUNCHER_SOCKET"] = self.socket_path
        self.env["MCP_LAUNCHER_PUBLIC_KEY"] = os.path.join(
            self.key_dir, "launcher.pub"
        )
        self.proc = None

    def _start_proxy(self, env=None):
        self.proc = subprocess.Popen(
            [sys.executable, PROXY],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=PROJECT_ROOT,
            env=env or self.env,
            bufsize=0,
        )

    def _send(self, msg):
        payload = json.dumps(msg).encode()
        header = f"Content-Length: {len(payload)}\r\n\r\n".encode()
        self.proc.stdin.write(header + payload)
        self.proc.stdin.flush()

    def _read(self, timeout=5):
        if self.proc is None or self.proc.stdout is None:
            return None

        length = None
        while True:
            ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
            if not ready:
                return None
            line = self.proc.stdout.readline()
            if not line:
                return None
            stripped = line.strip()
            if not stripped:
                break
            if stripped.lower().startswith(b"content-length:"):
                length = int(stripped.split(b":", 1)[1].strip())

        if length is None or length <= 0:
            return None
        body = self.proc.stdout.read(length)
        if len(body) < length:
            return None
        return json.loads(body.decode())

    def tearDown(self):
        if self.proc is not None:
            for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                try:
                    if stream:
                        stream.close()
                except Exception:
                    pass
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
                self.proc.wait(timeout=2)

    def test_initialize_forwarded(self):
        self._start_proxy()
        self._send(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        )
        resp = self._read()
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)
        self.assertEqual(resp["jsonrpc"], "2.0")
        self.assertEqual(resp["id"], 1)

    def test_tools_list_forwarded(self):
        self._start_proxy()
        self._send(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        resp = self._read()
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)
        self.assertIn("tools", resp["result"])
        self.assertGreater(len(resp["result"]["tools"]), 0)

    def test_allowed_operation_reaches_server(self):
        self._start_proxy()
        self._send(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        )
        self.assertIsNotNone(self._read())
        self._send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "files.read",
                    "arguments": {"path": "test.txt"},
                },
            }
        )
        resp = self._read()
        self.assertIsNotNone(resp)
        self.assertIn("result", resp, f"Allowed operation was denied: {resp}")

    def test_denied_operation_never_reaches_server(self):
        self._start_proxy()
        self._send(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        )
        self.assertIsNotNone(self._read())
        self._send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "files.write",
                    "arguments": {"path": "test.txt"},
                },
            }
        )
        resp = self._read()
        self.assertIsNotNone(resp)
        self.assertIn("error", resp, f"Denied operation was allowed: {resp}")
        self.assertEqual(resp["error"]["code"], -32001)

    def test_unknown_agent_denied(self):
        """A proxy without launcher credentials fails closed."""
        env = self.env.copy()
        env.pop("MCP_LAUNCHER_SOCKET", None)
        env.pop("MCP_LAUNCHER_PUBLIC_KEY", None)
        env["MCP_LAUNCHER_SOCKET"] = os.path.join(
            self.tmpdir.name, "does-not-exist.sock"
        )
        env["MCP_LAUNCHER_PUBLIC_KEY"] = os.path.join(
            self.tmpdir.name, "does-not-exist.pub"
        )
        self._start_proxy(env=env)
        self._send(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        )
        resp = self._read()
        self.assertIsNotNone(resp)
        self.assertIn("error", resp)


if __name__ == "__main__":
    unittest.main()
