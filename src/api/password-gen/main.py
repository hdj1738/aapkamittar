#!/usr/bin/env python3
"""Password generation CLI.

This module provides a simple command‑line interface for generating random
passwords using only the Python standard library. It supports specifying the
length of each password, whether to include symbols, and how many passwords to
generate.

The implementation deliberately avoids any cryptographic modules to keep the
dependency footprint minimal. For production use a cryptographically secure
source of randomness would be preferable.
"""

import argparse
import random
import string
import sys

__all__ = ["generate_password", "parse_args", "main"]

# ---------------------------------------------------------------------------
# Password generation logic
# ---------------------------------------------------------------------------

def generate_password(length: int, use_symbols: bool) -> str:
    """Return a random password.

    Parameters
    ----------
    length: int
        Desired length of the password. Must be a positive integer.
    use_symbols: bool
        If ``True`` include punctuation characters.

    Returns
    -------
    str
        A randomly generated password.
    """
    if length <= 0:
        raise ValueError("Password length must be a positive integer")

    alphabet = string.ascii_letters + string.digits
    if use_symbols:
        alphabet += string.punctuation

    # ``random.choice`` is sufficient for non‑cryptographic use.
    return "".join(random.choice(alphabet) for _ in range(length))

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def parse_args(argv=None):
    """Parse command‑line arguments.

    Parameters
    ----------
    argv: list[str] | None
        List of arguments to parse. If ``None`` ``sys.argv[1:]`` is used.

    Returns
    -------
    argparse.Namespace
        Parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Generate random passwords")
    parser.add_argument(
        "--length",
        type=int,
        default=12,
        help="Length of each password (default: 12)",
    )
    parser.add_argument(
        "--symbols",
        action="store_true",
        help="Include punctuation symbols in the password",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=1,
        help="Number of passwords to generate (default: 1)",
    )
    return parser.parse_args(argv)

# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def main(argv=None):
    args = parse_args(argv)
    for _ in range(args.count):
        print(generate_password(args.length, args.symbols))

if __name__ == "__main__":
    main()
