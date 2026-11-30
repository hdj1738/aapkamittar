"""File Conflict Detection & Integration Gate Engine.

This subsystem is intentionally self-contained and lives alongside the HITL
approval control plane.  It detects file conflicts between parallel AI-agent
development branches, enforces integration gates, and produces
human-readable integration-readiness reports.

It does **not** modify Phase 1 observability, the native orchestrator, the
existing dashboard, the permission manifest, LiteLLM routing, MCP governance,
or the HITL implementation.  It integrates with HITL through an adapter
interface (requesting approval for HIGH/CRITICAL conflicts) and with Run
Replay through an event contract (documented, not wired by default).

Design notes
------------
* Timestamps are ISO-8601 strings in UTC.
* All persistence is in a dedicated SQLite database (``conflicts.db`` by
  default) with ``conflict_*`` tables, following the same namespacing pattern
  as HITL's ``hitl_*`` tables.
* The detector is read-only: it inspects Git state without modifying the
  working tree.
* Heuristic findings are labelled as potential conflicts, not confirmed
  conflicts.
"""

from __future__ import annotations

from .models import (
    CONFLICT_CATEGORIES,
    CONFLICT_STATES,
    CONFLICT_SEVERITY_LEVELS,
    GATE_OUTCOMES,
    IntegrationReadiness,
    OwnershipScope,
    ReadinessDecision,
    Conflict,
    ConflictCategory,
    ConflictSeverity,
    ConflictState,
    GateOutcome,
    GateResult,
    GitChange,
    IntegrationReport,
    OwnershipRecord,
    conflict_id_from,
    utc_now,
    validate_agent_id,
    validate_branch,
    validate_file_path,
)
from .registry import OwnershipRegistry
from .store import ConflictStore, default_db_path
from .detector import GitChangeDetector
from .engine import ConflictEngine
from .gates import IntegrationGateEngine
from .coordinator import IntegrationCoordinator

__version__ = "1.0.0"

__all__ = [
    "CONFLICT_CATEGORIES",
    "CONFLICT_SEVERITY_LEVELS",
    "CONFLICT_STATES",
    "GATE_OUTCOMES",
    "IntegrationReadiness",
    "OwnershipScope",
    "ReadinessDecision",
    "Conflict",
    "ConflictCategory",
    "ConflictSeverity",
    "ConflictState",
    "GateOutcome",
    "ConflictEngine",
    "ConflictStore",
    "GateResult",
    "GitChange",
    "GitChangeDetector",
    "IntegrationCoordinator",
    "IntegrationGateEngine",
    "IntegrationReport",
    "OwnershipRecord",
    "OwnershipRegistry",
    "__version__",
    "default_db_path",
    "utc_now",
    "validate_agent_id",
    "validate_branch",
    "validate_file_path",
    "conflict_id_from",
]
