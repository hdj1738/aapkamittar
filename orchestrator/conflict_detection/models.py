"""Data models, contracts and taxonomy for the conflict detection subsystem.

All timestamps are ISO-8601 UTC strings.  Conflict severity and categories are
enums so the system remains deterministic and inspectable.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16].upper()}"


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class OwnershipScope(str, Enum):
    """Scope of a registered file ownership."""

    EXACT = "exact"          # a single file path
    DIRECTORY = "directory"  # a directory and everything under it
    PATTERN = "pattern"      # a glob pattern


class ConflictCategory(str, Enum):
    """Category of a detected conflict."""

    DIRECT_FILE_CONFLICT = "direct_file_conflict"       # same file, multiple agents
    SEMANTIC_CONFLICT = "semantic_conflict"              # related/shared functionality
    SHARED_CONTRACT_CONFLICT = "shared_contract_conflict"  # APIs, schemas, event contracts
    OWNERSHIP_VIOLATION = "ownership_violation"          # files outside registered ownership
    PROTECTED_FILE_VIOLATION = "protected_file_violation" # restricted/protected files


class ConflictSeverity(str, Enum):
    """Severity of a detected conflict."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ConflictState(str, Enum):
    """Lifecycle state of a conflict record."""

    DETECTED = "DETECTED"
    UNDER_REVIEW = "UNDER_REVIEW"
    RESOLVED = "RESOLVED"
    WAIVED = "WAIVED"
    BLOCKED = "BLOCKED"


class GateOutcome(str, Enum):
    """Outcome of an integration gate evaluation."""

    READY = "READY"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    BLOCKED = "BLOCKED"
    REQUIRES_HUMAN_APPROVAL = "REQUIRES_HUMAN_APPROVAL"


class IntegrationReadiness(str, Enum):
    """Final integration readiness decision."""

    READY = "READY"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    BLOCKED = "BLOCKED"
    REQUIRES_HUMAN_APPROVAL = "REQUIRES_HUMAN_APPROVAL"


# Taxonomy exports
CONFLICT_CATEGORIES = tuple(c.value for c in ConflictCategory)
CONFLICT_SEVERITY_LEVELS = tuple(s.value for s in ConflictSeverity)
CONFLICT_STATES = tuple(s.value for s in ConflictState)
GATE_OUTCOMES = tuple(o.value for o in GateOutcome)

#: Files/directories that are protected and require special authorization.
DEFAULT_PROTECTED_FILES = frozenset({
    "AGENTS.md",
    ".clinerules/01-hard-constraints.md",
    ".clinerules/02-phase-zero-contract.md",
    ".clinerules/03-multi-agent-architecture.md",
    "mcp_governance/manifest.json",
    "mcp_governance/interceptor.py",
    "permission_matrix.json",
    ".mcp.json",
    ".gitignore",
    "opencode.json",
    "src/types/index.ts",
})

#: Directories that are protected.
DEFAULT_PROTECTED_DIRS = frozenset({
    ".git",
    ".clinerules",
    "mcp_governance",
    "src/types",
    "litellm",
})

#: Shared contract paths (schemas, APIs, event contracts).
DEFAULT_SHARED_CONTRACT_PATHS = frozenset({
    "src/types",
    "mcp_governance/manifest.json",
    "permission_matrix.json",
})


