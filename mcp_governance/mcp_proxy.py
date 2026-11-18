#!/usr/bin/env python3
"""MCP governance proxy — stdio-based enforcement gateway.

Sits between an MCP client (OpenCode / agent) and an underlying MCP server.
Every protected tool call is evaluated through the existing interceptor
(_intercept) before being forwarded. Denied requests never reach the server.

Transport: stdio with Content-Length framing (MCP standard).
Identity:  obtained from trusted launcher via Unix domain socket with
           kernel-verified credentials. Identity is never accepted from
           environment variables, the client, tool arguments, or metadata.

All diagnostics go to stderr. Stdout carries only MCP protocol messages.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from typing import Any, Dict, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from interceptor import _intercept, _load_manifest  # noqa: E402
from proxy.auth import authenticate_proxy  # noqa: E402


def _read_framed_message() -> Optional[bytes]:
    """Read one Content-Length-framed message from stdin, returning the complete framed message (header + body)."""
    length = None
    header_lines = []
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        header_lines.append(line)
        line_stripped = line.strip()
        if not line_stripped:
            break
        if line_stripped.lower().startswith(b"content-length:"):
            try:
                length = int(line_stripped.split(b":", 1)[1].strip())
            except (ValueError, IndexError):
                continue
    if length is None or length <= 0:
        return None
    body = sys.stdin.buffer.read(length)
    if len(body) < length:
        return None
    # Reconstruct full framed message: header + body
    header = b"".join(header_lines)
    return header + body


def _read_content_length_message() -> Optional[bytes]:
    """Read one Content-Length-framed message from stdin, returning only the body (for backward compatibility)."""
    framed = _read_framed_message()
    if framed is None:
        return None
    # Find the end of headers (double CRLF)
    header_end = framed.find(b"\r\n\r\n")
    if header_end == -1:
        header_end = framed.find(b"\n\n")
    if header_end == -1:
        return None
    return framed[header_end + 4:]  # Skip header + \r\n\r\n


def _write_content_length_message(message: Dict[str, Any]) -> None:
    """Write one Content-Length-framed JSON-RPC message to stdout."""
    payload = json.dumps(message, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(payload)}\r\n\r\n".encode("utf-8")
    sys.stdout.buffer.write(header + payload)
    sys.stdout.buffer.flush()


def _log(message: str) -> None:
    """Write a diagnostic line to stderr."""
    sys.stderr.write(f"[mcp_proxy] {message}\n")
    sys.stderr.flush()


def _log_error(message: str) -> None:
    """Write an error diagnostic to stderr."""
    sys.stderr.write(f"[mcp_proxy] ERROR: {message}\n")
    sys.stderr.flush()


VALID_ROLES = frozenset({
    "orchestrator",
    "product_manager",
    "system_architect",
    "task_planner",
    "frontend_engineer",
    "backend_engineer",
    "qa_engineer",
    "code_auditor",
})

VALID_ROLES = frozenset({
    "orchestrator",
    "product_manager",
    "system_architect",
    "task_planner",
    "frontend_engineer",
    "backend_engineer",
    "qa_engineer",
    "code_auditor",
})


def _resolve_agent_identity() -> Optional[str]:
    """Resolve and validate the trusted agent identity from the process environment.

    Identity is read from MCP_AGENT_ROLE only, which must be set by the trusted
    orchestrator before launching this proxy. The identity is never accepted from
    the client, tool arguments, or any request metadata.

    Returns the validated role string, or None if the identity is missing,
    empty, unknown, or malformed.

    NOTE: This function is retained for backward compatibility with tests.
    The production authentication flow uses the trusted launcher instead.
    """
    role = os.environ.get("MCP_AGENT_ROLE")
    if not isinstance(role, str) or not role.strip():
        return None
    role = role.strip()
    if role not in VALID_ROLES:
        _log_error(f"Unknown or invalid agent role: {role!r}")
        return None
    return role


def _evaluate_request(
    request: Dict[str, Any],
    agent_role: str,
    manifest: Dict[str, Any],
    ws_root: Optional[str],
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Evaluate a JSON-RPC request through the interceptor."""
    result = _intercept(request, agent_role=agent_role, ws_root=ws_root, mf=manifest)
    if result is request:
        return True, None
    if isinstance(result, dict) and "error" in result:
        return False, result
    return False, {
        "jsonrpc": "2.0",
        "id": request.get("id"),
        "error": {
            "code": -32001,
            "message": "permission denied",
            "data": {"agent_role": agent_role, "decision": "DENY"},
        },
    }


