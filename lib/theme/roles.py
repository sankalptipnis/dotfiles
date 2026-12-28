"""Shared role schemas, paint-pot color math, and text/TOML utilities for `bin/theme`.

Leaf module above `theme.palettes` so `looks.py`, `config.py`, `renderers.py`,
`importer.py`, and `picker_view.py` share one single source of truth with zero
circular imports.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from theme.palettes import SLUG_RE, Palette, hex_to_rgb


class ConfigError(ValueError):
    """Raised when theme config, look, or role inputs fail validation."""


def has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def toml_quote(value: str) -> str:
    """Safely encode a string as a TOML basic string literal."""
    return json.dumps(value, ensure_ascii=False)


def blend_hex(hex_a: str, hex_b: str, weight_b: float) -> str:
    """Linearly interpolate two #RRGGBB colors (`weight_b` in 0.0..1.0)."""
    ra, ga, ba = hex_to_rgb(hex_a)
    rb, gb, bb = hex_to_rgb(hex_b)
    w = max(0.0, min(1.0, weight_b))
    r = round(ra * (1.0 - w) + rb * w)
    g = round(ga * (1.0 - w) + gb * w)
    b = round(ba * (1.0 - w) + bb * w)
    return f"#{r:02X}{g:02X}{b:02X}"


def validate_slug(value: str, label: str = "palette") -> str:
    if not isinstance(value, str) or not SLUG_RE.fullmatch(value):
        raise ConfigError(f"invalid {label} ID {value!r} (must match ^[a-z0-9][a-z0-9-]*$)")
    return value


# ─── Terminal Background Shift Math ──────────────────────────────────────────

TERMINAL_BG_SHIFT_MIN = -100
TERMINAL_BG_SHIFT_MAX = 100
TERMINAL_BG_LIGHTEN_MAX = 0.30


def validate_terminal_bg_shift(value: Any, label: str = "terminal_bg_shift") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(
            f"{label} must be an integer between {TERMINAL_BG_SHIFT_MIN} and {TERMINAL_BG_SHIFT_MAX} (got {value!r})"
        )
    if value < TERMINAL_BG_SHIFT_MIN or value > TERMINAL_BG_SHIFT_MAX:
        raise ConfigError(
            f"{label} must be between {TERMINAL_BG_SHIFT_MIN} and {TERMINAL_BG_SHIFT_MAX} (got {value})"
        )
    return value


def adjust_terminal_bg(hex_color: str, shift: int) -> str:
    """Shift a #RRGGBB terminal background darker (-100..0 -> #000000) or lighter (0..100 -> gently lifted).

    Uses half-up rounding (`int(x + 0.5)`) to match JavaScript's `Math.floor(x + 0.5)` bit-for-bit.
    """
    s = validate_terminal_bg_shift(shift)
    if s == 0:
        return hex_color
    r, g, b = hex_to_rgb(hex_color)
    if s < 0:
        t = (100 + s) / 100.0
        nr = max(0, min(255, int(r * t + 0.5)))
        ng = max(0, min(255, int(g * t + 0.5)))
        nb = max(0, min(255, int(b * t + 0.5)))
    else:
        f = (s / 100.0) * TERMINAL_BG_LIGHTEN_MAX
        nr = max(0, min(255, int(r + (255 - r) * f + 0.5)))
        ng = max(0, min(255, int(g + (255 - g) * f + 0.5)))
        nb = max(0, min(255, int(b + (255 - b) * f + 0.5)))
    return f"#{nr:02X}{ng:02X}{nb:02X}"


# ─── Prompt, Dircolors & Surface Role Schemas ────────────────────────────────

PROMPT_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("directory", "Directory"),
    ("git_branch", "Git branch"),
    ("git_status", "Git status"),
    ("python", "Python"),
    ("character_ok", "Prompt $ (ok)"),
    ("character_err", "Prompt $ (error)"),
    ("username", "SSH user"),
    ("hostname", "SSH host"),
    ("jobs", "Jobs"),
    ("cmd_duration", "Duration"),
)
PROMPT_SEGMENT_IDS: tuple[str, ...] = tuple(k for k, _ in PROMPT_SEGMENTS)
PROMPT_SEGMENT_SET = frozenset(PROMPT_SEGMENT_IDS)

