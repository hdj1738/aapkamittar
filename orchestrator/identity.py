"""Verified identity interface for the runtime.

Finding from inspecting the existing code:

* ``mcp_governance/interceptor.py`` and ``mcp_governance/manifest.json`` declare
  ``identity_source: trusted_orchestration_metadata``. The interceptor takes the
  role from its ``agent_role`` argument and never from the request payload.
* ``mcp_governance/proxy/auth.py`` implements the stronger E.2.1 launcher
  handshake (Unix socket + kernel credentials + Ed25519 session keys), but it
  requires OS prerequisites that are not provisioned on this machine
  (service users, ``mcp_agents`` group, ``/var/run/mcp_governance``, launchd).

The orchestrator is therefore the trusted orchestration layer: it resolves the
role from its own validated plan and passes it directly to the interceptor.
This is the interface the existing runtime already supports. The launcher path
is reported as unavailable rather than being faked.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Tuple

from .contracts import ROLES
from .errors import ConfigurationError

IDENTITY_SOURCE = "trusted_orchestration_metadata"
LAUNCHER_SOCKET = "/var/run/mcp_governance/launcher.sock"


@dataclass(frozen=True)
class VerifiedIdentity:
    role: str
    source: str
    verified: bool


def verify_manifest_identity(manifest: Dict[str, Any]) -> str:
    """Confirm that the manifest accepts trusted orchestration metadata."""

    source = manifest.get("identity_source")
    if source and source != IDENTITY_SOURCE:
        raise ConfigurationError(
            f"manifest identity_source is '{source}', but the runtime supplies"
            f" '{IDENTITY_SOURCE}'"
        )
    agents = manifest.get("agents")
    if not isinstance(agents, dict):
        raise ConfigurationError("manifest has no agents")
    missing = [role for role in ROLES if role not in agents]
    if missing:
        raise ConfigurationError("manifest is missing roles: " + ", ".join(missing))
    return IDENTITY_SOURCE


def resolve_identity(role: str, manifest: Dict[str, Any]) -> VerifiedIdentity:
    """Return the trusted identity the runtime will pass to the interceptor."""

    if role not in ROLES:
        raise ConfigurationError(f"unknown agent role '{role}'")
    verify_manifest_identity(manifest)
    return VerifiedIdentity(role=role, source=IDENTITY_SOURCE, verified=True)


def launcher_status() -> Tuple[bool, str]:
    """Report whether the kernel-verified launcher path is usable."""

    socket_path = Path(LAUNCHER_SOCKET)
    if socket_path.exists():
        return True, f"launcher socket present at {LAUNCHER_SOCKET}"
    return (
        False,
        "launcher socket not present; kernel-verified credentials require the E.2.1"
        " OS prerequisites (service users, mcp_agents group,"
        " /var/run/mcp_governance, launchd). The runtime uses trusted orchestration"
        " metadata instead.",
    )


def identity_report() -> Dict[str, Any]:
    available, reason = launcher_status()
    return {
        "identity_source": IDENTITY_SOURCE,
        "trusted_layer": "orchestrator",
        "launcher_available": available,
        "launcher_detail": reason,
        "uid": os.getuid(),
    }
