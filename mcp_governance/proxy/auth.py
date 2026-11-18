#!/usr/bin/env python3
"""Proxy-side authentication for the trusted launcher."""

import os
import json
import time
import hashlib
import base64
import struct
import cbor2
from pathlib import Path
from typing import Optional, Dict, Any, Tuple
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives import serialization
from cryptography.exceptions import InvalidSignature

import cbor2


@dataclass
class AgentCredential:
    """Credential issued by the trusted launcher."""
    role: str
    uid: int
    pid: int
    session_id: str
    nonce: bytes
    issued_at: int
    expires_at: int
    key_id: str
    signature: bytes

    @classmethod
    def from_cbor(cls, data: bytes) -> "AgentCredential":
        """Deserialize from CBOR."""
        data = cbor2.loads(data)
        return cls(
            role=data["role"],
            uid=data["uid"],
            pid=data["pid"],
            session_id=data["session_id"],
            nonce=data["nonce"],
            issued_at=data["issued_at"],
            expires_at=data["expires_at"],
            key_id=data["key_id"],
            signature=data["signature"],
        )

    def payload_for_signing(self) -> bytes:
        """Get the canonical payload for signing (excludes signature)."""
        import cbor2
        payload = {
            "role": self.role,
            "uid": self.uid,
            "pid": self.pid,
            "session_id": self.session_id,
            "nonce": self.nonce,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "key_id": self.key_id,
        }
        return cbor2.dumps(payload)

    @classmethod
    def from_cbor(cls, data: bytes) -> "AgentCredential":
        """Deserialize from CBOR."""
        data = cbor2.loads(data)
        return cls(
            role=data["role"],
            uid=data["uid"],
            pid=data["pid"],
            session_id=data["session_id"],
            nonce=data["nonce"],
            issued_at=data["issued_at"],
            expires_at=data["expires_at"],
            key_id=data["key_id"],
            signature=data["signature"],
        )


