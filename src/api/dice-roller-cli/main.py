#!/usr/bin/env python3
"""Dice roller CLI.

Usage examples:
  dice-roller-cli d20
  dice-roller-cli 2d6
  dice-roller-cli 3d6+2

The tool parses a dice expression, rolls the dice using the standard
``random`` module, prints each individual roll and the final total.
"""

import argparse
import random
import re

_DICE_RE = re.compile(r"^(?P<count>\d*)d(?P<sides>\d+)(?P<modifier>[+-]\d+)?$")


def parse_dice(expr: str):
    """Parse a dice expression.

    Returns a tuple (count, sides, modifier) where ``count`` and ``sides`` are
    integers and ``modifier`` is an integer (default 0).  ``count`` defaults to
    1 if omitted.
    """
    match = _DICE_RE.fullmatch(expr.strip())
    if not match:
        raise ValueError(f"Invalid dice expression: {expr!r}")
    count_str = match.group("count")
    count = int(count_str) if count_str else 1
    sides = int(match.group("sides"))
    mod_str = match.group("modifier")
    modifier = int(mod_str) if mod_str else 0
    return count, sides, modifier


def roll_dice(count: int, sides: int):
    """Return a list of ``count`` random integers between 1 and ``sides``."""
    return [random.randint(1, sides) for _ in range(count)]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Roll dice based on a simple expression.")
    parser.add_argument("expression", help="Dice expression, e.g. d20, 2d6, 3d6+2")
    args = parser.parse_args(argv)

    try:
        count, sides, modifier = parse_dice(args.expression)
    except ValueError as e:
        parser.error(str(e))

    rolls = roll_dice(count, sides)
    total = sum(rolls) + modifier

    for i, r in enumerate(rolls, start=1):
        print(f"Roll {i}: {r}")
    if modifier:
        print(f"Modifier: {modifier:+d}")
    print(f"Total: {total}")


if __name__ == "__main__":
    main()
