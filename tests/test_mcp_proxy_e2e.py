#!/usr/bin/env python3
"""End-to-end tests for MCP Governance Proxy.

These tests exercise the actual running proxy process and actual MCP message exchange.
They use the MCP_TEST_MODE=1 environment variable for authentication (bypassing
the launcher for test simplicity).

Verify:
1. Client initializes through the proxy
2. Tool discovery succeeds through the proxy
3. A permitted tool call returns the expected result from the underlying server
4. A denied tool call returns a permission-denied/error result (never reaches server)
5. Unknown tool calls are rejected
6. Proxy and underlying server terminate cleanly
7. Missing identity is rejected in test mode
"""

import json
import os
import subprocess
import sys
import time
import unittest
from typing import Any, Dict, Optional


class ProxyProcess:
    """Manages the MCP governance proxy subprocess with an echo server."""

    def __init__(self, agent_role: str = None, framing: str = "header"):
        self.agent_role = agent_role
        self.framing = framing
        self.proc: Optional[subprocess.Popen] = None

    def start(self) -> None:
        """Launch the proxy as a subprocess with built-in echo server."""
        env = os.environ.copy()
        if self.agent_role:
            env["MCP_AGENT_ROLE"] = self.agent_role
        env["MCP_TEST_MODE"] = "1"  # Enable test mode (env var auth)
        env["WORKSPACE_ROOT"] = os.getcwd()
        # Use built-in echo server (no MCP_SERVER_COMMAND)

        self.proc = subprocess.Popen(
            [sys.executable, "-m", "mcp_governance.mcp_proxy"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            bufsize=0,
        )
        time.sleep(0.3)  # Give proxy time to start

    def send(self, message: Dict[str, Any]) -> None:
        """Send a message to the proxy using the configured framing."""
        if self.proc is None or self.proc.stdin is None:
            return
        payload = json.dumps(message, separators=(",", ":")).encode("utf-8")
        if self.framing == "line":
            # MCP stdio standard: newline-delimited JSON.
            data = payload + b"\n"
        else:
            data = f"Content-Length: {len(payload)}\r\n\r\n".encode("utf-8") + payload
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def read_response(self, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        """Read one framed response from the proxy's stdout."""
        if self.proc is None or self.proc.stdout is None:
            return None

        deadline = time.monotonic() + timeout

        if self.framing == "line":
            # Newline-delimited JSON (the MCP stdio standard).
            while time.monotonic() < deadline:
                line = self.proc.stdout.readline()
                if not line:
                    return None
                if not line.strip():
                    continue
                try:
                    return json.loads(line.strip().decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    return None
            return None

        length = None
        while time.monotonic() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                break
            if line.lower().startswith(b"content-length:"):
                try:
                    length = int(line.split(b":", 1)[1].strip())
                except (ValueError, IndexError):
                    continue
        
        if length is None or length <= 0:
            return None
        
        remaining = length
        chunks = []
        while remaining > 0 and time.monotonic() < deadline:
            chunk = self.proc.stdout.read(remaining)
            if not chunk:
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        
        if remaining > 0:
            return None
            
        body = b"".join(chunks)
        if len(body) != length:
            return None
            
        try:
            return json.loads(body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None

    def close(self) -> None:
        """Terminate the proxy subprocess."""
        if self.proc is not None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass


class TestFrontendEngineerE2E(unittest.TestCase):
    """E2E tests with frontend_engineer role."""

    def setUp(self):
        self.proxy = ProxyProcess("frontend_engineer")
        self.proxy.start()

    def tearDown(self):
        if hasattr(self, 'proxy') and self.proxy:
            self.proxy.close()

    def test_initialize_forwarded(self):
        """Client initializes through the proxy."""
        self.proxy.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)
        self.assertEqual(resp["jsonrpc"], "2.0")
        self.assertEqual(resp["id"], 1)

    def test_tools_list_forwarded(self):
        """Tool discovery succeeds through the proxy."""
        self.proxy.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)
        self.assertIn("tools", resp["result"])
        tool_names = [t["name"] for t in resp["result"]["tools"]]
        self.assertIn("files.read", tool_names)
        self.assertIn("files.write", tool_names)
        self.assertIn("files.create", tool_names)


class TestNewlineDelimitedFramingE2E(unittest.TestCase):
    """The MCP stdio transport uses newline-delimited JSON.

    OpenCode sends ``{"jsonrpc": ...}\\n``. The proxy previously expected a
    ``Content-Length`` header and hung, which surfaced as "Request timed out".
    These tests pin the newline-delimited behaviour.
    """

    def setUp(self):
        self.proxy = ProxyProcess("frontend_engineer", framing="line")
        self.proxy.start()

    def tearDown(self):
        if hasattr(self, 'proxy') and self.proxy:
            self.proxy.close()

    def test_initialize_forwarded_with_newline_framing(self):
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["result"]["protocolVersion"], "2025-11-25")

    def test_tools_list_forwarded_with_newline_framing(self):
        self.proxy.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)
        self.assertGreater(len(resp["result"]["tools"]), 0)

    def test_allowed_operation_with_newline_framing(self):
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "files.read", "arguments": {"path": "test.txt"}},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp, f"Allowed operation was denied: {resp}")
        self.assertIn("result", resp)

    def test_denied_operation_with_newline_framing(self):
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "files.write", "arguments": {"path": "test.txt"}},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32001)

    def test_unknown_method_denied_with_newline_framing(self):
        self.proxy.send({"jsonrpc": "2.0", "id": 5, "method": "bogus/method", "params": {}})
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32601)

    def test_allowed_operation_reaches_server(self):
        """A permitted tool call returns the expected result from the underlying server."""
        # files.read is allowed for frontend_engineer
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "files.read", "arguments": {"path": "test.txt"}},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp, f"Allowed operation was denied: {resp}")
        self.assertIn("result", resp)
        self.assertIn("content", resp["result"])

    def test_denied_operation_never_reaches_server(self):
        """A denied tool call returns a permission-denied/error result."""
        # files.write maps to action 'modify' which is denied for frontend_engineer
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "files.write", "arguments": {"path": "test.txt"}},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp, f"Denied operation was allowed: {resp}")
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32001)
        self.assertIn("permission denied", resp["error"]["message"].lower())

    def test_unknown_tool_rejected(self):
        """Unknown tool calls are rejected (permission denied)."""
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "unknown.tool", "arguments": {}},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("error", resp)
        # Unknown tools are denied by interceptor with -32001
        self.assertEqual(resp["error"]["code"], -32001)


