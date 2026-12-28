"""Saved Terminal Looks (`themes/looks/*.toml` and `~/.config/dot/looks/*.toml`).

A Terminal Look bundles the 4 interdependent parts of a terminal aesthetic into
one named, switchable, comparable profile:
  - `palette`   (palette ID from the palette catalog)
  - `bg_shift`  (integer -100..+100 background lightness shift)
  - `[prompt]`  (Starship prompt segment overrides)
  - `[dircolors]` (`LS_COLORS` / `eza` file-category overrides)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Tuple

from theme.config import (
    DEFAULT_DIRCOLOR_ROLES,
    DEFAULT_PROMPT_ROLES,
    DEFAULT_SURFACE_ROLES,
    DIRCOLOR_SEGMENT_IDS,
    DIRCOLOR_SEGMENT_SET,
    PROMPT_SEGMENT_IDS,
    PROMPT_SEGMENT_SET,
    SURFACE_SEGMENT_IDS,
    SURFACE_SEGMENT_SET,
    ConfigError,
    adjust_terminal_bg,
    normalize_prompt_style,
    normalize_surface_token,
    parse_prompt_style,
    resolve_prompt_token_hex,
    validate_slug,
    validate_terminal_bg_shift,
)
from theme.io_safety import safe_atomic_write, safe_unlink
from theme.palettes import SLUG_RE, Palette, PaletteCatalog, load_toml_file

LOOK_ALLOWED_TABLES = frozenset({"meta", "surface", "prompt", "dircolors"})
LOOK_META_ALLOWED_KEYS = frozenset({"id", "name", "description", "palette", "bg_shift"})
_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")


def repo_looks_dir(repo_root: Path) -> Path:
    return repo_root / "themes" / "looks"


def private_looks_dir(xdg_config_home: Path) -> Path:
    return xdg_config_home / "dot" / "looks"


def slugify_look_name(name: str) -> str:
    slug = _NON_SLUG_RE.sub("-", name.strip().lower()).strip("-")
    if not slug or not SLUG_RE.fullmatch(slug):
        raise ConfigError(f"cannot derive valid look ID from {name!r} (use letters, digits, hyphens)")
    return slug[:48].rstrip("-")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


@dataclass(frozen=True)
class TerminalLook:
    id: str
    name: str
    description: str
    palette: str
    bg_shift: int
    prompt: Tuple[Tuple[str, str], ...]
    dircolors: Tuple[Tuple[str, str], ...]
    source: str  # "repo" or "private"
    path: Path
    surface: Tuple[Tuple[str, str], ...] = ()

    def resolved_surface(self) -> Dict[str, str]:
        out = dict(DEFAULT_SURFACE_ROLES)
        for k, v in self.surface:
            if k in SURFACE_SEGMENT_SET:
                out[k] = v
        return out

    def resolved_prompt(self) -> Dict[str, str]:
        out = dict(DEFAULT_PROMPT_ROLES)
        for k, v in self.prompt:
            if k in PROMPT_SEGMENT_SET:
                out[k] = v
        return out

    def resolved_dircolors(self) -> Dict[str, str]:
        out = dict(DEFAULT_DIRCOLOR_ROLES)
        for k, v in self.dircolors:
            if k in DIRCOLOR_SEGMENT_SET:
                out[k] = v
        return out

    def to_payload(self, pal: Palette) -> Dict[str, Any]:
        sf = self.resolved_surface()
        pr = self.resolved_prompt()
        dc = self.resolved_dircolors()
        adj_bg = adjust_terminal_bg(pal.ui["bg"], self.bg_shift)
        dir_tok = parse_prompt_style(pr["directory"])[0]
        br_tok = parse_prompt_style(pr["git_branch"])[0]
        fdir_tok = parse_prompt_style(dc["dir"])[0]
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "palette": self.palette,
            "bgShift": self.bg_shift,
            "bgHex": adj_bg,
            "surface": sf,
            "surfaceOverrides": dict(self.surface),
            "prompt": pr,
            "dircolors": dc,
            "promptOverrides": dict(self.prompt),
            "dircolorOverrides": dict(self.dircolors),
            "source": self.source,
            "dots": [
                resolve_prompt_token_hex(pal, dir_tok),
                resolve_prompt_token_hex(pal, br_tok),
                resolve_prompt_token_hex(pal, fdir_tok),
            ],
        }


@dataclass(frozen=True)
class LookCatalog:
    looks: Mapping[str, TerminalLook]
    repo_ids: FrozenSet[str]
    private_ids: FrozenSet[str]
    shadowed_ids: FrozenSet[str]
    warnings: Tuple[str, ...] = ()

    def ordered_ids(self) -> Tuple[str, ...]:
        priv = sorted(i for i in self.looks if self.looks[i].source == "private")
        repo = sorted(i for i in self.looks if self.looks[i].source == "repo")
        return tuple(priv + repo)

    def get(self, look_id: str) -> Optional[TerminalLook]:
        return self.looks.get(look_id)


def _parse_look_file(
    path: Path,
    *,
    source: str,
    palette_catalog: PaletteCatalog,
) -> TerminalLook:
    stem = path.stem
    if not SLUG_RE.fullmatch(stem):
        raise ConfigError(f"{path}: filename stem {stem!r} must match ^[a-z0-9][a-z0-9-]*$")
    raw = load_toml_file(path)
    extra_top = sorted(set(raw.keys()) - LOOK_ALLOWED_TABLES)
    if extra_top:
        raise ConfigError(f"{path}: unknown top-level tables: {', '.join(extra_top)}")
    meta = raw.get("meta")
    if not isinstance(meta, dict):
        raise ConfigError(f"{path}: missing [meta] table")
    extra_meta = sorted(set(meta.keys()) - LOOK_META_ALLOWED_KEYS)
    if extra_meta:
        raise ConfigError(f"{path}: [meta] unknown keys: {', '.join(extra_meta)}")

    lid = meta.get("id")
    name = meta.get("name")
    desc = meta.get("description", "")
    palette_id = meta.get("palette")
    bg_shift_raw = meta.get("bg_shift", 0)

    if not isinstance(lid, str) or not SLUG_RE.fullmatch(lid) or lid != stem:
        raise ConfigError(f"{path}: [meta].id must match filename stem {stem!r}")
    if not isinstance(name, str) or not name.strip() or _has_control_chars(name):
        raise ConfigError(f"{path}: [meta].name must be a non-empty string")
    if not isinstance(desc, str) or _has_control_chars(desc):
        raise ConfigError(f"{path}: [meta].description must be a string")
    if not isinstance(palette_id, str) or palette_id not in palette_catalog.palettes:
        raise ConfigError(f"{path}: [meta].palette {palette_id!r} not found in catalog")
    if source == "repo" and palette_catalog.palettes[palette_id].source != "repo":
        raise ConfigError(f"{path}: built-in look cannot reference private palette {palette_id!r}")
    bg_shift = validate_terminal_bg_shift(bg_shift_raw, label=f"{path}: [meta].bg_shift")

    surface_items: List[Tuple[str, str]] = []
    if "surface" in raw:
        sf_raw = raw["surface"]
        if not isinstance(sf_raw, dict):
            raise ConfigError(f"{path}: [surface] must be a table")
        for seg in SURFACE_SEGMENT_IDS:
            if seg in sf_raw:
                norm = normalize_surface_token(sf_raw[seg], label=f"{path}: [surface].{seg}")
                if norm != DEFAULT_SURFACE_ROLES[seg]:
                    surface_items.append((seg, norm))
        unknown_s = sorted(set(sf_raw.keys()) - SURFACE_SEGMENT_SET)
        if unknown_s:
            raise ConfigError(f"{path}: unknown [surface] key(s): {', '.join(unknown_s)}")

    prompt_items: List[Tuple[str, str]] = []
    if "prompt" in raw:
        pr_raw = raw["prompt"]
        if not isinstance(pr_raw, dict):
            raise ConfigError(f"{path}: [prompt] must be a table")
        for seg in PROMPT_SEGMENT_IDS:
            if seg in pr_raw:
                norm = normalize_prompt_style(pr_raw[seg], label=f"{path}: [prompt].{seg}")
                if norm != DEFAULT_PROMPT_ROLES[seg]:
                    prompt_items.append((seg, norm))
        unknown_p = sorted(set(pr_raw.keys()) - PROMPT_SEGMENT_SET)
        if unknown_p:
            raise ConfigError(f"{path}: unknown [prompt] segment(s): {', '.join(unknown_p)}")

    dc_items: List[Tuple[str, str]] = []
    if "dircolors" in raw:
        dc_raw = raw["dircolors"]
        if not isinstance(dc_raw, dict):
            raise ConfigError(f"{path}: [dircolors] must be a table")
        for seg in DIRCOLOR_SEGMENT_IDS:
            if seg in dc_raw:
                norm = normalize_prompt_style(dc_raw[seg], label=f"{path}: [dircolors].{seg}")
                if norm != DEFAULT_DIRCOLOR_ROLES[seg]:
                    dc_items.append((seg, norm))
        unknown_d = sorted(set(dc_raw.keys()) - DIRCOLOR_SEGMENT_SET)
        if unknown_d:
            raise ConfigError(f"{path}: unknown [dircolors] category(s): {', '.join(unknown_d)}")

    return TerminalLook(
        id=lid,
        name=name.strip(),
        description=desc.strip(),
        palette=palette_id,
        bg_shift=bg_shift,
        surface=tuple(surface_items),
        prompt=tuple(prompt_items),
        dircolors=tuple(dc_items),
        source=source,
        path=path,
    )


def load_looks(
    repo_root: Path,
    xdg_config_home: Path,
    palette_catalog: PaletteCatalog,
) -> LookCatalog:
    """Load built-in (`themes/looks/*.toml`) and private (`~/.config/dot/looks/*.toml`) Terminal Looks."""
    looks: Dict[str, TerminalLook] = {}
    repo_ids: set = set()
    private_ids: set = set()
    shadowed_ids: set = set()
    warnings: List[str] = []

    for directory, src in (
        (repo_looks_dir(repo_root), "repo"),
        (private_looks_dir(xdg_config_home), "private"),
    ):
        if not directory.is_dir():
            continue
        for cand in sorted(directory.glob("*.toml")):
            if cand.is_symlink() or not cand.is_file():
                warnings.append(f"ignoring non-regular or symlinked look file {cand}")
                continue
            try:
                look = _parse_look_file(cand, source=src, palette_catalog=palette_catalog)
            except Exception as exc:
                warnings.append(f"ignoring invalid look {cand}: {exc}")
                continue
            if src == "repo":
                repo_ids.add(look.id)
                looks[look.id] = look
            else:
                private_ids.add(look.id)
                if look.id in looks:
                    shadowed_ids.add(look.id)
                looks[look.id] = look

    return LookCatalog(
        looks=MappingProxyType(looks),
        repo_ids=frozenset(repo_ids),
        private_ids=frozenset(private_ids),
        shadowed_ids=frozenset(shadowed_ids),
        warnings=tuple(warnings),
    )


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def serialize_look_toml(
    *,
    look_id: str,
    name: str,
    description: str,
    palette_id: str,
    bg_shift: int,
    prompt_overrides: Mapping[str, str],
    dircolor_overrides: Mapping[str, str],
    surface_overrides: Optional[Mapping[str, str]] = None,
) -> str:
    validate_slug(look_id, "look id")
    shift = validate_terminal_bg_shift(bg_shift, label="bg_shift")
    if not isinstance(name, str) or not name.strip() or _has_control_chars(name):
        raise ConfigError("look name must be a non-empty string without control characters")
    if not isinstance(description, str) or _has_control_chars(description):
        raise ConfigError("look description must be a string without control characters")

    lines: List[str] = [
        "[meta]",
        f"id = {_toml_str(look_id)}",
        f"name = {_toml_str(name.strip())}",
    ]
    if description.strip():
        lines.append(f"description = {_toml_str(description.strip())}")
    lines.append(f"palette = {_toml_str(palette_id)}")
    if shift != 0:
        lines.append(f"bg_shift = {shift}")

    sf_rows: List[Tuple[str, str]] = []
    if surface_overrides:
        for seg in SURFACE_SEGMENT_IDS:
            if seg in surface_overrides:
                norm = normalize_surface_token(surface_overrides[seg], label=f"surface.{seg}")
                if norm != DEFAULT_SURFACE_ROLES[seg]:
                    sf_rows.append((seg, norm))
    if sf_rows:
        lines.append("")
        lines.append("[surface]")
        for k, v in sf_rows:
            lines.append(f"{k} = {_toml_str(v)}")

    pr_rows: List[Tuple[str, str]] = []
    for seg in PROMPT_SEGMENT_IDS:
        if seg in prompt_overrides:
            norm = normalize_prompt_style(prompt_overrides[seg], label=f"prompt.{seg}")
            if norm != DEFAULT_PROMPT_ROLES[seg]:
                pr_rows.append((seg, norm))
    if pr_rows:
        lines.append("")
        lines.append("[prompt]")
        for k, v in pr_rows:
            lines.append(f"{k} = {_toml_str(v)}")

    dc_rows: List[Tuple[str, str]] = []
    for seg in DIRCOLOR_SEGMENT_IDS:
        if seg in dircolor_overrides:
            norm = normalize_prompt_style(dircolor_overrides[seg], label=f"dircolors.{seg}")
            if norm != DEFAULT_DIRCOLOR_ROLES[seg]:
                dc_rows.append((seg, norm))
    if dc_rows:
        lines.append("")
        lines.append("[dircolors]")
        for k, v in dc_rows:
            lines.append(f"{k} = {_toml_str(v)}")

    return "\n".join(lines) + "\n"


def save_private_look(
    xdg_config_home: Path,
    repo_root: Path,
    palette_catalog: PaletteCatalog,
    *,
    look_id: str,
    name: str,
    palette_id: str,
    bg_shift: int = 0,
    surface_roles: Optional[Mapping[str, str]] = None,
    prompt_roles: Optional[Mapping[str, str]] = None,
    dircolor_roles: Optional[Mapping[str, str]] = None,
    description: str = "",
) -> TerminalLook:
    validate_slug(look_id, "look id")
    if palette_id not in palette_catalog.palettes:
        raise ConfigError(f"unknown palette {palette_id!r} for look {look_id!r}")
    shift = validate_terminal_bg_shift(bg_shift, label="bg_shift")

    sf_ovr: Dict[str, str] = {}
    if surface_roles:
        for seg, raw in surface_roles.items():
            if seg not in SURFACE_SEGMENT_SET:
                raise ConfigError(f"unknown surface key {seg!r}")
            norm = normalize_surface_token(raw, label=f"surface.{seg}")
            if norm != DEFAULT_SURFACE_ROLES[seg]:
                sf_ovr[seg] = norm

    pr_ovr: Dict[str, str] = {}
    if prompt_roles:
        for seg, raw in prompt_roles.items():
            if seg not in PROMPT_SEGMENT_SET:
                raise ConfigError(f"unknown prompt segment {seg!r}")
            norm = normalize_prompt_style(raw, label=f"prompt.{seg}")
            if norm != DEFAULT_PROMPT_ROLES[seg]:
                pr_ovr[seg] = norm

    dc_ovr: Dict[str, str] = {}
    if dircolor_roles:
        for seg, raw in dircolor_roles.items():
            if seg not in DIRCOLOR_SEGMENT_SET:
                raise ConfigError(f"unknown dircolors category {seg!r}")
            norm = normalize_prompt_style(raw, label=f"dircolors.{seg}")
            if norm != DEFAULT_DIRCOLOR_ROLES[seg]:
                dc_ovr[seg] = norm

    dest = private_looks_dir(xdg_config_home) / f"{look_id}.toml"
    text = serialize_look_toml(
        look_id=look_id,
        name=name,
        description=description,
        palette_id=palette_id,
        bg_shift=shift,
        surface_overrides=sf_ovr,
        prompt_overrides=pr_ovr,
        dircolor_overrides=dc_ovr,
    )
    safe_atomic_write(dest, text.encode("utf-8"), repo_root=repo_root, mode=0o644)
    return _parse_look_file(dest, source="private", palette_catalog=palette_catalog)


def delete_private_look(
    xdg_config_home: Path,
    repo_root: Path,
    look_id: str,
) -> bool:
    validate_slug(look_id, "look id")
    path = private_looks_dir(xdg_config_home) / f"{look_id}.toml"
    if not path.exists() and not path.is_symlink():
        if (repo_looks_dir(repo_root) / f"{look_id}.toml").is_file():
            raise ConfigError(f"cannot delete built-in repo look {look_id!r}")
        raise ConfigError(f"private look {look_id!r} not found")
    return safe_unlink(path, repo_root=repo_root)
