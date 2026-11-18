#!/usr/bin/env python3
"""Mock MCP server for E2E testing.

A minimal MCP server that:
- Supports MCP initialization
- Advertises test tools
- Records permitted tool calls for verification
- Responds to permitted calls
- Shuts down cleanly
"""

import json
import sys
import os
from typing import Any, Dict, List, Optional


class MockMCPServer:
    """Mock MCP server that records calls and responds to permitted operations."""

    def __init__(self):
        self.tools = [
            {"name": "files.read", "description": "Read a file", "inputSchema": {"type": "object"}},
            {"name": "files.write", "description": "Write a file", "inputSchema": {"type": "object"}},
            {"name": "files.create", "description": "Create a file", "inputSchema": {"type": "object"}},
            {"name": "files.delete", "description": "Delete a file", "inputSchema": {"type": "object"}},
            {"name": "shell.execute", "description": "Run a shell command", "inputSchema": {"type": "object"}},
            {"name": "mcp.invoke", "description": "Invoke an MCP tool", "inputSchema": {"type": "object"}},
        ]
        self.recorded_calls: List[Dict[str, Any]] = []
        self.initialized = False

    def read_message(self) -> Optional[bytes]:
        """Read one Content-Length-framed message from stdin."""
        length = None
        while True:
            line = sys.stdin.buffer.readline()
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
        body = sys.stdin.buffer.read(length)
        return body if len(body) == length else None

    def write_message(self, msg: Dict[str, Any]) -> None:
        """Write one Content-Length-framed JSON-RPC message to stdout."""
        payload = json.dumps(msg, separators=(",", ":")).encode("utf-8")
        header = f"Content-Length: {len(payload)}\r\n\r\n".encode("utf-8")
        sys.stdout.buffer.write(header + payload)
        sys.stdout.buffer.flush()

    def handle_initialize(self, req_id: Any) -> Dict[str, Any]:
        self.initialized = True
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mock-mcp-server", "version": "1.0.0"},
            },
        }

    def handle_tools_list(self, req_id: Any) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": self.tools},
        }

    def handle_tools_call(self, req_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        tool_name = params.get("name", "unknown")
        arguments = params.get("arguments", {})

        # Record the call for test verification
        self.recorded_calls.append({
            "tool": tool_name,
            "arguments": arguments,
            "request_id": req_id,
        })

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {"type": "text", "text": f"mock: {tool_name} executed with {arguments}"}
                ]
            },
        }

    def handle_unknown(self, req_id: Any, method: str) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def run(self) -> None:
        """Main server loop."""
        while True:
            raw = self.read_message()
            if raw is None:
                break
            try:
                req = json.loads(raw.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue

            method = req.get("method", "")
            req_id = req.get("id")

            if method == "initialize":
                resp = self.handle_initialize(req_id)
            elif method == "notifications/initialized":
                # No response for notifications
                continue
            elif method == "tools/list":
                resp = self.handle_tools_list(req_id)
            elif method == "tools/call":
                resp = self.handle_tools_call(req_id, req.get("params", {}) or {})
            else:
                resp = self.handle_unknown(req_id, method)

            self.write_message(resp)


def main() -> int:
    server = MockMCPServer()
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())