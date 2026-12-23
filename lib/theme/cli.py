"""CLI entrypoint for standalone `bin/theme`."""

from __future__ import annotations

import argparse
import difflib
import os
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from theme.config import (
    VALID_APPS,
    VALID_APP_SET,
    ConfigError,
    detect_masked_warnings,
    load_local_config,
    load_shared_config,
    local_config_path,
    reset_local_config,
    resolve_effective,
    save_local_config,
    save_shared_config,
    shared_config_path,
    validate_palette_for_save,
    validate_t3_base_id,
    with_updated_selection,
)
from theme.io_safety import FileLock, ThemeIOError, ThemeLockError
from theme.palettes import Palette, PaletteCatalog, PaletteError, hex_to_rgb, load_catalog
from theme.targets import (
    TargetContext,
    TargetResult,
    apply_effective,
    collect_status_diagnostics,
    is_repo_t3_base,
    resolve_t3_base,
)

# ─── ANSI Formatting Helpers ─────────────────────────────────────────────────

_RST = "\x1b[0m"
_BOLD = "\x1b[1m"
_DIM = "\x1b[2m"
_RED = "\x1b[31m"
_GREEN = "\x1b[32m"
_YELLOW = "\x1b[33m"
_CYAN = "\x1b[36m"


def _use_color(stream=None) -> bool:
    s = stream if stream is not None else sys.stdout
    return bool(getattr(s, "isatty", lambda: False)()) and not os.environ.get("NO_COLOR")


def _style(text: str, *codes: str, stream=None) -> str:
    if not _use_color(stream) or not codes:
        return text
    return "".join(codes) + text + _RST


def _short_path(path: Path | str, home: Path) -> str:
    p_str = str(path)
    h_str = str(home)
    if p_str == h_str:
        return "~"
    if p_str.startswith(h_str + os.sep):
        return "~" + p_str[len(h_str) :]
    return p_str


def _swatch_block(hex_color: str, width: int = 2) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"\x1b[48;2;{r};{g};{b}m{' ' * width}{_RST}"


def _format_palette_swatches(pal: Palette, *, compact: bool = False) -> str:
    colors = (
        (pal.ui["bg"], pal.ui["accent"], pal.syntax["keyword"], pal.syntax["string"], pal.syntax["function"])
        if compact
        else (
            pal.ui["bg"],
            pal.ui["accent"],
            pal.syntax["keyword"],
            pal.syntax["string"],
            pal.syntax["function"],
            pal.syntax["type"],
            pal.syntax["number"],
        )
    )
    if _use_color():
        w = 1 if compact else 2
        return "".join(_swatch_block(c, width=w) for c in colors)
    return "" if compact else " ".join(colors)


def _friendly_source(src: str) -> str:
    mapping = {
        "local.default": "local default",
        "local.apps": "pinned (local)",
        "shared.default": "shared default",
        "shared.apps": "pinned (shared)",
        "fallback": "fallback",
    }
    return mapping.get(src, src)


def _print_warnings(warnings: Sequence[str], *, indent: str = "", home: Optional[Path] = None) -> None:
    use_err_color = _use_color(sys.stderr)
    h_str = str(home if home is not None else Path.home())
    for w in warnings:
        clean = w.replace(h_str + os.sep, "~" + os.sep)
        bang = f"{_YELLOW}{_BOLD}!{_RST}" if use_err_color else "!"
        sys.stderr.write(f"{indent}{bang} {clean}\n")


