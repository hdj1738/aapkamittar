"""Tests for the design-token layer's Python side.

The point being proven: ``frontend/src/design/tokens.json`` is the *single*
source of truth for CAT's visual language — the web frontend consumes the CSS
generated from it, and the Tk dashboard consumes the palette through
``orchestrator.design_tokens``. These tests fail if either surface drifts, and
they re-check the declared WCAG contrast floors from the Python side so the
accessibility contract holds on both sides.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from orchestrator.dashboard_report import PINK_THEME
from orchestrator.design_tokens import (
    DESKTOP_THEME,
    TOKENS_PATH,
    contrast_declarations,
    load_tokens,
    palette,
    theme_names,
    token_values,
)
from orchestrator.errors import ConfigurationError


def _luminance(hex_color: str) -> float:
    value = int(hex_color.lstrip("#"), 16)
    channels = [(value >> 16) & 255, (value >> 8) & 255, value & 255]
    adjusted = []
    for raw in channels:
        channel = raw / 255
        adjusted.append(
            channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4
        )
    return 0.2126 * adjusted[0] + 0.7152 * adjusted[1] + 0.0722 * adjusted[2]


def _ratio(foreground: str, background: str) -> float:
    light, dark = sorted(
        (_luminance(foreground), _luminance(background)), reverse=True
    )
    return (light + 0.05) / (dark + 0.05)


class TokenFileTests(unittest.TestCase):
    def test_the_token_file_exists_and_declares_tokens(self) -> None:
        document = load_tokens()
        self.assertIn("tokens", document)
        self.assertTrue(document["tokens"])
        self.assertTrue(TOKENS_PATH.is_file())

    def test_the_desktop_theme_is_declared(self) -> None:
        self.assertIn(DESKTOP_THEME, theme_names())
        self.assertIn("rose-noir", theme_names())

    def test_the_dashboard_palette_is_the_token_palette(self) -> None:
        # Single source of truth: no second copy of the palette exists.
        self.assertEqual(PINK_THEME, palette(DESKTOP_THEME))
        self.assertGreater(len(PINK_THEME), 20)
        for name, value in PINK_THEME.items():
            self.assertRegex(value, r"^#[0-9a-fA-F]{6}$", f"{name} is a hex colour")

    def test_the_palette_covers_the_surfaces_the_dashboard_uses(self) -> None:
        values = palette(DESKTOP_THEME)
        for key in (
            "bg",
            "panel",
            "text",
            "muted",
            "accent",
            "border",
            "failed",
            "warning",
            "completed",
            "model",
            "tool",
            "governance",
        ):
            self.assertIn(key, values)

    def test_an_unknown_theme_is_refused(self) -> None:
        with self.assertRaises(ConfigurationError) as ctx:
            palette("no-such-theme")
        self.assertIn("not declared", str(ctx.exception))
        self.assertIn("rose-noir", str(ctx.exception))

    def test_a_missing_token_file_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigurationError) as ctx:
                load_tokens(Path(tmp) / "absent.json")
            self.assertIn("not found", str(ctx.exception))

    def test_a_malformed_token_file_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "tokens.json"
            broken.write_text('{"tokens": "not-an-object"}', encoding="utf-8")
            with self.assertRaises(ConfigurationError):
                load_tokens(broken)
            broken.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ConfigurationError):
                load_tokens(broken)

    def test_default_tokens_are_returned_for_the_css_layer(self) -> None:
        values = token_values()
        self.assertIn("bg", values)
        self.assertIn("accent", values)
        self.assertIn("radius-pill", values)
        self.assertIn("focus-ring", values)


class ContrastContractTests(unittest.TestCase):
    def test_every_declared_pair_meets_its_minimum(self) -> None:
        declarations = contrast_declarations()
        self.assertGreaterEqual(len(declarations), 20)
        for entry in declarations:
            ratio = _ratio(entry["fg"], entry["bg"])
            self.assertGreaterEqual(
                ratio,
                float(entry["min"]),
                f"{entry.get('theme', 'default')}: {entry['pair']} is {ratio:.2f}:1,"
                f" below {entry['min']}:1",
            )

    def test_both_themes_declare_a_contrast_floor(self) -> None:
        themes = {entry.get("theme") or "default" for entry in contrast_declarations()}
        self.assertEqual(themes, {"default", DESKTOP_THEME})


if __name__ == "__main__":  # pragma: no cover
    unittest.main()