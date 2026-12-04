"""CAT's design tokens, read from the single source of truth.

``frontend/src/design/tokens.json`` is authoritative for every CAT surface —
the web frontend consumes the CSS this file generates, and the Tk dashboard
consumes the palette through this module. One token file means one visual
language: a change made here reaches both surfaces, and the contrast floors
declared there are the accessibility contract for both.

The loader is deliberately strict: a missing token file, a missing theme or a
malformed document raises :class:`ConfigurationError` instead of falling back
to a second, drifting copy of the palette.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .errors import ConfigurationError

_KIT_ROOT = Path(__file__).resolve().parent.parent
TOKENS_PATH = _KIT_ROOT / "frontend" / "src" / "design" / "tokens.json"

#: The theme name CAT's desktop surfaces use.
DESKTOP_THEME = "rose-noir"


def load_tokens(path: Optional[Path] = None) -> Dict[str, Any]:
    """Read and minimally validate the token document."""

    target = path or TOKENS_PATH
    try:
        with open(target, "r", encoding="utf-8") as handle:
            document = json.load(handle)
    except FileNotFoundError as exc:
        raise ConfigurationError(
            f"design tokens not found at {target}; the frontend design layer is missing"
        ) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigurationError(f"design tokens at {target} are unreadable: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("tokens"), dict):
        raise ConfigurationError(f"design tokens at {target} have no 'tokens' object")
    return document


def theme_names(document: Optional[Dict[str, Any]] = None) -> Tuple[str, ...]:
    themes = (document or load_tokens()).get("themes") or {}
    return tuple(sorted(themes)) if isinstance(themes, dict) else ()


def palette(theme: str = DESKTOP_THEME, document: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """One named palette: ``{name: hex}``, exactly as the token file declares.

    The returned mapping is what a surface themes itself from; no surface may
    hard-code a colour that this function can return.
    """

    doc = document or load_tokens()
    themes = doc.get("themes") or {}
    if not isinstance(themes, dict) or theme not in themes:
        available = ", ".join(sorted(themes)) or "(none)"
        raise ConfigurationError(
            f"design theme '{theme}' is not declared in the token file"
            f" (available: {available})"
        )
    colors = themes[theme].get("colors")
    if not isinstance(colors, dict) or not colors:
        raise ConfigurationError(f"design theme '{theme}' declares no colors")
    for name, value in colors.items():
        if not isinstance(value, str) or not value.strip():
            raise ConfigurationError(
                f"design theme '{theme}' colour '{name}' is not a string"
            )
    return dict(colors)


def token_values(document: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """The default (flat) token values: ``{name: value}``."""

    doc = document or load_tokens()
    values: Dict[str, str] = {}
    for group in doc["tokens"].values():
        if isinstance(group, dict):
            for name, entry in group.items():
                if isinstance(entry, dict) and isinstance(entry.get("value"), str):
                    values[name] = entry["value"]
    return values


def contrast_declarations(
    document: Optional[Dict[str, Any]] = None
) -> Tuple[Dict[str, Any], ...]:
    """Every declared contrast pair, default theme included.

    Returned as data so a Python-side check (and the dashboard's own test) can
    verify the same accessibility contract the frontend test enforces.
    """

    doc = document or load_tokens()
    entries = list(doc.get("contrast") or [])
    themes = doc.get("themes") or {}
    if isinstance(themes, dict):
        for name in sorted(themes):
            for entry in themes[name].get("contrast") or []:
                if isinstance(entry, dict):
                    entries.append({**entry, "theme": name})
    return tuple(entries)