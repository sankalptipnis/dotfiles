"""Immutable TOML palette loader, `extends` resolver, `[terminal]` overrides, and WCAG/ANSI linter."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # Python 3.9 / 3.10 fallback
    from dot.vendor import tomli as tomllib  # type: ignore[no-redef]


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
T3_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
HEX_RE = re.compile(r"^#[0-9A-F]{6}$")

REQUIRED_TABLES = frozenset({"meta", "ui", "syntax", "ansi"})
ALLOWED_TABLES = frozenset({"meta", "ui", "syntax", "ansi", "terminal"})
META_REQUIRED_KEYS = frozenset({"id", "name", "appearance", "description"})
META_ALLOWED_KEYS = frozenset({"id", "name", "appearance", "description", "extends"})
META_KEYS = META_REQUIRED_KEYS  # backwards-compatible alias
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


def load_toml_file(path: Path) -> dict[str, object]:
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
    terminal: Mapping[str, str] = MappingProxyType({})
    extends: str | None = None

    @property
    def has_terminal_overrides(self) -> bool:
        return bool(self.terminal)

    @property
    def terminal_ansi(self) -> Mapping[str, str]:
        """Effective 16-slot ANSI palette for terminals (`[terminal]` overrides `[ansi]`)."""
        if not self.terminal:
            return self.ansi
        merged = dict(self.ansi)
        merged.update(self.terminal)
        return MappingProxyType(merged)

    def ansi_list(self, *, use_terminal: bool = True) -> tuple[str, ...]:
        src = self.terminal_ansi if use_terminal else self.ansi
        return tuple(src[f"c{i}"] for i in range(16))


@dataclass(frozen=True)
class PaletteCatalog:
    palettes: Mapping[str, Palette]
    repo_ids: frozenset[str]
    private_ids: frozenset[str]
    shadowed_ids: frozenset[str]
    warnings: tuple[str, ...]

    def ordered_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self.palettes.keys()))

    def get(self, palette_id: str) -> Palette | None:
        return self.palettes.get(palette_id)

    def is_repo_shared_eligible(self, palette_id: str) -> bool:
        return palette_id in self.repo_ids


def _validate_color_table(
    raw: object,
    expected_keys: frozenset[str],
    table_name: str,
    path: Path,
    *,
    allow_partial: bool = False,
) -> Mapping[str, str]:
    if not isinstance(raw, dict):
        raise PaletteError(f"{path}: [{table_name}] must be a table")
    keys = set(raw.keys())
    extra = sorted(keys - expected_keys)
    if extra:
        raise PaletteError(f"{path}: [{table_name}] unknown keys: {', '.join(extra)}")
    if not allow_partial:
        missing = sorted(expected_keys - keys)
        if missing:
            raise PaletteError(f"{path}: [{table_name}] missing keys: {', '.join(missing)}")

    cleaned: dict[str, str] = {}
    for k in sorted(keys):
        v = raw[k]
        if not isinstance(v, str) or not HEX_RE.fullmatch(v):
            raise PaletteError(
                f"{path}: [{table_name}].{k} must be uppercase #RRGGBB hex (got {v!r})"
            )
        cleaned[k] = v
    return MappingProxyType(cleaned)


@dataclass(frozen=True)
class _RawPaletteDoc:
    id: str
    name: str
    appearance: str
    description: str
    source: str
    path: Path
    extends: str | None
    ui: Mapping[str, str]
    syntax: Mapping[str, str]
    ansi: Mapping[str, str]
    terminal: Mapping[str, str]


def _parse_raw_palette_file(path: Path, *, source: str) -> _RawPaletteDoc:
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
    extra_t = sorted(top_keys - ALLOWED_TABLES)
    if extra_t:
        raise PaletteError(f"{path}: unknown top-level tables: {', '.join(extra_t)}")
    if "meta" not in top_keys:
        raise PaletteError(f"{path}: missing required tables: meta")

    meta = raw["meta"]
    if not isinstance(meta, dict):
        raise PaletteError(f"{path}: [meta] must be a table")
    mk = set(meta.keys())
    extra_m = sorted(mk - META_ALLOWED_KEYS)
    if extra_m:
        raise PaletteError(f"{path}: [meta] unknown keys: {', '.join(extra_m)}")

    extends_raw = meta.get("extends")
    extends: str | None = None
    if extends_raw is not None:
        if not isinstance(extends_raw, str) or not SLUG_RE.fullmatch(extends_raw):
            raise PaletteError(f"{path}: [meta].extends {extends_raw!r} must match ^[a-z0-9][a-z0-9-]*$")
        extends = extends_raw

    required_m = frozenset({"id", "name"}) if extends is not None else META_REQUIRED_KEYS
    missing_m = sorted(required_m - mk)
    if missing_m:
        raise PaletteError(f"{path}: [meta] missing keys: {', '.join(missing_m)}")

    pid = meta["id"]
    name = meta["name"]
    appearance = meta.get("appearance", "dark" if extends is not None else "")
    desc = meta.get("description", "")
    for field_name, val in (("id", pid), ("name", name), ("appearance", appearance)):
        if not isinstance(val, str) or not val.strip():
            raise PaletteError(f"{path}: [meta].{field_name} must be a non-empty string")
        if _has_control_chars(val):
            raise PaletteError(f"{path}: [meta].{field_name} contains control characters")
    if not isinstance(desc, str) or (extends is None and not desc.strip()):
        raise PaletteError(f"{path}: [meta].description must be a non-empty string")
    if _has_control_chars(desc):
        raise PaletteError(f"{path}: [meta].description contains control characters")

    if not SLUG_RE.fullmatch(pid):
        raise PaletteError(f"{path}: [meta].id {pid!r} must match ^[a-z0-9][a-z0-9-]*$")
    if pid != stem:
        raise PaletteError(f"{path}: [meta].id {pid!r} does not match filename stem {stem!r}")
    if appearance != "dark":
        raise PaletteError(f"{path}: only appearance = 'dark' is supported in v1 (got {appearance!r})")
    if extends == pid:
        raise PaletteError(f"{path}: [meta].extends cannot reference itself ({pid!r})")

    if extends is None:
        missing_t = sorted(REQUIRED_TABLES - top_keys)
        if missing_t:
            raise PaletteError(f"{path}: missing required tables: {', '.join(missing_t)}")

    allow_partial = extends is not None
    ui = _validate_color_table(raw["ui"], UI_KEYS, "ui", path, allow_partial=allow_partial) if "ui" in raw else MappingProxyType({})
    syntax = _validate_color_table(raw["syntax"], SYNTAX_KEYS, "syntax", path, allow_partial=allow_partial) if "syntax" in raw else MappingProxyType({})
    ansi = _validate_color_table(raw["ansi"], ANSI_KEYS, "ansi", path, allow_partial=allow_partial) if "ansi" in raw else MappingProxyType({})
    terminal = (
        _validate_color_table(raw["terminal"], ANSI_KEYS, "terminal", path, allow_partial=True)
        if "terminal" in raw
        else MappingProxyType({})
    )

    return _RawPaletteDoc(
        id=pid,
        name=name,
        appearance=appearance,
        description=desc,
        source=source,
        path=path,
        extends=extends,
        ui=ui,
        syntax=syntax,
        ansi=ansi,
        terminal=terminal,
    )


def parse_palette_file(path: Path, *, source: str) -> Palette:
    """Parse a standalone palette TOML file (rejects unresolved `extends`)."""
    doc = _parse_raw_palette_file(path, source=source)
    if doc.extends is not None:
        raise PaletteError(f"{path}: palette extends '{doc.extends}' and must be resolved via load_catalog()")
    return Palette(
        id=doc.id,
        name=doc.name,
        appearance=doc.appearance,
        description=doc.description,
        source=doc.source,
        path=doc.path,
        ui=doc.ui,
        syntax=doc.syntax,
        ansi=doc.ansi,
        terminal=doc.terminal,
        extends=None,
    )


def _resolve_raw_docs(
    raw_docs: Mapping[str, _RawPaletteDoc],
    *,
    strict_ids: frozenset[str],
    target_ids: frozenset[str] | None = None,
    pre_resolved: Mapping[str, Palette] | None = None,
) -> tuple[dict[str, Palette], list[str]]:
    resolved: dict[str, Palette] = dict(pre_resolved) if pre_resolved else {}
    warnings: list[str] = []

    def _resolve_one(pid: str, stack: list[str]) -> Palette:
        if pid in resolved:
            return resolved[pid]
        if pid in stack:
            cycle = " -> ".join(stack[stack.index(pid) :] + [pid])
            raise PaletteError(f"circular palette extends chain: {cycle}")
        doc = raw_docs[pid]
        if doc.extends is None:
            pal = Palette(
                id=doc.id,
                name=doc.name,
                appearance=doc.appearance,
                description=doc.description,
                source=doc.source,
                path=doc.path,
                ui=doc.ui,
                syntax=doc.syntax,
                ansi=doc.ansi,
                terminal=doc.terminal,
                extends=None,
            )
            resolved[pid] = pal
            return pal

        if doc.extends not in raw_docs:
            raise PaletteError(f"{doc.path}: extends unknown base palette '{doc.extends}'")
        if doc.source == "repo" and raw_docs[doc.extends].source != "repo":
            raise PaletteError(f"{doc.path}: repo palette cannot extend private palette '{doc.extends}'")

        base = _resolve_one(doc.extends, stack + [pid])
        ui = dict(base.ui)
        ui.update(doc.ui)
        syntax = dict(base.syntax)
        syntax.update(doc.syntax)
        ansi = dict(base.ansi)
        ansi.update(doc.ansi)
        terminal = dict(base.terminal)
        terminal.update(doc.terminal)

        pal = Palette(
            id=doc.id,
            name=doc.name,
            appearance=doc.appearance,
            description=doc.description or base.description,
            source=doc.source,
            path=doc.path,
            ui=MappingProxyType(ui),
            syntax=MappingProxyType(syntax),
            ansi=MappingProxyType(ansi),
            terminal=MappingProxyType(terminal),
            extends=doc.extends,
        )
        resolved[pid] = pal
        return pal

    for pid in sorted(target_ids if target_ids is not None else raw_docs.keys()):
        try:
            _resolve_one(pid, [])
        except PaletteError as exc:
            if pid in strict_ids:
                raise
            warnings.append(f"skipping invalid private palette {raw_docs[pid].path}: {exc}")

    return resolved, warnings


def load_catalog(repo_root: Path, xdg_config_home: Path) -> PaletteCatalog:
    repo_dir = repo_root / "themes" / "palettes"
    if not repo_dir.is_dir():
        raise PaletteError(f"repository palettes directory missing: {repo_dir}")

    raw_docs: dict[str, _RawPaletteDoc] = {}
    repo_ids: set[str] = set()
    private_ids: set[str] = set()
    shadowed_ids: set[str] = set()
    warnings: list[str] = []

    for path in sorted(repo_dir.glob("*.toml")):
        if path.is_symlink() or not path.is_file():
            raise PaletteError(f"refusing symlink or non-regular repo palette file: {path}")
        doc = _parse_raw_palette_file(path, source="repo")
        raw_docs[doc.id] = doc
        repo_ids.add(doc.id)

    if not repo_ids:
        raise PaletteError(f"no palettes found in {repo_dir}")

    # Resolve repo palettes in complete isolation so private shadows can never break repo extends chains
    repo_resolved, _ = _resolve_raw_docs(raw_docs, strict_ids=frozenset(repo_ids))

    priv_dir = xdg_config_home / "dot" / "palettes"
    priv_raw: dict[str, _RawPaletteDoc] = dict(raw_docs)
    priv_docs: dict[str, _RawPaletteDoc] = {}
    if priv_dir.is_dir():
        for path in sorted(priv_dir.glob("*.toml")):
            if path.is_symlink() or not path.is_file():
                warnings.append(f"skipping symlink or non-regular private palette {path}")
                continue
            try:
                doc = _parse_raw_palette_file(path, source="private")
            except PaletteError as exc:
                warnings.append(f"skipping invalid private palette {path}: {exc}")
                continue
            priv_raw[doc.id] = doc
            priv_docs[doc.id] = doc
            private_ids.add(doc.id)

    all_resolved: dict[str, Palette] = dict(repo_resolved)
    if priv_docs:
        non_shadowed_repo = {
            pid: pal for pid, pal in repo_resolved.items() if pid not in priv_docs
        }
        priv_resolved, res_warnings = _resolve_raw_docs(
            priv_raw,
            strict_ids=frozenset(),
            target_ids=frozenset(priv_docs.keys()),
            pre_resolved=non_shadowed_repo,
        )
        warnings.extend(res_warnings)
        for pid, doc in sorted(priv_docs.items()):
            if pid in priv_resolved:
                all_resolved[pid] = priv_resolved[pid]
                if pid in repo_ids:
                    shadowed_ids.add(pid)
                    warnings.append(
                        f"private palette '{pid}' ({doc.path}) shadows repo palette of the same ID"
                    )
            else:
                private_ids.discard(pid)

    return PaletteCatalog(
        palettes=MappingProxyType(all_resolved),
        repo_ids=frozenset(repo_ids),
        private_ids=frozenset(private_ids & set(all_resolved.keys())),
        shadowed_ids=frozenset(shadowed_ids),
        warnings=tuple(warnings),
    )


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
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


# ─── ANSI & Surface Contrast Linter (`theme lint`) ───────────────────────────


@dataclass(frozen=True)
class LintIssue:
    palette_id: str
    severity: str  # "error" or "warn"
    code: str
    message: str


def lint_palette(
    palette: Palette,
    *,
    bg_override: str | None = None,
    use_terminal: bool = True,
) -> list[LintIssue]:
    """Audit a palette's terminal ANSI contract (WCAG contrast, hue sanity, bright distinctness)."""
    issues: list[LintIssue] = []
    bg = bg_override or palette.ui["bg"]
    ansi = palette.terminal_ansi if use_terminal else palette.ansi

    # 1. Core readability: c1..c6 & c9..c14 >= 4.5:1; c8 (metadata/dim) >= 3.0:1
    for idx in range(1, 7):
        key = f"c{idx}"
        cr = contrast_ratio(ansi[key], bg)
        if cr < 4.5:
            issues.append(
                LintIssue(
                    palette_id=palette.id,
                    severity="error" if cr < 3.5 else "warn",
                    code="ansi-contrast",
                    message=f"{key} ({ansi[key]}) contrast {cr:.2f}:1 vs {bg} (< 4.5:1)",
                )
            )
    cr8 = contrast_ratio(ansi["c8"], bg)
    if cr8 < 3.0:
        issues.append(
            LintIssue(
                palette_id=palette.id,
                severity="warn",
                code="ansi-c8-contrast",
                message=f"c8 ({ansi['c8']}) metadata contrast {cr8:.2f}:1 vs {bg} (< 3.0:1)",
            )
        )
    for idx in range(9, 15):
        key = f"c{idx}"
        cr = contrast_ratio(ansi[key], bg)
        if cr < 4.5:
            issues.append(
                LintIssue(
                    palette_id=palette.id,
                    severity="error" if cr < 3.5 else "warn",
                    code="ansi-bright-contrast",
                    message=f"{key} ({ansi[key]}) contrast {cr:.2f}:1 vs {bg} (< 4.5:1)",
                )
            )

    # 2. Normal vs bright distinctness (avoid collapsed c1..c6 == c9..c14)
    collapsed = [f"c{i}/c{i+8}" for i in range(1, 7) if ansi[f"c{i}"] == ansi[f"c{i+8}"]]
    if collapsed:
        issues.append(
            LintIssue(
                palette_id=palette.id,
                severity="warn",
                code="ansi-collapsed-brights",
                message=f"normal and bright slots identical: {', '.join(collapsed)}",
            )
        )

    # 3. Hue sanity for c4 ("blue") — catch orange/red masquerading as blue
    r4, _g4, b4 = hex_to_rgb(ansi["c4"])
    if r4 > b4 + 40:
        issues.append(
            LintIssue(
                palette_id=palette.id,
                severity="warn",
                code="ansi-blue-hue",
                message=f"c4 'blue' ({ansi['c4']}) is warm/orange (R={r4} > B={b4}); breaks blue dirs/git",
            )
        )

    return issues


def lint_catalog(
    catalog: PaletteCatalog,
    *,
    palette_ids: Sequence[str] | None = None,
    use_terminal: bool = True,
) -> dict[str, list[LintIssue]]:
    ids = list(palette_ids) if palette_ids is not None else list(catalog.ordered_ids())
    return {pid: lint_palette(catalog.palettes[pid], use_terminal=use_terminal) for pid in ids}
