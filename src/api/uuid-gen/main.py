#!/usr/bin/env python3
"""UUID Generation CLI Tool.

This module provides a command‑line interface that outputs one or more
randomly generated UUIDv4 values. It uses only the Python standard library
and is fully compatible with the unittest framework.

Usage:
    python3 -m uuid_gen [--count N]

Examples:
    # Output a single UUID
    python3 -m uuid_gen

    # Output five UUIDs, one per line
    python3 -m uuid_gen --count 5
"""

import argparse
import sys
import uuid

__all__ = ["main"]


def _generate_uuids(count: int) -> list[str]:
    """Return a list of *count* UUIDv4 strings.

    Parameters
    ----------
    count:
        The number of UUIDs to generate. Must be a positive integer.
    """
    if count <= 0:
        raise ValueError("count must be a positive integer")
    return [str(uuid.uuid4()) for _ in range(count)]


def main(argv: list[str] | None = None) -> None:
    """Entry point for the CLI.

    Parameters
    ----------
    argv:
        Optional list of arguments. If ``None`` (the default), ``sys.argv``
        is used. This makes the function easier to test.
    """
    parser = argparse.ArgumentParser(description="Generate UUIDv4 values")
    parser.add_argument(
        "--count",
        type=int,
        default=1,
        help="Number of UUIDs to generate (default: 1)",
    )
    args = parser.parse_args(argv)

    try:
        uuids = _generate_uuids(args.count)
    except ValueError as exc:
        parser.error(str(exc))

    for u in uuids:
        print(u)


if __name__ == "__main__":
    main()
