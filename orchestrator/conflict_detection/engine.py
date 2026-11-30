"""Conflict Detection Engine (Component C).

Combines ownership registry data, Git change information, protected-file rules
and shared-contract information to classify and severity-rank conflicts.

Each conflict receives a unique deterministic ID, a category, a severity, and
a human-readable explanation. Heuristic findings are explicitly labelled as
potential conflicts, not confirmed conflicts.
"""

from __future__ import annotations

import fnmatch
import os
import posixpath
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .detector import ChangeReport, GitChangeDetector
from .models import (
    Conflict,
    ConflictCategory,
    ConflictSeverity,
    ConflictState,
    DEFAULT_PROTECTED_DIRS,
    DEFAULT_PROTECTED_FILES,
    DEFAULT_SHARED_CONTRACT_PATHS,
    GitChange,
    OwnershipRecord,
    conflict_id_from,
    utc_now,
    validate_agent_id,
    validate_branch,
    validate_file_path,
)
from .store import _file_covered_by_ownership


@dataclass(frozen=True)
class ConflictEngineConfig:
    """Configuration for the conflict detection engine."""

    protected_files: Tuple[str, ...] = tuple(sorted(DEFAULT_PROTECTED_FILES))
    protected_dirs: Tuple[str, ...] = tuple(sorted(DEFAULT_PROTECTED_DIRS))
    shared_contract_paths: Tuple[str, ...] = tuple(
        sorted(DEFAULT_SHARED_CONTRACT_PATHS)
    )
    # Additional agent-provided protected paths (not from config files)
    extra_protected_files: Tuple[str, ...] = ()
    extra_protected_dirs: Tuple[str, ...] = ()
    extra_shared_contract_paths: Tuple[str, ...] = ()

    @property
    def all_protected_files(self) -> Tuple[str, ...]:
        return tuple(
            sorted(set(self.protected_files) | set(self.extra_protected_files))
        )

    @property
    def all_protected_dirs(self) -> Tuple[str, ...]:
        return tuple(
            sorted(set(self.protected_dirs) | set(self.extra_protected_dirs))
        )

    @property
    def all_shared_contract_paths(self) -> Tuple[str, ...]:
        return tuple(
            sorted(set(self.shared_contract_paths) | set(self.extra_shared_contract_paths))
        )


@dataclass(frozen=True)
class ConflictDetectionResult:
    """Result of running conflict detection across multiple branches."""

    conflicts: Tuple[Conflict, ...]
    reports: Tuple[ChangeReport, ...]
    overlapping_files: Dict[str, List[str]]
    line_range_overlaps: Dict[str, List[Tuple[str, str, Tuple[int, int]]]]
    generated_at: str

    @property
    def critical(self) -> Tuple[Conflict, ...]:
        return tuple(
            c for c in self.conflicts
            if c.severity == ConflictSeverity.CRITICAL.value
        )

    @property
    def high(self) -> Tuple[Conflict, ...]:
        return tuple(
            c for c in self.conflicts
            if c.severity == ConflictSeverity.HIGH.value
        )

    @property
    def unresolved(self) -> Tuple[Conflict, ...]:
        return tuple(
            c for c in self.conflicts
            if c.status == ConflictState.DETECTED.value
        )