def _print_results(
    results: Sequence[TargetResult],
    *,
    home: Optional[Path] = None,
    catalog: Optional[PaletteCatalog] = None,
) -> int:
    had_error = False
    applied_n = 0
    unchanged_n = 0
    skipped_n = 0
    error_n = 0
    h = home if home is not None else Path.home()

    for r in results:
        if r.status == "applied":
            applied_n += 1
            icon = _style("✓", _GREEN, _BOLD)
            tag = _style("applied  ", _GREEN)
        elif r.status == "unchanged":
            unchanged_n += 1
            icon = _style("·", _DIM)
            tag = _style("unchanged", _DIM)
        elif r.status == "skipped":
            skipped_n += 1
            icon = _style("-", _DIM)
            tag = _style("skipped  ", _DIM)
        else:
            had_error = True
            error_n += 1
            icon = _style("✗", _RED, _BOLD)
            tag = _style("error    ", _RED, _BOLD)

        swatch = ""
        if catalog is not None and r.palette_id in catalog.palettes and _use_color():
            swatch = _format_palette_swatches(catalog.palettes[r.palette_id], compact=True) + " "

        detail = _short_path(r.detail, h)
        app_col = _style(f"{r.app:<8}", _BOLD) if r.status in ("applied", "error") else _style(f"{r.app:<8}", _DIM)
        detail_col = _style(detail, _RED) if r.status == "error" else _style(detail, _DIM)
        print(f"  {icon} {app_col} {swatch}{r.palette_id:<28} {tag}  {detail_col}")

        if r.warnings:
            _print_warnings(r.warnings, indent="      ", home=h)
        for hint in r.hints:
            arrow = _style("→", _CYAN)
            print(f"      {arrow} {_style(hint, _DIM)}")

    parts: List[str] = []
    if applied_n:
        parts.append(_style(f"{applied_n} applied", _GREEN))
    if unchanged_n:
        parts.append(_style(f"{unchanged_n} unchanged", _DIM))
    if skipped_n:
        parts.append(_style(f"{skipped_n} skipped", _DIM))
    if error_n:
        parts.append(_style(f"{error_n} error", _RED, _BOLD))
    if parts:
        print(f"\n  {', '.join(parts)}")
    return 1 if had_error else 0


def _parse_app_args(raw_apps: Optional[Sequence[str]]) -> Optional[Tuple[str, ...]]:
    """Parse repeatable and/or comma-separated `--app` arguments in canonical order."""
    if not raw_apps:
        return None
    chosen: List[str] = []
    for item in raw_apps:
        for part in item.split(","):
            name = part.strip().lower()
            if not name:
                continue
            if name not in VALID_APP_SET:
                close = difflib.get_close_matches(name, VALID_APPS, n=2, cutoff=0.5)
                hint = f" — did you mean: {', '.join(close)}?" if close else ""
                raise ConfigError(
                    f"unknown app target '{name}'{hint} (valid: {', '.join(VALID_APPS)})"
                )
            if name not in chosen:
                chosen.append(name)
    if not chosen:
        return None
    return tuple(a for a in VALID_APPS if a in chosen)


def _load_state(ctx: TargetContext):
    catalog = load_catalog(ctx.repo_root, ctx.xdg_config_home)
    shared = load_shared_config(shared_config_path(ctx.repo_root))
    local, local_warns = load_local_config(local_config_path(ctx.xdg_config_home))
    effective = resolve_effective(shared, local, catalog, extra_warnings=tuple(local_warns))
    return catalog, shared, local, effective


# ─── Commands ────────────────────────────────────────────────────────────────


