#!/usr/bin/env python3
"""Credential signing and verification for the trusted launcher."""

import os
import json
import struct
import time
import hashlib
import secrets
from dataclasses import dataclass, asdict
from typing import Optional, Dict, Any, Tuple
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives import serialization
from cryptography.exceptions import InvalidSignature

import cbor2


# Constants
PROTOCOL_VERSION = 1
DEFAULT_TTL = 900  # 15 minutes
NONCE_SIZE = 32
KEY_ID_PREFIX = "sha256:"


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

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for CBOR serialization."""
        return {
            "role": self.role,
            "uid": self.uid,
            "pid": self.pid,
            "session_id": self.session_id,
            "nonce": self.nonce.hex(),
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "key_id": self.key_id,
            "signature": self.signature.hex(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AgentCredential":
        return cls(
            role=data["role"],
            uid=data["uid"],
            pid=data["pid"],
            session_id=data["session_id"],
            nonce=bytes.fromhex(data["nonce"]),
            issued_at=data["issued_at"],
            expires_at=data["expires_at"],
            key_id=data["key_id"],
            signature=bytes.fromhex(data["signature"]),
        )

    def to_cbor(self) -> bytes:
        """Serialize to CBOR (without signature for signing)."""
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

    def to_cbor_with_sig(self) -> bytes:
        """Serialize full credential with signature to CBOR."""
        return cbor2.dumps({
            "role": self.role,
            "uid": self.uid,
            "pid": self.pid,
            "session_id": self.session_id,
            "nonce": self.nonce,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "key_id": self.key_id,
            "signature": self.signature,
        })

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


class CredentialManager:
    """Manages credential signing and verification."""

    def __init__(self, private_key_path: str, public_key_path: str):
        self.private_key_path = private_key_path
        self.public_key_path = public_key_path
        self._private_key: Optional[ed25519.Ed25519PrivateKey] = None
        self._public_key: Optional[ed25519.Ed25519PublicKey] = None
        self._public_key_bytes: Optional[bytes] = None
        self._key_id: Optional[str] = None

    @property
    def private_key(self) -> ed25519.Ed25519PrivateKey:
        if self._private_key is None:
            self._load_private_key()
        return self._private_key

    @property
    def public_key(self) -> ed25519.Ed25519PublicKey:
        if self._public_key is None:
            self._load_public_key()
        return self._public_key

    @property
    def public_key_bytes(self) -> bytes:
        if self._public_key_bytes is None:
            self._load_public_key()
        return self._public_key_bytes

    @property
    def key_id(self) -> str:
        if self._key_id is None:
            self._compute_key_id()
        return self._key_id

    def _load_private_key(self):
        with open(self.private_key_path, "rb") as f:
            private_bytes = f.read()
        self._private_key = ed25519.Ed25519PrivateKey.from_private_bytes(private_bytes)

    def _load_public_key(self):
        with open(self.public_key_path, "rb") as f:
            self._public_key_bytes = f.read()
        self._public_key = ed25519.Ed25519PublicKey.from_public_bytes(self._public_key_bytes)

    def _compute_key_id(self):
        digest = hashlib.sha256(self.public_key_bytes).digest()
        self._key_id = KEY_ID_PREFIX + digest.hex()

    def sign_credential(self, credential: AgentCredential) -> bytes:
        """Sign a credential and return the signature."""
        payload = credential.payload_for_signing()
        return self.private_key.sign(payload)

    def verify_credential(self, credential: AgentCredential) -> bool:
        """Verify a credential's signature."""
        try:
            payload = credential.payload_for_signing()
            self.public_key.verify(credential.signature, payload)
            return True
        except InvalidSignature:
            return False

    def create_credential(
        self,
        role: str,
        uid: int,
        pid: int,
        session_id: str,
        nonce: bytes,
        ttl: int = 900,  # 15 minutes
    ) -> AgentCredential:
        """Create and sign a new credential."""
        now = int(time.time())
        credential = AgentCredential(
            role=role,
            uid=uid,
            pid=pid,
            session_id=session_id,
            nonce=nonce,
            issued_at=int(time.time()),
            expires_at=int(time.time()) + ttl,
            key_id=self.key_id,
            signature=b"",  # Will be filled in
        )
        # Sign the credential
        signature = self.sign_credential(credential)
        credential.signature = signature
        return credential

    def verify_credential_full(self, credential: AgentCredential) -> Tuple[bool, str]:
        """
        Fully verify a credential including all fields.

        Returns (is_valid, error_message).
        """
        # Check key_id matches our current key
        if credential.key_id != self.key_id:
            return False, f"key_id mismatch: expected {self.key_id}, got {credential.key_id}"

        # Check expiry
        now = int(time.time())
        if credential.expires_at <= int(time.time()):
            return False, "credential expired"

        if credential.issued_at > int(time.time()):
            return False, "credential issued in the future"

        # Verify signature
        if not self.verify_credential(credential):
            return False, "invalid signature"

        # Check role validity
        valid_roles = {
            "orchestrator", "product_manager", "system_architect", "task_planner",
            "frontend_engineer", "backend_engineer", "qa_engineer", "code_auditor",
        }
        if credential.role not in valid_roles:
            return False, f"invalid role: {credential.role}"

        return True, "ok"

    def serialize_credential(self, credential: AgentCredential) -> bytes:
        """Serialize credential to CBOR with base64url encoding."""
        import base64
        cbor_data = credential.to_cbor_with_sig()
        return base64.urlsafe_b64encode(cbor_data).rstrip(b"=")

    def deserialize_credential(self, data: bytes) -> AgentCredential:
        """Deserialize credential from base64url-encoded CBOR."""
        import base64
        # Add padding if needed
        padding = 4 - (len(data) % 4)
        if padding != 4:
            data += b"=" * padding
        cbor_data = base64.urlsafe_b64decode(data)
        return AgentCredential.from_cbor(cbor_data)