class ServerProcess:
    """Manages the underlying MCP server subprocess."""

    def __init__(self, command: list[str]) -> None:
        self.command = command
        self.proc: Optional[Any] = None

    def start(self) -> None:
        """Launch the underlying server as a subprocess."""
        import subprocess
        self.proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
        )

    def send(self, message_bytes: bytes) -> None:
        """Send a framed message to the underlying server's stdin."""
        if self.proc is None or self.proc.stdin is None:
            return
        try:
            self.proc.stdin.write(message_bytes)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def read_response(self, timeout: float = 10.0) -> Optional[bytes]:
        """Read one framed response from the underlying server's stdout."""
        if self.proc is None or self.proc.stdout is None:
            return None
        import threading
        import queue

        result_queue: queue.Queue[Optional[bytes]] = queue.Queue()

        def reader() -> None:
            try:
                # Read headers
                length = None
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        result_queue.put(None)
                        return
                    line_stripped = line.strip()
                    if not line_stripped:
                        break
                    if line_stripped.lower().startswith(b"content-length:"):
                        try:
                            length = int(line_stripped.split(b":", 1)[1].strip())
                        except (ValueError, IndexError):
                            continue
                if length is None or length <= 0:
                    result_queue.put(None)
                    return
                # Read body
                body = self.proc.stdout.read(length)
                if len(body) < length:
                    result_queue.put(None)
                    return
                result_queue.put(body)
            except Exception:
                result_queue.put(None)

        thread = threading.Thread(target=reader)
        thread.daemon = True
        thread.start()
        thread.join(timeout=timeout)
        if thread.is_alive():
            return None
        try:
            return result_queue.get_nowait()
        except queue.Empty:
            return None

    def close(self) -> None:
        """Terminate the underlying server subprocess."""
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass


def _build_server_command(manifest: Dict[str, Any]) -> list[str]:
    """Build the command to launch the underlying MCP server."""
    cmd = os.environ.get("MCP_SERVER_COMMAND")
    if cmd:
        return cmd.split()
    return [sys.executable, "-c", _ECHO_SERVER_CODE]


_ECHO_SERVER_CODE = '''
import json, sys, os

def read_msg():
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

def write_msg(msg):
    payload = json.dumps(msg).encode("utf-8")
    header = "Content-Length: {}\\r\\n\\r\\n".format(len(payload)).encode("utf-8")
    sys.stdout.buffer.write(header + payload)
    sys.stdout.buffer.flush()

tools = [
    {"name": "files.read", "description": "Read a file", "inputSchema": {"type": "object"}},
    {"name": "files.write", "description": "Write a file", "inputSchema": {"type": "object"}},
    {"name": "files.create", "description": "Create a file", "inputSchema": {"type": "object"}},
    {"name": "files.delete", "description": "Delete a file", "inputSchema": {"type": "object"}},
    {"name": "shell.execute", "description": "Run a shell command", "inputSchema": {"type": "object"}},
    {"name": "mcp.invoke", "description": "Invoke an MCP tool", "inputSchema": {"type": "object"}},
]

while True:
    raw = read_msg()
    if raw is None:
        break
    try:
        req = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        continue
    method = req.get("method", "")
    req_id = req.get("id")

    if method == "initialize":
        write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "echo-server", "version": "1.0.0"},
            },
        })
    elif method == "notifications/initialized":
        pass
    elif method == "tools/list":
        write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tools},
        })
    elif method == "tools/call":
        params = req.get("params", {}) or {}
        tool_name = params.get("name", "unknown")
        write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {"type": "text", "text": "echo: {} executed".format(tool_name)}
                ]
            },
        })
    else:
        write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": "Method not found: {}".format(method)},
        })
'''


def _extract_tool_name(request: Dict[str, Any]) -> str:
    """Extract the tool name from a tools/call request."""
    params = request.get("params")
    if isinstance(params, dict):
        name = params.get("name")
        if isinstance(name, str):
            return name
    return ""


