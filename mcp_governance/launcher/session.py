#!/usr/bin/env python3
"""Session management for the trusted launcher."""

import threading
import time
import uuid
import secrets
from dataclasses import dataclass, field
from typing import Dict, Optional, Any


@dataclass
class Session:
    """Represents an authenticated agent session."""
    session_id: str
    nonce: bytes
    uid: int
    pid: int
    role: str
    issued_at: float
    expires_at: float
    key_id: str
    credential: Optional[bytes] = None
    nonce_consumed: bool = False
    created_at: float = field(default_factory=time.time)

    def is_expired(self) -> bool:
        return time.time() > self.expires_at

    def is_valid_for(self, uid: int, pid: int, nonce: bytes) -> bool:
        """Check if this session matches the given credentials."""
        return (
            self.uid == uid
            and self.pid == pid
            and self.nonce == nonce
            and not self.nonce_consumed
            and not self.is_expired()
        )


class SessionRegistry:
    """Thread-safe session registry for the launcher."""

    def __init__(self, default_ttl: float = 900.0):  # 15 minutes default
        self._sessions: Dict[str, Session] = {}
        self._lock = threading.RLock()
        self.default_ttl = default_ttl
        self._revoked_sessions: set[str] = set()

    def create_session(
        self,
        uid: int,
        pid: int,
        role: str,
        key_id: str,
        nonce: Optional[bytes] = None,
        ttl: Optional[float] = None,
        session_id: Optional[str] = None,
    ) -> tuple[str, bytes, float, float]:
        """Create a new session and return (session_id, nonce, issued_at, expires_at)."""
        now = time.time()
        ttl = ttl or self.default_ttl
        session_id = session_id or str(uuid.uuid4())
        nonce = nonce or secrets.token_bytes(32)
        issued_at = time.time()
        expires_at = issued_at + (ttl or self.default_ttl)

        with self._lock:
            session = Session(
                session_id=session_id,
                nonce=nonce,
                uid=uid,
                pid=pid,
                role=role,
                issued_at=issued_at,
                expires_at=expires_at,
                key_id=key_id,
            )
            self._sessions[session_id] = session

        return session_id, nonce, issued_at, expires_at

    def get_session(self, session_id: str) -> Optional[Session]:
        """Get a session by ID."""
        with self._lock:
            return self._sessions.get(session_id)

    def activate_session(
        self,
        session_id: str,
        presented_nonce: bytes,
        presented_uid: int,
        presented_pid: int,
    ) -> tuple[bool, str]:
        """
        Atomically validate and consume a session's nonce.

        Returns (success, error_message).
        """
        with self._lock:
            session = self._sessions.get(session_id)
            if not session:
                return False, "invalid or unknown session"

            if session.is_expired():
                self._revoked_sessions.add(session_id)
                return False, "session expired"

            if session.nonce_consumed:
                return False, "nonce already consumed"

            if session.nonce != presented_nonce:
                return False, "nonce mismatch"

            if session.uid != presented_uid or session.pid != presented_pid:
                return False, "UID/PID mismatch"

            if time.time() > session.expires_at:
                self._revoked_sessions.add(session_id)
                return False, "session expired"

            # All validations passed - atomically consume the nonce
            session.nonce_consumed = True
            return True, "success"

    def revoke_session(self, session_id: str) -> bool:
        """Explicitly revoke a session."""
        with self._lock:
            if session_id in self._sessions:
                session = self._sessions[session_id]
                session.nonce_consumed = True
                return True
        return False

    def revoke_all_for_uid(self, uid: int) -> int:
        """Revoke all sessions for a given UID. Returns count of revoked sessions."""
        count = 0
        with self._lock:
            for session_id, session in self._sessions.items():
                if session.uid == uid and not session.nonce_consumed:
                    session.nonce_consumed = True
                    count += 1
        return count

    def cleanup_expired(self) -> int:
        """Remove expired sessions. Returns count of removed sessions."""
        now = time.time()
        removed = 0
        with self._lock:
            expired = [
                sid for sid, session in self._sessions.items()
                if session.is_expired()
            ]
            for sid in expired:
                del self._sessions[sid]
                removed += 1
        return removed

    def is_revoked(self, session_id: str) -> bool:
        """Check if a session has been explicitly revoked."""
        with self._lock:
            return session_id in self._revoked_sessions

    def get_session_stats(self) -> dict:
        """Get statistics about the session registry."""
        with self._lock:
            active = sum(1 for s in self._sessions.values() if not s.is_expired() and not s.nonce_consumed)
            expired = sum(1 for s in self._sessions.values() if s.is_expired())
            consumed = sum(1 for s in self._sessions.values() if s.nonce_consumed and not s.is_expired())
            return {
                "total": len(self._sessions),
                "active": active,
                "expired": expired,
                "consumed": consumed,
                "revoked_explicit": len(self._revoked_sessions),
            }


def main():
    """Test the session registry."""
    registry = SessionRegistry(default_ttl=60.0)

    # Create a session
    session_id, nonce, issued, expires = registry.create_session(
        uid=501, pid=12345, role="orchestrator", key_id="test-key"
    )
    print(f"Created session: {session_id}")
    print(f"Nonce: {nonce.hex()}")
    print(f"Issued: {issued}, Expires: {expires}")

    # Try to activate with wrong nonce
    success, msg = registry.activate_session(session_id, b"wrong", 501, 12345)
    print(f"Wrong nonce: success={msg}")

    # Activate with correct nonce
    # Note: The actual nonce is stored in the session, we need to get it
    session = registry.get_session(session_id)
    if session:
        success, msg = registry.activate_session(session_id, session.nonce, 501, 12345)
        print(f"Correct nonce: success={msg}")

    # Try to activate again (should fail)
    success, msg = registry.activate_session(session_id, session.nonce, 501, 12345)
    print(f"Replay attempt: success={msg}")

    # Test stats
    print(f"Stats: {registry.get_session_stats()}")

    # Cleanup
    registry.cleanup_expired()


if __name__ == "__main__":
    main()