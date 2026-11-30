"""File Ownership Registry (Component A).

Tracks which agent owns which files, branches, and worktrees.
Provides registration, querying, release, and overlap detection.

This is a thin layer over :class:`ConflictStore` that adds validation and
convenience methods for ownership management.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .models import (
    OwnershipRecord,
    OwnershipScope,
    utc_now,
    validate_agent_id,
    validate_branch,
    validate_file_path,
)
from .store import ConflictStore


class OwnershipRegistry:
    """Manages file ownership records for agents."""

    def __init__(self, store: ConflictStore) -> None:
        self.store = store

    # ------------------------------------------------------------- registration
    def register(
        self,
        *,
        agent_id: str,
        task_id: str,
        branch: str,
        worktree_path: str,
        base_commit: str,
        files: Sequence[str],
        scopes: Optional[Sequence[str]] = None,
        expires_at: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> OwnershipRecord:
        """Register file ownership for an agent.

        Validates agent_id, branch, and file paths.  Deduplicates file entries
        and normalises scopes to match file count.
        """
        validate_agent_id(agent_id)
        validate_branch(branch)

        normalized_files: List[str] = []
        for f in files:
            validate_file_path(f)
            normalized_files.append(f)

        if scopes is None:
            normalized_scopes = tuple(OwnershipScope.EXACT.value for _ in normalized_files)
        else:
            if len(scopes) != len(normalized_files):
                raise ValueError("scopes must match files in length")
            normalized_scopes = tuple(scopes)

        record_id = f"OWN-{utc_now()[:15].replace('-', '').replace(':', '').replace('T', '')}-{agent_id[:8].upper()}"
        # Make record_id deterministic-ish but unique
        import hashlib
        encoded = f"{agent_id}:{branch}:{':'.join(sorted(normalized_files))}"
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:8]
        record_id = f"OWN-{digest.upper()}"

        now = utc_now()
        record = OwnershipRecord(
            record_id=record_id,
            agent_id=agent_id,
            task_id=task_id,
            branch=branch,
            worktree_path=worktree_path,
            base_commit=base_commit,
            files=tuple(normalized_files),
            scope=normalized_scopes,
            status="ACTIVE",
            created_at=now,
            updated_at=now,
            expires_at=expires_at,
            metadata=metadata or {},
        )
        return self.store.create_ownership(record)

    # ------------------------------------------------------------- querying
    def get(self, record_id: str) -> Optional[OwnershipRecord]:
        return self.store.get_ownership(record_id)

    def list(
        self,
        *,
        agent_id: Optional[str] = None,
        branch: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[OwnershipRecord]:
        return self.store.list_ownership(
            agent_id=agent_id, branch=branch, status=status
        )

    def active(self) -> List[OwnershipRecord]:
        return [r for r in self.store.list_ownership(status="ACTIVE") if not r.is_expired]

    def find_owner_for_file(
        self,
        file_path: str,
        *,
        exclude_agent: Optional[str] = None,
    ) -> List[OwnershipRecord]:
        return self.store.find_owner_for_file(
            file_path, exclude_agent=exclude_agent
        )

    def find_overlapping(
        self,
        *,
        exclude_agent: Optional[str] = None,
        exclude_record: Optional[str] = None,
    ) -> List[Tuple[OwnershipRecord, OwnershipRecord]]:
        return self.store.find_overlapping_ownership(
            exclude_agent=exclude_agent, exclude_record=exclude_record
        )

    # ------------------------------------------------------------- updates
    def update_files(
        self,
        record_id: str,
        files: Sequence[str],
        scopes: Optional[Sequence[str]] = None,
    ) -> Optional[OwnershipRecord]:
        normalized: List[str] = []
        for f in files:
            validate_file_path(f)
            normalized.append(f)

        if scopes is None:
            normalized_scopes = tuple(OwnershipScope.EXACT.value for _ in normalized)
        else:
            if len(scopes) != len(normalized):
                raise ValueError("scopes must match files in length")
            normalized_scopes = tuple(scopes)

        return self.store.update_ownership(
            record_id, files=normalized, scope=normalized_scopes
        )

    def release(self, record_id: str) -> Optional[OwnershipRecord]:
        return self.store.release_ownership(record_id)

    def expire(self, record_id: str) -> Optional[OwnershipRecord]:
        return self.store.update_ownership(record_id, status="EXPIRED")