class ProxyAuth:
    """Proxy-side authentication for the trusted launcher."""

    def __init__(self, launcher_socket: Optional[str] = None,
                 public_key_path: Optional[str] = None):
        # Allow override via environment variable for integration flexibility
        self.launcher_socket = launcher_socket or os.environ.get(
            "MCP_LAUNCHER_SOCKET", "/var/run/mcp_governance/launcher.sock"
        )
        self.public_key_path = public_key_path or os.path.expanduser(
            "~/.mcp_governance/launcher.pub"
        )
        self.credential: Optional[AgentCredential] = None
        self.session_id: Optional[str] = None
        self.role: Optional[str] = None
        self._public_key: Optional[ed25519.Ed25519PublicKey] = None

    @property
    def public_key(self) -> ed25519.Ed25519PublicKey:
        if self._public_key is None:
            self._load_public_key()
        return self._public_key

    def _load_public_key(self):
        """Load the launcher's public key from file."""
        if not os.path.exists(self.public_key_path):
            raise RuntimeError(
                f"Launcher public key not found at {self.public_key_path}. "
                "Ensure the launcher has been set up and the public key distributed."
            )
        with open(self.public_key_path, "rb") as f:
            public_bytes = f.read()
        self._public_key = ed25519.Ed25519PublicKey.from_public_bytes(public_bytes)

    def authenticate(self) -> "AgentCredential":
        """
        Perform the complete authentication handshake with the launcher.

        Returns the authenticated credential.
        """
        # 1. Load trusted public key
        self._load_public_key()

        # 2. Connect to launcher
        import socket
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(self.launcher_socket)

            # 3. Request credential
            request = {"type": "issue_credential", "version": 1}
            self._send_message(sock, request)

            # 4. Receive credential
            response = self._receive_message(sock)
            if response is None:
                raise RuntimeError("No response from launcher")

            if response.get("type") == "error":
                raise RuntimeError(f"Launcher error: {response.get('code')}: {response.get('message')}")

            if response.get("type") != "credential":
                raise RuntimeError(f"Unexpected response type: {response.get('type')}")

            # 5. Decode and validate credential
            import base64
            cred_b64 = response["credential"]
            padding = 4 - (len(cred_b64) % 4)
            if padding != 4:
                cred_b64 += "=" * padding
            cbor_data = base64.urlsafe_b64decode(cred_b64)
            import cbor2
            cred_dict = cbor2.loads(cbor_data)

            credential = AgentCredential(
                role=cred_dict["role"],
                uid=cred_dict["uid"],
                pid=cred_dict["pid"],
                session_id=cred_dict["session_id"],
                nonce=bytes.fromhex(cred_dict["nonce"]),
                issued_at=cred_dict["issued_at"],
                expires_at=cred_dict["expires_at"],
                key_id=cred_dict["key_id"],
                signature=bytes.fromhex(cred_dict["signature"]),
            )

            # 6. Validate credential
            self._validate_credential(credential)

            # 7. Activate session with launcher
            self._activate_session(sock, credential)

            # 8. Bind identity
            self.credential = credential
            self.session_id = credential.session_id
            self.role = credential.role

            return credential

        finally:
            sock.close()

    def _validate_credential(self, credential: AgentCredential) -> None:
        """Validate all aspects of the credential."""
        # Check key_id matches our trusted key
        import hashlib
        with open(os.path.expanduser("~/.mcp_governance/launcher.pub"), "rb") as f:
            pub_bytes = f.read()
        expected_key_id = "sha256:" + hashlib.sha256(pub_bytes).hexdigest()

        if credential.key_id != expected_key_id:
            raise ValueError(f"Key ID mismatch: expected {expected_key_id}, got {credential.key_id}")

        # Check expiry
        now = int(time.time())
        if credential.expires_at <= int(time.time()):
            raise ValueError("Credential expired")

        if credential.issued_at > int(time.time()):
            raise ValueError("Credential issued in the future")

        # Verify signature
        import cbor2
        from cryptography.hazmat.primitives.asymmetric import ed25519
        from cryptography.exceptions import InvalidSignature

        self._load_public_key()

        payload = {
            "role": credential.role,
            "uid": credential.uid,
            "pid": credential.pid,
            "session_id": credential.session_id,
            "nonce": credential.nonce,
            "issued_at": credential.issued_at,
            "expires_at": credential.expires_at,
            "key_id": credential.key_id,
        }
        payload_bytes = cbor2.dumps(payload)

        try:
            self.public_key.verify(credential.signature, payload_bytes)
        except InvalidSignature:
            raise ValueError("Invalid signature")

        # Check PID/UID binding
        if credential.pid != os.getpid():
            raise ValueError(f"PID mismatch: credential has {credential.pid}, current is {os.getpid()}")
        if credential.uid != os.getuid():
            raise ValueError(f"UID mismatch: credential has {credential.uid}, current is {os.getuid()}")

        if credential.expires_at <= int(time.time()):
            raise ValueError("Credential expired")

        if credential.role not in {
            "orchestrator", "product_manager", "system_architect", "task_planner",
            "frontend_engineer", "backend_engineer", "qa_engineer", "code_auditor"
        }:
            raise ValueError(f"Invalid role: {credential.role}")

    def _activate_session(self, sock: socket.socket, credential: AgentCredential) -> None:
        """Activate the session with the launcher by presenting the credential for nonce consumption."""
        activation_request = {
            "type": "activate",
            "version": 1,
            "session_id": credential.session_id,
            "nonce": credential.nonce.hex(),
        }
        self._send_message(sock, activation_request)
        response = self._receive_message(sock)
        if response is None:
            raise RuntimeError("No response from launcher during activation")
        if response.get("type") == "error":
            raise RuntimeError(f"Activation failed: {response.get('code')}: {response.get('message')}")
        if response.get("type") != "activated":
            raise RuntimeError(f"Unexpected activation response type: {response.get('type')}")

    def _send_message(self, sock: socket.socket, message: dict):
        """Send a length-prefixed CBOR message."""
        import cbor2
        payload = cbor2.dumps(message)
        if len(payload) > 65535:
            raise ValueError("Message too large")
        header = struct.pack(">H", len(payload))
        sock.sendall(header + payload)

    def _receive_message(self, sock: socket.socket) -> Optional[dict]:
        """Receive a length-prefixed CBOR message."""
        import cbor2
        length_bytes = sock.recv(2)
        if not length_bytes:
            return None
        length = struct.unpack(">H", length_bytes)[0]

        if length > 1024 * 1024:  # 1MB max
            raise ValueError("Message too large")

        data = b""
        while len(data) < length:
            chunk = sock.recv(length - len(data))
            if not chunk:
                return None
            data += chunk
        return cbor2.loads(data)

    def close(self):
        """Clean up resources."""
        pass


def authenticate_proxy(launcher_socket: str = "/var/run/mcp_governance/launcher.sock",
                       public_key_path: Optional[str] = None) -> tuple[str, str]:
    """
    Convenience function to authenticate a proxy and return (role, session_id).

    Returns (role, session_id) on success.
    Raises exception on failure.
    """
    auth = ProxyAuth(launcher_socket, public_key_path)
    credential = auth.authenticate()
    return credential.role, credential.session_id


if __name__ == "__main__":
    import sys
    try:
        role, session_id = authenticate_proxy()
        print(f"Authenticated as {role}, session: {session_id}")
        sys.exit(0)
    except Exception as e:
        print(f"Authentication failed: {e}", file=sys.stderr)
        sys.exit(1)