def _cmd_list(ctx: TargetContext, *, show_swatch: bool) -> int:
    catalog, _shared, _local, effective = _load_state(ctx)
    _print_warnings(effective.warnings)
    default_effective = effective.local.default or effective.shared.default

    repo_ids = [pid for pid in catalog.ordered_ids() if catalog.palettes[pid].source == "repo"]
    priv_ids = [pid for pid in catalog.ordered_ids() if catalog.palettes[pid].source == "private"]

    def _render_group(title: str, ids: Sequence[str]) -> None:
        if not ids:
            return
        print(_style(f"{title} ({len(ids)})", _BOLD))
        for pid in ids:
            pal = catalog.palettes[pid]
            is_active = pid == default_effective
            marker = _style("*", _GREEN, _BOLD) if is_active else " "
            id_col = _style(f"{pid:<30}", _BOLD) if is_active else f"{pid:<30}"
            sw = (_format_palette_swatches(pal) + "  ") if show_swatch else ""
            shadow = _style(" (overrides repo)", _YELLOW) if pid in catalog.shadowed_ids else ""
            if show_swatch and _use_color():
                print(f" {marker} {id_col} {sw}{pal.name}{shadow}")
            else:
                prov = "private (shadows repo)" if pid in catalog.shadowed_ids else pal.source
                print(f" {marker} {id_col} {sw}{pal.name:<28} [{prov}]  {_style(pal.description, _DIM)}")

    _render_group("Built-in palettes", repo_ids)
    if priv_ids:
        print("")
        _render_group(f"Private palettes ({_short_path(ctx.xdg_config_home / 'dot' / 'palettes', ctx.home)})", priv_ids)
    if _use_color():
        print("")
        print(_style("  * active default   •   run 'theme' to preview interactively, or 'theme set <id>'", _DIM))
    return 0


def _cmd_status(ctx: TargetContext) -> int:
    catalog, shared, local, effective = _load_state(ctx)
    rows, warnings = collect_status_diagnostics(ctx, effective, catalog)

    def _pal_badge(pid: Optional[str]) -> str:
        if not pid:
            return _style("none", _DIM)
        pal = catalog.get(pid)
        sw = (_format_palette_swatches(pal, compact=True) + " ") if (pal and _use_color()) else ""
        return f"{sw}{_style(pid, _BOLD)}"

    print(_style("Configuration", _BOLD))
    shared_p = _short_path(shared_config_path(ctx.repo_root), ctx.home)
    print(f"  Shared  {_style(shared_p, _DIM)}")
    print(f"          default = {_pal_badge(shared.default)}   t3_base = {_style(shared.t3_base or 't3-clawd-custom', _CYAN)}")

    local_path = local_config_path(ctx.xdg_config_home)
    local_p = _short_path(local_path, ctx.home)
    if local_path.exists():
        pins = local.apps_dict()
        pins_txt = ", ".join(f"{a}={v}" for a, v in sorted(pins.items())) if pins else "none"
        print(f"  Local   {_style(local_p, _DIM)}")
        print(f"          default = {_pal_badge(local.default)}   pinned = {_style(pins_txt, _YELLOW if pins else _DIM)}")
    else:
        print(f"  Local   {_style('none (following shared config)', _DIM)}")

    t3_pal = catalog.palettes[effective.per_app["t3"]]
    res_base_id, _base_data, origin, _bw = resolve_t3_base(ctx, effective.t3_base, t3_pal)
    print(f"  T3 UI   {_style(res_base_id, _CYAN)} {_style(f'({effective.t3_base_source}, {origin})', _DIM)}")

    print("")
    print(_style("Targets", _BOLD))
    hdr = f"  {'APP':<8} {'PALETTE':<36} {'SOURCE':<16} STATE"
    print(_style(hdr, _DIM))
    for app, pid, src, state in rows:
        pal = catalog.get(pid)
        sw = (_format_palette_swatches(pal, compact=True) + " ") if (pal and _use_color()) else ""
        pad_w = 30 if sw else 36
        src_txt = _friendly_source(src)
        src_col = _style(f"{src_txt:<16}", _YELLOW if "pinned" in src_txt else _DIM)
        if state == "synced":
            st_col = _style("✓ synced", _GREEN)
        elif state.startswith("missing"):
            st_col = _style(f"○ {state}", _YELLOW)
        elif state.startswith("drifted"):
            st_col = _style(f"~ {state}", _YELLOW)
        elif state.startswith("skipped"):
            st_col = _style(f"· {state}", _DIM)
        else:
            st_col = _style(f"✗ {state}", _RED, _BOLD)
        print(f"  {_style(f'{app:<8}', _BOLD)} {sw}{pid:<{pad_w}} {src_col} {st_col}")

    if warnings:
        print("")
        print(_style("Notes", _BOLD))
        _print_warnings(warnings, indent="  ", home=ctx.home)
    return 0


