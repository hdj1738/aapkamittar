#!/usr/bin/env python3
"""Trusted launcher daemon for MCP governance proxy."""

import base64
import contextlib
import logging
import os
import secrets
import signal
import socket
import struct
import sys
import threading
import time
import uuid
from typing import Any, Dict, Optional

import cbor2

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from credential import (
    KEY_ID_PREFIX,
    AgentCredential,
    CredentialManager,
)
from session import SessionRegistry

# Constants
SOCKET_PATH = "/var/run/mcp_governance/launcher.sock"
SOCKET_DIR = "/var/run/mcp_governance"
DEFAULT_TTL = 900  # 15 minutes
NGROUPS_MAX = 16
XUCRED_SIZE = 76  # sizeof(struct xucred) on macOS

# Socket options (macOS)
LOCAL_PEERCRED = 1
LOCAL_PEERPID = 2
SOL_LOCAL = 0

# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger("mcp_launcher")


class TrustedLauncher:
    """Main launcher daemon class."""

    def __init__(
        self,
        socket_path: str = "/var/run/mcp_governance/launcher.sock",
        key_dir: str = "~/.mcp_governance",
        uid_role_map: Optional[Dict[int, str]] = None,
        default_ttl: int = 900,
    ):
        self.socket_path = socket_path
        self.key_dir = os.path.expanduser(key_dir)
        self.uid_role_map = uid_role_map or {}
        self.default_ttl = default_ttl
        self.session_registry = SessionRegistry(default_ttl=default_ttl)
        self.credential_manager = None
        self.server_socket: Optional[socket.socket] = None
        self.running = False
        self._shutdown = threading.Event()

        # Initialize credential manager
        self._init_credential_manager()

    def _init_credential_manager(self):
        """Initialize the credential manager with keys."""
        private_path = os.path.join(self.key_dir, "launcher.key")
        public_path = os.path.join(self.key_dir, "launcher.pub")

        if not os.path.exists(private_path) or not os.path.exists(public_path):
            raise RuntimeError(
                f"Keys not found in {self.key_dir}. Run keygen.py first."
            )

        self.credential_manager = CredentialManager(
            private_key_path=private_path,
            public_key_path=public_path,
        )

    def setup_socket(self):
        """Create and bind the Unix domain socket."""
        # Ensure socket directory exists
        os.makedirs(os.path.dirname(self.socket_path), exist_ok=True)

        # Remove stale socket
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.socket_path)

        self.server_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_socket.bind(self.socket_path)

        # Set socket permissions: owner=rw, group=rw, other=none
        os.chmod(self.socket_path, 0o660)  # nosec B103
        # Set group ownership to mcp_agents
        try:
            import grp
            gid = grp.getgrnam("mcp_agents").gr_gid
            os.chown(self.socket_path, -1, gid)
        except KeyError:
            logger.warning("Group 'mcp_agents' not found, socket permissions may not work correctly")
        except OSError as exc:
            # Partially provisioned or unprivileged context: the process cannot
            # chown to the group. Degrade to owner-only 0660 instead of dying —
            # a daemon that never listens locks out every proxy that trusts it.
            logger.warning(f"Could not set socket group ownership ({exc}); continuing with owner-only permissions")

        self.server_socket.listen(32)
        logger.info(f"Launcher listening on {self.socket_path}")

    def _get_peer_credentials(self, conn: socket.socket) -> tuple[int, int, list[int]]:
        """Extract UID, PID, and groups from connected peer."""
        # Get UID and groups via LOCAL_PEERCRED
        cred = conn.getsockopt(SOL_LOCAL, LOCAL_PEERCRED, 1024)
        if len(cred) != 76:
            raise ValueError(f"Invalid xucred length: expected 76, got {len(cred)}")

        version, uid, ngroups = struct.unpack("=IIH", cred[:10])
        if version != 0:
            raise ValueError(f"Unknown xucred version: {version}")
        if ngroups < 0 or ngroups > 16:
            raise ValueError(f"Invalid ngroups: {ngroups}")

        groups = struct.unpack("=16I", cred[12:76])
        valid_groups = groups[:ngroups]

        # Get PID via LOCAL_PEERPID
        pid_bytes = conn.getsockopt(SOL_LOCAL, LOCAL_PEERPID, 4)
        pid = struct.unpack("=I", pid_bytes)[0]

        return uid, pid, list(valid_groups)

    def handle_connection(self, conn: socket.socket, addr: Any):
        """Handle a client connection.

        The proxy performs a two-step handshake (``issue_credential`` then
        ``activate``) over a single socket, so the connection is served until
        the peer disconnects rather than for exactly one request.
        """
        try:
            # Get peer credentials
            uid, pid, groups = self._get_peer_credentials(conn)
            logger.info(f"Connection from UID={uid}, PID={pid}, groups={groups}")

            # Verify UID against allowlist
            role = self.uid_role_map.get(uid)
            if role is None:
                logger.warning(f"UID {uid} not in allowlist, rejecting connection")
                self._send_error(conn, "UNAUTHORIZED", "UID not authorized")
                return

            logger.info(f"UID {uid} mapped to role: {role}")

            while not self._shutdown.is_set():
                request_data = self._receive_message(conn)
                if request_data is None:
                    break

                try:
                    request = cbor2.loads(request_data)
                except Exception as e:
                    logger.error(f"Failed to parse CBOR request: {e}")
                    self._send_error(conn, "INVALID_REQUEST", "Invalid CBOR")
                    break

                if not self._handle_request(conn, request, uid, pid, role):
                    break
        except Exception as e:
            logger.error(f"Error handling connection: {e}")
            with contextlib.suppress(Exception):
                self._send_error(conn, "INTERNAL_ERROR", str(e))
        finally:
            conn.close()

    def _handle_request(
        self,
        conn: socket.socket,
        request: Dict[str, Any],
        uid: int,
        pid: int,
        role: str,
    ) -> bool:
        """Handle one request. Returns False when the connection should close."""

        if request.get("type") == "issue_credential":
            # Generate credential
            session_id = str(uuid.uuid4())
            nonce = secrets.token_bytes(32)
            now = int(time.time())
            expires_at = now + self.default_ttl

            # Create credential
            credential = AgentCredential(
                role=role,
                uid=uid,
                pid=pid,
                session_id=session_id,
                nonce=nonce,
                issued_at=now,
                expires_at=expires_at,
                key_id=self.credential_manager.key_id,
                signature=b"",
            )

            # Sign credential
            signature = self.credential_manager.sign_credential(credential)
            credential.signature = signature

            # Store session (using the same session_id as the credential)
            self.session_registry.create_session(
                session_id=session_id,
                nonce=nonce,
                uid=uid,
                pid=pid,
                role=role,
                key_id=self.credential_manager.key_id,
            )

            # Send response with credential
            response = {
                "type": "credential",
                "version": 1,
                "credential": base64.urlsafe_b64encode(
                    cbor2.dumps({
                        "role": credential.role,
                        "uid": credential.uid,
                        "pid": credential.pid,
                        "session_id": credential.session_id,
                        "nonce": credential.nonce.hex(),
                        "issued_at": credential.issued_at,
                        "expires_at": credential.expires_at,
                        "key_id": credential.key_id,
                        "signature": credential.signature.hex(),
                    })
                ).decode(),
                "key_id": KEY_ID_PREFIX + self._get_key_fingerprint(),
            }

            self._send_message(conn, response)
            return True

        if request.get("type") == "activate":
            # Activate session by consuming nonce
            session_id = request.get("session_id")
            nonce_hex = request.get("nonce")
            if not session_id or not nonce_hex:
                self._send_error(conn, "INVALID_REQUEST", "Missing session_id or nonce")
                return False
            try:
                nonce = bytes.fromhex(nonce_hex)
            except ValueError:
                self._send_error(conn, "INVALID_REQUEST", "Invalid nonce format")
                return False

            success, error_msg = self.session_registry.activate_session(
                session_id=session_id,
                presented_nonce=nonce,
                presented_uid=uid,
                presented_pid=pid,
            )
            if success:
                response = {"type": "activated", "version": 1}
            else:
                response = {
                    "type": "error",
                    "version": 1,
                    "code": "ACTIVATION_FAILED",
                    "message": error_msg,
                }
            self._send_message(conn, response)
            return True

        self._send_error(conn, "INVALID_REQUEST", "Unknown request type")
        return False

    def _get_key_fingerprint(self) -> str:
        """Get SHA-256 fingerprint of public key."""
        return self.credential_manager.key_id.replace("sha256:", "")

    def _receive_message(self, conn: socket.socket) -> Optional[bytes]:
        """Receive a length-prefixed CBOR message."""
        # Read length prefix (2 bytes big-endian)
        length_bytes = self._recv_exact(conn, 2)
        if not length_bytes:
            return None
        length = struct.unpack(">H", length_bytes)[0]

        if length > 1024 * 1024:  # 1MB max
            raise ValueError("Message too large")

        data = b""
        while len(data) < length:
            chunk = conn.recv(length - len(data))
            if not chunk:
                return None
            data += chunk
        return data

    def _send_message(self, conn: socket.socket, message: dict):
        """Send a length-prefixed CBOR message."""
        payload = cbor2.dumps(message)
        if len(payload) > 65535:
            raise ValueError("Message too large")
        header = struct.pack(">H", len(payload))
        conn.sendall(header + payload)

    def _send_error(self, conn: socket.socket, code: str, message: str):
        """Send an error response."""
        error = {
            "type": "error",
            "version": 1,
            "code": code,
            "message": message,
        }
        self._send_message(conn, error)

    def _recv_exact(self, conn: socket.socket, n: int) -> Optional[bytes]:
        """Receive exactly n bytes."""
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                return None
            data += chunk
        return data

    def run(self):
        """Main loop."""
        self.setup_socket()
        self.running = True

        logger.info("Launcher started, waiting for connections...")

        while not self._shutdown.is_set():
            try:
                conn, addr = self.server_socket.accept()
                thread = threading.Thread(target=self.handle_connection, args=(conn, addr))
                thread.daemon = True
                thread.start()
            except Exception as e:
                if not self._shutdown.is_set():
                    logger.error(f"Accept error: {e}")

    def stop(self):
        """Stop the launcher."""
        self._shutdown.set()
        self.running = False
        if self.server_socket:
            self.server_socket.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.socket_path)


