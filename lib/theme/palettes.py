"""Immutable TOML palette loader, strict validator, and contrast helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Dict, FrozenSet, List, Mapping, Optional, Tuple

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # Python 3.9 / 3.10 fallback
    from dot.vendor import tomli as tomllib  # type: ignore[no-redef]


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
T3_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
HEX_RE = re.compile(r"^#[0-9A-F]{6}$")

REQUIRED_TABLES = frozenset({"meta", "ui", "syntax", "ansi"})
META_KEYS = frozenset({"id", "name", "appearance", "description"})
UI_KEYS = frozenset(
    {
        "bg",
        "bg_chrome",
        "bg_surface",
        "bg_hover",
        "border",
        "selection",
        "fg",
        "fg_muted",
        "fg_subtle",
        "accent",
        "accent_hover",
        "accent_fg",
        "cursor",
    }
)
SYNTAX_KEYS = frozenset(
    {
        "comment",
        "string",
        "number",
        "constant",
        "keyword",
        "function",
        "type",
        "variable",
        "parameter",
        "property",
        "operator",
        "punctuation",
        "error",
        "warning",
        "added",
        "deleted",
        "modified",
    }
)
ANSI_KEYS = frozenset({f"c{i}" for i in range(16)})


class PaletteError(ValueError):
    """Raised when a palette TOML file is malformed or violates schema rules."""


def load_toml_file(path: Path) -> Dict[str, object]:
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    if not isinstance(data, dict):
        raise PaletteError(f"{path}: expected TOML table at top level")
    return data


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


@dataclass(frozen=True)
class Palette:
    id: str
    name: str
    appearance: str
    description: str
    source: str  # "repo" or "private"
    path: Path
    ui: Mapping[str, str]
    syntax: Mapping[str, str]
    ansi: Mapping[str, str]

    def ansi_list(self) -> Tuple[str, ...]:
        return tuple(self.ansi[f"c{i}"] for i in range(16))


@dataclass(frozen=True)
class PaletteCatalog:
    palettes: Mapping[str, Palette]
    repo_ids: FrozenSet[str]
    private_ids: FrozenSet[str]
    shadowed_ids: FrozenSet[str]
    warnings: Tuple[str, ...]

    def ordered_ids(self) -> Tuple[str, ...]:
        return tuple(sorted(self.palettes.keys()))

    def get(self, palette_id: str) -> Optional[Palette]:
        return self.palettes.get(palette_id)

    def is_repo_shared_eligible(self, palette_id: str) -> bool:
        return palette_id in self.repo_ids


def _validate_color_table(
    raw: object,
    expected_keys: FrozenSet[str],
    table_name: str,
    path: Path,
) -> Mapping[str, str]:
    if not isinstance(raw, dict):
        raise PaletteError(f"{path}: [{table_name}] must be a table")
    keys = set(raw.keys())
    missing = sorted(expected_keys - keys)
    extra = sorted(keys - expected_keys)
    if missing:
        raise PaletteError(f"{path}: [{table_name}] missing keys: {', '.join(missing)}")
    if extra:
        raise PaletteError(f"{path}: [{table_name}] unknown keys: {', '.join(extra)}")

    cleaned: Dict[str, str] = {}
    for k in sorted(expected_keys):
        v = raw[k]
        if not isinstance(v, str) or not HEX_RE.fullmatch(v):
            raise PaletteError(
                f"{path}: [{table_name}].{k} must be uppercase #RRGGBB hex (got {v!r})"
            )
        cleaned[k] = v
    return MappingProxyType(cleaned)


def parse_palette_file(path: Path, *, source: str) -> Palette:
    if source not in ("repo", "private"):
        raise ValueError(f"invalid palette source: {source!r}")
    stem = path.stem
    if not SLUG_RE.fullmatch(stem):
        raise PaletteError(f"{path}: filename stem {stem!r} must match ^[a-z0-9][a-z0-9-]*$")

    try:
        raw = load_toml_file(path)
    except PaletteError:
        raise
    except Exception as exc:
        raise PaletteError(f"{path}: failed to parse TOML: {exc}") from exc

    top_keys = set(raw.keys())
    missing_t = sorted(REQUIRED_TABLES - top_keys)
    extra_t = sorted(top_keys - REQUIRED_TABLES)
    if missing_t:
        raise PaletteError(f"{path}: missing required tables: {', '.join(missing_t)}")
    if extra_t:
        raise PaletteError(f"{path}: unknown top-level tables: {', '.join(extra_t)}")

    meta = raw["meta"]
    if not isinstance(meta, dict):
        raise PaletteError(f"{path}: [meta] must be a table")
    mk = set(meta.keys())
    missing_m = sorted(META_KEYS - mk)
    extra_m = sorted(mk - META_KEYS)
    if missing_m:
        raise PaletteError(f"{path}: [meta] missing keys: {', '.join(missing_m)}")
    if extra_m:
        raise PaletteError(f"{path}: [meta] unknown keys: {', '.join(extra_m)}")

    pid = meta["id"]
    name = meta["name"]
    appearance = meta["appearance"]
    desc = meta["description"]
    for field_name, val in (("id", pid), ("name", name), ("appearance", appearance), ("description", desc)):
        if not isinstance(val, str) or not val.strip():
            raise PaletteError(f"{path}: [meta].{field_name} must be a non-empty string")
        if _has_control_chars(val):
            raise PaletteError(f"{path}: [meta].{field_name} contains control characters")

    if not SLUG_RE.fullmatch(pid):
        raise PaletteError(f"{path}: [meta].id {pid!r} must match ^[a-z0-9][a-z0-9-]*$")
    if pid != stem:
        raise PaletteError(f"{path}: [meta].id {pid!r} does not match filename stem {stem!r}")
    if appearance != "dark":
        raise PaletteError(f"{path}: only appearance = 'dark' is supported in v1 (got {appearance!r})")

    ui = _validate_color_table(raw["ui"], UI_KEYS, "ui", path)
    syntax = _validate_color_table(raw["syntax"], SYNTAX_KEYS, "syntax", path)
    ansi = _validate_color_table(raw["ansi"], ANSI_KEYS, "ansi", path)

    return Palette(
        id=pid,
        name=name,
        appearance=appearance,
        description=desc,
        source=source,
        path=path,
        ui=ui,
        syntax=syntax,
        ansi=ansi,
    )


def load_catalog(repo_root: Path, xdg_config_home: Path) -> PaletteCatalog:
    repo_dir = repo_root / "themes" / "palettes"
    if not repo_dir.is_dir():
        raise PaletteError(f"repository palettes directory missing: {repo_dir}")

    palettes: Dict[str, Palette] = {}
    repo_ids: set[str] = set()
    private_ids: set[str] = set()
    shadowed_ids: set[str] = set()
    warnings: List[str] = []

    for path in sorted(repo_dir.glob("*.toml")):
        pal = parse_palette_file(path, source="repo")
        palettes[pal.id] = pal
        repo_ids.add(pal.id)

    if not repo_ids:
        raise PaletteError(f"no palettes found in {repo_dir}")

    priv_dir = xdg_config_home / "dot" / "palettes"
    if priv_dir.is_dir():
        for path in sorted(priv_dir.glob("*.toml")):
            try:
                pal = parse_palette_file(path, source="private")
            except PaletteError as exc:
                warnings.append(f"skipping invalid private palette {path.name}: {exc}")
                continue
            if pal.id in repo_ids:
                shadowed_ids.add(pal.id)
                warnings.append(
                    f"private palette '{pal.id}' ({path}) shadows repo palette of the same ID"
                )
            palettes[pal.id] = pal
            private_ids.add(pal.id)

    return PaletteCatalog(
        palettes=MappingProxyType(palettes),
        repo_ids=frozenset(repo_ids),
        private_ids=frozenset(private_ids),
        shadowed_ids=frozenset(shadowed_ids),
        warnings=tuple(warnings),
    )


def hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _channel_luminance(c: int) -> float:
    s = c / 255.0
    return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    r, g, b = hex_to_rgb(hex_color)
    return 0.2126 * _channel_luminance(r) + 0.7152 * _channel_luminance(g) + 0.0722 * _channel_luminance(b)


def contrast_ratio(hex_a: str, hex_b: str) -> float:
    la = relative_luminance(hex_a)
    lb = relative_luminance(hex_b)
    hi, lo = (la, lb) if la >= lb else (lb, la)
    return (hi + 0.05) / (lo + 0.05)