def _cmd_apply(ctx: TargetContext, apps: Optional[Tuple[str, ...]]) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, _shared, _local, effective = _load_state(ctx)
        _print_warnings(effective.warnings)
        scope_label = ", ".join(apps) if apps else "all 7 targets"
        print(_style(f"Applying theme ({scope_label})", _BOLD))
        results = apply_effective(ctx, effective, catalog, apps=apps)
        return _print_results(results, home=ctx.home, catalog=catalog)


def _cmd_set(ctx: TargetContext, palette_id: str, apps: Optional[Tuple[str, ...]], shared_flag: bool) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, shared, local, _effective = _load_state(ctx)
        pal = validate_palette_for_save(palette_id, catalog, shared=shared_flag)

        scope_name = "shared" if shared_flag else "local"
        if apps is None:
            if shared_flag:
                shared = with_updated_selection(shared, palette_id=palette_id, app=None)
                save_shared_config(ctx.repo_root, shared)
            else:
                local = with_updated_selection(local, palette_id=palette_id, app=None)
                save_local_config(ctx.xdg_config_home, ctx.repo_root, local)
        else:
            for app in apps:
                if shared_flag:
                    shared = with_updated_selection(shared, palette_id=palette_id, app=app)
                else:
                    local = with_updated_selection(local, palette_id=palette_id, app=app)
            if shared_flag:
                save_shared_config(ctx.repo_root, shared)
            else:
                save_local_config(ctx.xdg_config_home, ctx.repo_root, local)

        effective = resolve_effective(shared, local, catalog)
        masks: List[str] = []
        if apps is None:
            masks.extend(
                detect_masked_warnings(effective, scope=scope_name, target_app=None, saved_palette=palette_id)
            )
        else:
            for app in apps:
                masks.extend(
                    detect_masked_warnings(effective, scope=scope_name, target_app=app, saved_palette=palette_id)
                )

        sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
        if apps is None:
            print(f"{_style(f'Saved {scope_name} default', _BOLD)} → {sw}{_style(palette_id, _BOLD)}")
        else:
            print(f"{_style(f'Pinned {scope_name}', _BOLD)} ({', '.join(apps)}) → {sw}{_style(palette_id, _BOLD)}")
        _print_warnings(list(effective.warnings) + masks, indent="  ")
        results = apply_effective(ctx, effective, catalog, apps=apps)
        return _print_results(results, home=ctx.home, catalog=catalog)


def _cmd_unset(ctx: TargetContext, apps: Optional[Tuple[str, ...]], shared_flag: bool) -> int:
    if shared_flag and apps is None:
        raise ConfigError("cannot unset shared 'default' in themes/active.toml (specify --app)")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, shared, local, _effective = _load_state(ctx)
        if apps is None:
            local = with_updated_selection(local, app=None, unset=True)
            save_local_config(ctx.xdg_config_home, ctx.repo_root, local)
        else:
            for app in apps:
                if shared_flag:
                    shared = with_updated_selection(shared, app=app, unset=True)
                else:
                    local = with_updated_selection(local, app=app, unset=True)
            if shared_flag:
                save_shared_config(ctx.repo_root, shared)
            else:
                save_local_config(ctx.xdg_config_home, ctx.repo_root, local)

        effective = resolve_effective(shared, local, catalog)
        scope_name = "shared" if shared_flag else "local"
        what = f"pin ({', '.join(apps)})" if apps else "default"
        print(_style(f"Cleared {scope_name} {what}", _BOLD))
        _print_warnings(effective.warnings, indent="  ")
        results = apply_effective(ctx, effective, catalog, apps=apps)
        return _print_results(results, home=ctx.home, catalog=catalog)