def generate_nonce() -> bytes:
    """Generate a cryptographically secure 32-byte nonce."""
    return secrets.token_bytes(32)


def compute_key_id(public_key_bytes: bytes) -> str:
    """Compute the key ID (SHA-256 fingerprint) of a public key."""
    digest = hashlib.sha256(public_key_bytes).digest()
    return KEY_ID_PREFIX + digest.hex()


def load_private_key(path: str) -> ed25519.Ed25519PrivateKey:
    with open(path, "rb") as f:
        private_bytes = f.read()
    return ed25519.Ed25519PrivateKey.from_private_bytes(private_bytes)


def load_public_key(path: str) -> ed25519.Ed25519PublicKey:
    with open(path, "rb") as f:
        public_bytes = f.read()
    return ed25519.Ed25519PublicKey.from_public_bytes(public_bytes)


def generate_keypair() -> tuple[bytes, bytes]:
    """Generate a new Ed25519 keypair. Returns (private_bytes, public_bytes)."""
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key()

    private_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return private_bytes, public_bytes


def write_keys(key_dir: str, private_bytes: bytes, public_bytes: bytes) -> None:
    """Write private and public keys to files with correct permissions."""
    os.makedirs(key_dir, exist_ok=True)

    private_path = os.path.join(key_dir, "launcher.key")
    public_path = os.path.join(key_dir, "launcher.pub")

    with open(private_path, "wb") as f:
        f.write(private_bytes)
    os.chmod(private_path, 0o600)

    with open(public_path, "wb") as f:
        f.write(public_bytes)
    os.chmod(public_path, 0o644)

    print(f"Private key written to: {private_path} (mode 0600)")
    print(f"Public key written to: {public_path} (mode 0644)")