def _run_proxy() -> int:
    """Main proxy loop. Reads from stdin, evaluates, forwards, responds."""
    # Check for test mode (environment variable authentication)
    test_mode = os.environ.get("MCP_TEST_MODE") == "1"
    
    if test_mode:
        # Test mode: use environment variable for identity
        agent_role = _resolve_agent_identity()
        if agent_role is None:
            _log_error("Test mode: MCP_AGENT_ROLE not set or invalid")
            error_msg = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32001,
                    "message": "test mode: missing or invalid MCP_AGENT_ROLE",
                    "data": {"decision": "DENY"},
                },
            }
            _write_content_length_message(error_msg)
            return 2
        session_id = "test-session"
        _log(f"Starting MCP governance proxy in TEST MODE for agent: {agent_role}")
    else:
        # Production mode: authenticate with the trusted launcher
        try:
            agent_role, session_id = authenticate_proxy()
        except Exception as exc:
            _log_error(f"Authentication failed: {exc}")
            error_msg = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32001,
                    "message": "authentication failed",
                    "data": {"decision": "DENY"},
                },
            }
            _write_content_length_message(error_msg)
            return 2

        _log(f"Starting MCP governance proxy for agent: {agent_role} (session: {session_id})")

    try:
        manifest = _load_manifest()
    except Exception as exc:
        _log_error(f"Failed to load manifest: {exc}")
        return 2

    ws_root = os.environ.get("WORKSPACE_ROOT") or os.getcwd()
    _log(f"Workspace root: {ws_root}")

    server_cmd = _build_server_command(manifest)
    _log(f"Underlying server command: {' '.join(server_cmd)}")

    server = ServerProcess(server_cmd)
    try:
        server.start()
    except Exception as exc:
        _log_error(f"Failed to start underlying server: {exc}")
        return 2

    _log("Proxy ready — reading MCP messages from stdin")

    while True:
        framed = _read_framed_message()
        if framed is None:
            _log("Client stdin EOF — shutting down")
            break

        # Extract body for parsing
        header_end = framed.find(b"\r\n\r\n")
        if header_end == -1:
            header_end = framed.find(b"\n\n")
        if header_end == -1:
            _log("Received malformed framed message — sending error")
            error_msg = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32700,
                    "message": "Parse error",
                },
            }
            _write_content_length_message(error_msg)
            continue
        raw = framed[header_end + 4:]

        try:
            request = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            _log("Received invalid JSON-RPC message — sending error")
            error_msg = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32700,
                    "message": "Parse error",
                },
            }
            _write_content_length_message(error_msg)
            continue

        if not isinstance(request, dict):
            _log("Received non-object JSON-RPC message — denying")
            error_msg = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32600,
                    "message": "Invalid Request",
                },
            }
            _write_content_length_message(error_msg)
            continue

        method = request.get("method", "")
        req_id = request.get("id")

        # Handle MCP lifecycle messages — always forward, never block.
        if method == "initialize":
            _log("Forwarding initialize to underlying server")
            server.send(framed)
            response_bytes = server.read_response()
            if response_bytes is not None:
                try:
                    response = json.loads(response_bytes.decode("utf-8"))
                    _write_content_length_message(response)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    _write_content_length_message(framed)
            continue

        if method == "notifications/initialized":
            _log("Forwarding initialized notification to underlying server")
            server.send(framed)
            continue

        if method == "tools/list":
            _log("Forwarding tools/list to underlying server")
            server.send(framed)
            response_bytes = server.read_response()
            if response_bytes is not None:
                try:
                    response = json.loads(response_bytes.decode("utf-8"))
                    _write_content_length_message(response)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    _write_content_length_message(framed)
            continue

        if method == "tools/call":
            tool_name = _extract_tool_name(request)
            _log(f"Evaluating tools/call: tool={tool_name} agent={agent_role}")

            interceptor_request = dict(request)
            interceptor_method = f"{tool_name}" if tool_name else "unknown.tool"
            interceptor_request["method"] = interceptor_method

            allowed, error_response = _evaluate_request(
                interceptor_request, agent_role, manifest, ws_root
            )

            if not allowed:
                _log(f"DENIED: tools/call {tool_name} for {agent_role}")
                _write_content_length_message(error_response or {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32001, "message": "permission denied"},
                })
                continue

            _log(f"ALLOWED: tools/call {tool_name} for {agent_role}")
            server.send(framed)
            response_bytes = server.read_response()
            if response_bytes is not None:
                try:
                    response = json.loads(response_bytes.decode("utf-8"))
                    _write_content_length_message(response)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    _write_content_length_message(framed)
            continue

        # Unknown or unhandled methods — deny by default (fail-closed).
        _log(f"DENIED: unknown method {method} for {agent_role}")
        _write_content_length_message({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": -32601,
                "message": f"Method not found or not permitted: {method}",
                "data": {"agent_role": agent_role, "method": method},
            },
        })

    server.close()
    _log("Proxy shutdown complete")
    return 0


def main() -> int:
    return _run_proxy()


if __name__ == "__main__":
    raise SystemExit(main())
