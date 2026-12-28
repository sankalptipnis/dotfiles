"""Pure-stdlib palette importer (`theme import`).

Converts VS Code theme JSON/JSONC, iTerm2 `.itermcolors` plist, Ghostty theme configs,
and Zed theme JSON files into validated `~/.config/dot/palettes/<id>.toml` palettes
with immediate ANSI contrast & hue lint feedback.
"""

from __future__ import annotations

import json
import plistlib
import re
import xml.parsers.expat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from theme.io_safety import safe_atomic_write, strip_jsonc
from theme.palettes import (
    SLUG_RE,
    SYNTAX_KEYS,
    UI_KEYS,
    LintIssue,
    Palette,
    PaletteError,
    contrast_ratio,
    hex_to_rgb,
    lint_palette,
    parse_palette_file,
)


class ImportError_(ValueError):
    """Raised when an external theme file cannot be parsed or imported."""


_HEX_ANY_RE = re.compile(r"^#?([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def _norm_hex(val: Any, *, bg: str | None = None) -> str | None:
    if not isinstance(val, str):
        return None
    m = _HEX_ANY_RE.fullmatch(val.strip())
    if not m:
        return None
    raw = m.group(1).upper()
    alpha_hex: str | None = None
    if len(raw) == 3:
        rgb = "".join(ch * 2 for ch in raw)
    elif len(raw) == 4:
        rgb = "".join(ch * 2 for ch in raw[:3])
        alpha_hex = raw[3] * 2
    elif len(raw) == 6:
        rgb = raw
    else:
        rgb = raw[:6]
        alpha_hex = raw[6:]
    hx = "#" + rgb
    if alpha_hex is not None and alpha_hex != "FF" and bg is not None:
        return _blend(bg, hx, int(alpha_hex, 16) / 255.0)
    return hx


def _blend(hex_a: str, hex_b: str, weight_b: float) -> str:
    ra, ga, ba = hex_to_rgb(hex_a)
    rb, gb, bb = hex_to_rgb(hex_b)
    w = max(0.0, min(1.0, weight_b))
    r = round(ra * (1.0 - w) + rb * w)
    g = round(ga * (1.0 - w) + gb * w)
    b = round(ba * (1.0 - w) + bb * w)
    return f"#{r:02X}{g:02X}{b:02X}"


def _best_accent_fg(accent: str, bg: str) -> str:
    dark_cr = contrast_ratio(accent, bg)
    white_cr = contrast_ratio(accent, "#FFFFFF")
    return bg if dark_cr >= white_cr else "#FFFFFF"


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not s or not SLUG_RE.fullmatch(s):
        return "imported-theme"
    return s


def _complete_palette_tables(
    ui_in: Mapping[str, str | None],
    syn_in: Mapping[str, str | None],
    ansi_in: Mapping[str, str | None],
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Fill any missing UI/syntax/ANSI keys coherently from whatever the source provided."""
    bg = ui_in.get("bg") or ansi_in.get("c0") or "#1E1E1E"
    fg = ui_in.get("fg") or ansi_in.get("c7") or "#E6E6E6"

    # ANSI 0..15 defaults
    ansi_defaults = {
        "c0": bg,
        "c1": syn_in.get("error") or syn_in.get("deleted") or "#F38BA8",
        "c2": syn_in.get("added") or syn_in.get("string") or "#A6E3A1",
        "c3": syn_in.get("warning") or syn_in.get("modified") or "#F9E2AF",
        "c4": syn_in.get("function") or "#89B4FA",
        "c5": syn_in.get("keyword") or "#CBA6F7",
        "c6": syn_in.get("type") or "#94E2D5",
        "c7": fg,
        "c8": ui_in.get("fg_subtle") or _blend(bg, fg, 0.42),
    }
    ansi: dict[str, str] = {}
    for i in range(9):
        k = f"c{i}"
        ansi[k] = ansi_in.get(k) or ansi_defaults[k]
    for i in range(9, 15):
        k = f"c{i}"
        base = ansi[f"c{i - 8}"]
        ansi[k] = ansi_in.get(k) or _blend(base, "#FFFFFF", 0.22)
    ansi["c15"] = ansi_in.get("c15") or "#FFFFFF"

    accent = ui_in.get("accent") or ansi["c4"]
    ui: dict[str, str] = {
        "bg": bg,
        "bg_chrome": ui_in.get("bg_chrome") or _blend(bg, "#000000", 0.24),
        "bg_surface": ui_in.get("bg_surface") or _blend(bg, fg, 0.06),
        "bg_hover": ui_in.get("bg_hover") or _blend(bg, fg, 0.12),
        "border": ui_in.get("border") or _blend(bg, fg, 0.16),
        "fg": fg,
        "fg_muted": ui_in.get("fg_muted") or _blend(bg, fg, 0.72),
        "fg_subtle": ui_in.get("fg_subtle") or ansi["c8"],
        "accent": accent,
        "accent_fg": ui_in.get("accent_fg") or _best_accent_fg(accent, bg),
        "accent_hover": ui_in.get("accent_hover") or _blend(accent, "#FFFFFF", 0.15),
        "selection": ui_in.get("selection") or _blend(bg, accent, 0.30),
        "cursor": ui_in.get("cursor") or accent,
    }

    syntax: dict[str, str] = {
        "comment": syn_in.get("comment") or ui["fg_subtle"],
        "keyword": syn_in.get("keyword") or ansi["c5"],
        "operator": syn_in.get("operator") or ui["fg_muted"],
        "function": syn_in.get("function") or ansi["c4"],
        "type": syn_in.get("type") or ansi["c6"],
        "string": syn_in.get("string") or ansi["c2"],
        "number": syn_in.get("number") or ansi["c3"],
        "constant": syn_in.get("constant") or ansi["c13"],
        "variable": syn_in.get("variable") or fg,
        "parameter": syn_in.get("parameter") or ansi["c11"],
        "property": syn_in.get("property") or fg,
        "punctuation": syn_in.get("punctuation") or ui["fg_muted"],
        "added": syn_in.get("added") or ansi["c2"],
        "modified": syn_in.get("modified") or ansi["c3"],
        "deleted": syn_in.get("deleted") or ansi["c1"],
        "error": syn_in.get("error") or ansi["c1"],
        "warning": syn_in.get("warning") or ansi["c3"],
    }
    return ui, syntax, ansi


# ─── Format Parsers ──────────────────────────────────────────────────────────


def _parse_itermcolors(path: Path) -> tuple[str, dict[str, str], dict[str, str], dict[str, str]]:
    try:
        with path.open("rb") as fh:
            plist = plistlib.load(fh)
    except (OSError, plistlib.InvalidFileException, xml.parsers.expat.ExpatError, ValueError) as exc:
        raise ImportError_(f"{path}: invalid .itermcolors plist: {exc}") from exc
    if not isinstance(plist, dict):
        raise ImportError_(f"{path}: .itermcolors must be a plist dictionary")

    def _entry(key: str) -> str | None:
        d = plist.get(key)
        if not isinstance(d, dict):
            return None
        try:
            r = round(max(0.0, min(1.0, float(d["Red Component"]))) * 255)
            g = round(max(0.0, min(1.0, float(d["Green Component"]))) * 255)
            b = round(max(0.0, min(1.0, float(d["Blue Component"]))) * 255)
            return f"#{r:02X}{g:02X}{b:02X}"
        except (KeyError, TypeError, ValueError):
            return None

    ansi_in = {f"c{i}": _entry(f"Ansi {i} Color") for i in range(16)}
    ui_in = {
        "bg": _entry("Background Color"),
        "fg": _entry("Foreground Color"),
        "cursor": _entry("Cursor Color"),
        "selection": _entry("Selection Color"),
        "accent": _entry("Link Color") or ansi_in.get("c4"),
    }
    ui, syn, ansi = _complete_palette_tables(ui_in, {}, ansi_in)
    return path.stem.replace("_", " "), ui, syn, ansi


def _parse_ghostty(path: Path) -> tuple[str, dict[str, str], dict[str, str], dict[str, str]]:
    ansi_in: dict[str, str | None] = {}
    ui_in: dict[str, str | None] = {}
    found_any = False
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ImportError_(f"{path}: could not read Ghostty theme: {exc}") from exc
    for raw_line in text.splitlines():
        if "=" not in raw_line or raw_line.strip().startswith("#"):
            continue
        k, v = raw_line.split("=", 1)
        key = k.strip()
        val = v.strip()
        if key == "palette" and "=" in val:
            idx_s, col_s = val.split("=", 1)
            try:
                idx = int(idx_s.strip())
            except ValueError:
                continue
            hx = _norm_hex(col_s.strip())
            if 0 <= idx <= 15 and hx:
                ansi_in[f"c{idx}"] = hx
                found_any = True
        elif key == "background":
            hx = _norm_hex(val)
            if hx:
                ui_in["bg"] = hx
                found_any = True
        elif key == "foreground":
            hx = _norm_hex(val)
            if hx:
                ui_in["fg"] = hx
                found_any = True
        elif key == "cursor-color":
            hx = _norm_hex(val)
            if hx:
                ui_in["cursor"] = hx
                found_any = True
        elif key == "selection-background":
            hx = _norm_hex(val)
            if hx:
                ui_in["selection"] = hx
                found_any = True
    if not found_any:
        raise ImportError_(f"{path}: no Ghostty color entries found")
    ui, syn, ansi = _complete_palette_tables(ui_in, {}, ansi_in)
    return path.stem.replace("-", " ").title(), ui, syn, ansi


def _parse_zed_json(doc: Mapping[str, Any], path: Path) -> tuple[str, dict[str, str], dict[str, str], dict[str, str]]:
    themes = doc.get("themes")
    if not isinstance(themes, list) or not themes:
        raise ImportError_(f"{path}: Zed theme JSON has empty 'themes' list")
    theme = next((t for t in themes if isinstance(t, dict) and t.get("appearance") == "dark"), themes[0])
    if not isinstance(theme, dict) or not isinstance(theme.get("style"), dict):
        raise ImportError_(f"{path}: malformed Zed theme entry")
    st = theme["style"]
    syn_map = st.get("syntax") if isinstance(st.get("syntax"), dict) else {}
    base_bg = _norm_hex(st.get("editor.background")) or _norm_hex(st.get("background")) or "#1E1E1E"

    def _s(k: str, *, composite: bool = True) -> str | None:
        return _norm_hex(st.get(k), bg=base_bg if composite else None)

    def _syn(k: str) -> str | None:
        entry = syn_map.get(k)
        if isinstance(entry, dict):
            return _norm_hex(entry.get("color"), bg=base_bg)
        return None

    players = st.get("players")
    cursor = None
    selection = None
    if isinstance(players, list) and players and isinstance(players[0], dict):
        cursor = _norm_hex(players[0].get("cursor"), bg=base_bg)
        selection = _norm_hex(players[0].get("selection"), bg=base_bg)

    ui_in = {
        "bg": _s("editor.background", composite=False) or _s("background", composite=False),
        "bg_chrome": _s("panel.background") or _s("title_bar.background"),
        "bg_surface": _s("surface.background") or _s("elevated_surface.background"),
        "bg_hover": _s("element.hover"),
        "border": _s("border"),
        "fg": _s("text") or _s("editor.foreground"),
        "fg_muted": _s("text.muted"),
        "fg_subtle": _s("text.placeholder"),
        "accent": _s("text.accent") or _s("border.focused"),
        "cursor": cursor,
        "selection": selection,
    }
    syn_in = {
        "comment": _syn("comment"),
        "keyword": _syn("keyword"),
        "operator": _syn("operator"),
        "function": _syn("function"),
        "type": _syn("type"),
        "string": _syn("string"),
        "number": _syn("number"),
        "constant": _syn("constant") or _syn("boolean"),
        "variable": _syn("variable"),
        "parameter": _syn("variable.special") or _syn("attribute"),
        "property": _syn("property"),
        "punctuation": _syn("punctuation"),
        "added": _s("created"),
        "modified": _s("modified"),
        "deleted": _s("deleted"),
        "error": _s("error"),
        "warning": _s("warning"),
    }
    ansi_names = [
        "black", "red", "green", "yellow", "blue", "magenta", "cyan", "white",
        "bright_black", "bright_red", "bright_green", "bright_yellow",
        "bright_blue", "bright_magenta", "bright_cyan", "bright_white",
    ]
    ansi_in = {f"c{i}": _s(f"terminal.ansi.{nm}") for i, nm in enumerate(ansi_names)}
    ui, syn, ansi = _complete_palette_tables(ui_in, syn_in, ansi_in)
    name = str(theme.get("name") or doc.get("name") or path.stem)
    return name, ui, syn, ansi


def _parse_vscode_json(doc: Mapping[str, Any], path: Path) -> tuple[str, dict[str, str], dict[str, str], dict[str, str]]:
    colors = doc.get("colors") if isinstance(doc.get("colors"), dict) else {}
    tokens = doc.get("tokenColors") if isinstance(doc.get("tokenColors"), list) else []
    if not colors and not tokens:
        raise ImportError_(f"{path}: VS Code theme JSON must define 'colors' or 'tokenColors'")

    base_bg = _norm_hex(colors.get("editor.background")) or _norm_hex(colors.get("terminal.background")) or "#1E1E1E"

    def _c(*keys: str, composite: bool = True) -> str | None:
        for k in keys:
            hx = _norm_hex(colors.get(k), bg=base_bg if composite else None)
            if hx:
                return hx
        return None

    scope_fg: dict[str, str] = {}
    for rule in tokens:
        if not isinstance(rule, dict):
            continue
        settings = rule.get("settings")
        if not isinstance(settings, dict):
            continue
        fg = _norm_hex(settings.get("foreground"), bg=base_bg)
        if not fg:
            continue
        scopes = rule.get("scope")
        if isinstance(scopes, str):
            scope_list = [s.strip() for s in scopes.split(",")]
        elif isinstance(scopes, list):
            scope_list = [str(s).strip() for s in scopes]
        else:
            scope_list = []
        for sc in scope_list:
            if sc:
                scope_fg[sc] = fg

    def _tok(*prefixes: str) -> str | None:
        for pref in prefixes:
            if pref in scope_fg:
                return scope_fg[pref]
            for sc, col in scope_fg.items():
                if sc.startswith(pref + ".") or sc == pref:
                    return col
        return None

    ui_in = {
        "bg": _c("editor.background", "terminal.background", composite=False),
        "bg_chrome": _c("sideBar.background", "activityBar.background", "titleBar.activeBackground"),
        "bg_surface": _c("editorWidget.background", "tab.activeBackground"),
        "bg_hover": _c("list.hoverBackground", "editor.lineHighlightBackground"),
        "border": _c("panel.border", "sideBar.border", "editorGroup.border"),
        "fg": _c("editor.foreground", "foreground"),
        "fg_muted": _c("descriptionForeground", "sideBar.foreground"),
        "fg_subtle": _c("editorLineNumber.foreground"),
        "accent": _c("focusBorder", "button.background", "textLink.foreground"),
        "accent_fg": _c("button.foreground"),
        "accent_hover": _c("button.hoverBackground"),
        "selection": _c("editor.selectionBackground"),
        "cursor": _c("editorCursor.foreground"),
    }
    syn_in = {
        "comment": _tok("comment"),
        "keyword": _tok("keyword", "storage.type"),
        "operator": _tok("keyword.operator"),
        "function": _tok("entity.name.function", "support.function"),
        "type": _tok("entity.name.type", "entity.name.class", "support.type"),
        "string": _tok("string"),
        "number": _tok("constant.numeric"),
        "constant": _tok("constant.language", "constant"),
        "variable": _tok("variable"),
        "parameter": _tok("variable.parameter"),
        "property": _tok("variable.other.property", "meta.object-literal.key", "support.type.property-name"),
        "punctuation": _tok("punctuation"),
        "added": _c("gitDecoration.addedResourceForeground", "editorGutter.addedBackground"),
        "modified": _c("gitDecoration.modifiedResourceForeground", "editorGutter.modifiedBackground"),
        "deleted": _c("gitDecoration.deletedResourceForeground", "editorGutter.deletedBackground"),
        "error": _c("editorError.foreground"),
        "warning": _c("editorWarning.foreground"),
    }
    ansi_keys = [
        "Black", "Red", "Green", "Yellow", "Blue", "Magenta", "Cyan", "White",
        "BrightBlack", "BrightRed", "BrightGreen", "BrightYellow",
        "BrightBlue", "BrightMagenta", "BrightCyan", "BrightWhite",
    ]
    ansi_in = {f"c{i}": _c(f"terminal.ansi{nm}") for i, nm in enumerate(ansi_keys)}
    ui, syn, ansi = _complete_palette_tables(ui_in, syn_in, ansi_in)
    name = str(doc.get("name") or path.stem)
    return name, ui, syn, ansi


def serialize_palette_toml(
    *,
    palette_id: str,
    name: str,
    description: str,
    ui: Mapping[str, str],
    syntax: Mapping[str, str],
    ansi: Mapping[str, str],
) -> str:
    def _q(s: str) -> str:
        return json.dumps(s)

    lines = [
        "[meta]",
        f"id = {_q(palette_id)}",
        f"name = {_q(name)}",
        'appearance = "dark"',
        f"description = {_q(description)}",
        "",
        "[ui]",
    ]
    for k in sorted(UI_KEYS):
        lines.append(f"{k} = {_q(ui[k])}")
    lines.extend(["", "[syntax]"])
    for k in sorted(SYNTAX_KEYS):
        lines.append(f"{k} = {_q(syntax[k])}")
    lines.extend(["", "[ansi]"])
    for i in range(16):
        k = f"c{i}"
        lines.append(f"{k} = {_q(ansi[k])}")
    return "\n".join(lines) + "\n"


def import_palette_file(
    source_path: Path,
    *,
    xdg_config_home: Path,
    repo_root: Path,
    palette_id: str | None = None,
    name: str | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> tuple[Palette, Path, str, list[LintIssue]]:
    """Parse `source_path`, validate as Palette, lint it, and write to `~/.config/dot/palettes/<id>.toml`."""
    if not source_path.is_file():
        raise ImportError_(f"source theme file not found: {source_path}")

    suffix = source_path.suffix.lower()
    fmt = "ghostty"
    if suffix == ".itermcolors":
        fmt = "itermcolors"
        detected_name, ui, syn, ansi = _parse_itermcolors(source_path)
    elif suffix in (".json", ".jsonc"):
        try:
            doc = json.loads(strip_jsonc(source_path.read_text(encoding="utf-8")))
        except Exception as exc:
            raise ImportError_(f"failed to parse JSON theme {source_path}: {exc}") from exc
        if not isinstance(doc, dict):
            raise ImportError_(f"{source_path}: theme JSON must be an object")
        if isinstance(doc.get("themes"), list):
            fmt = "zed"
            detected_name, ui, syn, ansi = _parse_zed_json(doc, source_path)
        else:
            fmt = "vscode"
            detected_name, ui, syn, ansi = _parse_vscode_json(doc, source_path)
    else:
        fmt = "ghostty"
        detected_name, ui, syn, ansi = _parse_ghostty(source_path)

    final_name = (name or detected_name).strip() or "Imported Theme"
    final_id = palette_id.strip() if palette_id else slugify(final_name)
    if not SLUG_RE.fullmatch(final_id):
        raise ImportError_(f"palette id {final_id!r} must match ^[a-z0-9][a-z0-9-]*$")

    dest = xdg_config_home / "dot" / "palettes" / f"{final_id}.toml"
    if dest.exists() and not force and not dry_run:
        raise ImportError_(f"palette '{final_id}' already exists at {dest} (pass --force to overwrite)")

    desc = f"Imported from {source_path.name} ({fmt})"
    toml_text = serialize_palette_toml(
        palette_id=final_id,
        name=final_name,
        description=desc,
        ui=ui,
        syntax=syn,
        ansi=ansi,
    )

    # Validate round-trip through parse_palette_file before saving
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        tmp_toml = Path(td) / f"{final_id}.toml"
        tmp_toml.write_text(toml_text, encoding="utf-8")
        try:
            pal = parse_palette_file(tmp_toml, source="private")
        except PaletteError as exc:
            raise ImportError_(f"imported palette failed schema validation: {exc}") from exc

    issues = lint_palette(pal, use_terminal=True)
    if not dry_run:
        safe_atomic_write(dest, toml_text.encode("utf-8"), repo_root=repo_root, mode=0o644)
    return pal, dest, fmt, issues