# ---------------------------------------------------------------------------
# Ownership record
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OwnershipRecord:
    """A registered file ownership for an agent."""

    record_id: str
    agent_id: str
    task_id: str
    branch: str
    worktree_path: str
    base_commit: str
    files: Tuple[str, ...]          # registered file/dir/pattern entries
    scope: Tuple[str, ...]          # matching scope per file entry
    status: str                     # ACTIVE | RELEASED | EXPIRED
    created_at: str
    updated_at: str
    expires_at: Optional[str] = None
    released_at: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_active(self) -> bool:
        return self.status == "ACTIVE"

    @property
    def is_expired(self) -> bool:
        if self.expires_at is None:
            return False
        return utc_now() >= self.expires_at

    def as_dict(self) -> Dict[str, Any]:
        return {
            "record_id": self.record_id,
            "agent_id": self.agent_id,
            "task_id": self.task_id,
            "branch": self.branch,
            "worktree_path": self.worktree_path,
            "base_commit": self.base_commit,
            "files": list(self.files),
            "scope": list(self.scope),
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "expires_at": self.expires_at,
            "released_at": self.released_at,
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------------------
# Git change
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GitChange:
    """A single file change detected by inspecting Git state."""

    file_path: str
    change_type: str                # added | modified | deleted | renamed | untracked
    branch: str
    commit_sha: Optional[str] = None
    old_path: Optional[str] = None  # for renames
    line_ranges: Tuple[Tuple[int, int], ...] = ()  # (start, end) line ranges
    metadata: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "file_path": self.file_path,
            "change_type": self.change_type,
            "branch": self.branch,
            "commit_sha": self.commit_sha,
            "old_path": self.old_path,
            "line_ranges": [list(r) for r in self.line_ranges],
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------------------
# Conflict
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Conflict:
    """A detected conflict between agent workstreams."""

    conflict_id: str
    category: str                   # ConflictCategory value
    severity: str                   # ConflictSeverity value
    agents: Tuple[str, ...]
    branches: Tuple[str, ...]
    files: Tuple[str, ...]
    evidence: Dict[str, Any]
    explanation: str
    recommended_resolution: str
    status: str                     # ConflictState value
    detected_at: str
    resolved_at: Optional[str] = None
    resolved_by: Optional[str] = None
    resolution_note: Optional[str] = None
    waiver_reason: Optional[str] = None
    waiver_approved_by: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_terminal(self) -> bool:
        return self.status in (
            ConflictState.RESOLVED.value,
            ConflictState.WAIVED.value,
            ConflictState.BLOCKED.value,
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "conflict_id": self.conflict_id,
            "category": self.category,
            "severity": self.severity,
            "agents": list(self.agents),
            "branches": list(self.branches),
            "files": list(self.files),
            "evidence": dict(self.evidence),
            "explanation": self.explanation,
            "recommended_resolution": self.recommended_resolution,
            "status": self.status,
            "detected_at": self.detected_at,
            "resolved_at": self.resolved_at,
            "resolved_by": self.resolved_by,
            "resolution_note": self.resolution_note,
            "waiver_reason": self.waiver_reason,
            "waiver_approved_by": self.waiver_approved_by,
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------------------
# Gate result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GateResult:
    """Result of evaluating a single integration gate."""

    gate_name: str
    outcome: str                    # GateOutcome value
    explanation: str
    details: Dict[str, Any] = field(default_factory=dict)
    conflicts: Tuple[str, ...] = ()  # conflict IDs relevant to this gate
    requires_human_approval: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "gate_name": self.gate_name,
            "outcome": self.outcome,
            "explanation": self.explanation,
            "details": dict(self.details),
            "conflicts": list(self.conflicts),
            "requires_human_approval": self.requires_human_approval,
        }


# ---------------------------------------------------------------------------
# Integration report
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IntegrationReport:
    """A complete integration-readiness report for a branch."""

    report_id: str
    branch: str
    agent_id: str
    base_commit: str
    readiness: str                  # IntegrationReadiness value
    gates: Tuple[GateResult, ...]
    conflicts: Tuple[Conflict, ...]
    changed_files: Tuple[str, ...]
    ownership_violations: Tuple[str, ...]
    protected_file_changes: Tuple[str, ...]
    test_summary: Dict[str, Any]
    recommendations: Tuple[str, ...]
    generated_at: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_blocked(self) -> bool:
        return self.readiness == IntegrationReadiness.BLOCKED.value

    @property
    def requires_human_approval(self) -> bool:
        return self.readiness == IntegrationReadiness.REQUIRES_HUMAN_APPROVAL.value

    @property
    def critical_conflicts(self) -> Tuple[Conflict, ...]:
        return tuple(
            c for c in self.conflicts
            if c.severity == ConflictSeverity.CRITICAL.value
            and not c.is_terminal
        )

    @property
    def high_conflicts(self) -> Tuple[Conflict, ...]:
        return tuple(
            c for c in self.conflicts
            if c.severity == ConflictSeverity.HIGH.value
            and not c.is_terminal
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "report_id": self.report_id,
            "branch": self.branch,
            "agent_id": self.agent_id,
            "base_commit": self.base_commit,
            "readiness": self.readiness,
            "gates": [g.as_dict() for g in self.gates],
            "conflicts": [c.as_dict() for c in self.conflicts],
            "changed_files": list(self.changed_files),
            "ownership_violations": list(self.ownership_violations),
            "protected_file_changes": list(self.protected_file_changes),
            "test_summary": dict(self.test_summary),
            "recommendations": list(self.recommendations),
            "generated_at": self.generated_at,
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------------------
# Readiness decision
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReadinessDecision:
    """Final readiness decision with explanation."""

    decision: str                   # IntegrationReadiness value
    explanation: str
    blocking_conflicts: Tuple[str, ...] = ()
    missing_approvals: Tuple[str, ...] = ()
    recommended_actions: Tuple[str, ...] = ()

    def as_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision,
            "explanation": self.explanation,
            "blocking_conflicts": list(self.blocking_conflicts),
            "missing_approvals": list(self.missing_approvals),
            "recommended_actions": list(self.recommended_actions),
        }


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

_FILE_RE = re.compile(r"^[A-Za-z0-9._\-/]+$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$")


def validate_branch(value: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ValueError("branch must not be empty")
    if not _BRANCH_RE.match(text):
        raise ValueError("branch has an invalid format")
    return text


def validate_agent_id(value: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ValueError("agent_id must not be empty")
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$", text):
        raise ValueError("agent_id has an invalid format")
    return text


def validate_file_path(value: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ValueError("file path must not be empty")
    if ".." in text.split("/"):
        raise ValueError("file path must not contain traversal segments")
    if not _FILE_RE.match(text):
        raise ValueError("file path has an invalid format")
    return text


def conflict_id_from(evidence: Dict[str, Any], category: str) -> str:
    """Deterministic conflict ID from evidence + category."""
    encoded = json.dumps({"category": category, "evidence": evidence},
                         ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
    return f"CONFLICT-{digest.upper()}"
