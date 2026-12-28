"""Two-rule theme configuration: repo seed + machine-local main theme & exceptions."""

from __future__ import annotations

import difflib
import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from theme.io_safety import safe_atomic_write, safe_unlink
from theme.palettes import (
    SLUG_RE,
    T3_ID_RE,
    Palette,
    PaletteCatalog,
    load_catalog,
    load_toml_file,
)

VALID_APPS: tuple[str, ...] = (
    "ghostty",
    "shell",
    "bat",
    "zed",
    "sublime",
    "vscode",
    "t3",
)
VALID_APP_SET = frozenset(VALID_APPS)
APP_GROUPS: Mapping[str, tuple[str, ...]] = {
    "terminal": ("ghostty", "shell"),
}
UNMANAGED_VALUE = "default"
HISTORY_MAX_ENTRIES = 20
FALLBACK_PALETTE_ID = "monokai-pro"
DEFAULT_T3_BASE = "t3-clawd-custom"
RESERVED_T3_BASE_IDS = frozenset({"global-theme", "dot-active", "system", "light", "dark"})

SEED_TOP_KEYS = frozenset({"default", "t3_base", "terminal_look"})
LOCAL_TOP_KEYS = frozenset({"default", "t3_base", "terminal_look", "terminal_bg_shift", "apps", "surface", "prompt", "dircolors"})

TERMINAL_BG_SHIFT_MIN = -100
TERMINAL_BG_SHIFT_MAX = 100
TERMINAL_BG_LIGHTEN_MAX = 0.30


def validate_terminal_bg_shift(value: Any, label: str = "terminal_bg_shift") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{label} must be an integer between {TERMINAL_BG_SHIFT_MIN} and {TERMINAL_BG_SHIFT_MAX} (got {value!r})")
    if value < TERMINAL_BG_SHIFT_MIN or value > TERMINAL_BG_SHIFT_MAX:
        raise ConfigError(f"{label} must be between {TERMINAL_BG_SHIFT_MIN} and {TERMINAL_BG_SHIFT_MAX} (got {value})")
    return value


def adjust_terminal_bg(hex_color: str, shift: int) -> str:
    """Shift a #RRGGBB terminal background darker (-100..0 -> toward #000000) or lighter (0..100 -> gently toward #FFFFFF).

    Uses half-up rounding (`int(x + 0.5)`) to match JavaScript's `Math.floor(x + 0.5)` bit-for-bit.
    """
    s = validate_terminal_bg_shift(shift)
    if s == 0:
        return hex_color
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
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

# Canonical Starship prompt segments and semantic palette tokens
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

PROMPT_PRESETS: tuple[tuple[str, str, str, Mapping[str, str]], ...] = ()
PROMPT_PRESET_MAP: Mapping[str, Mapping[str, str]] = {}

# Canonical LS_COLORS / eza file categories (mapped onto shell/.dircolors sections)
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

DIRCOLOR_PRESETS: tuple[tuple[str, str, str, Mapping[str, str]], ...] = ()
DIRCOLOR_PRESET_MAP: Mapping[str, Mapping[str, str]] = {}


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
        if raw in ("dim", "dimmed"):
            dimmed = True
            continue
        raw = _PROMPT_TOKEN_ALIASES.get(raw, raw)
        if raw in PROMPT_TOKEN_SOURCES:
            if token is not None:
                raise ConfigError(f"{label} cannot specify multiple color tokens ({token!r}, {raw!r})")
            token = raw
        else:
            valid = ", ".join(PROMPT_TOKEN_SOURCES.keys())
            raise ConfigError(f"{label} contains unknown color {raw_part!r} (valid modifiers: bold, dimmed; colors: {valid})")
    if token is None:
        raise ConfigError(f"{label} must include a color (got {spec!r})")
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


# ─── Terminal Surface Overrides (`[surface]` in theme.toml / looks/*.toml) ──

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
SURFACE_PRESETS: tuple[tuple[str, str, str, int, Mapping[str, str]], ...] = ()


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


class ConfigError(ValueError):
    """Raised when theme configuration or user input is invalid."""


@dataclass(frozen=True)
class SelectionDoc:
    default: str | None = None
    t3_base: str | None = None
    terminal_look: str | None = None
    terminal_bg_shift: int = 0
    apps: tuple[tuple[str, str], ...] = ()
    surface: tuple[tuple[str, str], ...] = ()
    prompt: tuple[tuple[str, str], ...] = ()
    dircolors: tuple[tuple[str, str], ...] = ()
    malformed: bool = False

    def apps_dict(self) -> dict[str, str]:
        return dict(self.apps)

    def surface_dict(self) -> dict[str, str]:
        return dict(self.surface)

    def prompt_dict(self) -> dict[str, str]:
        return dict(self.prompt)

    def dircolors_dict(self) -> dict[str, str]:
        return dict(self.dircolors)

    def is_empty(self) -> bool:
        return (
            self.default is None
            and self.t3_base is None
            and self.terminal_look is None
            and self.terminal_bg_shift == 0
            and not self.apps
            and not self.surface
            and not self.prompt
            and not self.dircolors
        )


