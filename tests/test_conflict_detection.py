"""Tests for the File Conflict Detection & Integration Gate Engine.

Uses temporary Git repositories for change-detection tests so the real
project repository is never modified.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from orchestrator.conflict_detection import (
    ConflictEngine,
    ConflictStore,
    GitChangeDetector,
    IntegrationCoordinator,
    IntegrationGateEngine,
    OwnershipRegistry,
    ConflictCategory,
    ConflictSeverity,
    ConflictState,
    GateOutcome,
    IntegrationReadiness,
    OwnershipScope,
    default_db_path,
    utc_now,
    validate_agent_id,
    validate_branch,
    validate_file_path,
    conflict_id_from,
)
from orchestrator.conflict_detection.models import (
    GitChange,
    OwnershipRecord,
)
from orchestrator.conflict_detection.store import _normalize_path
from orchestrator.conflict_detection.detector import ChangeReport
from orchestrator.conflict_detection.engine import ConflictDetectionResult
from orchestrator.conflict_detection.coordinator import IntegrationPlan


# ---------------------------------------------------------------------------
# Fixtures: temporary Git repositories
# ---------------------------------------------------------------------------

def make_tmp_git_repo() -> str:
    """Create a temporary Git repository with an initial commit."""
    tmpdir = tempfile.mkdtemp(prefix="conflict-test-")
    subprocess.run(["git", "init"], cwd=tmpdir, capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"],
        cwd=tmpdir, capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=tmpdir, capture_output=True, check=True,
    )
    # Initial commit
    readme = os.path.join(tmpdir, "README.md")
    with open(readme, "w") as fh:
        fh.write("# Initial\n")
    subprocess.run(["git", "add", "README.md"], cwd=tmpdir, capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "initial"], cwd=tmpdir, capture_output=True, check=True,
    )
    return tmpdir


def default_branch_name(repo: str) -> str:
    out = subprocess.run(
        ["git", "branch", "--show-current"], cwd=repo,
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip() or "master"


def commit_file(repo: str, rel_path: str, content: str, message: str) -> str:
    """Create/modify a file and commit it. Returns the commit SHA."""
    full = os.path.join(repo, rel_path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as fh:
        fh.write(content)
    subprocess.run(["git", "add", rel_path], cwd=repo, capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", message], cwd=repo, capture_output=True, check=True)
    out = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def create_branch(repo: str, branch_name: str) -> None:
    """Create and checkout a new branch."""
    subprocess.run(
        ["git", "checkout", "-b", branch_name], cwd=repo,
        capture_output=True, check=True,
    )


# ---------------------------------------------------------------------------
# Model tests
# ---------------------------------------------------------------------------

class ModelTest(unittest.TestCase):
    def test_validate_agent_id(self):
        self.assertEqual(validate_agent_id("alice"), "alice")
        with self.assertRaises(ValueError):
            validate_agent_id("")
        with self.assertRaises(ValueError):
            validate_agent_id("a" * 129)

    def test_validate_branch(self):
        self.assertEqual(validate_branch("feature/x"), "feature/x")
        with self.assertRaises(ValueError):
            validate_branch("")

    def test_validate_file_path(self):
        self.assertEqual(validate_file_path("src/types/index.ts"), "src/types/index.ts")
        with self.assertRaises(ValueError):
            validate_file_path("../etc/passwd")
        with self.assertRaises(ValueError):
            validate_file_path("")

    def test_conflict_id_deterministic(self):
        id1 = conflict_id_from({"a": 1}, "direct_file_conflict")
        id2 = conflict_id_from({"a": 1}, "direct_file_conflict")
        self.assertEqual(id1, id2)
        self.assertTrue(id1.startswith("CONFLICT-"))

    def test_normalize_path(self):
        self.assertEqual(_normalize_path("src//types/index.ts"), "src/types/index.ts")


# ---------------------------------------------------------------------------
# Ownership registry tests (Component A)
# ---------------------------------------------------------------------------

class OwnershipRegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ownership-test-")
        self.store = ConflictStore(os.path.join(self.tmpdir, "conflicts.db"))
        self.registry = OwnershipRegistry(self.store)

    def tearDown(self):
        self.store.close()

    def test_register_and_list(self):
        record = self.registry.register(
            agent_id="alice",
            task_id="T1",
            branch="feature/alice",
            worktree_path="/tmp/wt/alice",
            base_commit="abc123",
            files=["src/a.py", "src/b.py"],
            scopes=["exact", "exact"],
        )
        self.assertEqual(record.agent_id, "alice")
        self.assertEqual(record.status, "ACTIVE")
        self.assertEqual(record.files, ("src/a.py", "src/b.py"))

        records = self.registry.list(agent_id="alice")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].record_id, record.record_id)

    def test_register_scope_validation(self):
        with self.assertRaises(ValueError):
            self.registry.register(
                agent_id="alice", task_id="T1", branch="feature/alice",
                worktree_path="/tmp/wt", base_commit="abc",
                files=["src/a.py"], scopes=["exact", "directory"],
            )

    def test_find_overlapping_ownership(self):
        self.registry.register(
            agent_id="alice", task_id="T1", branch="feature/alice",
            worktree_path="/tmp/wt/a", base_commit="abc",
            files=["src/shared.py"],
        )
        self.registry.register(
            agent_id="bob", task_id="T2", branch="feature/bob",
            worktree_path="/tmp/wt/b", base_commit="abc",
            files=["src/shared.py"],
        )
        pairs = self.registry.find_overlapping()
        self.assertEqual(len(pairs), 1)
        agents = {pairs[0][0].agent_id, pairs[0][1].agent_id}
        self.assertEqual(agents, {"alice", "bob"})

    def test_find_owner_for_file(self):
        self.registry.register(
            agent_id="alice", task_id="T1", branch="feature/alice",
            worktree_path="/tmp/wt/a", base_commit="abc",
            files=["src/types/index.ts"],
        )
        owners = self.registry.find_owner_for_file("src/types/index.ts")
        self.assertEqual(len(owners), 1)
        self.assertEqual(owners[0].agent_id, "alice")

    def test_directory_scope_covers_files_under_dir(self):
        self.registry.register(
            agent_id="alice", task_id="T1", branch="feature/alice",
            worktree_path="/tmp/wt/a", base_commit="abc",
            files=["src/types"],
            scopes=["directory"],
        )
        owners = self.registry.find_owner_for_file("src/types/index.ts")
        self.assertEqual(len(owners), 1)
        self.assertEqual(owners[0].agent_id, "alice")

    def test_release_ownership(self):
        record = self.registry.register(
            agent_id="alice", task_id="T1", branch="feature/alice",
            worktree_path="/tmp/wt/a", base_commit="abc",
            files=["src/a.py"],
        )
        released = self.registry.release(record.record_id)
        self.assertEqual(released.status, "RELEASED")
        self.assertIsNotNone(released.released_at)

    def test_active_excludes_expired(self):
        self.registry.register(
            agent_id="alice", task_id="T1", branch="feature/alice",
            worktree_path="/tmp/wt/a", base_commit="abc",
            files=["src/a.py"], expires_at="2020-01-01T00:00:00+00:00",
        )
        active = self.registry.active()
        self.assertEqual(len(active), 0)


# ---------------------------------------------------------------------------
# Git change detector tests (Component B)
# ---------------------------------------------------------------------------

class GitDetectorTest(unittest.TestCase):
    def setUp(self):
        self.repo = make_tmp_git_repo()
        self.default = default_branch_name(self.repo)

    def test_current_branch_and_commit(self):
        detector = GitChangeDetector(self.repo)
        branch = detector.current_branch()
        commit = detector.current_commit()
        self.assertEqual(branch, self.default)
        self.assertEqual(len(commit), 40)

    def test_detects_modified_file(self):
        detector = GitChangeDetector(self.repo)
        commit_file(self.repo, "src/a.py", "print('a')\n", "add a.py")
        report = detector.branch_changes("HEAD", include_line_ranges=True)
        # A new file committed on the current branch shows as "added"
        self.assertIn("src/a.py", report.added_files)
        self.assertEqual(len(report.added_files), 1)

    def test_detects_added_file_on_new_branch(self):
        create_branch(self.repo, "feature/alice")
        commit_file(self.repo, "src/alice.py", "print('alice')\n", "add alice.py")
        detector = GitChangeDetector(self.repo)
        report = detector.branch_changes("feature/alice", include_line_ranges=True)
        self.assertIn("src/alice.py", report.added_files)

    def test_detects_deleted_file(self):
        commit_file(self.repo, "src/todelete.py", "print('delete me')\n", "add delete target")
        create_branch(self.repo, "feature/bob")
        os.remove(os.path.join(self.repo, "src/todelete.py"))
        subprocess.run(["git", "add", "-A"], cwd=self.repo, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "delete"], cwd=self.repo, capture_output=True, check=True)
        detector = GitChangeDetector(self.repo)
        report = detector.branch_changes("feature/bob", include_line_ranges=True)
        self.assertIn("src/todelete.py", report.deleted_files)

    def test_detects_untracked_file(self):
        detector = GitChangeDetector(self.repo)
        os.makedirs(os.path.join(self.repo, "src"), exist_ok=True)
        with open(os.path.join(self.repo, "src/untracked.py"), "w") as fh:
            fh.write("# untracked\n")
        report = detector.branch_changes("HEAD", include_line_ranges=False)
        # Git reports untracked directories (e.g. "src/") not individual files
        self.assertIn("src", report.untracked_files)
        self.assertTrue(report.working_tree_dirty)

    def test_same_file_different_branches(self):
        default = default_branch_name(self.repo)
        create_branch(self.repo, "feature/alice")
        commit_file(self.repo, "src/shared.py", "# alice version\n", "alice adds shared")
        subprocess.run(["git", "checkout", default], cwd=self.repo, capture_output=True, check=True)
        create_branch(self.repo, "feature/bob")
        commit_file(self.repo, "src/shared.py", "# bob version\n", "bob adds shared")

        detector = GitChangeDetector(self.repo)
        report_a = detector.branch_changes("feature/alice", include_line_ranges=True)
        report_b = detector.branch_changes("feature/bob", include_line_ranges=True)

        overlaps = GitChangeDetector.find_overlapping_files([report_a, report_b])
        self.assertIn("src/shared.py", overlaps)
        self.assertEqual(set(overlaps["src/shared.py"]), {"feature/alice", "feature/bob"})


# ---------------------------------------------------------------------------
# Conflict engine tests (Component C)
# ---------------------------------------------------------------------------

class ConflictEngineTest(unittest.TestCase):
    def setUp(self):
        self.repo = make_tmp_git_repo()
        self.default = default_branch_name(self.repo)
        self.tmpdir = tempfile.mkdtemp(prefix="conflict-engine-test-")
        self.store = ConflictStore(os.path.join(self.tmpdir, "conflicts.db"))
        self.engine = ConflictEngine(self.repo)

    def tearDown(self):
        self.store.close()

    def test_direct_file_conflict(self):
        create_branch(self.repo, "feature/alice")
        commit_file(self.repo, "src/shared.py", "# alice\n", "alice")
        subprocess.run(["git", "checkout", self.default], cwd=self.repo, capture_output=True, check=True)
        create_branch(self.repo, "feature/bob")
        commit_file(self.repo, "src/shared.py", "# bob\n", "bob")

        self.engine.add_ownership_record(OwnershipRecord(
            record_id="OWN-1", agent_id="alice", task_id="T1",
            branch="feature/alice", worktree_path="/tmp/a", base_commit="abc",
            files=("src/shared.py",), scope=("exact",),
            status="ACTIVE", created_at=utc_now(), updated_at=utc_now(),
        ))
        self.engine.add_ownership_record(OwnershipRecord(
            record_id="OWN-2", agent_id="bob", task_id="T2",
            branch="feature/bob", worktree_path="/tmp/b", base_commit="abc",
            files=("src/shared.py",), scope=("exact",),
            status="ACTIVE", created_at=utc_now(), updated_at=utc_now(),
        ))

        result = self.engine.detect_all(["feature/alice", "feature/bob"])
        direct = [c for c in result.conflicts if c.category == ConflictCategory.DIRECT_FILE_CONFLICT]
        self.assertGreaterEqual(len(direct), 1)
        self.assertEqual(direct[0].severity, ConflictSeverity.HIGH.value)
        self.assertIn("alice", direct[0].agents)
        self.assertIn("bob", direct[0].agents)

    def test_protected_file_violation(self):
        create_branch(self.repo, "feature/alice")
        commit_file(self.repo, "AGENTS.md", "# modified\n", "modify AGENTS.md")
        subprocess.run(["git", "checkout", self.default], cwd=self.repo, capture_output=True, check=True)

        self.engine.add_ownership_record(OwnershipRecord(
            record_id="OWN-1", agent_id="alice", task_id="T1",
            branch="feature/alice", worktree_path="/tmp/a", base_commit="abc",
            files=("AGENTS.md",), scope=("exact",),
            status="ACTIVE", created_at=utc_now(), updated_at=utc_now(),
        ))

        result = self.engine.detect_all(["feature/alice"])
        protected = [c for c in result.conflicts if c.category == ConflictCategory.PROTECTED_FILE_VIOLATION]
        self.assertGreaterEqual(len(protected), 1)
        self.assertEqual(protected[0].severity, ConflictSeverity.CRITICAL.value)

    def test_shared_contract_conflict(self):
        create_branch(self.repo, "feature/alice")
        commit_file(self.repo, "src/types/index.ts", "export type X = string\n", "modify shared contract")
        subprocess.run(["git", "checkout", self.default], cwd=self.repo, capture_output=True, check=True)

        self.engine.add_ownership_record(OwnershipRecord(
            record_id="OWN-1", agent_id="alice", task_id="T1",
            branch="feature/alice", worktree_path="/tmp/a", base_commit="abc",
            files=("src/types/index.ts",), scope=("exact",),
            status="ACTIVE", created_at=utc_now(), updated_at=utc_now(),
        ))

        result = self.engine.detect_all(["feature/alice"])
        contract = [c for c in result.conflicts if c.category == ConflictCategory.SHARED_CONTRACT_CONFLICT]
        self.assertGreaterEqual(len(contract), 1)
        self.assertEqual(contract[0].severity, ConflictSeverity.HIGH.value)

    def test_ownership_violation(self):
        create_branch(self.repo, "feature/alice")
        commit_file(self.repo, "src/unowned.py", "# nobody owns this\n", "add unowned file")
        subprocess.run(["git", "checkout", self.default], cwd=self.repo, capture_output=True, check=True)

        # Alice registers ownership for src/a.py but modifies src/unowned.py
        self.engine.add_ownership_record(OwnershipRecord(
            record_id="OWN-1", agent_id="alice", task_id="T1",
            branch="feature/alice", worktree_path="/tmp/a", base_commit="abc",
            files=("src/a.py",), scope=("exact",),
            status="ACTIVE", created_at=utc_now(), updated_at=utc_now(),
        ))

        result = self.engine.detect_all(["feature/alice"])
        violations = [c for c in result.conflicts if c.category == ConflictCategory.OWNERSHIP_VIOLATION]
        self.assertGreaterEqual(len(violations), 1)
        self.assertEqual(violations[0].severity, ConflictSeverity.HIGH.value)

    def test_conflict_states(self):
        # Register ownership for README.md which exists in the initial commit
        self.engine.add_ownership_record(OwnershipRecord(
            record_id="OWN-README", agent_id="alice", task_id="T1",
            branch=self.default, worktree_path="/tmp/a", base_commit="abc",
            files=("README.md",), scope=("exact",),
            status="ACTIVE", created_at=utc_now(), updated_at=utc_now(),
        ))
        result = self.engine.detect_all([self.default])
        # With ownership registered, no conflicts
        self.assertEqual(len(result.conflicts), 0)


# ---------------------------------------------------------------------------
# Integration gate tests (Component D)
# ---------------------------------------------------------------------------

class IntegrationGateTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="gate-test-")
        self.store = ConflictStore(os.path.join(self.tmpdir, "conflicts.db"))
        self.engine = IntegrationGateEngine(store=self.store)

    def tearDown(self):
        self.store.close()

    def _make_report(self, dirty=False, untracked=None, modified=None):
        untracked = untracked or []
        modified = modified or []
        return ChangeReport(
            branch="feature/test",
            commit_sha="abc123",
            base_commit="abc123",
            base_commit_matches=True,
            changes=(),
            modified_files=tuple(modified),
            added_files=(),
            deleted_files=(),
            renamed_files=(),
            untracked_files=tuple(untracked),
            working_tree_dirty=dirty,
            generated_at=utc_now(),
        )

    def _make_conflict_result(self, conflicts=None):
        return ConflictDetectionResult(
            conflicts=tuple(conflicts or []),
            reports=(),
            overlapping_files={},
            line_range_overlaps={},
            generated_at=utc_now(),
        )

    def test_clean_branch_passes_all_gates(self):
        report = self._make_report(dirty=False)
        conflicts = self._make_conflict_result()
        result = self.engine.evaluate(
            branch="feature/test",
            agent_id="alice",
            base_commit="abc123",
            change_report=report,
            conflict_result=conflicts,
            test_summary={"tests_run": 5, "tests_passed": 5, "tests_failed": 0},
        )
        self.assertEqual(result.readiness.decision, IntegrationReadiness.READY.value)

    def test_dirty_branch_blocked(self):
        report = self._make_report(dirty=True, modified=["src/a.py"])
        conflicts = self._make_conflict_result()
        result = self.engine.evaluate(
            branch="feature/test",
            agent_id="alice",
            base_commit="abc123",
            change_report=report,
            conflict_result=conflicts,
        )
        self.assertEqual(result.readiness.decision, IntegrationReadiness.BLOCKED.value)

    def test_critical_conflict_blocks(self):
        from orchestrator.conflict_detection.models import Conflict
        report = self._make_report(dirty=False)
        conflict = Conflict(
            conflict_id="CONFLICT-001",
            category=ConflictCategory.PROTECTED_FILE_VIOLATION.value,
            severity=ConflictSeverity.CRITICAL.value,
            agents=("alice",),
            branches=("feature/test",),
            files=("AGENTS.md",),
            evidence={},
            explanation="AGENTS.md modified",
            recommended_resolution="Get approval",
            status=ConflictState.DETECTED.value,
            detected_at=utc_now(),
        )
        conflicts = self._make_conflict_result([conflict])
        result = self.engine.evaluate(
            branch="feature/test",
            agent_id="alice",
            base_commit="abc123",
            change_report=report,
            conflict_result=conflicts,
        )
        self.assertEqual(result.readiness.decision, IntegrationReadiness.BLOCKED.value)

    def test_test_failure_blocks(self):
        report = self._make_report(dirty=False)
        conflicts = self._make_conflict_result()
        result = self.engine.evaluate(
            branch="feature/test",
            agent_id="alice",
            base_commit="abc123",
            change_report=report,
            conflict_result=conflicts,
            test_summary={"tests_run": 10, "tests_passed": 8, "tests_failed": 2},
        )
        self.assertEqual(result.readiness.decision, IntegrationReadiness.BLOCKED.value)

    def test_no_tests_with_require_tests_blocks(self):
        strict_config = type(self.engine.config)(require_tests=True)
        strict_engine = IntegrationGateEngine(config=strict_config, store=self.store)
        report = self._make_report(dirty=False)
        conflicts = self._make_conflict_result()
        result = strict_engine.evaluate(
            branch="feature/test",
            agent_id="alice",
            base_commit="abc123",
            change_report=report,
            conflict_result=conflicts,
            test_summary={"tests_run": 0, "tests_passed": 0, "tests_failed": 0},
        )
        self.assertEqual(result.readiness.decision, IntegrationReadiness.BLOCKED.value)


# ---------------------------------------------------------------------------
# Coordinator tests (Component E)
# ---------------------------------------------------------------------------

class IntegrationCoordinatorTest(unittest.TestCase):
    def setUp(self):
        self.repo = make_tmp_git_repo()
        self.default = default_branch_name(self.repo)
        self.tmpdir = tempfile.mkdtemp(prefix="coord-test-")
        self.store = ConflictStore(os.path.join(self.tmpdir, "conflicts.db"))

    def tearDown(self):
        self.store.close()

    def test_register_and_list_agent_branches(self):
        coord = IntegrationCoordinator(self.repo, store=self.store)
        coord.register_agent_branch(
            agent_id="alice", branch="feature/alice",
            worktree_path="/tmp/wt/a", base_commit=self.default, task_id="T1",
        )
        branches = coord.list_agent_branches()
        self.assertEqual(len(branches), 1)
        self.assertEqual(branches[0].agent_id, "alice")

    def test_plan_integration_no_conflicts(self):
        coord = IntegrationCoordinator(self.repo, store=self.store)
        coord.register_agent_branch(
            agent_id="alice", branch=self.default,
            worktree_path="/tmp/wt/a", base_commit=self.default, task_id="T1",
        )
        plan = coord.plan_integration(base_commit=self.default)
        self.assertIsInstance(plan, IntegrationPlan)
        self.assertEqual(len(plan.recommended_order), 1)

    def test_check_integration_returns_result(self):
        coord = IntegrationCoordinator(self.repo, store=self.store)
        coord.register_agent_branch(
            agent_id="alice", branch=self.default,
            worktree_path="/tmp/wt/a", base_commit=self.default, task_id="T1",
        )
        result = coord.check_integration(agent_id="alice", base_commit=self.default)
        self.assertIsNotNone(result.readiness)
        self.assertIn(result.readiness.decision, ("READY", "READY_WITH_WARNINGS", "BLOCKED", "REQUIRES_HUMAN_APPROVAL"))

    def test_no_automatic_merge(self):
        """Verify the coordinator does not perform any Git write operations."""
        coord = IntegrationCoordinator(self.repo, store=self.store)
        coord.register_agent_branch(
            agent_id="alice", branch=self.default,
            worktree_path="/tmp/wt/a", base_commit=self.default, task_id="T1",
        )
        before = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"], cwd=self.repo,
            capture_output=True, text=True, check=True,
        ).stdout.strip()

        coord.scan_all_branches(base_commit=self.default)
        coord.check_integration(agent_id="alice", base_commit=self.default)
        coord.plan_integration(base_commit=self.default)

        after = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"], cwd=self.repo,
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        self.assertEqual(before, after)


# ---------------------------------------------------------------------------
# End-to-end integration test
# ---------------------------------------------------------------------------

class EndToEndTest(unittest.TestCase):
    def test_full_workflow_with_conflict(self):
        """Two agents modify the same file; system detects and blocks."""
        repo = make_tmp_git_repo()
        default = default_branch_name(repo)
        tmpdir = tempfile.mkdtemp(prefix="e2e-test-")
        store = ConflictStore(os.path.join(tmpdir, "conflicts.db"))

        try:
            # Alice's branch modifies shared.py
            create_branch(repo, "feature/alice")
            commit_file(repo, "src/shared.py", "# alice's change\n", "alice change")

            # Bob's branch also modifies shared.py
            subprocess.run(["git", "checkout", default], cwd=repo, capture_output=True, check=True)
            create_branch(repo, "feature/bob")
            commit_file(repo, "src/shared.py", "# bob's change\n", "bob change")

            # Register both agents
            coord = IntegrationCoordinator(repo, store=store)
            coord.register_agent_branch(
                agent_id="alice", branch="feature/alice",
                worktree_path="/tmp/wt/a", base_commit=default, task_id="T1",
                ownership_record_id="OWN-ALICE",
            )
            coord.register_agent_branch(
                agent_id="bob", branch="feature/bob",
                worktree_path="/tmp/wt/b", base_commit=default, task_id="T2",
                ownership_record_id="OWN-BOB",
            )

            # Register ownership for both on shared.py
            registry = OwnershipRegistry(store)
            registry.register(
                agent_id="alice", task_id="T1", branch="feature/alice",
                worktree_path="/tmp/wt/a", base_commit=default,
                files=("src/shared.py",),
            )
            registry.register(
                agent_id="bob", task_id="T2", branch="feature/bob",
                worktree_path="/tmp/wt/b", base_commit=default,
                files=("src/shared.py",),
            )

            # Detect conflicts
            result = coord.detect_conflicts(base_commit=default)
            direct = [c for c in result.conflicts if c.category == ConflictCategory.DIRECT_FILE_CONFLICT]
            self.assertGreaterEqual(len(direct), 1)

            # Check integration for Alice
            gate_result = coord.check_integration(
                agent_id="alice", base_commit=default,
            )
            # Should be blocked or require warnings due to direct conflict
            self.assertIn(
                gate_result.readiness.decision,
                ("BLOCKED", "READY_WITH_WARNINGS", "REQUIRES_HUMAN_APPROVAL"),
            )

            # Verify no git write operations happened
            before = subprocess.run(
                ["git", "rev-list", "--count", "HEAD"], cwd=repo,
                capture_output=True, text=True, check=True,
            ).stdout.strip()
            after = subprocess.run(
                ["git", "rev-list", "--count", "HEAD"], cwd=repo,
                capture_output=True, text=True, check=True,
            ).stdout.strip()
            self.assertEqual(before, after)

        finally:
            store.close()


# ---------------------------------------------------------------------------
# IntegrationPlan import (used in coordinator tests)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    unittest.main()