def _cmd_reset_local(ctx: TargetContext) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        removed = reset_local_config(ctx.xdg_config_home, ctx.repo_root)
        catalog, _shared, _local, effective = _load_state(ctx)
        lpath = _short_path(local_config_path(ctx.xdg_config_home), ctx.home)
        if removed:
            print(f"{_style('Reset local overrides', _BOLD)} {_style(f'(removed {lpath})', _DIM)}")
        else:
            print(f"{_style('No local overrides present', _DIM)} {_style(f'({lpath})', _DIM)}")
        _print_warnings(effective.warnings, indent="  ")
        results = apply_effective(ctx, effective, catalog)
        return _print_results(results, home=ctx.home, catalog=catalog)


def _cmd_t3_base(ctx: TargetContext, base_id: str, shared_flag: bool) -> int:
    validate_t3_base_id(base_id, "t3_base")
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, shared, local, _effective = _load_state(ctx)
        if shared_flag and not is_repo_t3_base(ctx, base_id):
            raise ConfigError(
                f"cannot save local-only or missing t3_base '{base_id}' to shared themes/active.toml "
                "(must exist in t3/themes/ or be 'default')"
            )
        if not shared_flag and base_id != "default":
            in_repo = is_repo_t3_base(ctx, base_id)
            local_file = ctx.t3_themes_dir / f"{base_id}.json"
            if not in_repo and not (local_file.is_file() and not local_file.is_symlink()):
                raise ConfigError(
                    f"t3_base '{base_id}' not found in t3/themes/ or {ctx.t3_themes_dir}"
                )

        if shared_flag:
            shared = with_updated_selection(shared, t3_base=base_id)
            save_shared_config(ctx.repo_root, shared)
        else:
            local = with_updated_selection(local, t3_base=base_id)
            save_local_config(ctx.xdg_config_home, ctx.repo_root, local)

        effective = resolve_effective(shared, local, catalog)
        warnings = list(effective.warnings)
        if shared_flag and local.t3_base is not None:
            warnings.append(
                f"saved shared t3_base '{base_id}', "
                f"but your machine-local t3_base ('{local.t3_base}') takes precedence on this machine"
            )
        scope_name = "shared" if shared_flag else "local"
        print(f"{_style(f'Saved {scope_name} T3 UI base', _BOLD)} → {_style(base_id, _CYAN, _BOLD)}")
        _print_warnings(warnings, indent="  ")
        results = apply_effective(ctx, effective, catalog, apps=["t3"])
        return _print_results(results, home=ctx.home, catalog=catalog)


def _cmd_pick(ctx: TargetContext, apps: Optional[Tuple[str, ...]], no_live: bool) -> int:
    try:
        from theme.picker import run_picker
    except ImportError:
        sys.stderr.write("error: interactive picker is not installed yet\n")
        return 2
    return run_picker(ctx, apps=apps, no_live=no_live)


# ─── Argument Parser ─────────────────────────────────────────────────────────