@dataclass(frozen=True)
class EffectiveSelection:
    main_palette: str                  # resolved main theme (guaranteed in catalog)
    main_source: str                   # "local" | "seed" | "fallback"
    per_app: Mapping[str, str]         # app -> resolved palette_id (in catalog) or UNMANAGED_VALUE ("default")
    per_app_source: Mapping[str, str]  # app -> "main" | "exception" | "unmanaged" | "fallback"
    exceptions: Mapping[str, str]      # app -> explicit local exception palette_id (or "default")
    t3_base: str                       # resolved t3_base id ("default" or valid slug)
    t3_base_source: str                # "local" | "seed" | "builtin"
    seed: SelectionDoc
    local: SelectionDoc
    local_exists: bool
    local_malformed: bool
    warnings: tuple[str, ...]
    surface_roles: Mapping[str, str] = DEFAULT_SURFACE_ROLES
    surface_overrides: Mapping[str, str] = MappingProxyType({})
    prompt_roles: Mapping[str, str] = DEFAULT_PROMPT_ROLES
    prompt_overrides: Mapping[str, str] = MappingProxyType({})
    dircolor_roles: Mapping[str, str] = DEFAULT_DIRCOLOR_ROLES
    dircolor_overrides: Mapping[str, str] = MappingProxyType({})
    terminal_bg_shift: int = 0
    terminal_look: str | None = None

    def following_apps(self) -> tuple[str, ...]:
        """Apps that follow the main theme (not listed in local [apps] exceptions)."""
        return tuple(a for a in VALID_APPS if a not in self.exceptions)

    def unmanaged_apps(self) -> frozenset[str]:
        """Apps explicitly pinned to `default` (unmanaged by bin/theme)."""
        return frozenset(a for a, v in self.per_app.items() if v == UNMANAGED_VALUE)


def validate_slug(value: str, label: str) -> str:
    if not isinstance(value, str) or not SLUG_RE.fullmatch(value):
        raise ConfigError(f"{label} must match ^[a-z0-9][a-z0-9-]*$ (got {value!r})")
    return value


def validate_t3_base_id(value: str, label: str = "t3_base") -> str:
    if not isinstance(value, str) or not T3_ID_RE.fullmatch(value):
        raise ConfigError(f"{label} must match ^[a-z0-9][a-z0-9-]{{0,47}}$ (got {value!r})")
    if value in RESERVED_T3_BASE_IDS:
        raise ConfigError(f"{label} cannot be reserved ID {value!r}")
    return value


def shared_config_path(repo_root: Path) -> Path:
    return repo_root / "themes" / "active.toml"


def local_config_path(xdg_config_home: Path) -> Path:
    return xdg_config_home / "dot" / "theme.toml"


def load_shared_config(path: Path) -> SelectionDoc:
    """Load the tracked repo starter seed (`themes/active.toml`)."""
    if not path.is_file():
        raise ConfigError(f"repo seed config missing: {path}")
    try:
        raw = load_toml_file(path)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"failed to parse {path}: {exc}") from exc

    extra = sorted(set(raw.keys()) - SEED_TOP_KEYS)
    if extra:
        raise ConfigError(f"{path}: unknown top-level keys: {', '.join(extra)}")

    default_val = raw.get("default")
    if not isinstance(default_val, str):
        raise ConfigError(f"{path}: required string key 'default' missing or invalid")
    validate_slug(default_val, f"{path}: default")

    t3_base_val = raw.get("t3_base")
    if t3_base_val is not None:
        if not isinstance(t3_base_val, str):
            raise ConfigError(f"{path}: 't3_base' must be a string")
        validate_t3_base_id(t3_base_val, f"{path}: t3_base")

    term_look_val = raw.get("terminal_look")
    if term_look_val is not None:
        if not isinstance(term_look_val, str):
            raise ConfigError(f"{path}: 'terminal_look' must be a string")
        validate_slug(term_look_val, f"{path}: terminal_look")

    return SelectionDoc(default=default_val, t3_base=t3_base_val, terminal_look=term_look_val)


