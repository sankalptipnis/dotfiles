"""Theme selection loading, precedence resolution, masking checks, and TOML writing."""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

from theme.io_safety import safe_atomic_write, safe_unlink
from theme.palettes import SLUG_RE, T3_ID_RE, Palette, PaletteCatalog, load_toml_file

VALID_APPS: Tuple[str, ...] = (
    "ghostty",
    "shell",
    "bat",
    "zed",
    "sublime",
    "vscode",
    "t3",
)
VALID_APP_SET = frozenset(VALID_APPS)
FALLBACK_PALETTE_ID = "monokai-pro"
DEFAULT_T3_BASE = "t3-clawd-custom"
RESERVED_T3_BASE_IDS = frozenset({"dot-active", "system", "light", "dark"})

SHARED_TOP_KEYS = frozenset({"default", "t3_base", "apps"})
LOCAL_TOP_KEYS = frozenset({"default", "t3_base", "apps"})


class ConfigError(ValueError):
    """Raised when selection configuration is invalid."""


@dataclass(frozen=True)
class SelectionDoc:
    default: Optional[str] = None
    t3_base: Optional[str] = None
    apps: Tuple[Tuple[str, str], ...] = ()
    unknown_apps: Tuple[Tuple[str, str], ...] = ()

    def apps_dict(self) -> Dict[str, str]:
        return dict(self.apps)

    def is_empty(self) -> bool:
        return (
            self.default is None
            and self.t3_base is None
            and not self.apps
            and not self.unknown_apps
        )


@dataclass(frozen=True)
class EffectiveSelection:
    per_app: Mapping[str, str]          # app -> resolved palette_id (guaranteed in catalog)
    per_app_source: Mapping[str, str]   # app -> "local.apps" | "local.default" | "shared.apps" | "shared.default" | "fallback"
    t3_base: str                        # resolved t3_base id ("default" or valid slug)
    t3_base_source: str                 # "local" | "shared" | "builtin"
    shared: SelectionDoc
    local: SelectionDoc
    warnings: Tuple[str, ...]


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
    if not path.is_file():
        raise ConfigError(f"shared config missing: {path}")
    try:
        raw = load_toml_file(path)
    except Exception as exc:
        raise ConfigError(f"failed to parse {path}: {exc}") from exc

    extra = sorted(set(raw.keys()) - SHARED_TOP_KEYS)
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

    apps_raw = raw.get("apps", {})
    if not isinstance(apps_raw, dict):
        raise ConfigError(f"{path}: [apps] must be a table")
    unknown_apps = sorted(set(apps_raw.keys()) - VALID_APP_SET)
    if unknown_apps:
        raise ConfigError(f"{path}: unknown [apps] keys: {', '.join(unknown_apps)}")

    apps: List[Tuple[str, str]] = []
    for app in VALID_APPS:
        if app in apps_raw:
            val = apps_raw[app]
            if not isinstance(val, str):
                raise ConfigError(f"{path}: [apps].{app} must be a string")
            validate_slug(val, f"{path}: [apps].{app}")
            apps.append((app, val))

    return SelectionDoc(default=default_val, t3_base=t3_base_val, apps=tuple(apps))


def load_local_config(path: Path) -> Tuple[SelectionDoc, List[str]]:
    warnings: List[str] = []
    if not path.exists() and not path.is_symlink():
        return SelectionDoc(), warnings

    try:
        raw = load_toml_file(path)
    except Exception as exc:
        warnings.append(
            f"ignoring malformed local config {path}: {exc} (run 'theme reset-local' to clear)"
        )
        return SelectionDoc(), warnings

    extra_top = sorted(set(raw.keys()) - LOCAL_TOP_KEYS)
    if extra_top:
        warnings.append(f"{path}: ignoring unknown top-level keys: {', '.join(extra_top)}")

    default_val: Optional[str] = None
    if "default" in raw:
        v = raw["default"]
        if isinstance(v, str) and SLUG_RE.fullmatch(v):
            default_val = v
        else:
            warnings.append(f"{path}: ignoring invalid 'default' value {v!r}")

    t3_base_val: Optional[str] = None
    if "t3_base" in raw:
        v = raw["t3_base"]
        if isinstance(v, str) and T3_ID_RE.fullmatch(v) and v not in RESERVED_T3_BASE_IDS:
            t3_base_val = v
        else:
            warnings.append(f"{path}: ignoring invalid 't3_base' value {v!r}")

    apps: List[Tuple[str, str]] = []
    unknown_apps: List[Tuple[str, str]] = []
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
                    warnings.append(f"{path}: unknown [apps] key {k!r} (preserving)")
                    unknown_apps.append((k, v))

    return (
        SelectionDoc(
            default=default_val,
            t3_base=t3_base_val,
            apps=tuple(apps),
            unknown_apps=tuple(unknown_apps),
        ),
        warnings,
    )