class ConflictEngine:
    """Detects and classifies conflicts across agent workstreams."""

    def __init__(
        self,
        repo_path: str,
        *,
        config: Optional[ConflictEngineConfig] = None,
        ownership_records: Optional[Sequence[OwnershipRecord]] = None,
        store: Optional[ConflictStore] = None,
    ) -> None:
        self.repo_path = os.path.abspath(repo_path)
        self.config = config or ConflictEngineConfig()
        self._ownership: List[OwnershipRecord] = list(ownership_records or [])
        self._store = store
        self._detector = GitChangeDetector(self.repo_path)

    # ------------------------------------------------------------- ownership
    def set_ownership_records(self, records: Sequence[OwnershipRecord]) -> None:
        self._ownership = list(records)

    def add_ownership_record(self, record: OwnershipRecord) -> None:
        self._ownership.append(record)

    def active_ownership(self) -> List[OwnershipRecord]:
        return [r for r in self._ownership if r.is_active and not r.is_expired]

    # ------------------------------------------------------------- detection
    def detect_all(
        self,
        branches: Sequence[str],
        base_commit: Optional[str] = None,
        include_line_ranges: bool = True,
    ) -> ConflictDetectionResult:
        """Run conflict detection across all *branches* compared to *base_commit*."""
        reports: List[ChangeReport] = []
        for branch in branches:
            report = self._detector.branch_changes(
                branch,
                base_commit=base_commit,
                include_line_ranges=include_line_ranges,
            )
            reports.append(report)

        overlaps = GitChangeDetector.find_overlapping_files(reports)
        line_overlaps = GitChangeDetector.find_overlapping_line_ranges(reports)

        conflicts: List[Conflict] = []

        # Direct file conflicts: same file changed by multiple branches
        for file_path, branch_list in overlaps.items():
            involved_agents = self._agents_for_branches(branch_list)
            conflicts.append(self._make_conflict(
                category=ConflictCategory.DIRECT_FILE_CONFLICT,
                severity=ConflictSeverity.HIGH,
                agents=involved_agents,
                branches=tuple(branch_list),
                files=(file_path,),
                evidence={
                    "file_path": file_path,
                    "branches": list(branch_list),
                    "change_types": self._change_types_for_file(reports, file_path),
                },
                explanation=(
                    f"File '{file_path}' is modified by {len(branch_list)} "
                    f"branches: {', '.join(branch_list)}"
                ),
                recommended_resolution=(
                    "Coordinate between the involved agents to decide which"
                    " change takes precedence, then rebase or merge manually."
                ),
            ))

        # Line-range overlaps (heuristic - potential semantic conflict)
        for file_path, overlap_list in line_overlaps.items():
            branches_involved = sorted({b for b, _, _ in overlap_list})
            agents = self._agents_for_branches(branches_involved)
            conflicts.append(self._make_conflict(
                category=ConflictCategory.SEMANTIC_CONFLICT,
                severity=ConflictSeverity.MEDIUM,
                agents=agents,
                branches=tuple(branches_involved),
                files=(file_path,),
                evidence={
                    "file_path": file_path,
                    "overlapping_ranges": [
                        {"branch_a": a, "branch_b": b, "range": list(r)}
                        for a, b, r in overlap_list
                    ],
                    "note": "heuristic - overlapping line ranges are potential, not confirmed",
                },
                explanation=(
                    f"Branches {', '.join(branches_involved)} touch overlapping"
                    f" line ranges in '{file_path}'. This is a potential semantic"
                    " conflict requiring manual review."
                ),
                recommended_resolution=(
                    "Review the overlapping changes manually to determine"
                    " whether they are compatible."
                ),
            ))

        # Ownership violations: changed files outside registered ownership
        ownership_by_file: Dict[str, List[OwnershipRecord]] = {}
        for report in reports:
            for change in report.changes:
                if change.change_type in ("added", "modified", "deleted", "renamed"):
                    owners = self._find_owners_for_file(change.file_path)
                    ownership_by_file.setdefault(change.file_path, [])
                    for o in owners:
                        if o not in ownership_by_file[change.file_path]:
                            ownership_by_file[change.file_path].append(o)

        for file_path, owners in ownership_by_file.items():
            # Find which branches changed this file without ownership
            for report in reports:
                for change in report.changes:
                    if change.file_path != file_path:
                        continue
                    if change.change_type not in ("added", "modified", "deleted", "renamed"):
                        continue
                    if not owners:
                        conflicts.append(self._make_conflict(
                            category=ConflictCategory.OWNERSHIP_VIOLATION,
                            severity=ConflictSeverity.HIGH,
                            agents=(self._agent_for_branch(report.branch),),
                            branches=(report.branch,),
                            files=(file_path,),
                            evidence={
                                "file_path": file_path,
                                "branch": report.branch,
                                "change_type": change.change_type,
                                "reason": "no registered owner for this file",
                            },
                            explanation=(
                                f"Branch '{report.branch}' changed '{file_path}'"
                                " but no agent has registered ownership of it."
                            ),
                            recommended_resolution=(
                                "Register ownership for this file before"
                                " integrating, or confirm the change is"
                                " authorized by the relevant agent."
                            ),
                        ))
                    elif not any(
                        o.agent_id == self._agent_for_branch(report.branch)
                        for o in owners
                    ):
                        conflicts.append(self._make_conflict(
                            category=ConflictCategory.OWNERSHIP_VIOLATION,
                            severity=ConflictSeverity.HIGH,
                            agents=tuple(o.agent_id for o in owners)
                            + (self._agent_for_branch(report.branch),),
                            branches=(report.branch,),
                            files=(file_path,),
                            evidence={
                                "file_path": file_path,
                                "branch": report.branch,
                                "change_type": change.change_type,
                                "registered_owners": [o.agent_id for o in owners],
                                "reason": "file is owned by another agent",
                            },
                            explanation=(
                                f"Branch '{report.branch}' changed '{file_path}'"
                                " which is registered to agent(s):"
                                f" {', '.join(o.agent_id for o in owners)}."
                            ),
                            recommended_resolution=(
                                "Obtain approval from the owning agent(s)"
                                " before integrating this change."
                            ),
                        ))

        # Protected-file violations
        for report in reports:
            for change in report.changes:
                if change.change_type not in ("added", "modified", "deleted", "renamed"):
                    continue
                if self._is_protected_file(change.file_path):
                    conflicts.append(self._make_conflict(
                        category=ConflictCategory.PROTECTED_FILE_VIOLATION,
                        severity=ConflictSeverity.CRITICAL,
                        agents=(self._agent_for_branch(report.branch),),
                        branches=(report.branch,),
                        files=(change.file_path,),
                        evidence={
                            "file_path": change.file_path,
                            "branch": report.branch,
                            "change_type": change.change_type,
                            "reason": "protected file modified",
                        },
                        explanation=(
                            f"Branch '{report.branch}' modified protected file"
                            f" '{change.file_path}'. This requires special"
                            " authorization."
                        ),
                        recommended_resolution=(
                            "Obtain explicit human approval before integrating"
                            " changes to protected files."
                        ),
                    ))

        # Shared contract conflicts
        for report in reports:
            for change in report.changes:
                if change.change_type not in ("added", "modified", "deleted", "renamed"):
                    continue
                if self._is_shared_contract(change.file_path):
                    conflicts.append(self._make_conflict(
                        category=ConflictCategory.SHARED_CONTRACT_CONFLICT,
                        severity=ConflictSeverity.HIGH,
                        agents=(self._agent_for_branch(report.branch),),
                        branches=(report.branch,),
                        files=(change.file_path,),
                        evidence={
                            "file_path": change.file_path,
                            "branch": report.branch,
                            "change_type": change.change_type,
                            "reason": "shared contract modified",
                        },
                        explanation=(
                            f"Branch '{report.branch}' modified shared contract"
                            f" '{change.file_path}'. This affects all agents and"
                            " requires coordination."
                        ),
                        recommended_resolution=(
                            "Review with all affected agents and obtain"
                            " consensus before integrating."
                        ),
                    ))

        # Deduplicate conflicts by ID
        seen: Set[str] = set()
        unique: List[Conflict] = []
        for c in conflicts:
            if c.conflict_id not in seen:
                seen.add(c.conflict_id)
                unique.append(c)

        return ConflictDetectionResult(
            conflicts=tuple(unique),
            reports=tuple(reports),
            overlapping_files=overlaps,
            line_range_overlaps=line_overlaps,
            generated_at=utc_now(),
        )

    # ------------------------------------------------------------- helpers
    def _make_conflict(
        self,
        *,
        category: ConflictCategory,
        severity: ConflictSeverity,
        agents: Sequence[str],
        branches: Sequence[str],
        files: Sequence[str],
        evidence: Dict[str, Any],
        explanation: str,
        recommended_resolution: str,
    ) -> Conflict:
        validated_agents = tuple(
            validate_agent_id(a) for a in agents if a
        )
        validated_branches = tuple(
            validate_branch(b) for b in branches if b
        )
        validated_files = tuple(
            validate_file_path(f) for f in files if f
        )

        conflict_id = conflict_id_from(
            {
                "category": category.value,
                "agents": sorted(validated_agents),
                "branches": sorted(validated_branches),
                "files": sorted(validated_files),
                "evidence": evidence,
            },
            category.value,
        )

        return Conflict(
            conflict_id=conflict_id,
            category=category.value,
            severity=severity.value,
            agents=validated_agents,
            branches=validated_branches,
            files=validated_files,
            evidence=evidence,
            explanation=explanation,
            recommended_resolution=recommended_resolution,
            status=ConflictState.DETECTED.value,
            detected_at=utc_now(),
        )

    def _agents_for_branches(self, branches: Sequence[str]) -> Tuple[str, ...]:
        agents: Set[str] = set()
        for branch in branches:
            agent = self._agent_for_branch(branch)
            if agent:
                agents.add(agent)
        return tuple(sorted(agents))

    def _agent_for_branch(self, branch: str) -> str:
        """Look up the agent registered for a branch."""
        for record in self.active_ownership():
            if record.branch == branch:
                return record.agent_id
        return ""

    def _find_owners_for_file(self, file_path: str) -> List[OwnershipRecord]:
        normalized = file_path.replace("\\", "/").strip("/")
        results: List[OwnershipRecord] = []
        for record in self.active_ownership():
            if _file_covered_by_ownership(normalized, record):
                results.append(record)
        return results

    def _is_protected_file(self, file_path: str) -> bool:
        norm = file_path.replace("\\", "/").strip("/")
        # Exact match
        if norm in self.config.all_protected_files:
            return True
        # Directory prefix match
        for protected_dir in self.config.all_protected_dirs:
            if norm == protected_dir or norm.startswith(protected_dir + "/"):
                return True
        # Glob pattern match for protected files
        for pattern in self.config.all_protected_files:
            if fnmatch.fnmatch(norm, pattern):
                return True
        return False

    def _is_shared_contract(self, file_path: str) -> bool:
        norm = file_path.replace("\\", "/").strip("/")
        for path in self.config.all_shared_contract_paths:
            if norm == path or norm.startswith(path + "/"):
                return True
            if fnmatch.fnmatch(norm, path):
                return True
        return False

    def _change_types_for_file(
        self, reports: Sequence[ChangeReport], file_path: str
    ) -> Dict[str, str]:
        result: Dict[str, str] = {}
        for report in reports:
            for change in report.changes:
                if change.file_path == file_path:
                    result[report.branch] = change.change_type
        return result