def load_local_config(path: Path) -> tuple[SelectionDoc, list[str]]:
    """Load machine-local `~/.config/dot/theme.toml` (malformed files warn cleanly)."""
    warnings: list[str] = []
    if not path.exists() and not path.is_symlink():
        return SelectionDoc(), warnings

    if path.is_symlink():
        warnings.append(
            f"ignoring symlinked local config {path} (remove symlink manually before saving)"
        )
        return SelectionDoc(malformed=True), warnings

    try:
        raw = load_toml_file(path)
    except (OSError, ValueError) as exc:
        warnings.append(
            f"ignoring malformed local config {path}: {exc} (fix it or run 'theme reset' to clear)"
        )
        return SelectionDoc(malformed=True), warnings

    extra_top = sorted(set(raw.keys()) - LOCAL_TOP_KEYS)
    if extra_top:
        warnings.append(f"{path}: ignoring unknown top-level keys: {', '.join(extra_top)}")

    default_val: str | None = None
    if "default" in raw:
        v = raw["default"]
        if isinstance(v, str) and SLUG_RE.fullmatch(v):
            default_val = v
        else:
            warnings.append(f"{path}: ignoring invalid 'default' value {v!r}")

    t3_base_val: str | None = None
    if "t3_base" in raw:
        v = raw["t3_base"]
        if isinstance(v, str) and T3_ID_RE.fullmatch(v) and v not in RESERVED_T3_BASE_IDS:
            t3_base_val = v
        else:
            warnings.append(f"{path}: ignoring invalid 't3_base' value {v!r}")

    term_look_val: str | None = None
    if "terminal_look" in raw:
        v = raw["terminal_look"]
        if isinstance(v, str) and SLUG_RE.fullmatch(v):
            term_look_val = v
        else:
            warnings.append(f"{path}: ignoring invalid 'terminal_look' value {v!r}")

    term_bg_shift = 0
    if "terminal_bg_shift" in raw:
        v = raw["terminal_bg_shift"]
        try:
            term_bg_shift = validate_terminal_bg_shift(v, label="terminal_bg_shift")
        except ConfigError:
            warnings.append(f"{path}: ignoring invalid 'terminal_bg_shift' value {v!r}")

    apps: list[tuple[str, str]] = []
    if "apps" in raw:
        apps_raw = raw["apps"]
        if not isinstance(apps_raw, dict):
            warnings.append(f"{path}: ignoring non-table [apps]")
        else:
            for k in sorted(apps_raw.keys()):
                v = apps_raw[k]
                if not isinstance(v, str) or not SLUG_RE.fullmatch(v):
                    warnings.append(f"{path}: ignoring invalid [apps].{k} value {v!r}")
                    continue
                if k in VALID_APP_SET:
                    apps.append((k, v))
                else:
                    warnings.append(f"{path}: ignoring unknown [apps] key {k!r}")

    surface_entries: list[tuple[str, str]] = []
    if "surface" in raw:
        sf_raw = raw["surface"]
        if not isinstance(sf_raw, dict):
            warnings.append(f"{path}: ignoring non-table [surface]")
        else:
            for k in SURFACE_SEGMENT_IDS:
                if k not in sf_raw:
                    continue
                v = sf_raw[k]
                try:
                    norm = normalize_surface_token(v, label=f"[surface].{k}")
                except ConfigError as exc:
                    warnings.append(f"{path}: ignoring invalid {exc}")
                    continue
                if norm != DEFAULT_SURFACE_ROLES[k]:
                    surface_entries.append((k, norm))
            for k in sorted(set(sf_raw.keys()) - SURFACE_SEGMENT_SET):
                warnings.append(f"{path}: ignoring unknown [surface] key {k!r}")

    prompt_entries: list[tuple[str, str]] = []
    if "prompt" in raw:
        prompt_raw = raw["prompt"]
        if not isinstance(prompt_raw, dict):
            warnings.append(f"{path}: ignoring non-table [prompt]")
        else:
            for k in PROMPT_SEGMENT_IDS:
                if k not in prompt_raw:
                    continue
                v = prompt_raw[k]
                try:
                    norm = normalize_prompt_style(v, label=f"[prompt].{k}")
                except ConfigError as exc:
                    warnings.append(f"{path}: ignoring invalid {exc}")
                    continue
                if norm != DEFAULT_PROMPT_ROLES[k]:
                    prompt_entries.append((k, norm))
            for k in sorted(set(prompt_raw.keys()) - PROMPT_SEGMENT_SET):
                warnings.append(f"{path}: ignoring unknown [prompt] segment {k!r}")

    dircolor_entries: list[tuple[str, str]] = []
    if "dircolors" in raw:
        dc_raw = raw["dircolors"]
        if not isinstance(dc_raw, dict):
            warnings.append(f"{path}: ignoring non-table [dircolors]")
        else:
            for k in DIRCOLOR_SEGMENT_IDS:
                if k not in dc_raw:
                    continue
                v = dc_raw[k]
                try:
                    norm = normalize_prompt_style(v, label=f"[dircolors].{k}")
                except ConfigError as exc:
                    warnings.append(f"{path}: ignoring invalid {exc}")
                    continue
                if norm != DEFAULT_DIRCOLOR_ROLES[k]:
                    dircolor_entries.append((k, norm))
            for k in sorted(set(dc_raw.keys()) - DIRCOLOR_SEGMENT_SET):
                warnings.append(f"{path}: ignoring unknown [dircolors] category {k!r}")

    return (
        SelectionDoc(
            default=default_val,
            t3_base=t3_base_val,
            terminal_look=term_look_val,
            terminal_bg_shift=term_bg_shift,
            apps=tuple(apps),
            surface=tuple(surface_entries),
            prompt=tuple(prompt_entries),
            dircolors=tuple(dircolor_entries),
        ),
        warnings,
    )


