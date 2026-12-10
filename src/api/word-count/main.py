#!/usr/bin/env python3
"""Word Count CLI Tool

This script provides a simple command-line interface to count words in a
text file or from standard input. It uses only the Python standard library
and is fully compatible with the unittest framework.

Usage:
    python -m word_count --file story.txt
    python -m word_count --case-insensitive --file story.txt
    cat story.txt | python -m word_count

The output is a single line: "X words." where X is the number of words
found.
"""

import argparse
import sys
from pathlib import Path
from typing import Iterable


def _read_text(source: Iterable[str]) -> str:
    """Read all lines from the source iterator and join them into a single string."""
    return "\n".join(line.rstrip("\n") for line in source)


def _count_words(text: str, case_insensitive: bool = False) -> int:
    """Count words in *text*.

    Words are defined as sequences of non-whitespace characters separated by
    whitespace. If *case_insensitive* is True, the text is lower‑cased before
    counting to ensure that "Word" and "word" are treated as the same token.
    """
    if case_insensitive:
        text = text.lower()
    # Split on any whitespace; filter out empty strings that may result from
    # leading/trailing whitespace.
    words = [w for w in text.split() if w]
    return len(words)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command line arguments.

    Supports:
        --file <path>          Path to a text file. If omitted, stdin is used.
        --case-insensitive     Treat words case‑insensitively.
    """
    parser = argparse.ArgumentParser(description="Count words in a text file or stdin.")
    parser.add_argument("--file", type=Path, help="Path to the input text file. If omitted, reads from stdin.")
    parser.add_argument("--case-insensitive", action="store_true", help="Count words case‑insensitively.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.file:
        try:
            text = args.file.read_text(encoding="utf-8")
        except OSError as exc:
            sys.stderr.write(f"Error reading file {args.file}: {exc}\n")
            sys.exit(1)
    else:
        text = _read_text(sys.stdin)
    count = _count_words(text, case_insensitive=args.case_insensitive)
    print(f"{count} words.")


if __name__ == "__main__":
    main()
