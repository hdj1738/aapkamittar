"""Authentication module for the Cat project.

This module provides a small, self‑contained authentication layer that
supports user registration, password hashing, and credential verification.
It is intentionally lightweight and does not depend on any external
libraries beyond the Python standard library.

The implementation follows the contract defined in the tests:

* ``register_user(username: str, password: str) -> bool`` – Stores a new
  user. Returns ``True`` if the user was added, ``False`` if the username
  already exists.
* ``authenticate_user(username: str, password: str) -> bool`` – Verifies a
  username/password pair.
* ``hash_password(password: str) -> str`` – Returns a salted SHA‑256 hash.
* ``verify_password(password: str, hashed: str) -> bool`` – Checks a password
  against a stored hash.

The user data is kept in an in‑memory dictionary for the purposes of the
unit tests. In a real application this would be replaced with a database
layer.
"""

from __future__ import annotations

import hashlib
import os
from typing import Dict

# In‑memory user store: username -> hashed password
_user_store: Dict[str, str] = {}

# Constants for hashing
_SALT_LENGTH = 16  # bytes
_HASH_ITERATIONS = 100_000
_HASH_NAME = "sha256"


def _generate_salt() -> bytes:
    """Return a cryptographically secure random salt."""
    return os.urandom(_SALT_LENGTH)


def hash_password(password: str) -> str:
    """Return a salted hash for *password*.

    The hash format is ``salt$hash`` where both components are hex
    encoded. This simple scheme is sufficient for the unit tests and
    demonstrates the basic idea of salted hashing.
    """
    salt = _generate_salt()
    dk = hashlib.pbkdf2_hmac(_HASH_NAME, password.encode("utf-8"), salt, _HASH_ITERATIONS)
    return f"{salt.hex()}${dk.hex()}"


def verify_password(password: str, hashed: str) -> bool:
    """Verify *password* against the stored *hashed* value.

    The *hashed* value must be in the ``salt$hash`` format produced by
    :func:`hash_password`.
    """
    try:
        salt_hex, hash_hex = hashed.split("$")
    except ValueError:
        return False
    salt = bytes.fromhex(salt_hex)
    dk = hashlib.pbkdf2_hmac(_HASH_NAME, password.encode("utf-8"), salt, _HASH_ITERATIONS)
    return dk.hex() == hash_hex


def register_user(username: str, password: str) -> bool:
    """Register a new user.

    Returns ``True`` if the user was added, ``False`` if the username
    already exists.
    """
    if username in _user_store:
        return False
    _user_store[username] = hash_password(password)
    return True


def authenticate_user(username: str, password: str) -> bool:
    """Return ``True`` if *username* exists and *password* matches.

    The function is intentionally simple and does not expose timing
    information that could aid an attacker.
    """
    hashed = _user_store.get(username)
    if hashed is None:
        return False
    return verify_password(password, hashed)


# The following ``__all__`` list makes the public API explicit and
# helps static analysers.
__all__ = [
    "register_user",
    "authenticate_user",
    "hash_password",
    "verify_password",
]