def load_state(
    repo_root: Path,
    xdg_config_home: Path,
) -> tuple[PaletteCatalog, SelectionDoc, SelectionDoc, EffectiveSelection]:
    """Load palette catalog, repo seed, local config, and resolved effective selection."""
    catalog = load_catalog(repo_root, xdg_config_home)
    seed = load_shared_config(shared_config_path(repo_root))
    lpath = local_config_path(xdg_config_home)
    local, local_warns = load_local_config(lpath)
    local_exists = lpath.exists() or lpath.is_symlink()
    seed_look = None
    extra_warns = list(local_warns)
    if not local_exists and seed.terminal_look:
        from theme.looks import load_looks

        look_cat = load_looks(repo_root, xdg_config_home, catalog)
        extra_warns.extend(look_cat.warnings)
        cand = look_cat.get(seed.terminal_look)
        if cand is not None and cand.source == "repo":
            seed_look = cand
        elif cand is not None:
            extra_warns.append(
                f"seed terminal_look '{seed.terminal_look}' is shadowed by a private look; ignoring"
            )
        else:
            extra_warns.append(
                f"seed terminal_look '{seed.terminal_look}' not found; ignoring"
            )
    effective = resolve_effective(
        seed,
        local,
        catalog,
        local_exists=local_exists,
        extra_warnings=tuple(extra_warns),
        seed_look=seed_look,
    )
    return catalog, seed, local, effective


def _fallback_palette_id(catalog: PaletteCatalog) -> str:
    if FALLBACK_PALETTE_ID in catalog.palettes:
        return FALLBACK_PALETTE_ID
    return catalog.ordered_ids()[0]


def resolve_effective(
    seed: SelectionDoc,
    local: SelectionDoc,
    catalog: PaletteCatalog,
    *,
    local_exists: bool = False,
    extra_warnings: tuple[str, ...] = (),
    seed_look: Any = None,
) -> EffectiveSelection:
    """Resolve effective palettes using 2 simple rules:
    1. Main theme = local.default (if set) else seed.default.
    2. Every app uses main theme, unless explicitly listed in local [apps] (or seed.terminal_look on a fresh machine).
    """
    warnings: list[str] = list(catalog.warnings) + list(extra_warnings)
    fallback_id = _fallback_palette_id(catalog)

    if local.default is not None:
        raw_main, main_src = local.default, "local"
    elif seed.default is not None:
        raw_main, main_src = seed.default, "seed"
    else:
        raw_main, main_src = fallback_id, "fallback"

    missing_warned: set = set()
    if raw_main not in catalog.palettes:
        warnings.append(
            f"main palette '{raw_main}' ({main_src}) not found; falling back to '{fallback_id}'"
        )
        missing_warned.add(raw_main)
        main_palette, main_src = fallback_id, "fallback"
    else:
        main_palette = raw_main

    use_seed_look = (
        (not local_exists)
        and local.is_empty()
        and seed_look is not None
        and seed_look.palette in catalog.palettes
    )
    local_apps = local.apps_dict()
    if use_seed_look and seed_look.palette != main_palette:
        for term_app in APP_GROUPS["terminal"]:
            if term_app not in local_apps:
                local_apps[term_app] = seed_look.palette

    per_app: dict[str, str] = {}
    per_app_source: dict[str, str] = {}
    resolved_exceptions: dict[str, str] = {}

    for app in VALID_APPS:
        if app in local_apps:
            exc_id = local_apps[app]
            if exc_id == UNMANAGED_VALUE:
                per_app[app] = UNMANAGED_VALUE
                per_app_source[app] = "unmanaged"
                resolved_exceptions[app] = UNMANAGED_VALUE
            elif exc_id not in catalog.palettes:
                if exc_id not in missing_warned:
                    warnings.append(
                        f"palette '{exc_id}' for {app} not found; falling back to '{main_palette}'"
                    )
                    missing_warned.add(exc_id)
                per_app[app] = main_palette
                per_app_source[app] = "fallback"
            else:
                per_app[app] = exc_id
                per_app_source[app] = "exception"
                resolved_exceptions[app] = exc_id
        else:
            per_app[app] = main_palette
            per_app_source[app] = "main"

    if local.t3_base is not None:
        t3_base, t3_base_src = local.t3_base, "local"
    elif seed.t3_base is not None:
        t3_base, t3_base_src = seed.t3_base, "seed"
    else:
        t3_base, t3_base_src = DEFAULT_T3_BASE, "builtin"

    if use_seed_look:
        surface_roles = dict(seed_look.resolved_surface())
        surface_overrides = {
            k: v for k, v in surface_roles.items() if v != DEFAULT_SURFACE_ROLES[k]
        }
        prompt_roles = dict(seed_look.resolved_prompt())
        prompt_overrides = {
            k: v for k, v in prompt_roles.items() if v != DEFAULT_PROMPT_ROLES[k]
        }
        dircolor_roles = dict(seed_look.resolved_dircolors())
        dircolor_overrides = {
            k: v for k, v in dircolor_roles.items() if v != DEFAULT_DIRCOLOR_ROLES[k]
        }
        eff_bg_shift = seed_look.bg_shift
        eff_look = seed_look.id
    else:
        surface_roles = dict(DEFAULT_SURFACE_ROLES)
        surface_overrides = {}
        for seg, tok_str in local.surface:
            if seg in SURFACE_SEGMENT_SET:
                surface_roles[seg] = tok_str
                if tok_str != DEFAULT_SURFACE_ROLES[seg]:
                    surface_overrides[seg] = tok_str

        prompt_roles = dict(DEFAULT_PROMPT_ROLES)
        prompt_overrides = {}
        for seg, style_str in local.prompt:
            if seg in PROMPT_SEGMENT_SET:
                prompt_roles[seg] = style_str
                if style_str != DEFAULT_PROMPT_ROLES[seg]:
                    prompt_overrides[seg] = style_str

        dircolor_roles = dict(DEFAULT_DIRCOLOR_ROLES)
        dircolor_overrides = {}
        for seg, style_str in local.dircolors:
            if seg in DIRCOLOR_SEGMENT_SET:
                dircolor_roles[seg] = style_str
                if style_str != DEFAULT_DIRCOLOR_ROLES[seg]:
                    dircolor_overrides[seg] = style_str
        eff_bg_shift = local.terminal_bg_shift
        eff_look = local.terminal_look

    return EffectiveSelection(
        main_palette=main_palette,
        main_source=main_src,
        per_app=per_app,
        per_app_source=per_app_source,
        exceptions=resolved_exceptions,
        t3_base=t3_base,
        t3_base_source=t3_base_src,
        seed=seed,
        local=local,
        local_exists=local_exists or not local.is_empty(),
        local_malformed=local.malformed,
        warnings=tuple(warnings),
        surface_roles=surface_roles,
        surface_overrides=surface_overrides,
        prompt_roles=prompt_roles,
        prompt_overrides=prompt_overrides,
        dircolor_roles=dircolor_roles,
        dircolor_overrides=dircolor_overrides,
        terminal_bg_shift=eff_bg_shift,
        terminal_look=eff_look,
    )


