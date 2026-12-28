"""Self-contained multi-language & shell HTML gallery generator (`theme index` / `theme studio`).

Reads real frontend assets from `lib/theme/web/{index.html,studio.css,studio.js}`
and inlines them in a single pass with pre-tokenized sentinel role spans
(`themes/gallery-tokens.json`) and live catalog palettes — zero external runtime
dependencies, zero network calls in static mode.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from theme.config import (
    DEFAULT_DIRCOLOR_ROLES,
    DEFAULT_PROMPT_ROLES,
    DEFAULT_SURFACE_ROLES,
    DIRCOLOR_PRESETS,
    DIRCOLOR_SEGMENTS,
    PROMPT_PRESETS,
    PROMPT_SEGMENTS,
    PROMPT_TOKENS,
    SURFACE_PRESETS,
    SURFACE_SEGMENTS,
    EffectiveSelection,
    load_state,
    resolve_prompt_token_hex,
)
from theme.io_safety import ThemeIOError, safe_atomic_write
from theme.looks import load_looks
from theme.output import (
    BOLD,
    CYAN,
    DIM,
    GREEN,
    YELLOW,
    print_warnings,
    short_path,
    style,
)
from theme.palettes import (
    PaletteCatalog,
    PaletteError,
    contrast_ratio,
    lint_palette,
    relative_luminance,
)
from theme.renderers import VSCODE_CHROME_DARK_MODERN
from theme.shell_specimen import (
    BALANCED_SCHEME,
    CALM_SCHEME,
    ShellScheme,
    load_live_shell_scheme,
)
from theme.targets import TargetContext

TOKENS_FILENAME = "gallery-tokens.json"
_WEB_DIR = Path(__file__).resolve().parent / "web"
_PLACEHOLDER_RE = re.compile(r"__(TITLE|CSS|PAYLOAD|JS)__")


def default_index_path(ctx: TargetContext) -> Path:
    return ctx.xdg_state_home / "dot" / "theme-index.html"


def gallery_tokens_path(repo_root: Path) -> Path:
    return repo_root / "themes" / TOKENS_FILENAME


def load_gallery_tokens(repo_root: Path) -> dict[str, Any]:
    """Load pre-tokenized sentinel role spans bundled with the repo."""
    path = gallery_tokens_path(repo_root)
    if not path.is_file():
        raise ThemeIOError(f"missing gallery token map: {path}")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ThemeIOError(f"failed reading gallery token map {path}: {exc}") from exc
    if not isinstance(doc, dict) or "roles" not in doc or "langs" not in doc or "tokens" not in doc:
        raise ThemeIOError(f"malformed gallery token map: {path}")
    return doc


def _safe_accent_fg(accent: str, preferred_fg: str, bg: str) -> str:
    """Ensure primary accent button text meets WCAG >= 4.5:1 even on mid-gray or light accents."""
    if contrast_ratio(accent, preferred_fg) >= 4.5:
        return preferred_fg
    candidates = ("#000000", "#0D0D10", bg, "#FFFFFF")
    return max(candidates, key=lambda c: contrast_ratio(accent, c))


def _build_palette_entries(
    catalog: PaletteCatalog,
    effective: EffectiveSelection,
    roles: list[str],
    *,
    public_only: bool = False,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for pid in catalog.ordered_ids():
        pal = catalog.palettes[pid]
        if public_only and pal.source != "repo":
            continue
        role_colors = [pal.ui["fg"] if r == "fg" else pal.syntax[r] for r in roles]
        eff_ansi = [pal.terminal_ansi[f"c{i}"] for i in range(16)]
        raw_ansi = [pal.ansi[f"c{i}"] for i in range(16)]
        eff_lint = [
            {"severity": i.severity, "code": i.code, "message": i.message}
            for i in lint_palette(pal, use_terminal=True)
        ]
        raw_lint = [
            {"severity": i.severity, "code": i.code, "message": i.message}
            for i in lint_palette(pal, use_terminal=False)
        ]
        entries.append(
            {
                "id": pal.id,
                "name": pal.name,
                "source": pal.source,
                "active": pal.id == effective.main_palette,
                "isLight": relative_luminance(pal.ui["bg"]) > 0.35,
                "description": pal.description,
                "bg": pal.ui["bg"],
                "bg_chrome": pal.ui["bg_chrome"],
                "bg_surface": pal.ui["bg_surface"],
                "bg_hover": pal.ui["bg_hover"],
                "border": pal.ui["border"],
                "fg": pal.ui["fg"],
                "fg_muted": pal.ui["fg_muted"],
                "fg_subtle": pal.ui["fg_subtle"],
                "accent": pal.ui["accent"],
                "accent_fg": _safe_accent_fg(pal.ui["accent"], pal.ui["accent_fg"], pal.ui["bg"]),
                "cursor": pal.ui["cursor"],
                "selection": pal.ui["selection"],
                "ansi": eff_ansi,
                "ansiRaw": raw_ansi,
                "hasTerminalOverrides": pal.has_terminal_overrides,
                "ansiContrast": [round(contrast_ratio(c, pal.ui["bg"]), 2) for c in eff_ansi],
                "ansiRawContrast": [round(contrast_ratio(c, pal.ui["bg"]), 2) for c in raw_ansi],
                "lint": eff_lint,
                "lintRaw": raw_lint,
                "dots": [
                    pal.ui["bg"],
                    pal.ui["accent"],
                    pal.syntax["keyword"],
                    pal.syntax["function"],
                    pal.syntax["string"],
                    pal.syntax["type"],
                ],
                "roleColors": role_colors,
                "promptTokens": {
                    tid: resolve_prompt_token_hex(pal, tid) for tid, _lbl, _tbl in PROMPT_TOKENS
                },
            }
        )
    return entries


def _load_web_assets() -> tuple[str, str, str]:
    try:
        tpl = (_WEB_DIR / "index.html").read_text(encoding="utf-8")
        css = (_WEB_DIR / "studio.css").read_text(encoding="utf-8")
        js = (_WEB_DIR / "studio.js").read_text(encoding="utf-8")
    except OSError as exc:
        raise ThemeIOError(f"missing studio web assets under {_WEB_DIR}: {exc}") from exc
    return tpl, css, js


def render_gallery_html(
    catalog: PaletteCatalog,
    effective: EffectiveSelection,
    tokens_doc: dict[str, Any],
    *,
    initial_theme: str | None = None,
    public_only: bool = False,
    shell_schemes: Sequence[ShellScheme] | None = None,
    studio_config: dict[str, Any] | None = None,
    looks_payload: Sequence[dict[str, Any]] | None = None,
) -> str:
    """Render a self-contained HTML comparison gallery (or live Studio workbench) for all palettes."""
    roles: list[str] = list(tokens_doc["roles"])
    langs: list[dict[str, str]] = list(tokens_doc["langs"]) + [{"id": "shell", "label": "Shell"}]
    palettes_data = _build_palette_entries(catalog, effective, roles, public_only=public_only)
    visible_ids = {p["id"] for p in palettes_data}

    selected = initial_theme or effective.main_palette
    if selected not in catalog.palettes:
        raise PaletteError(f"unknown palette '{selected}' (run 'theme list' to see available palettes)")
    if selected not in visible_ids:
        if initial_theme:
            raise PaletteError(
                f"palette '{selected}' is private and excluded under --public (pass --include-private or choose a repo palette)"
            )
        selected = palettes_data[0]["id"] if palettes_data else selected

    schemes = list(shell_schemes) if shell_schemes is not None else [CALM_SCHEME, BALANCED_SCHEME]
    surface_meta = {
        "segments": [{"id": seg_id, "label": label, "description": desc} for seg_id, label, desc in SURFACE_SEGMENTS],
        "tokens": [{"id": "default", "label": "Theme default"}]
        + [{"id": tid, "label": label} for tid, label, _tbl in PROMPT_TOKENS],
        "defaults": dict(DEFAULT_SURFACE_ROLES),
        "presets": [
            {"id": pid, "label": label, "description": desc, "bgShift": shift, "roles": dict(roles)}
            for pid, label, desc, shift, roles in SURFACE_PRESETS
        ],
        "roles": dict(effective.surface_roles),
        "overrides": dict(effective.surface_overrides),
    }
    prompt_meta = {
        "segments": [{"id": seg_id, "label": label} for seg_id, label in PROMPT_SEGMENTS],
        "tokens": [{"id": tid, "label": label} for tid, label, _tbl in PROMPT_TOKENS],
        "defaults": dict(DEFAULT_PROMPT_ROLES),
        "presets": [
            {"id": pid, "label": label, "description": desc, "roles": dict(roles)}
            for pid, label, desc, roles in PROMPT_PRESETS
        ],
        "roles": dict(effective.prompt_roles),
        "overrides": dict(effective.prompt_overrides),
    }
    dircolors_meta = {
        "segments": [{"id": seg_id, "label": label} for seg_id, label in DIRCOLOR_SEGMENTS],
        "tokens": [{"id": tid, "label": label} for tid, label, _tbl in PROMPT_TOKENS],
        "defaults": dict(DEFAULT_DIRCOLOR_ROLES),
        "presets": [
            {"id": pid, "label": label, "description": desc, "roles": dict(roles)}
            for pid, label, desc, roles in DIRCOLOR_PRESETS
        ],
        "roles": dict(effective.dircolor_roles),
        "overrides": dict(effective.dircolor_overrides),
    }
    if looks_payload is not None:
        looks_list = list(looks_payload)
    elif studio_config and isinstance(studio_config.get("state"), dict) and isinstance(studio_config["state"].get("looks"), list):
        looks_list = list(studio_config["state"]["looks"])
    else:
        looks_list = []

    active_look = effective.terminal_look
    if studio_config and isinstance(studio_config.get("state"), dict) and "terminalLook" in studio_config["state"]:
        active_look = studio_config["state"]["terminalLook"]
    elif active_look and public_only:
        visible_look_ids = {str(lk.get("id")) for lk in looks_list if isinstance(lk, dict)}
        if active_look not in visible_look_ids:
            active_look = "(private)"

    payload = {
        "roles": roles,
        "langs": langs,
        "palettes": palettes_data,
        "tokens": tokens_doc["tokens"],
        "initialTheme": selected,
        "shellSchemes": [s.to_payload() for s in schemes],
        "vscodeChrome": dict(VSCODE_CHROME_DARK_MODERN),
        "surface": surface_meta,
        "prompt": prompt_meta,
        "dircolors": dircolors_meta,
        "terminalBgShift": effective.terminal_bg_shift,
        "terminalLook": active_look,
        "looks": looks_list,
        "studio": studio_config or {"live": False},
    }
    count = len(palettes_data)
    lang_count = len(tokens_doc["langs"])
    mode_prefix = "Theme Studio" if (studio_config and studio_config.get("live")) else "Theme Index"
    title = f"{mode_prefix} — {count} Themes × {lang_count} Languages + Shell"
    payload_json = (
        json.dumps(payload, separators=(",", ":"))
        .replace("</", "<\\/")
        .replace("<!--", "\\u003c!--")
    )

    tpl, css, js = _load_web_assets()
    replacements = {
        "TITLE": html.escape(title),
        "CSS": css.replace("</style", "<\\/style"),
        "PAYLOAD": payload_json,
        "JS": js.replace("</script", "<\\/script"),
    }
    found: set = set()

    def _sub(match: re.Match[str]) -> str:
        key = match.group(1)
        found.add(key)
        return replacements[key]

    out = _PLACEHOLDER_RE.sub(_sub, tpl)
    missing = sorted(set(replacements.keys()) - found)
    if missing:
        raise ThemeIOError(f"studio template missing placeholder(s): {', '.join(missing)}")
    return out


def _open_in_browser(ctx: TargetContext, target: Path | str) -> str | None:
    """Open a local file or URL in the default OS browser; return a warning string if unavailable."""
    loc = str(target)
    if ctx.os_name == "macos":
        try:
            ctx.spawn_cmd(["open", loc])
            return None
        except OSError as exc:
            return f"could not launch browser via 'open': {exc}"
    opener = ctx.which("xdg-open")
    if not opener:
        return "xdg-open not found; open the file manually in a browser"
    try:
        ctx.spawn_cmd([opener, loc])
        return None
    except OSError as exc:
        return f"could not launch browser via 'xdg-open': {exc}"


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def run_index(
    ctx: TargetContext,
    *,
    out_path: Path | None = None,
    theme_id: str | None = None,
    open_browser: bool = True,
    public_only: bool = False,
    include_private: bool = False,
) -> int:
    """Generate the self-contained HTML theme gallery and optionally open it."""
    catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
    print_warnings(effective.warnings, home=ctx.home)

    target = out_path.expanduser() if out_path else default_index_path(ctx)
    if not target.is_absolute():
        target = Path.cwd() / target

    state_dot_dir = ctx.xdg_state_home / "dot"
    external_out = out_path is not None and not _is_within(target, state_dot_dir)
    effective_public = public_only or (external_out and not include_private)

    tokens_doc = load_gallery_tokens(ctx.repo_root)
    live_scheme = load_live_shell_scheme(ctx.repo_root)
    look_cat = load_looks(ctx.repo_root, ctx.xdg_config_home, catalog)
    visible_looks = [
        lk.to_payload(catalog.palettes[lk.palette])
        for lid in look_cat.ordered_ids()
        for lk in (look_cat.looks[lid],)
        if not effective_public or (lk.source == "repo" and catalog.palettes[lk.palette].source == "repo")
    ]
    html_text = render_gallery_html(
        catalog,
        effective,
        tokens_doc,
        initial_theme=theme_id,
        public_only=effective_public,
        shell_schemes=[live_scheme, CALM_SCHEME, BALANCED_SCHEME],
        looks_payload=visible_looks,
    )
    safe_atomic_write(target, html_text.encode("utf-8"), repo_root=ctx.repo_root)

    disp = short_path(target, ctx.home)
    n_priv = sum(1 for p in catalog.palettes.values() if p.source != "repo")
    n_pal = len(catalog.palettes) - (n_priv if effective_public else 0)
    n_langs = len(tokens_doc["langs"])
    print(
        f"{style('✓', GREEN, BOLD)} Wrote {style(disp, BOLD)} "
        f"{style(f'({n_pal} themes × {n_langs} languages + Shell)', DIM)}"
    )
    if effective_public and n_priv > 0 and not public_only:
        print(
            f"  {style('note:', YELLOW)} excluded {n_priv} private palette(s) for external --out "
            f"(pass --include-private to embed them)"
        )

    if open_browser:
        warn = _open_in_browser(ctx, target)
        if warn:
            print(f"{style('!', YELLOW, BOLD)} {warn}")
        else:
            print(f"{style('→', CYAN, BOLD)} Opened in browser")
    return 0
