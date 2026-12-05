"""Git-aware change detector for the conflict detection subsystem.

This module inspects the actual Git repository state in a read-only fashion.
It never modifies the working tree, branches, or commits.

It identifies:
  - Modified, added, deleted, renamed and untracked files
  - Branch changes and base-commit differences
  - Files changed by each agent's branch
  - Overlapping line ranges where supported

All findings are deterministic where possible; heuristic line-range overlap
is explicitly labelled as potential, not confirmed.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404: subprocess imported for git operations; commands are constructed with fixed argv
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .models import GitChange


def utc_now_str() -> str:
    return datetime.now(timezone.utc).isoformat()


class GitError(RuntimeError):
    """Raised when a Git command fails."""


def _run_git(
    *args: str,
    cwd: Optional[str] = None,
    capture: bool = True,
) -> str:
    """Run a Git command and return its stdout, or raise GitError."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=capture,
            text=True,
            check=False,
        )  # nosec B603 B404 B607: argv is fixed list with git executable; git is a standard system utility
    except FileNotFoundError as exc:
        raise GitError("git executable not found") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() if capture else ""
        raise GitError(
            f"git {' '.join(args)} failed (exit {result.returncode}): {detail}"
        )
    return result.stdout


def _is_git_repo(path: str) -> bool:
    try:
        _run_git("rev-parse", "--is-inside-work-tree", cwd=path)
        return True
    except GitError:
        return False