def materialize_local(
    seed: SelectionDoc,
    local: SelectionDoc,
    *,
    effective: EffectiveSelection | None = None,
) -> SelectionDoc:
    """Ensure local config carries complete defaults (incl. seed terminal_look if active) when first saved."""
    if local.default is not None:
        return local
    if effective is not None and not effective.local_exists and effective.terminal_look:
        return SelectionDoc(
            default=seed.default,
            t3_base=local.t3_base,
            terminal_look=effective.terminal_look,
            terminal_bg_shift=effective.terminal_bg_shift,
            apps=tuple((a, effective.exceptions[a]) for a in VALID_APPS if a in effective.exceptions),
            surface=tuple((k, v) for k, v in effective.surface_overrides.items()),
            prompt=tuple((k, v) for k, v in effective.prompt_overrides.items()),
            dircolors=tuple((k, v) for k, v in effective.dircolor_overrides.items()),
            malformed=local.malformed,
        )
    return SelectionDoc(
        default=seed.default,
        t3_base=local.t3_base,
        terminal_look=local.terminal_look,
        terminal_bg_shift=local.terminal_bg_shift,
        apps=local.apps,
        surface=local.surface,
        prompt=local.prompt,
        dircolors=local.dircolors,
        malformed=local.malformed,
    )


def serialize_selection_toml(doc: SelectionDoc, *, is_seed: bool) -> str:
    lines: list[str] = []
    if is_seed:
        lines.extend(
            [
                "# Starter theme seed for new machines (`athena`, `atlas`, `vulcan`) and `theme reset`.",
                "# Machine-local theme choices live in `~/.config/dot/theme.toml` (untracked by Git).",
                "# Update deliberately with `theme seed <palette>`.",
            ]
        )
    else:
        lines.extend(
            [
                "# Machine-local theme settings (untracked by Git).",
                "# Every app follows `default`, except those listed under `[apps]`.",
                "# Run `theme reset` to return to the repo starter seed.",
            ]
        )

    if doc.default is not None:
        validate_slug(doc.default, "default")
        lines.append(f'default = "{doc.default}"')
    if doc.t3_base is not None:
        validate_t3_base_id(doc.t3_base, "t3_base")
        lines.append(f't3_base = "{doc.t3_base}"')
    if doc.terminal_look is not None:
        validate_slug(doc.terminal_look, "terminal_look")
        lines.append(f'terminal_look = "{doc.terminal_look}"')
    if not is_seed and doc.terminal_bg_shift != 0:
        shift = validate_terminal_bg_shift(doc.terminal_bg_shift)
        lines.append(f"terminal_bg_shift = {shift}")

    if not is_seed:
        all_apps: list[tuple[str, str]] = []
        known = doc.apps_dict()
        for app in VALID_APPS:
            if app in known:
                validate_slug(known[app], f"apps.{app}")
                all_apps.append((app, known[app]))

        if all_apps:
            lines.append("")
            lines.append("[apps]")
            for k, v in all_apps:
                lines.append(f'{k} = "{v}"')

        surface_known = doc.surface_dict()
        surface_rows: list[tuple[str, str]] = []
        for seg in SURFACE_SEGMENT_IDS:
            if seg in surface_known:
                norm = normalize_surface_token(surface_known[seg], label=f"surface.{seg}")
                if norm != DEFAULT_SURFACE_ROLES[seg]:
                    surface_rows.append((seg, norm))
        if surface_rows:
            lines.append("")
            lines.append("[surface]")
            for k, v in surface_rows:
                lines.append(f'{k} = "{v}"')

        prompt_known = doc.prompt_dict()
        prompt_rows: list[tuple[str, str]] = []
        for seg in PROMPT_SEGMENT_IDS:
            if seg in prompt_known:
                norm = normalize_prompt_style(prompt_known[seg], label=f"prompt.{seg}")
                if norm != DEFAULT_PROMPT_ROLES[seg]:
                    prompt_rows.append((seg, norm))
        if prompt_rows:
            lines.append("")
            lines.append("[prompt]")
            for k, v in prompt_rows:
                lines.append(f'{k} = "{v}"')

        dc_known = doc.dircolors_dict()
        dc_rows: list[tuple[str, str]] = []
        for seg in DIRCOLOR_SEGMENT_IDS:
            if seg in dc_known:
                norm = normalize_prompt_style(dc_known[seg], label=f"dircolors.{seg}")
                if norm != DEFAULT_DIRCOLOR_ROLES[seg]:
                    dc_rows.append((seg, norm))
        if dc_rows:
            lines.append("")
            lines.append("[dircolors]")
            for k, v in dc_rows:
                lines.append(f'{k} = "{v}"')

    return "\n".join(lines) + "\n"