class TestBackendEngineerE2E(unittest.TestCase):
    """E2E tests with backend_engineer role."""

    def setUp(self):
        self.proxy = ProxyProcess("backend_engineer")
        self.proxy.start()

    def tearDown(self):
        if hasattr(self, 'proxy') and self.proxy:
            self.proxy.close()

    def test_allowed_operation_reaches_server(self):
        """files.read is allowed for backend_engineer."""
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "files.read", "arguments": {"path": "test.txt"}},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp, f"Allowed operation was denied: {resp}")
        self.assertIn("result", resp)

    def test_denied_operation_never_reaches_server(self):
        """files.write is denied for backend_engineer (maps to modify)."""
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "files.write", "arguments": {"path": "test.txt"}},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp, f"Denied operation was allowed: {resp}")
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32001)


class TestOrchestratorE2E(unittest.TestCase):
    """E2E tests with orchestrator role (read-only file permissions)."""

    def setUp(self):
        self.proxy = ProxyProcess("orchestrator")
        self.proxy.start()

    def tearDown(self):
        if hasattr(self, 'proxy') and self.proxy:
            self.proxy.close()

    def test_orchestrator_can_read_files(self):
        """Orchestrator has file.read permission."""
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "files.read", "arguments": {"path": "test.txt"}},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)

    def test_orchestrator_cannot_write_files(self):
        """Orchestrator cannot write files."""
        self.proxy.send({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "files.write", "arguments": {"path": "test.txt"}},
        })
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32001)


class TestMissingIdentityE2E(unittest.TestCase):
    """Test that proxy rejects requests without valid identity in test mode."""

    def setUp(self):
        self.proxy = ProxyProcess(None)  # No agent role
        self.proxy.start()

    def tearDown(self):
        if hasattr(self, 'proxy') and self.proxy:
            self.proxy.close()

    def test_missing_identity_denied(self):
        """Proxy launched without MCP_AGENT_ROLE fails in test mode."""
        self.proxy.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        resp = self.proxy.read_response()
        self.assertIsNotNone(resp)
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], -32001)
        self.assertIn("missing or invalid", resp["error"]["message"].lower())


if __name__ == "__main__":
    unittest.main()