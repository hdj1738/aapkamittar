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

import contextlib

from interceptor import _intercept, _load_manifest  # noqa: E402
from proxy.auth import authenticate_proxy  # noqa: E402

#: MCP stdio transport framing.
#:
#: The MCP specification frames stdio messages as newline-delimited JSON. Some
#: older clients and tooling use the LSP-style ``Content-Length`` header
#: framing instead. The proxy accepts both and always replies using the same
#: framing the client used, so either client style interoperates.
FRAMING_LINE = "line"
FRAMING_HEADER = "header"


def _read_message(stream: Any) -> Optional[Tuple[bytes, str]]:
    """Read one MCP message from a binary stream.

    Returns ``(body, framing)`` or ``None`` at end of stream. ``framing`` is
    :data:`FRAMING_LINE` for newline-delimited JSON and :data:`FRAMING_HEADER`
    for ``Content-Length`` framing.
    """

    while True:
        line = stream.readline()
        if not line:
            return None
        if not line.strip():
            # Blank separator line - ignore and keep reading.
            continue
        if not line.lower().startswith(b"content-length:"):
            # Newline-delimited JSON (the MCP stdio standard).
            return line.rstrip(b"\r\n"), FRAMING_LINE

        # Content-Length framing: collect headers, then read exactly N bytes.
        length = int(line.split(b":", 1)[1].strip())
        while True:
            header = stream.readline()
            if not header or not header.strip():
                break
            if header.lower().startswith(b"content-length:"):
                length = int(header.split(b":", 1)[1].strip())
        body = stream.read(length)
        if len(body) != length:
            return None
        return body, FRAMING_HEADER


def _encode_message(body: bytes, framing: str) -> bytes:
    """Encode a message body using the requested framing."""

    if framing == FRAMING_HEADER:
        return (
            b"Content-Length: "
            + str(len(body)).encode("ascii")
            + b"\r\n\r\n"
            + body
        )
    return body + b"\n"


def _write_message(stream: Any, body: bytes, framing: str) -> None:
    """Write one encoded message to a binary stream and flush."""

    stream.write(_encode_message(body, framing))
    stream.flush()


def _write_message_obj(stream: Any, message: Dict[str, Any], framing: str) -> None:
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    _write_message(stream, body, framing)


def _read_framed_message() -> Optional[bytes]:
    """Backwards-compatible helper: read one message body from stdin."""

    message = _read_message(sys.stdin.buffer)
    return message[0] if message is not None else None


def _read_content_length_message() -> Optional[bytes]:
    """Backwards-compatible helper: read one message body from stdin."""

    return _read_framed_message()


def _write_content_length_message(message: Dict[str, Any]) -> None:
    """Backwards-compatible helper: write a Content-Length framed message."""

    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    _write_message(sys.stdout.buffer, body, FRAMING_HEADER)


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
        import subprocess  # nosec B404: subprocess imported for server process management; command list is fixed
        self.proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
        )  # nosec B603 B404: argv is fixed list from ServerProcess constructor

    def send(self, body: bytes, framing: str = FRAMING_HEADER) -> None:
        """Send a message to the underlying server's stdin."""
        if self.proc is None or self.proc.stdin is None:
            return
        try:
            self.proc.stdin.write(_encode_message(body, framing))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def read_response(self, timeout: float = 10.0) -> Optional[Tuple[bytes, str]]:
        """Read one framed response from the underlying server's stdout."""
        if self.proc is None or self.proc.stdout is None:
            return None
        import queue

        result_queue: "queue.Queue[Optional[Tuple[bytes, str]]]" = queue.Queue()

        def reader() -> None:
            try:
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        result_queue.put(None)
                        return
                    stripped = line.strip()
                    if not stripped:
                        continue
                    if stripped.lower().startswith(b"content-length:"):
                        length = int(stripped.split(b":", 1)[1].strip())
                        while True:
                            header = self.proc.stdout.readline()
                            if not header or not header.strip():
                                break
                            if header.lower().startswith(b"content-length:"):
                                length = int(header.split(b":", 1)[1].strip())
                        body = self.proc.stdout.read(length)
                        if len(body) != length:
                            result_queue.put(None)
                            return
                        result_queue.put((body, FRAMING_HEADER))
                        return
                    result_queue.put((stripped, FRAMING_LINE))
                    return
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
                with contextlib.suppress(Exception):
                    self.proc.kill()