def save_seed_config(repo_root: Path, doc: SelectionDoc) -> bool:
    if doc.default is None:
        raise ConfigError("repo seed themes/active.toml requires a 'default' palette")
    path = shared_config_path(repo_root)
    clean_doc = SelectionDoc(default=doc.default, t3_base=doc.t3_base, terminal_look=doc.terminal_look)
    text = serialize_selection_toml(clean_doc, is_seed=True)
    return safe_atomic_write(
        path,
        text.encode("utf-8"),
        repo_root=repo_root,
        allow_repo_path=path,
        mode=0o644,
    )


def save_local_config(xdg_config_home: Path, repo_root: Path, doc: SelectionDoc) -> bool:
    path = local_config_path(xdg_config_home)
    if doc.is_empty():
        return safe_unlink(path, repo_root=repo_root)
    text = serialize_selection_toml(doc, is_seed=False)
    return safe_atomic_write(
        path,
        text.encode("utf-8"),
        repo_root=repo_root,
        mode=0o644,
    )


def reset_local_config(xdg_config_home: Path, repo_root: Path) -> bool:
    """Remove local theme.toml without parsing it; refuses symlinks and repo paths."""
    return safe_unlink(local_config_path(xdg_config_home), repo_root=repo_root)


_UNSET_LOOK = object()