PROMPT_TOKENS: tuple[tuple[str, str, str], ...] = (
    ("red", "Red", "ansi:c1"),
    ("green", "Green", "ansi:c2"),
    ("yellow", "Yellow", "ansi:c3"),
    ("blue", "Blue", "ansi:c4"),
    ("magenta", "Magenta", "ansi:c5"),
    ("cyan", "Cyan", "ansi:c6"),
    ("white", "White", "ansi:c7"),
    ("bright_black", "Bright Black", "ansi:c8"),
    ("bright_red", "Bright Red", "ansi:c9"),
    ("bright_green", "Bright Green", "ansi:c10"),
    ("bright_yellow", "Bright Yellow", "ansi:c11"),
    ("bright_blue", "Bright Blue", "ansi:c12"),
    ("bright_magenta", "Bright Magenta", "ansi:c13"),
    ("bright_cyan", "Bright Cyan", "ansi:c14"),
    ("bright_white", "Bright White", "ansi:c15"),
    ("fg", "Default", "ui:fg"),
    ("accent", "Accent", "ui:accent"),
)
PROMPT_TOKEN_SOURCES: Mapping[str, str] = MappingProxyType(
    {tid: src for tid, _lbl, src in PROMPT_TOKENS}
)
_PROMPT_TOKEN_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        "purple": "magenta",
        "bright_purple": "bright_magenta",
        "gray": "bright_black",
        "grey": "bright_black",
        "default": "fg",
    }
)

DEFAULT_PROMPT_ROLES: Mapping[str, str] = MappingProxyType(
    {
        "directory": "bold bright_blue",
        "git_branch": "yellow",
        "git_status": "bold bright_red",
        "python": "green",
        "character_ok": "bold green",
        "character_err": "bold red",
        "username": "bold bright_black",
        "hostname": "bright_magenta",
        "jobs": "cyan",
        "cmd_duration": "dimmed white",
    }
)

DIRCOLOR_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("dir", "Directories"),
    ("executable", "Executables"),
    ("link", "Symlinks"),
    ("orphan", "Broken links"),
    ("code", "Code & Shell"),
    ("data", "Data & Config"),
    ("doc", "Documents"),
    ("archive", "Archives"),
    ("media", "Images & Media"),
    ("log", "Logs & Temp"),
)
DIRCOLOR_SEGMENT_IDS: tuple[str, ...] = tuple(k for k, _ in DIRCOLOR_SEGMENTS)
DIRCOLOR_SEGMENT_SET = frozenset(DIRCOLOR_SEGMENT_IDS)

DEFAULT_DIRCOLOR_ROLES: Mapping[str, str] = MappingProxyType(
    {
        "dir": "bold bright_blue",
        "executable": "bold bright_green",
        "link": "bright_cyan",
        "orphan": "bold red",
        "code": "green",
        "data": "bright_magenta",
        "doc": "bright_red",
        "archive": "bold yellow",
        "media": "blue",
        "log": "bright_black",
    }
)

SURFACE_SEGMENTS: tuple[tuple[str, str, str], ...] = (
    ("fg", "Foreground (text)", "Plain terminal text in Ghostty, Zed, VS Code, T3"),
    ("cursor", "Cursor", "Block/bar cursor color in Ghostty, VS Code, T3"),
    ("selection", "Selection", "Text selection highlight in Ghostty, VS Code, T3"),
)
SURFACE_SEGMENT_IDS: tuple[str, ...] = tuple(s[0] for s in SURFACE_SEGMENTS)
SURFACE_SEGMENT_SET: frozenset[str] = frozenset(SURFACE_SEGMENT_IDS)
DEFAULT_SURFACE_ROLES: Mapping[str, str] = MappingProxyType(
    {
        "fg": "default",
        "cursor": "default",
        "selection": "default",
    }
)


