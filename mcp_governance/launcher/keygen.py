#!/usr/bin/env python3
"""Generate Ed25519 keypair for the trusted launcher."""

import os
import sys
from pathlib import Path

# Ensure we can import from parent directory
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives import serialization


def generate_keypair(key_dir: str) -> tuple[bytes, bytes]:
    """Generate Ed25519 keypair and return (private_key, public_key) as raw bytes."""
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

    # Write private key (0600 - only owner can read/write)
    with open(private_path, "wb") as f:
        f.write(private_bytes)
    os.chmod(private_path, 0o600)

    # Write public key (0644 - readable by all, writable by owner)
    with open(public_path, "wb") as f:
        f.write(public_bytes)
    os.chmod(public_path, 0o644)

    print(f"Private key written to: {private_path} (mode 0600)")
    print(f"Public key written to: {public_path} (mode 0644)")


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Generate Ed25519 keypair for MCP launcher")
    parser.add_argument(
        "--key-dir",
        default=os.path.expanduser("~/.mcp_governance"),
        help="Directory to store keys (default: ~/.mcp_governance)",
    )
    parser.add_argument(
        "--distribute",
        action="store_true",
        help="Also distribute public key to agent home directories",
    )
    args = parser.parse_args()

    # Generate keypair
    private_bytes, public_bytes = generate_keypair(args.key_dir)

    # Write keys
    write_keys(args.key_dir, private_bytes, public_bytes)

    if args.distribute:
        # Distribute to agent users
        import pwd
        import grp
        import shutil

        agents = [
            "mcp_orchestrator", "mcp_pm", "mcp_sa", "mcp_tp",
            "mcp_fe", "mcp_be", "mcp_qa", "mcp_ca"
        ]

        for agent in agents:
            try:
                user = pwd.getpwnam(agent)
                agent_key_dir = os.path.join(user.pw_dir, ".mcp_governance")
                os.makedirs(agent_key_dir, exist_ok=True)
                public_dest = os.path.join(agent_key_dir, "launcher.pub")
                shutil.copy2(os.path.join(args.key_dir, "launcher.pub"), public_dest)
                os.chown(agent_key_dir, user.pw_uid, user.pw_gid)
                os.chown(public_dest, user.pw_uid, user.pw_gid)
                print(f"Distributed public key to {agent}: {public_dest}")
            except KeyError:
                print(f"User {agent} does not exist, skipping")


if __name__ == "__main__":
    main()