def main():
    import argparse

    parser = argparse.ArgumentParser(description="MCP Trusted Launcher")
    parser.add_argument("--socket", default="/var/run/mcp_governance/launcher.sock", help="Unix socket path")
    parser.add_argument("--key-dir", default="~/.mcp_governance", help="Key directory")
    parser.add_argument("--ttl", type=int, default=900, help="Credential TTL in seconds")
    args = parser.parse_args()

    # Load UID role map from environment or config
    import pwd
    uid_role_map = {}
    for role in ["orchestrator", "pm", "sa", "tp", "fe", "be", "qa", "ca"]:
        try:
            uid = pwd.getpwnam(f"mcp_{role}").pw_uid
            role_name = {
                "orchestrator": "orchestrator",
                "pm": "product_manager",
                "sa": "system_architect",
                "tp": "task_planner",
                "fe": "frontend_engineer",
                "be": "backend_engineer",
                "qa": "qa_engineer",
                "ca": "code_auditor",
            }[role]
            uid_role_map[uid] = role_name
        except KeyError:
            pass

    launcher = TrustedLauncher(
        socket_path=args.socket,
        key_dir=args.key_dir,
        uid_role_map=uid_role_map,
        default_ttl=args.ttl,
    )

    def signal_handler(signum, frame):
        logger.info("Shutting down...")
        launcher.stop()

    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    try:
        launcher.run()
    except KeyboardInterrupt:
        logger.info("Interrupted")
    finally:
        launcher.stop()


if __name__ == "__main__":
    main()