def _current_branch(cwd: str) -> str:
    out = _run_git("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd)
    return out.strip()


def _current_commit(cwd: str) -> str:
    out = _run_git("rev-parse", "HEAD", cwd=cwd)
    return out.strip()


def _merge_base(cwd: str, branch: str, base: str = "HEAD") -> str:
    out = _run_git("merge-base", branch, base, cwd=cwd)
    return out.strip() or ""


def _parse_diff_lines(diff_text: str) -> Dict[str, List[Tuple[int, int]]]:
    """Parse a unified diff into per-file line-range maps.

    Returns a mapping from file path to a list of (start, end) line ranges
    that were added or modified in the new version of the file.
    """
    ranges: Dict[str, List[Tuple[int, int]]] = {}
    current_file: Optional[str] = None
    new_start: Optional[int] = None
    new_count: int = 0

    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            current_file = None
            new_start = None
            new_count = 0
            # Extract the b/ path
            parts = line.split(" ")
            for part in parts:
                if part.startswith("b/"):
                    current_file = part[2:]
                    break
            continue

        if line.startswith("--- ") or line.startswith("+++ "):
            continue

        m = hunk_re.match(line)
        if m:
            new_start = int(m.group(1))
            new_count = int(m.group(2) or 1)
            if new_count > 0:
                ranges.setdefault(current_file or "", []).append(
                    (new_start, new_start + new_count - 1)
                )
            new_start = None
            new_count = 0
            continue

    return ranges


@dataclass(frozen=True)
class ChangeReport:
    """A complete change report for one branch."""

    branch: str
    commit_sha: str
    base_commit: str
    base_commit_matches: bool
    changes: Tuple[GitChange, ...]
    modified_files: Tuple[str, ...]
    added_files: Tuple[str, ...]
    deleted_files: Tuple[str, ...]
    renamed_files: Tuple[str, ...]
    untracked_files: Tuple[str, ...]
    working_tree_dirty: bool
    generated_at: str

    def as_dict(self) -> Dict[str, Any]:
        return {
            "branch": self.branch,
            "commit_sha": self.commit_sha,
            "base_commit": self.base_commit,
            "base_commit_matches": self.base_commit_matches,
            "changes": [c.as_dict() for c in self.changes],
            "modified_files": list(self.modified_files),
            "added_files": list(self.added_files),
            "deleted_files": list(self.deleted_files),
            "renamed_files": list(self.renamed_files),
            "untracked_files": list(self.untracked_files),
            "working_tree_dirty": self.working_tree_dirty,
            "generated_at": self.generated_at,
        }


class GitChangeDetector:
    """Read-only Git change detector."""

    def __init__(self, repo_path: str) -> None:
        self.repo_path = os.path.abspath(repo_path)
        if not _is_git_repo(self.repo_path):
            raise GitError(f"not a Git repository: {self.repo_path}")

    # ------------------------------------------------------------------ basics
    def current_branch(self) -> str:
        return _current_branch(self.repo_path)

    def current_commit(self) -> str:
        return _current_commit(self.repo_path)

    def working_tree_status(self) -> Dict[str, Any]:
        """Return high-level working-tree status without mutating state."""
        status_output = _run_git("status", "--porcelain=v1", cwd=self.repo_path)
        modified: List[str] = []
        added: List[str] = []
        deleted: List[str] = []
        renamed: List[str] = []
        untracked: List[str] = []

        for line in status_output.splitlines():
            if not line:
                continue
            xy = line[:2]
            path = line[3:].strip()
            # Handle renames: "R  old -> new"
            if xy.strip() == "R":
                renamed.append(path)
            elif xy[1] == "M":
                modified.append(path)
            elif xy[0] == "A":
                added.append(path)
            elif xy[0] == "D":
                deleted.append(path)
            elif xy == "??":
                untracked.append(path.rstrip("/"))

        return {
            "branch": self.current_branch(),
            "commit": self.current_commit(),
            "modified": modified,
            "added": added,
            "deleted": deleted,
            "renamed": renamed,
            "untracked": untracked,
            "dirty": bool(status_output.strip()),
        }

    # -------------------------------------------------------------- branch diff
    def branch_changes(
        self,
        branch: str,
        base_commit: Optional[str] = None,
        include_line_ranges: bool = False,
    ) -> ChangeReport:
        """Inspect changes on *branch* relative to *base_commit*.

        When *base_commit* is None, the merge base of *branch* with the
        repository's default branch is used, so the diff shows changes
        introduced by the branch since it diverged.
        """
        actual_branch = self.current_branch() if branch == "HEAD" else branch
        commit_sha = self.current_commit()
        if base_commit is None:
            base = _merge_base(self.repo_path, actual_branch)
            # If the branch is the current branch, its merge base with itself
            # is itself, producing an empty diff.  In that case compare against
            # the parent commit instead.
            if base == commit_sha:
                try:
                    parent = _run_git("rev-parse", "HEAD~1", cwd=self.repo_path).strip()
                    base = parent or ""
                except GitError:
                    base = ""
        else:
            base = base_commit
        base_matches = bool(base_commit) and base == base_commit

        # Get the diff between base and the branch tip.
        # Empty tree hash for diffing against no base (first commit).
        EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
        diff_base = base or EMPTY_TREE
        diff_text = _run_git(
            "diff", diff_base, actual_branch, "--", cwd=self.repo_path
        )

        status = self.working_tree_status()

        # Build change records from the diff using --name-status to get
        # accurate change types (Added, Deleted, Modified, Renamed).
        name_status = _run_git(
            "diff", "--name-status", diff_base, actual_branch, "--", cwd=self.repo_path
        )

        file_ranges = _parse_diff_lines(diff_text) if include_line_ranges else {}

        changes: List[GitChange] = []
        modified_list: List[str] = []
        added_list: List[str] = []
        deleted_list: List[str] = []
        renamed_list: List[str] = []
        untracked_list: List[str] = status["untracked"]

        for line in name_status.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            status_code = parts[0]
            old_path: Optional[str] = None
            if status_code.startswith("R"):
                # Renamed: "R100\told_path\tnew_path"
                old_path = parts[1] if len(parts) > 1 else None
                file_path = parts[2] if len(parts) > 2 else parts[1]
                change_type = "renamed"
                renamed_list.append(file_path)
            elif status_code.startswith("A"):
                file_path = parts[1]
                change_type = "added"
                added_list.append(file_path)
            elif status_code.startswith("D"):
                file_path = parts[1]
                change_type = "deleted"
                deleted_list.append(file_path)
            else:
                # Modified or other
                file_path = parts[1]
                change_type = "modified"
                modified_list.append(file_path)

            ranges = tuple(
                (s, e) for s, e in file_ranges.get(file_path, [])
            ) if include_line_ranges else ()

            changes.append(GitChange(
                file_path=file_path,
                change_type=change_type,
                branch=actual_branch,
                commit_sha=commit_sha,
                old_path=old_path,
                line_ranges=ranges,
            ))

        # Add untracked files from working tree status
        for path in sorted(set(untracked_list)):
            changes.append(GitChange(
                file_path=path,
                change_type="untracked",
                branch=actual_branch,
                commit_sha=None,
            ))

        return ChangeReport(
            branch=actual_branch,
            commit_sha=commit_sha,
            base_commit=base,
            base_commit_matches=base_matches,
            changes=tuple(changes),
            modified_files=tuple(sorted(modified_list)),
            added_files=tuple(sorted(added_list)),
            deleted_files=tuple(sorted(deleted_list)),
            renamed_files=tuple(sorted(renamed_list)),
            untracked_files=tuple(sorted(set(untracked_list))),
            working_tree_dirty=status["dirty"],
            generated_at=utc_now_str(),
        )

    # -------------------------------------------------------------- overlap
    @staticmethod
    def find_overlapping_files(
        reports: Sequence[ChangeReport],
    ) -> Dict[str, List[str]]:
        """Return a mapping from file path to branches that changed it."""
        file_to_branches: Dict[str, List[str]] = {}
        for report in reports:
            for change in report.changes:
                file_to_branches.setdefault(change.file_path, [])
                if report.branch not in file_to_branches[change.file_path]:
                    file_to_branches[change.file_path].append(report.branch)
        return {
            f: branches
            for f, branches in file_to_branches.items()
            if len(branches) > 1
        }

    @staticmethod
    def find_overlapping_line_ranges(
        reports: Sequence[ChangeReport],
    ) -> Dict[str, List[Tuple[str, str, Tuple[int, int]]]]:
        """Find files where branches touch overlapping line ranges.

        Returns mapping: file_path -> [(branch_a, branch_b, (start, end)), ...]
        This is heuristic: overlapping ranges suggest potential conflict but
        do not prove one.
        """
        # Collect per-file, per-branch ranges
        file_branch_ranges: Dict[str, Dict[str, List[Tuple[int, int]]]] = {}
        for report in reports:
            for change in report.changes:
                if not change.line_ranges:
                    continue
                file_branch_ranges.setdefault(change.file_path, {})
                file_branch_ranges[change.file_path].setdefault(
                    report.branch, []
                ).extend(change.line_ranges)

        overlaps: Dict[str, List[Tuple[str, str, Tuple[int, int]]]] = {}
        for file_path, branch_map in file_branch_ranges.items():
            branches = sorted(branch_map.keys())
            for i in range(len(branches)):
                for j in range(i + 1, len(branches)):
                    b1, b2 = branches[i], branches[j]
                    for r1 in branch_map[b1]:
                        for r2 in branch_map[b2]:
                            start = max(r1[0], r2[0])
                            end = min(r1[1], r2[1])
                            if start <= end:
                                overlaps.setdefault(file_path, []).append(
                                    (b1, b2, (start, end))
                                )
        return overlaps