def _fallback_palette_id(catalog: PaletteCatalog) -> str:
    if FALLBACK_PALETTE_ID in catalog.palettes:
        return FALLBACK_PALETTE_ID
    return catalog.ordered_ids()[0]


def resolve_effective(
    shared: SelectionDoc,
    local: SelectionDoc,
    catalog: PaletteCatalog,
    extra_warnings: Tuple[str, ...] = (),
) -> EffectiveSelection:
    warnings: List[str] = list(catalog.warnings) + list(extra_warnings)
    fallback_id = _fallback_palette_id(catalog)

    shared_apps = shared.apps_dict()
    local_apps = local.apps_dict()

    per_app: Dict[str, str] = {}
    per_app_source: Dict[str, str] = {}
    missing_warned: set[str] = set()

    for app in VALID_APPS:
        if app in local_apps:
            cand, src = local_apps[app], "local.apps"
        elif local.default is not None:
            cand, src = local.default, "local.default"
        elif app in shared_apps:
            cand, src = shared_apps[app], "shared.apps"
        elif shared.default is not None:
            cand, src = shared.default, "shared.default"
        else:
            cand, src = fallback_id, "fallback"

        if cand not in catalog.palettes:
            if cand not in missing_warned:
                warnings.append(
                    f"selected palette '{cand}' ({src}) not found; falling back to '{fallback_id}'"
                )
                missing_warned.add(cand)
            cand, src = fallback_id, "fallback"

        per_app[app] = cand
        per_app_source[app] = src

    if local.t3_base is not None:
        t3_base, t3_base_src = local.t3_base, "local"
    elif shared.t3_base is not None:
        t3_base, t3_base_src = shared.t3_base, "shared"
    else:
        t3_base, t3_base_src = DEFAULT_T3_BASE, "builtin"

    return EffectiveSelection(
        per_app=per_app,
        per_app_source=per_app_source,
        t3_base=t3_base,
        t3_base_source=t3_base_src,
        shared=shared,
        local=local,
        warnings=tuple(warnings),
    )


def detect_masked_warnings(
    effective: EffectiveSelection,
    *,
    scope: str,  # "local" or "shared"
    target_app: Optional[str],
    saved_palette: str,
) -> List[str]:
    """Return plain-English notes when pinned apps or local overrides take precedence."""
    msgs: List[str] = []
    if target_app is not None:
        eff_val = effective.per_app[target_app]
        eff_src = effective.per_app_source[target_app]
        if scope == "shared" and eff_src.startswith("local."):
            label = "local pin" if eff_src == "local.apps" else "machine-local default"
            msgs.append(
                f"saved shared pin {target_app}={saved_palette}, "
                f"but your {label} ('{eff_val}') takes precedence on this machine"
            )
        return msgs

    # Saved `default`
    if scope == "shared" and effective.local.default is not None:
        msgs.append(
            f"saved shared default '{saved_palette}', "
            f"but your machine-local default ('{effective.local.default}') takes precedence on this machine "
            "(run 'theme reset-local' or 'theme unset' to follow shared)"
        )
    local_app_pins = sorted(effective.local.apps_dict().keys())
    if local_app_pins:
        details = ", ".join(f"{a}={effective.local.apps_dict()[a]}" for a in local_app_pins)
        msgs.append(
            f"pinned apps stayed on their own theme: {details} "
            "(run 'theme unset --app <app>' to follow default)"
        )
    if scope == "shared" and effective.local.default is None:
        shared_app_pins = sorted(effective.shared.apps_dict().keys())
        if shared_app_pins:
            details = ", ".join(f"{a}={effective.shared.apps_dict()[a]}" for a in shared_app_pins)
            msgs.append(f"shared pinned apps still apply: {details}")
    return msgs