def with_updated_selection(
    doc: SelectionDoc,
    *,
    palette_id: str | None = None,
    app: str | None = None,
    apps: Iterable[str] | None = None,
    unset: bool = False,
    clear_apps: bool = False,
    t3_base: str | None = None,
    terminal_look: Any = _UNSET_LOOK,
    terminal_bg_shift: int | None = None,
    surface_updates: Mapping[str, str] | None = None,
    reset_surface: bool = False,
    prompt_updates: Mapping[str, str] | None = None,
    reset_prompt: bool = False,
    dircolor_updates: Mapping[str, str] | None = None,
    reset_dircolors: bool = False,
) -> SelectionDoc:
    apps_map = {} if clear_apps else doc.apps_dict()
    surface_map = {} if reset_surface else doc.surface_dict()
    prompt_map = {} if reset_prompt else doc.prompt_dict()
    dc_map = {} if reset_dircolors else doc.dircolors_dict()
    new_default = doc.default
    new_t3_base = doc.t3_base
    new_look = doc.terminal_look
    if terminal_look is not _UNSET_LOOK:
        if terminal_look is None:
            new_look = None
        else:
            validate_slug(terminal_look, "terminal_look")
            new_look = terminal_look
    new_shift = doc.terminal_bg_shift
    if terminal_bg_shift is not None:
        new_shift = validate_terminal_bg_shift(terminal_bg_shift)

    target_list: list[str] = []
    if apps is not None:
        target_list.extend(apps)
    if app is not None and app not in target_list:
        target_list.append(app)
    for a in target_list:
        if a not in VALID_APP_SET:
            raise ConfigError(f"unknown app {a!r} (valid: {', '.join(VALID_APPS)})")

    if t3_base is not None:
        validate_t3_base_id(t3_base, "t3_base")
        new_t3_base = t3_base
    if unset:
        if target_list:
            for a in target_list:
                apps_map.pop(a, None)
        else:
            new_default = None
    elif palette_id is not None:
        validate_slug(palette_id, "palette")
        if target_list:
            for a in target_list:
                apps_map[a] = palette_id
        else:
            new_default = palette_id

    if surface_updates is not None:
        for seg, raw_tok in surface_updates.items():
            if seg not in SURFACE_SEGMENT_SET:
                raise ConfigError(
                    f"unknown surface key {seg!r} (valid: {', '.join(SURFACE_SEGMENT_IDS)})"
                )
            norm = normalize_surface_token(raw_tok, label=f"surface.{seg}")
            if norm == DEFAULT_SURFACE_ROLES[seg]:
                surface_map.pop(seg, None)
            else:
                surface_map[seg] = norm

    if prompt_updates is not None:
        for seg, raw_style in prompt_updates.items():
            if seg not in PROMPT_SEGMENT_SET:
                raise ConfigError(
                    f"unknown prompt segment {seg!r} (valid: {', '.join(PROMPT_SEGMENT_IDS)})"
                )
            norm = normalize_prompt_style(raw_style, label=f"prompt.{seg}")
            if norm == DEFAULT_PROMPT_ROLES[seg]:
                prompt_map.pop(seg, None)
            else:
                prompt_map[seg] = norm

    if dircolor_updates is not None:
        for seg, raw_style in dircolor_updates.items():
            if seg not in DIRCOLOR_SEGMENT_SET:
                raise ConfigError(
                    f"unknown dircolors category {seg!r} (valid: {', '.join(DIRCOLOR_SEGMENT_IDS)})"
                )
            norm = normalize_prompt_style(raw_style, label=f"dircolors.{seg}")
            if norm == DEFAULT_DIRCOLOR_ROLES[seg]:
                dc_map.pop(seg, None)
            else:
                dc_map[seg] = norm

    ordered_apps = tuple((a, apps_map[a]) for a in VALID_APPS if a in apps_map)
    ordered_surface = tuple(
        (seg, surface_map[seg])
        for seg in SURFACE_SEGMENT_IDS
        if seg in surface_map and surface_map[seg] != DEFAULT_SURFACE_ROLES[seg]
    )
    ordered_prompt = tuple(
        (seg, prompt_map[seg])
        for seg in PROMPT_SEGMENT_IDS
        if seg in prompt_map and prompt_map[seg] != DEFAULT_PROMPT_ROLES[seg]
    )
    ordered_dc = tuple(
        (seg, dc_map[seg])
        for seg in DIRCOLOR_SEGMENT_IDS
        if seg in dc_map and dc_map[seg] != DEFAULT_DIRCOLOR_ROLES[seg]
    )
    return SelectionDoc(
        default=new_default,
        t3_base=new_t3_base,
        terminal_look=new_look,
        terminal_bg_shift=new_shift,
        apps=ordered_apps,
        surface=ordered_surface,
        prompt=ordered_prompt,
        dircolors=ordered_dc,
    )


def validate_palette_for_save(
    palette_id: str,
    catalog: PaletteCatalog,
    *,
    shared: bool = False,
) -> Palette:
    validate_slug(palette_id, "palette")
    pal = catalog.get(palette_id)
    if pal is None:
        ordered = catalog.ordered_ids()
        close = difflib.get_close_matches(palette_id, ordered, n=3, cutoff=0.45)
        if close:
            raise ConfigError(
                f"unknown palette '{palette_id}' — did you mean: {', '.join(close)}? "
                "(run 'theme list' to see all palettes)"
            )
        raise ConfigError(
            f"unknown palette '{palette_id}' (available: {', '.join(ordered)})"
        )
    if shared:
        if not catalog.is_repo_shared_eligible(palette_id):
            raise ConfigError(
                f"cannot save private-only palette '{palette_id}' to repo seed themes/active.toml "
                "(private palettes stay local to this machine)"
            )
        if palette_id in catalog.shadowed_ids:
            raise ConfigError(
                f"cannot save '{palette_id}' to repo seed while a private overlay shadows it on this machine"
            )
    return pal


# ─── Undo History (`~/.local/state/dot/theme-history.json`) ──────────────────


def history_path(xdg_state_home: Path) -> Path:
    return xdg_state_home / "dot" / "theme-history.json"


def _doc_to_snapshot(doc: SelectionDoc, *, local_existed: bool, label: str = "") -> dict[str, Any]:
    return {
        "ts": int(time.time()),
        "label": label,
        "local_existed": bool(local_existed),
        "default": doc.default,
        "t3_base": doc.t3_base,
        "terminal_look": doc.terminal_look,
        "terminal_bg_shift": doc.terminal_bg_shift,
        "apps": [[k, v] for k, v in doc.apps],
        "surface": [[k, v] for k, v in doc.surface],
        "prompt": [[k, v] for k, v in doc.prompt],
        "dircolors": [[k, v] for k, v in doc.dircolors],
    }