def parse_prompt_style(spec: str, label: str = "prompt style") -> tuple[str, bool, bool]:
    """Parse a prompt style string like 'bold blue' or 'bright_red' into (token, bold, dimmed)."""
    if not isinstance(spec, str) or not spec.strip():
        raise ConfigError(f"{label} must be a non-empty string (e.g. 'bold blue')")
    bold = False
    dimmed = False
    token: str | None = None
    for raw_part in spec.strip().lower().split():
        raw = raw_part.replace("-", "_")
        if raw == "bold":
            bold = True
            continue
        if raw in ("dimmed", "dim"):
            dimmed = True
            continue
        norm = _PROMPT_TOKEN_ALIASES.get(raw, raw)
        if norm in PROMPT_TOKEN_SOURCES:
            if token is not None:
                raise ConfigError(f"{label} specifies multiple colors ({token!r} and {norm!r})")
            token = norm
            continue
        valid = ", ".join(PROMPT_TOKEN_SOURCES.keys())
        raise ConfigError(f"{label} contains unknown token {raw_part!r} (valid: bold, dimmed, {valid})")
    if token is None:
        raise ConfigError(f"{label} must specify a color token (got {spec!r})")
    return token, bold, dimmed


def normalize_prompt_style(spec: str, label: str = "prompt style") -> str:
    """Validate and canonicalize a prompt style string."""
    token, bold, dimmed = parse_prompt_style(spec, label=label)
    parts: list[str] = []
    if bold:
        parts.append("bold")
    if dimmed:
        parts.append("dimmed")
    parts.append(token)
    return " ".join(parts)


def resolve_prompt_token_hex(palette: Palette, token: str) -> str:
    """Resolve a prompt paint pot token to its #RRGGBB hex color in `palette`."""
    cleaned = token.strip().lower().replace("-", "_")
    norm = _PROMPT_TOKEN_ALIASES.get(cleaned, cleaned)
    src = PROMPT_TOKEN_SOURCES.get(norm)
    if src is None:
        raise ConfigError(f"unknown prompt color token: {token!r}")
    table, key = src.split(":", 1)
    if table == "ansi":
        return palette.terminal_ansi[key]
    return palette.ui[key]


def normalize_surface_token(spec: str, label: str = "surface color") -> str:
    """Validate a terminal surface color token ('default' or any palette paint pot)."""
    if not isinstance(spec, str) or not spec.strip():
        raise ConfigError(f"{label} must be a non-empty string (e.g. 'default', 'accent', 'bright_white')")
    raw = spec.strip().lower().replace("-", "_")
    if raw == "default":
        return "default"
    raw = _PROMPT_TOKEN_ALIASES.get(raw, raw)
    if raw in PROMPT_TOKEN_SOURCES:
        return raw
    valid = ", ".join(("default",) + tuple(PROMPT_TOKEN_SOURCES.keys()))
    raise ConfigError(f"{label} contains unknown color {spec!r} (valid: {valid})")


def resolve_surface_colors(
    palette: Palette,
    *,
    bg_shift: int = 0,
    surface_roles: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Resolve effective terminal bg, fg, cursor, and selection #RRGGBB hexes."""
    roles = surface_roles or DEFAULT_SURFACE_ROLES
    bg = adjust_terminal_bg(palette.ui["bg"], bg_shift)

    def _pick(slot: str) -> str:
        raw_tok = roles.get(slot, "default")
        tok = raw_tok.strip().lower().replace("-", "_") if isinstance(raw_tok, str) else "default"
        if not tok or tok == "default":
            return palette.ui[slot]
        return resolve_prompt_token_hex(palette, tok)

    return {
        "bg": bg,
        "fg": _pick("fg"),
        "cursor": _pick("cursor"),
        "selection": _pick("selection"),
    }
