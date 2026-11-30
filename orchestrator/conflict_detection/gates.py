"""Integration Gate Engine (Component D).

Determines whether an agent's branch is ready for integration by evaluating
configurable gates:

  1. Git cleanliness
  2. File ownership
  3. Conflict detection
  4. Protected-file safety
  5. Test evidence
  6. Integration readiness

Every decision includes a clear explanation. Gates never merge branches or
modify the working tree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .detector import ChangeReport
from .engine import ConflictEngine, ConflictDetectionResult
from .models import (
    DEFAULT_PROTECTED_FILES,
    DEFAULT_PROTECTED_DIRS,
    ConflictSeverity,
    ConflictState,
    GateOutcome,
    GateResult,
    IntegrationReadiness,
    ReadinessDecision,
    utc_now,
)
from .store import ConflictStore


@dataclass(frozen=True)
class GateConfig:
    """Configuration for integration gates."""

    require_clean_working_tree: bool = True
    allow_untracked: bool = True
    require_ownership: bool = True
    block_on_critical_conflicts: bool = True
    block_on_high_conflicts: bool = False
    require_tests: bool = False
    protected_files: Tuple[str, ...] = tuple(sorted(DEFAULT_PROTECTED_FILES))
    protected_dirs: Tuple[str, ...] = tuple(sorted(DEFAULT_PROTECTED_DIRS))
    # Gate names in evaluation order
    gate_order: Tuple[str, ...] = (
        "git_cleanliness",
        "file_ownership",
        "conflict_detection",
        "protected_file_safety",
        "test_evidence",
        "integration_readiness",
    )


@dataclass(frozen=True)
class GateEvaluationResult:
    """Complete result of running all integration gates."""

    gate_results: Tuple[GateResult, ...]
    readiness: ReadinessDecision
    conflicts: Tuple[ConflictDetectionResult, ...] = ()

    @property
    def overall_outcome(self) -> str:
        return self.readiness.decision

    @property
    def is_blocked(self) -> bool:
        return self.readiness.decision == IntegrationReadiness.BLOCKED.value

    @property
    def requires_human_approval(self) -> bool:
        return self.readiness.decision == IntegrationReadiness.REQUIRES_HUMAN_APPROVAL.value


class IntegrationGateEngine:
    """Evaluates integration gates for a branch."""

    def __init__(
        self,
        *,
        config: Optional[GateConfig] = None,
        store: Optional[ConflictStore] = None,
        conflict_engine: Optional[ConflictEngine] = None,
    ) -> None:
        self.config = config or GateConfig()
        self.store = store
        self.conflict_engine = conflict_engine

    # ------------------------------------------------------------- evaluation
    def evaluate(
        self,
        *,
        branch: str,
        agent_id: str,
        base_commit: str,
        change_report: ChangeReport,
        conflict_result: ConflictDetectionResult,
        test_summary: Optional[Dict[str, Any]] = None,
        htil_approval_ids: Optional[Sequence[str]] = None,
        htil_approval_satisfied: bool = False,
    ) -> GateEvaluationResult:
        """Run all configured gates and produce a readiness decision."""

        gate_results: List[GateResult] = []
        all_conflicts: List = []

        gate_order = list(self.config.gate_order)

        # Gate 1: Git cleanliness
        if "git_cleanliness" in gate_order:
            gate_results.append(self._gate_git_cleanliness(change_report))

        # Gate 2: File ownership
        if "file_ownership" in gate_order:
            gate_results.append(self._gate_file_ownership(change_report, conflict_result))

        # Gate 3: Conflict detection
        if "conflict_detection" in gate_order:
            gate_results.append(self._gate_conflict_detection(conflict_result))

        # Gate 4: Protected-file safety
        if "protected_file_safety" in gate_order:
            gate_results.append(self._gate_protected_file_safety(change_report, conflict_result))

        # Gate 5: Test evidence
        if "test_evidence" in gate_order:
            gate_results.append(self._gate_test_evidence(test_summary or {}))

        # Gate 6: Integration readiness (aggregating gate)
        if "integration_readiness" in gate_order:
            gate_results.append(self._gate_integration_readiness(
                gate_results, conflict_result, htil_approval_ids, htil_approval_satisfied
            ))

        all_conflicts = list(conflict_result.conflicts)
        readiness = self._compute_readiness(gate_results, all_conflicts,
                                            htil_approval_ids, htil_approval_satisfied)

        return GateEvaluationResult(
            gate_results=tuple(gate_results),
            readiness=readiness,
            conflicts=(conflict_result,),
        )

    # ------------------------------------------------------------- gate 1
    def _gate_git_cleanliness(self, report: ChangeReport) -> GateResult:
        issues: List[str] = []
        details: Dict[str, Any] = {
            "branch": report.branch,
            "commit_sha": report.commit_sha,
            "working_tree_dirty": report.working_tree_dirty,
            "untracked_count": len(report.untracked_files),
            "modified_count": len(report.modified_files),
            "added_count": len(report.added_files),
            "deleted_count": len(report.deleted_files),
        }

        if report.working_tree_dirty and self.config.require_clean_working_tree:
            if not self.config.allow_untracked and report.untracked_files:
                issues.append(f"untracked files present: {', '.join(report.untracked_files[:5])}")
            if report.modified_files or report.added_files or report.deleted_files or report.renamed_files:
                issues.append(
                    f"uncommitted changes: "
                    f"{len(report.modified_files)} modified, "
                    f"{len(report.added_files)} added, "
                    f"{len(report.deleted_files)} deleted, "
                    f"{len(report.renamed_files)} renamed"
                )

        if issues:
            outcome = GateOutcome.BLOCKED
            explanation = "Working tree is not clean: " + "; ".join(issues)
        else:
            outcome = GateOutcome.READY
            explanation = "Working tree is clean; no uncommitted changes."

        return GateResult(
            gate_name="git_cleanliness",
            outcome=outcome.value,
            explanation=explanation,
            details=details,
        )

    # ------------------------------------------------------------- gate 2
    def _gate_file_ownership(
        self,
        report: ChangeReport,
        conflict_result: ConflictDetectionResult,
    ) -> GateResult:
        violations: List[str] = []
        details: Dict[str, Any] = {
            "branch": report.branch,
            "ownership_required": self.config.require_ownership,
        }

        if not self.config.require_ownership:
            return GateResult(
                gate_name="file_ownership",
                outcome=GateOutcome.READY.value,
                explanation="File ownership checks are disabled.",
                details=details,
            )

        # Collect ownership violations from conflict result
        ownership_conflicts = [
            c for c in conflict_result.conflicts
            if c.category == "ownership_violation"
        ]
        for c in ownership_conflicts:
            violations.append(c.explanation)
            details.setdefault("ownership_violations", [])
            details["ownership_violations"].append({
                "file": c.files[0] if c.files else "",
                "branch": c.branches[0] if c.branches else "",
                "conflict_id": c.conflict_id,
            })

        if violations:
            outcome = GateOutcome.BLOCKED
            explanation = (
                f"Found {len(violations)} ownership violation(s): "
                + "; ".join(violations[:3])
                + ("..." if len(violations) > 3 else "")
            )
            details["conflicts"] = [c.conflict_id for c in ownership_conflicts]
            return GateResult(
                gate_name="file_ownership",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
                conflicts=tuple(c.conflict_id for c in ownership_conflicts),
                requires_human_approval=True,
            )

        outcome = GateOutcome.READY
        explanation = "All changed files are within registered ownership."
        return GateResult(
            gate_name="file_ownership",
            outcome=outcome.value,
            explanation=explanation,
            details=details,
        )

    # ------------------------------------------------------------- gate 3
    def _gate_conflict_detection(
        self,
        conflict_result: ConflictDetectionResult,
    ) -> GateResult:
        critical = conflict_result.critical
        high = conflict_result.high
        unresolved = conflict_result.unresolved

        details: Dict[str, Any] = {
            "total_conflicts": len(conflict_result.conflicts),
            "critical_count": len(critical),
            "high_count": len(high),
            "unresolved_count": len(unresolved),
            "overlapping_files": conflict_result.overlapping_files,
        }

        if critical:
            outcome = GateOutcome.BLOCKED
            explanation = (
                f"Found {len(critical)} critical conflict(s) requiring resolution."
            )
            details["conflicts"] = [c.conflict_id for c in critical]
            return GateResult(
                gate_name="conflict_detection",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
                conflicts=tuple(c.conflict_id for c in critical),
                requires_human_approval=True,
            )

        if high and self.config.block_on_high_conflicts:
            outcome = GateOutcome.BLOCKED
            explanation = (
                f"Found {len(high)} high-severity conflict(s) blocking integration."
            )
            details["conflicts"] = [c.conflict_id for c in high]
            return GateResult(
                gate_name="conflict_detection",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
                conflicts=tuple(c.conflict_id for c in high),
                requires_human_approval=False,
            )

        if unresolved:
            outcome = GateOutcome.READY_WITH_WARNINGS
            explanation = (
                f"Found {len(unresolved)} unresolved conflict(s). "
                "Review before integrating."
            )
            details["conflicts"] = [c.conflict_id for c in unresolved]
            return GateResult(
                gate_name="conflict_detection",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
                conflicts=tuple(c.conflict_id for c in unresolved),
                requires_human_approval=False,
            )

        outcome = GateOutcome.READY
        explanation = "No unresolved conflicts detected."
        return GateResult(
            gate_name="conflict_detection",
            outcome=outcome.value,
            explanation=explanation,
            details=details,
        )

    # ------------------------------------------------------------- gate 4
    def _gate_protected_file_safety(
        self,
        report: ChangeReport,
        conflict_result: ConflictDetectionResult,
    ) -> GateResult:
        protected_conflicts = [
            c for c in conflict_result.conflicts
            if c.category == "protected_file_violation"
        ]

        details: Dict[str, Any] = {
            "protected_files": list(self.config.protected_files),
            "protected_dirs": list(self.config.protected_dirs),
            "protected_file_changes": [],
        }

        for c in protected_conflicts:
            details["protected_file_changes"].append({
                "file": c.files[0] if c.files else "",
                "branch": c.branches[0] if c.branches else "",
                "conflict_id": c.conflict_id,
            })

        if protected_conflicts:
            outcome = GateOutcome.REQUIRES_HUMAN_APPROVAL
            explanation = (
                f"Found {len(protected_conflicts)} protected-file change(s). "
                "Human approval required before integration."
            )
            details["conflicts"] = [c.conflict_id for c in protected_conflicts]
            return GateResult(
                gate_name="protected_file_safety",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
                conflicts=tuple(c.conflict_id for c in protected_conflicts),
                requires_human_approval=True,
            )

        outcome = GateOutcome.READY
        explanation = "No protected files were modified."
        return GateResult(
            gate_name="protected_file_safety",
            outcome=outcome.value,
            explanation=explanation,
            details=details,
        )

    # ------------------------------------------------------------- gate 5
    def _gate_test_evidence(
        self,
        test_summary: Dict[str, Any],
    ) -> GateResult:
        tests_run = test_summary.get("tests_run", 0)
        tests_passed = test_summary.get("tests_passed", 0)
        tests_failed = test_summary.get("tests_failed", 0)

        details: Dict[str, Any] = {
            "tests_run": tests_run,
            "tests_passed": tests_passed,
            "tests_failed": tests_failed,
            "require_tests": self.config.require_tests,
        }

        if tests_failed > 0:
            outcome = GateOutcome.BLOCKED
            explanation = (
                f"Tests failed: {tests_failed} failure(s), "
                f"{tests_passed} passed, {tests_run} total."
            )
            return GateResult(
                gate_name="test_evidence",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
            )

        if self.config.require_tests and tests_run == 0:
            outcome = GateOutcome.BLOCKED
            explanation = "No tests were executed; test evidence is required."
            return GateResult(
                gate_name="test_evidence",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
            )

        if tests_run > 0:
            outcome = GateOutcome.READY
            explanation = f"All {tests_passed} test(s) passed ({tests_run} total)."
        else:
            outcome = GateOutcome.READY_WITH_WARNINGS
            explanation = "No test evidence available."

        return GateResult(
            gate_name="test_evidence",
            outcome=outcome.value,
            explanation=explanation,
            details=details,
        )

    # ------------------------------------------------------------- gate 6
    def _gate_integration_readiness(
        self,
        prior_results: Sequence[GateResult],
        conflict_result: ConflictDetectionResult,
        htil_approval_ids: Optional[Sequence[str]],
        htil_approval_satisfied: bool,
    ) -> GateResult:
        blocked = [r for r in prior_results if r.outcome == GateOutcome.BLOCKED.value]
        requires_human = [r for r in prior_results
                          if r.outcome == GateOutcome.REQUIRES_HUMAN_APPROVAL.value]
        warnings = [r for r in prior_results
                    if r.outcome == GateOutcome.READY_WITH_WARNINGS.value]

        details: Dict[str, Any] = {
            "total_gates": len(prior_results),
            "blocked_gates": [r.gate_name for r in blocked],
            "human_approval_gates": [r.gate_name for r in requires_human],
            "warning_gates": [r.gate_name for r in warnings],
        }

        if blocked:
            outcome = GateOutcome.BLOCKED
            explanation = (
                f"Integration blocked by {len(blocked)} gate(s): "
                + ", ".join(r.gate_name for r in blocked)
            )
            details["conflicts"] = []
            for r in blocked:
                details["conflicts"].extend(r.conflicts)
            return GateResult(
                gate_name="integration_readiness",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
                conflicts=tuple(details["conflicts"]),
                requires_human_approval=any(r.requires_human_approval for r in blocked),
            )

        if requires_human:
            outcome = GateOutcome.REQUIRES_HUMAN_APPROVAL
            explanation = (
                f"Integration requires human approval for {len(requires_human)} gate(s): "
                + ", ".join(r.gate_name for r in requires_human)
            )
            details["conflicts"] = []
            for r in requires_human:
                details["conflicts"].extend(r.conflicts)
            # Check if HITL approval already satisfies this
            if htil_approval_satisfied and htil_approval_ids:
                explanation += f". HITL approval(s) {', '.join(htil_approval_ids)} recorded."
            return GateResult(
                gate_name="integration_readiness",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
                conflicts=tuple(details["conflicts"]),
                requires_human_approval=True,
            )

        if warnings:
            outcome = GateOutcome.READY_WITH_WARNINGS
            explanation = (
                f"Integration ready with warnings from {len(warnings)} gate(s): "
                + ", ".join(r.gate_name for r in warnings)
            )
            return GateResult(
                gate_name="integration_readiness",
                outcome=outcome.value,
                explanation=explanation,
                details=details,
                requires_human_approval=False,
            )

        outcome = GateOutcome.READY
        explanation = "All integration gates passed."
        return GateResult(
            gate_name="integration_readiness",
            outcome=outcome.value,
            explanation=explanation,
            details=details,
        )

    # ------------------------------------------------------------- readiness
    def _compute_readiness(
        self,
        gate_results: Sequence[GateResult],
        conflicts: Sequence,
        htil_approval_ids: Optional[Sequence[str]],
        htil_approval_satisfied: bool,
    ) -> ReadinessDecision:
        blocked_gates = [g for g in gate_results if g.outcome == GateOutcome.BLOCKED.value]
        human_gates = [g for g in gate_results
                       if g.outcome == GateOutcome.REQUIRES_HUMAN_APPROVAL.value]
        warning_gates = [g for g in gate_results
                         if g.outcome == GateOutcome.READY_WITH_WARNINGS.value]

        blocking_conflicts: List[str] = []
        for g in blocked_gates:
            blocking_conflicts.extend(g.conflicts)

        missing_approvals: List[str] = []
        if human_gates and not (htil_approval_satisfied and htil_approval_ids):
            for g in human_gates:
                missing_approvals.extend(g.conflicts)

        recommended_actions: List[str] = []

        if blocked_gates:
            decision = IntegrationReadiness.BLOCKED
            explanation = (
                f"Integration is BLOCKED: {len(blocked_gates)} gate(s) failed. "
                "Resolve the blocking issues before integrating."
            )
            recommended_actions.append(
                "Resolve all blocking gate failures before attempting integration."
            )
        elif human_gates:
            if htil_approval_satisfied and htil_approval_ids:
                decision = IntegrationReadiness.REQUIRES_HUMAN_APPROVAL
                explanation = (
                    "Integration requires human approval. HITL approval(s) "
                    f"{', '.join(htil_approval_ids)} have been recorded but "
                    "governance must still independently authorize."
                )
            else:
                decision = IntegrationReadiness.REQUIRES_HUMAN_APPROVAL
                explanation = (
                    "Integration requires human approval for protected-file "
                    "or other critical changes. Request HITL approval before proceeding."
                )
                recommended_actions.append(
                    "Request HITL approval for HIGH/CRITICAL conflicts before integration."
                )
        elif warning_gates:
            decision = IntegrationReadiness.READY_WITH_WARNINGS
            explanation = (
                f"Integration is READY WITH WARNINGS: {len(warning_gates)} "
                "gate(s) produced warnings. Review before integrating."
            )
            recommended_actions.append(
                "Review warning-level gate results before integrating."
            )
        else:
            decision = IntegrationReadiness.READY
            explanation = "Integration is READY: all gates passed."

        if blocking_conflicts:
            recommended_actions.append(
                f"Resolve blocking conflicts: {', '.join(blocking_conflicts[:5])}"
            )

        return ReadinessDecision(
            decision=decision.value,
            explanation=explanation,
            blocking_conflicts=tuple(blocking_conflicts),
            missing_approvals=tuple(missing_approvals),
            recommended_actions=tuple(recommended_actions),
        )