_HELP_EPILOG = f"""\
targets:
  {', '.join(VALID_APPS)}
  (--app accepts a comma list or repeated flags, e.g. --app ghostty,shell)

examples:
  theme                              Open interactive switcher (1-7 toggle apps, ? for help)
  theme list                         List all built-in and private palettes with color swatches
  theme status                       Show active palettes, pinned apps, and sync state
  theme set dark-modern              Set local default palette for all apps on this machine
  theme set classic --app shell,ghostty
                                     Pin shell and Ghostty to 'classic' without changing editors
  theme set monokai-pro --shared     Update tracked themes/active.toml across machines
  theme unset --app shell            Unpin shell so it follows your default palette again
  theme reset-local                  Clear all machine-local overrides and follow shared config
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="theme",
        description="Unified cross-OS theme & palette switcher for terminal, editors, bat/delta, and T3 Code.",
        epilog=_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="cmd")

    p_pick = sub.add_parser("pick", help="Open interactive full-window theme switcher (default)")
    p_pick.add_argument(
        "--app",
        action="append",
        metavar="APP[,APP...]",
        help="Pre-select specific target(s) (still toggleable inside with 1-7 / a)",
    )
    p_pick.add_argument("--no-live", action="store_true", help="Disable live preview while browsing")

    p_set = sub.add_parser("set", help="Set default palette or pin specific app(s) (local by default)")
    p_set.add_argument("palette", help="Palette ID (run 'theme list' to see all)")
    p_set.add_argument("--app", action="append", metavar="APP[,APP...]", help="Pin palette to specific app(s) only")
    p_set.add_argument("--shared", action="store_true", help="Save to tracked themes/active.toml")

    p_unset = sub.add_parser("unset", help="Clear local default or unpin specific app(s)")
    p_unset.add_argument("--app", action="append", metavar="APP[,APP...]", help="Unpin specific app(s)")
    p_unset.add_argument("--shared", action="store_true", help="Clear shared app pin in themes/active.toml")

    sub.add_parser("reset-local", help="Remove ~/.config/dot/theme.toml and return to shared defaults")

    p_apply = sub.add_parser("apply", help="Re-render generated theme files without changing config")
    p_apply.add_argument("--app", action="append", metavar="APP[,APP...]", help="Apply only specific app(s)")

    p_list = sub.add_parser("list", help="List available built-in and private palettes")
    p_list.add_argument("--swatch", action="store_true", help="Show inline color swatches (default in a terminal)")
    p_list.add_argument("--no-swatch", action="store_true", help="Show plain text descriptions without swatches")

    sub.add_parser("status", help="Show effective per-app palettes, pinned apps, T3 UI base, and diagnostics")

    p_t3 = sub.add_parser("t3-base", help="Set T3 Code UI base theme JSON (or 'default')")
    p_t3.add_argument("base", help="T3 theme ID in t3/themes/ or ~/.t3/userdata/themes/, or 'default'")
    p_t3.add_argument("--shared", action="store_true", help="Save t3_base to tracked themes/active.toml")

    return p


def main(argv: Optional[Sequence[str]] = None, *, repo_root: Optional[str] = None) -> int:
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
    ctx = TargetContext.from_env(root)
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    cmd = args.cmd or "pick"
    try:
        if cmd == "list":
            no_sw = getattr(args, "no_swatch", False)
            req_sw = getattr(args, "swatch", False)
            show_swatch = False if no_sw else (True if req_sw else _use_color())
            return _cmd_list(ctx, show_swatch=show_swatch)
        if cmd == "status":
            return _cmd_status(ctx)
        if cmd == "apply":
            return _cmd_apply(ctx, apps=_parse_app_args(getattr(args, "app", None)))
        if cmd == "set":
            return _cmd_set(
                ctx,
                args.palette,
                apps=_parse_app_args(args.app),
                shared_flag=args.shared,
            )
        if cmd == "unset":
            return _cmd_unset(
                ctx,
                apps=_parse_app_args(args.app),
                shared_flag=args.shared,
            )
        if cmd == "reset-local":
            return _cmd_reset_local(ctx)
        if cmd == "t3-base":
            return _cmd_t3_base(ctx, args.base, shared_flag=args.shared)
        if cmd == "pick":
            return _cmd_pick(
                ctx,
                apps=_parse_app_args(getattr(args, "app", None)),
                no_live=getattr(args, "no_live", False),
            )
        parser.print_help()
        return 2
    except (ConfigError, PaletteError, ThemeLockError, ThemeIOError) as exc:
        err_prefix = _style("error:", _RED, _BOLD, stream=sys.stderr)
        sys.stderr.write(f"{err_prefix} {exc}\n")
        return 1