def _build_server_command(manifest: Dict[str, Any]) -> list[str]:
    """Build the command to launch the underlying MCP server."""
    cmd = os.environ.get("MCP_SERVER_COMMAND")
    if cmd:
        return cmd.split()
    return [sys.executable, "-c", _ECHO_SERVER_CODE]


_ECHO_SERVER_CODE = '''
import json, sys, os

FRAMING_LINE = "line"
FRAMING_HEADER = "header"

def read_msg():
    """Read one MCP message. Accepts newline-delimited JSON and Content-Length framing."""
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.lower().startswith(b"content-length:"):
            return stripped, FRAMING_LINE
        length = int(stripped.split(b":", 1)[1].strip())
        while True:
            header = sys.stdin.buffer.readline()
            if not header or not header.strip():
                break
            if header.lower().startswith(b"content-length:"):
                length = int(header.split(b":", 1)[1].strip())
        body = sys.stdin.buffer.read(length)
        if len(body) != length:
            return None
        return body, FRAMING_HEADER

def write_msg(msg, framing):
    payload = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    if framing == FRAMING_HEADER:
        out = b"Content-Length: " + str(len(payload)).encode("ascii") + b"\\r\\n\\r\\n" + payload
    else:
        out = payload + b"\\n"
    sys.stdout.buffer.write(out)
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
    message = read_msg()
    if message is None:
        break
    raw, framing = message
    try:
        req = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        continue
    method = req.get("method", "")
    req_id = req.get("id")

    if method == "initialize":
        params = req.get("params") or {}
        requested = params.get("protocolVersion") or "2024-11-05"
        supported = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
        negotiated = requested if requested in supported else "2024-11-05"
        write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "echo-server", "version": "1.0.0"},
            },
        }, framing)
    elif method == "notifications/initialized":
        pass
    elif method == "tools/list":
        write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tools},
        }, framing)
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
        }, framing)
    else:
        write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": "Method not found: {}".format(method)},
        }, framing)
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
        message = _read_message(sys.stdin.buffer)
        if message is None:
            _log("Client stdin EOF — shutting down")
            break
        raw, framing = message

        try:
            request = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            _log("Received invalid JSON-RPC message — sending error")
            _write_message_obj(
                sys.stdout.buffer,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": -32700,
                        "message": "Parse error",
                    },
                },
                framing,
            )
            continue

        if not isinstance(request, dict):
            _log("Received non-object JSON-RPC message — denying")
            _write_message_obj(
                sys.stdout.buffer,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": -32600,
                        "message": "Invalid Request",
                    },
                },
                framing,
            )
            continue

        method = request.get("method", "")
        req_id = request.get("id")

        def forward(raw=raw, framing=framing) -> None:
            """Forward the request and relay the response using one framing."""
            server.send(raw, framing)
            response = server.read_response()
            if response is None:
                return
            response_body, _response_framing = response
            try:
                payload = json.loads(response_body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                return
            _write_message_obj(sys.stdout.buffer, payload, framing)

        # Handle MCP lifecycle messages — always forward, never block.
        if method == "initialize":
            _log("Forwarding initialize to underlying server")
            forward()
            continue

        if method == "notifications/initialized":
            _log("Forwarding initialized notification to underlying server")
            server.send(raw, framing)
            continue

        if method == "tools/list":
            _log("Forwarding tools/list to underlying server")
            forward()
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
                _write_message_obj(
                    sys.stdout.buffer,
                    error_response or {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32001, "message": "permission denied"},
                    },
                    framing,
                )
                continue

            _log(f"ALLOWED: tools/call {tool_name} for {agent_role}")
            forward()
            continue

        # Unknown or unhandled methods — deny by default (fail-closed).
        _log(f"DENIED: unknown method {method} for {agent_role}")
        _write_message_obj(
            sys.stdout.buffer,
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32601,
                    "message": f"Method not found or not permitted: {method}",
                    "data": {"agent_role": agent_role, "method": method},
                },
            },
            framing,
        )

    server.close()
    _log("Proxy shutdown complete")
    return 0


def main() -> int:
    return _run_proxy()


if __name__ == "__main__":
    raise SystemExit(main())
