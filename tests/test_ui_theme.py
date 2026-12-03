"""Tests for the rose-noir UI theme and the no-emoticon invariant.

These are deliberately cheap: palette checks are pure data, the widget checks
build a withdrawn Tk root, and the emoticon check is a source scan. No window is
ever shown.
"""

from __future__ import annotations

import os
import unittest

from orchestrator import dashboard_report, dashboard_ui

UI_FILES = (
    "orchestrator/dashboard.py",
    "orchestrator/dashboard_ui.py",
    "orchestrator/dashboard_report.py",
    "orchestrator/dashboard_flow_ui.py",
    "orchestrator/dashboard_files_ui.py",
    "orchestrator/dashboard_hitl_ui.py",
    "orchestrator/observer_ui.py",
)

#: Emoticons / kaomoji that used to sit in tab labels, banners and headers.
EMOTICONS = ("(=^", "ฅ", "ᴥ", "⸝", "🙀", "( o.o )", "=^..^=")


def _luminance(colour: str) -> float:
    value = colour.lstrip("#")
    r, g, b = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255


class PaletteTest(unittest.TestCase):
    def test_required_tokens_exist(self):
        required = {
            "bg", "panel", "panel_alt", "field", "stripe", "text", "muted",
            "accent", "accent_soft", "accent_alt", "border", "on_accent",
            "failed", "warning", "completed", "started", "idle",
            "working", "planning", "reviewing", "waiting",
        }
        self.assertTrue(required.issubset(dashboard_report.PINK_THEME))

    def test_background_is_black_and_accent_is_pink(self):
        theme = dashboard_report.PINK_THEME
        self.assertLess(_luminance(theme["bg"]), 0.15)
        self.assertLess(_luminance(theme["panel"]), 0.20)

        value = theme["accent"].lstrip("#")
        r, g, b = (int(value[i:i + 2], 16) for i in (0, 2, 4))
        self.assertEqual(max(r, g, b), r, "pink accent must be red-dominant")
        self.assertGreater(b, g, "pink accent must carry more blue than green")

    def test_text_contrasts_with_the_background(self):
        theme = dashboard_report.PINK_THEME
        self.assertGreater(
            _luminance(theme["text"]) - _luminance(theme["bg"]), 0.70
        )


class WidgetTest(unittest.TestCase):
    def setUp(self):
        try:
            import tkinter as tk

            self.tk = tk
            self.root = tk.Tk()
            self.root.withdraw()
        except Exception as exc:  # pragma: no cover - platform dependent
            self.skipTest(f"tkinter unavailable: {exc}")
        dashboard_ui.apply_pink_theme(self.root)

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:  # pragma: no cover - already gone
            pass

    def test_theme_text_never_leaves_a_white_pane(self):
        text = self.tk.Text(self.root)
        dashboard_ui.theme_text(text, mono=True)
        self.assertNotIn(text.cget("background").lower(), ("white", "#ffffff"))

    def test_cat_mark_is_drawn_not_typed(self):
        mark = dashboard_ui.cat_mark(self.root, 26)
        self.assertGreaterEqual(len(mark.find_all()), 5)
        self.assertEqual(mark.cget("background"), dashboard_report.PINK_THEME["panel"])

    def test_brand_header_builds(self):
        bar = dashboard_ui.brand_header(
            self.root, "AapkaMittar", "read-only", right_text="no controls"
        )
        self.assertTrue(bar.winfo_exists())


class NoEmoticonTest(unittest.TestCase):
    def test_visible_ui_source_has_no_emoticons(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in UI_FILES:
            path = os.path.join(root, name)
            with open(path, encoding="utf-8") as handle:
                source = handle.read()
            for token in EMOTICONS:
                self.assertNotIn(token, source, f"{name} still contains {token!r}")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