def distribute_public_key(key_dir: str, agent_users: list[str]) -> None:
    """Distribute public key to agent user directories."""
    import pwd
    import shutil

    public_src = os.path.join(key_dir, "launcher.pub")
    for agent in agent_users:
        try:
            user = pwd.getpwnam(agent)
            agent_key_dir = os.path.join(user.pw_dir, ".mcp_governance")
            os.makedirs(agent_key_dir, exist_ok=True)
            public_dest = os.path.join(agent_key_dir, "launcher.pub")
            import shutil
            shutil.copy2(os.path.join(key_dir, "launcher.pub"), public_dest)
            os.chown(agent_key_dir, user.pw_uid, user.pw_gid)
            os.chown(public_dest, user.pw_uid, user.pw_gid)
            print(f"Distributed public key to {agent}: {public_dest}")
        except KeyError:
            print(f"User {agent} does not exist, skipping")
        except Exception as e:
            print(f"Failed to distribute to {agent}: {e}")


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Credential management utilities")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Generate keypair
    gen_parser = subparsers.add_parser("generate", help="Generate Ed25519 keypair")
    gen_parser.add_argument("--key-dir", default=os.path.expanduser("~/.mcp_governance"))
    gen_parser.add_argument("--distribute", action="store_true")

    # Sign credential
    sign_parser = subparsers.add_parser("sign", help="Sign a credential")
    sign_parser.add_argument("--private-key", required=True)
    sign_parser.add_argument("--role", required=True)
    sign_parser.add_argument("--uid", type=int, required=True)
    sign_parser.add_argument("--pid", type=int, required=True)
    sign_parser.add_argument("--session-id", required=True)
    sign_parser.add_argument("--nonce", required=True)  # hex
    sign_parser.add_argument("--ttl", type=int, default=900)

    # Verify credential
    verify_parser = subparsers.add_parser("verify", help="Verify a credential")
    verify_parser.add_argument("--public-key", required=True)
    verify_parser.add_argument("--credential", required=True)  # base64url encoded

    args = parser.parse_args()

    if args.command == "generate":
        private_bytes, public_bytes = generate_keypair()
        write_keys(args.key_dir, private_bytes, public_bytes)

        if args.distribute:
            agents = [
                "mcp_orchestrator", "mcp_pm", "mcp_sa", "mcp_tp",
                "mcp_fe", "mcp_be", "mcp_qa", "mcp_ca"
            ]
            import pwd
            import shutil
            for agent in agents:
                try:
                    user = pwd.getpwnam(agent)
                    agent_key_dir = os.path.join(user.pw_dir, ".mcp_governance")
                    os.makedirs(agent_key_dir, exist_ok=True)
                    public_dest = os.path.join(agent_key_dir, "launcher.pub")
                    shutil.copy2(os.path.join(args.key_dir, "launcher.pub"), public_dest)
                    os.chown(agent_key_dir, user.pw_uid, user.pw_gid)
                    os.chown(public_dest, user.pw_uid, user.pw_gid)
                    print(f"Distributed public key to {agent}")
                except KeyError:
                    print(f"User {agent} does not exist, skipping")
    elif args.command == "sign":
        private_key = load_private_key(args.private_key)
        nonce = bytes.fromhex(args.nonce)
        credential = AgentCredential(
            role=args.role,
            uid=args.uid,
            pid=args.pid,
            session_id=args.session_id,
            nonce=nonce,
            issued_at=int(time.time()),
            expires_at=int(time.time()) + args.ttl,
            key_id="",  # Will be computed
            signature=b"",
        )
        # Create credential manager to sign
        import tempfile
        with tempfile.NamedTemporaryFile(mode='wb', delete=False) as f:
            f.write(load_public_key(args.private_key.replace('.key', '.pub')).public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            ))
            pub_temp = f.name

        cm = CredentialManager(args.private_key, pub_temp)
        credential = cm.create_credential(
            role=args.role,
            uid=args.uid,
            pid=args.pid,
            session_id=args.session_id,
            nonce=nonce,
            ttl=args.ttl,
        )
        os.unlink(pub_temp)
        print(credential.to_cbor_with_sig().hex())
    elif args.command == "verify":
        import base64
        import tempfile
        public_key = load_public_key(args.public_key)
        with tempfile.NamedTemporaryFile(mode='wb', delete=False) as f:
            f.write(public_key.public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            ))
            pub_temp = f.name

        cm = CredentialManager("/dev/null", pub_temp)  # private not needed for verify
        os.unlink(pub_temp)

        # Decode credential
        import base64
        cred_data = args.credential
        padding = 4 - (len(cred_data) % 4)
        if padding != 4:
            cred_data += "=" * padding
        cbor_data = base64.urlsafe_b64decode(cred_data)
        credential = AgentCredential.from_cbor(cbor_data)

        cm._public_key = public_key
        cm._public_key_bytes = public_key.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        cm._key_id = "sha256:" + hashlib.sha256(cm._public_key_bytes).hexdigest()

        valid, msg = cm.verify_credential_full(credential)
        print(f"Valid: {valid}, Message: {msg}")


if __name__ == "__main__":
    main()