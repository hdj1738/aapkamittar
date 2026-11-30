"""Integration Coordinator (Component E).

Discovers registered agent branches, collects change reports, compares changes
against a common base commit, detects conflicts, runs integration gates, and
produces integration-readiness reports.

The coordinator prepares integration but does NOT:
  - Automatically merge branches
  - Force-push
  - Delete branches
  - Overwrite files
  - Automatically resolve conflicts
  - Bypass human approval
  - Modify another agent's worktree
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .detector import ChangeReport, GitChangeDetector
from .engine import ConflictEngine, ConflictDetectionResult, ConflictEngineConfig
from .gates import GateConfig, GateEvaluationResult, IntegrationGateEngine
from .models import (
    Conflict,
    ConflictSeverity,
    ConflictState,
    GateOutcome,
    GateResult,
    IntegrationReport,
    IntegrationReadiness,
    OwnershipRecord,
    utc_now,
    validate_agent_id,
    validate_branch,
)
from .store import ConflictStore


@dataclass(frozen=True)
class AgentBranchInfo:
    """Information about a registered agent branch."""

    agent_id: str
    branch: str
    worktree_path: str
    base_commit: str
    task_id: str
    ownership_record_id: Optional[str] = None


@dataclass(frozen=True)
class IntegrationPlan:
    """A recommended integration order for multiple branches."""

    plan_id: str
    base_commit: str
    recommended_order: Tuple[str, ...]  # branch names in order
    dependencies: Dict[str, Tuple[str, ...]]  # branch -> deps
    blocked_branches: Tuple[str, ...]
    reasoning: str
    generated_at: str

    def as_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "base_commit": self.base_commit,
            "recommended_order": list(self.recommended_order),
            "dependencies": {k: list(v) for k, v in self.dependencies.items()},
            "blocked_branches": list(self.blocked_branches),
            "reasoning": self.reasoning,
            "generated_at": self.generated_at,
        }


class IntegrationCoordinator:
    """Coordinates integration across multiple agent branches."""

    def __init__(
        self,
        repo_path: str,
        *,
        store: Optional[ConflictStore] = None,
        gate_config: Optional[GateConfig] = None,
        conflict_config: Optional[ConflictEngineConfig] = None,
    ) -> None:
        self.repo_path = os.path.abspath(repo_path)
        self.store = store
        self.gate_config = gate_config or GateConfig()
        self.conflict_config = conflict_config or ConflictEngineConfig()
        self._agent_branches: Dict[str, AgentBranchInfo] = {}
        self._detector = GitChangeDetector(self.repo_path)

    # ------------------------------------------------------------- agent registration
    def register_agent_branch(
        self,
        *,
        agent_id: str,
        branch: str,
        worktree_path: str,
        base_commit: str,
        task_id: str,
        ownership_record_id: Optional[str] = None,
    ) -> AgentBranchInfo:
        validate_agent_id(agent_id)
        validate_branch(branch)
        info = AgentBranchInfo(
            agent_id=agent_id,
            branch=branch,
            worktree_path=worktree_path,
            base_commit=base_commit,
            task_id=task_id,
            ownership_record_id=ownership_record_id,
        )
        self._agent_branches[agent_id] = info
        return info

    def get_agent_branch(self, agent_id: str) -> Optional[AgentBranchInfo]:
        return self._agent_branches.get(agent_id)

    def list_agent_branches(self) -> Tuple[AgentBranchInfo, ...]:
        return tuple(self._agent_branches.values())

    def remove_agent_branch(self, agent_id: str) -> bool:
        if agent_id in self._agent_branches:
            del self._agent_branches[agent_id]
            return True
        return False

    # ------------------------------------------------------------- scanning
    def scan_all_branches(
        self,
        base_commit: Optional[str] = None,
        include_line_ranges: bool = True,
    ) -> Tuple[ChangeReport, ...]:
        """Scan all registered agent branches for changes."""
        reports: List[ChangeReport] = []
        branches = [info.branch for info in self._agent_branches.values()]
        base = base_commit or self._detector.current_commit()

        for branch in branches:
            try:
                report = self._detector.branch_changes(
                    branch,
                    base_commit=base,
                    include_line_ranges=include_line_ranges,
                )
                reports.append(report)
            except Exception:
                # Branch may not exist locally; skip with empty report
                reports.append(ChangeReport(
                    branch=branch,
                    commit_sha="",
                    base_commit=base,
                    base_commit_matches=False,
                    changes=(),
                    modified_files=(),
                    added_files=(),
                    deleted_files=(),
                    renamed_files=(),
                    untracked_files=(),
                    working_tree_dirty=False,
                    generated_at=utc_now(),
                ))
        return tuple(reports)

    # ------------------------------------------------------------- conflict detection
    def detect_conflicts(
        self,
        base_commit: Optional[str] = None,
        ownership_records: Optional[Sequence[OwnershipRecord]] = None,
        include_line_ranges: bool = True,
    ) -> ConflictDetectionResult:
        """Run conflict detection across all registered branches."""
        engine = ConflictEngine(
            self.repo_path,
            config=self.conflict_config,
            ownership_records=ownership_records,
        )
        branches = [info.branch for info in self._agent_branches.values()]
        return engine.detect_all(
            branches,
            base_commit=base_commit,
            include_line_ranges=include_line_ranges,
        )

    # ------------------------------------------------------------- integration check
    def check_integration(
        self,
        *,
        agent_id: str,
        base_commit: Optional[str] = None,
        test_summary: Optional[Dict[str, Any]] = None,
        htil_approval_ids: Optional[Sequence[str]] = None,
        htil_approval_satisfied: bool = False,
        ownership_records: Optional[Sequence[OwnershipRecord]] = None,
    ) -> GateEvaluationResult:
        """Run integration gates for a specific agent's branch."""
        info = self._agent_branches.get(agent_id)
        if info is None:
            raise ValueError(f"no registered branch for agent '{agent_id}'")

        base = base_commit or info.base_commit

        # Scan the agent's branch
        report = self._detector.branch_changes(
            info.branch,
            base_commit=base,
            include_line_ranges=True,
        )

        # Run conflict detection across all branches
        engine = ConflictEngine(
            self.repo_path,
            config=self.conflict_config,
            ownership_records=ownership_records,
        )
        branches = [b.branch for b in self._agent_branches.values()]
        conflict_result = engine.detect_all(
            branches,
            base_commit=base,
            include_line_ranges=True,
        )

        # Run integration gates
        gate_engine = IntegrationGateEngine(
            config=self.gate_config,
            store=self.store,
            conflict_engine=engine,
        )
        return gate_engine.evaluate(
            branch=info.branch,
            agent_id=agent_id,
            base_commit=base,
            change_report=report,
            conflict_result=conflict_result,
            test_summary=test_summary,
            htil_approval_ids=htil_approval_ids,
            htil_approval_satisfied=htil_approval_satisfied,
        )

    # ------------------------------------------------------------- reporting
    def generate_report(
        self,
        *,
        agent_id: str,
        base_commit: Optional[str] = None,
        test_summary: Optional[Dict[str, Any]] = None,
        htil_approval_ids: Optional[Sequence[str]] = None,
        htil_approval_satisfied: bool = False,
        ownership_records: Optional[Sequence[OwnershipRecord]] = None,
    ) -> IntegrationReport:
        """Generate a complete integration-readiness report."""
        from .models import IntegrationReport, new_id

        info = self._agent_branches.get(agent_id)
        if info is None:
            raise ValueError(f"no registered branch for agent '{agent_id}'")

        base = base_commit or info.base_commit

        # Scan branch
        report = self._detector.branch_changes(
            info.branch,
            base_commit=base,
            include_line_ranges=True,
        )

        # Conflict detection
        engine = ConflictEngine(
            self.repo_path,
            config=self.conflict_config,
            ownership_records=ownership_records,
        )
        branches = [b.branch for b in self._agent_branches.values()]
        conflict_result = engine.detect_all(
            branches,
            base_commit=base,
            include_line_ranges=True,
        )

        # Gate evaluation
        gate_engine = IntegrationGateEngine(
            config=self.gate_config,
            store=self.store,
            conflict_engine=engine,
        )
        gate_result = gate_engine.evaluate(
            branch=info.branch,
            agent_id=agent_id,
            base_commit=base,
            change_report=report,
            conflict_result=conflict_result,
            test_summary=test_summary or {},
            htil_approval_ids=htil_approval_ids,
            htil_approval_satisfied=htil_approval_satisfied,
        )

        # Build recommendations
        recommendations = list(gate_result.readiness.recommended_actions)

        # Collect ownership violations
        ownership_violations: List[str] = []
        protected_changes: List[str] = []
        for c in conflict_result.conflicts:
            if c.category == "ownership_violation":
                ownership_violations.extend(c.files)
            if c.category == "protected_file_violation":
                protected_changes.extend(c.files)

        integration_report = IntegrationReport(
            report_id=new_id("REPORT"),
            branch=info.branch,
            agent_id=agent_id,
            base_commit=base,
            readiness=gate_result.readiness.decision,
            gates=gate_result.gate_results,
            conflicts=conflict_result.conflicts,
            changed_files=report.modified_files + report.added_files + report.deleted_files + report.renamed_files,
            ownership_violations=tuple(ownership_violations),
            protected_file_changes=tuple(protected_changes),
            test_summary=test_summary or {},
            recommendations=tuple(recommendations),
            generated_at=utc_now(),
        )

        # Persist if store available
        if self.store is not None:
            self.store.create_report(integration_report)

        return integration_report

    # ------------------------------------------------------------- planning
    def plan_integration(
        self,
        base_commit: Optional[str] = None,
        ownership_records: Optional[Sequence[OwnershipRecord]] = None,
    ) -> IntegrationPlan:
        """Propose a safe integration order for all registered branches."""
        base = base_commit or self._detector.current_commit()
        branches = [info.branch for info in self._agent_branches.values()]

        # Detect conflicts
        engine = ConflictEngine(
            self.repo_path,
            config=self.conflict_config,
            ownership_records=ownership_records,
        )
        conflict_result = engine.detect_all(
            branches,
            base_commit=base,
            include_line_ranges=True,
        )

        # Determine blocked branches (those with critical/unresolved conflicts)
        blocked: List[str] = []
        branch_conflicts: Dict[str, List[Conflict]] = {b: [] for b in branches}
        for c in conflict_result.conflicts:
            if c.status != ConflictState.DETECTED.value:
                continue
            for branch in c.branches:
                if branch in branch_conflicts:
                    branch_conflicts[branch].append(c)
                    if c.severity in (ConflictSeverity.CRITICAL.value, ConflictSeverity.HIGH.value):
                        if branch not in blocked:
                            blocked.append(branch)

        # Determine dependencies: if two branches touch the same file, they're coupled
        dependencies: Dict[str, Tuple[str, ...]] = {}
        overlapping = conflict_result.overlapping_files
        for file_path, branch_list in overlapping.items():
            for branch in branch_list:
                deps = set(dependencies.get(branch, ()))
                for other in branch_list:
                    if other != branch:
                        deps.add(other)
                dependencies[branch] = tuple(sorted(deps))

        # Simple topological ordering: non-blocked branches first, then blocked
        non_blocked = [b for b in branches if b not in blocked]
        recommended_order = tuple(non_blocked + blocked)

        reasoning = (
            f"Recommended integration order for {len(branches)} branch(es) "
            f"against base {base[:12]}... "
        )
        if blocked:
            reasoning += (
                f"{len(blocked)} branch(es) have blocking conflicts and "
                "should be integrated last, after resolution."
            )
        else:
            reasoning += "No blocking conflicts detected."

        return IntegrationPlan(
            plan_id=f"PLAN-{base[:8].upper()}",
            base_commit=base,
            recommended_order=recommended_order,
            dependencies=dependencies,
            blocked_branches=tuple(blocked),
            reasoning=reasoning,
            generated_at=utc_now(),
        )