def serialize_selection_toml(doc: SelectionDoc, *, is_shared: bool) -> str:
    lines: List[str] = []
    if is_shared:
        lines.extend(
            [
                "# Shared default theme configuration across machines (`athena`, `atlas`, `vulcan`).",
                "# Machine-local overrides live in `${XDG_CONFIG_HOME:-~/.config}/dot/theme.toml`",
                "# (managed via `theme`, `theme set`, `theme unset`, and `theme reset-local`).",
            ]
        )
    else:
        lines.extend(
            [
                "# Machine-local theme overrides (untracked by Git).",
                "# Managed by `bin/theme`. Run `theme reset-local` to return to shared defaults.",
            ]
        )

    if doc.default is not None:
        validate_slug(doc.default, "default")
        lines.append(f'default = "{doc.default}"')
    if doc.t3_base is not None:
        validate_t3_base_id(doc.t3_base, "t3_base")
        lines.append(f't3_base = "{doc.t3_base}"')

    all_apps: List[Tuple[str, str]] = []
    known = doc.apps_dict()
    for app in VALID_APPS:
        if app in known:
            validate_slug(known[app], f"apps.{app}")
            all_apps.append((app, known[app]))
    for k, v in sorted(doc.unknown_apps):
        validate_slug(k, f"apps.{k}")
        validate_slug(v, f"apps.{k}")
        all_apps.append((k, v))

    if all_apps:
        lines.append("")
        lines.append("[apps]")
        for k, v in all_apps:
            lines.append(f'{k} = "{v}"')
    elif is_shared:
        lines.extend(["", "# Optional shared per-app overrides:", "# [apps]", '# ghostty = "monokai-pro"'])

    return "\n".join(lines) + "\n"


def save_shared_config(repo_root: Path, doc: SelectionDoc) -> bool:
    if doc.default is None:
        raise ConfigError("shared themes/active.toml requires a 'default' palette")
    path = shared_config_path(repo_root)
    text = serialize_selection_toml(doc, is_shared=True)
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
    text = serialize_selection_toml(doc, is_shared=False)
    return safe_atomic_write(
        path,
        text.encode("utf-8"),
        repo_root=repo_root,
        mode=0o644,
    )


def reset_local_config(xdg_config_home: Path, repo_root: Path) -> bool:
    """Remove local theme.toml without parsing it; refuses symlinks and repo paths."""
    return safe_unlink(local_config_path(xdg_config_home), repo_root=repo_root)


def with_updated_selection(
    doc: SelectionDoc,
    *,
    palette_id: Optional[str] = None,
    app: Optional[str] = None,
    unset: bool = False,
    t3_base: Optional[str] = None,
) -> SelectionDoc:
    apps_map = doc.apps_dict()
    new_default = doc.default
    new_t3_base = doc.t3_base

    if t3_base is not None:
        validate_t3_base_id(t3_base, "t3_base")
        new_t3_base = t3_base
    elif unset:
        if app is not None:
            apps_map.pop(app, None)
        else:
            new_default = None
    else:
        assert palette_id is not None
        validate_slug(palette_id, "palette")
        if app is not None:
            apps_map[app] = palette_id
        else:
            new_default = palette_id

    ordered_apps = tuple((a, apps_map[a]) for a in VALID_APPS if a in apps_map)
    return SelectionDoc(
        default=new_default,
        t3_base=new_t3_base,
        apps=ordered_apps,
        unknown_apps=doc.unknown_apps,
    )


def validate_palette_for_save(
    palette_id: str,
    catalog: PaletteCatalog,
    *,
    shared: bool,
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
    if shared and not catalog.is_repo_shared_eligible(palette_id):
        raise ConfigError(
            f"cannot save private-only palette '{palette_id}' to shared themes/active.toml "
            "(omit --shared to save machine-locally)"
        )
    return pal