def snapshot_to_doc(entry: Mapping[str, Any]) -> tuple[SelectionDoc, bool]:
    apps_raw = entry.get("apps") or []
    apps: list[tuple[str, str]] = []
    if isinstance(apps_raw, list):
        for pair in apps_raw:
            if (
                isinstance(pair, (list, tuple))
                and len(pair) == 2
                and isinstance(pair[0], str)
                and isinstance(pair[1], str)
                and pair[0] in VALID_APP_SET
                and SLUG_RE.fullmatch(pair[1])
            ):
                apps.append((pair[0], pair[1]))
    surface_raw = entry.get("surface") or []
    surface_items: list[tuple[str, str]] = []
    if isinstance(surface_raw, list):
        for pair in surface_raw:
            if (
                isinstance(pair, (list, tuple))
                and len(pair) == 2
                and isinstance(pair[0], str)
                and isinstance(pair[1], str)
                and pair[0] in SURFACE_SEGMENT_SET
            ):
                try:
                    norm = normalize_surface_token(pair[1], label=f"history.surface.{pair[0]}")
                except ConfigError:
                    continue
                if norm != DEFAULT_SURFACE_ROLES[pair[0]]:
                    surface_items.append((pair[0], norm))
    prompt_raw = entry.get("prompt") or []
    prompt_items: list[tuple[str, str]] = []
    if isinstance(prompt_raw, list):
        for pair in prompt_raw:
            if (
                isinstance(pair, (list, tuple))
                and len(pair) == 2
                and isinstance(pair[0], str)
                and isinstance(pair[1], str)
                and pair[0] in PROMPT_SEGMENT_SET
            ):
                try:
                    norm = normalize_prompt_style(pair[1], label=f"history.prompt.{pair[0]}")
                except ConfigError:
                    continue
                if norm != DEFAULT_PROMPT_ROLES[pair[0]]:
                    prompt_items.append((pair[0], norm))
    dc_raw = entry.get("dircolors") or []
    dc_items: list[tuple[str, str]] = []
    if isinstance(dc_raw, list):
        for pair in dc_raw:
            if (
                isinstance(pair, (list, tuple))
                and len(pair) == 2
                and isinstance(pair[0], str)
                and isinstance(pair[1], str)
                and pair[0] in DIRCOLOR_SEGMENT_SET
            ):
                try:
                    norm = normalize_prompt_style(pair[1], label=f"history.dircolors.{pair[0]}")
                except ConfigError:
                    continue
                if norm != DEFAULT_DIRCOLOR_ROLES[pair[0]]:
                    dc_items.append((pair[0], norm))
    shift_val = 0
    if "terminal_bg_shift" in entry:
        try:
            shift_val = validate_terminal_bg_shift(entry["terminal_bg_shift"])
        except ConfigError:
            shift_val = 0
    look_val = entry.get("terminal_look")
    if not (isinstance(look_val, str) and SLUG_RE.fullmatch(look_val)):
        look_val = None
    default_val = entry.get("default")
    if not (isinstance(default_val, str) and SLUG_RE.fullmatch(default_val)):
        default_val = None
    t3_base_val = entry.get("t3_base")
    if not (
        isinstance(t3_base_val, str)
        and T3_ID_RE.fullmatch(t3_base_val)
        and t3_base_val not in RESERVED_T3_BASE_IDS
    ):
        t3_base_val = None
    doc = SelectionDoc(
        default=default_val,
        t3_base=t3_base_val,
        terminal_look=look_val,
        terminal_bg_shift=shift_val,
        apps=tuple(apps),
        surface=tuple(surface_items),
        prompt=tuple(prompt_items),
        dircolors=tuple(dc_items),
    )
    return doc, bool(entry.get("local_existed", not doc.is_empty()))


def peek_history(xdg_state_home: Path) -> list[dict[str, Any]]:
    path = history_path(xdg_state_home)
    if not path.is_file() or path.is_symlink():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [e for e in raw if isinstance(e, dict)]
    except (OSError, ValueError):
        return []
    return []


def push_history(
    xdg_state_home: Path,
    repo_root: Path,
    doc: SelectionDoc,
    *,
    local_existed: bool,
    label: str = "",
) -> None:
    if doc.malformed:
        return
    entries = peek_history(xdg_state_home)
    snap = _doc_to_snapshot(doc, local_existed=local_existed, label=label)
    if entries:
        top = entries[-1]
        if (
            top.get("local_existed") == snap["local_existed"]
            and top.get("default") == snap["default"]
            and top.get("t3_base") == snap["t3_base"]
            and top.get("terminal_look") == snap["terminal_look"]
            and (top.get("terminal_bg_shift") or 0) == snap["terminal_bg_shift"]
            and top.get("apps") == snap["apps"]
            and (top.get("surface") or []) == snap["surface"]
            and (top.get("prompt") or []) == snap["prompt"]
            and (top.get("dircolors") or []) == snap["dircolors"]
        ):
            return
    entries.append(snap)
    entries = entries[-HISTORY_MAX_ENTRIES:]
    safe_atomic_write(
        history_path(xdg_state_home),
        (json.dumps(entries, indent=2) + "\n").encode("utf-8"),
        repo_root=repo_root,
        mode=0o600,
    )


def pop_history(xdg_state_home: Path, repo_root: Path) -> dict[str, Any] | None:
    entries = peek_history(xdg_state_home)
    if not entries:
        return None
    entry = entries.pop()
    safe_atomic_write(
        history_path(xdg_state_home),
        (json.dumps(entries, indent=2) + "\n").encode("utf-8"),
        repo_root=repo_root,
        mode=0o600,
    )
    return entry
