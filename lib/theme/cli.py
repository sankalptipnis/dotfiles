"""CLI entrypoint for standalone `bin/theme`."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from theme.config import (
    VALID_APPS,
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


def _use_color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _swatch_block(hex_color: str) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"\x1b[48;2;{r};{g};{b}m  \x1b[0m"


def _format_palette_swatches(pal: Palette) -> str:
    colors = (
        pal.ui["bg"],
        pal.ui["accent"],
        pal.syntax["keyword"],
        pal.syntax["string"],
        pal.syntax["function"],
        pal.syntax["type"],
        pal.syntax["number"],
    )
    if _use_color():
        return "".join(_swatch_block(c) for c in colors)
    return " ".join(colors)


def _print_warnings(warnings: Sequence[str]) -> None:
    for w in warnings:
        sys.stderr.write(f"warning: {w}\n")


def _print_results(results: Sequence[TargetResult]) -> int:
    had_error = False
    icons = {
        "applied": "✓",
        "unchanged": "·",
        "skipped": "-",
        "error": "✗",
    }
    for r in results:
        if r.status == "error":
            had_error = True
        icon = icons.get(r.status, "?")
        print(f"  {icon} {r.app:<8} {r.palette_id:<30} [{r.status}] {r.detail}")
        for w in r.warnings:
            sys.stderr.write(f"      warning: {w}\n")
        for h in r.hints:
            print(f"      hint: {h}")
    return 1 if had_error else 0


def _load_state(ctx: TargetContext):
    catalog = load_catalog(ctx.repo_root, ctx.xdg_config_home)
    shared = load_shared_config(shared_config_path(ctx.repo_root))
    local, local_warns = load_local_config(local_config_path(ctx.xdg_config_home))
    effective = resolve_effective(shared, local, catalog, extra_warnings=tuple(local_warns))
    return catalog, shared, local, effective


def _cmd_list(ctx: TargetContext, swatch: bool) -> int:
    catalog, _shared, _local, effective = _load_state(ctx)
    _print_warnings(effective.warnings)
    default_effective = effective.local.default or effective.shared.default
    for pid in catalog.ordered_ids():
        pal = catalog.palettes[pid]
        marker = "*" if pid == default_effective else " "
        if pid in catalog.shadowed_ids:
            prov = "private (shadows repo)"
        else:
            prov = pal.source
        if swatch:
            sw = _format_palette_swatches(pal)
            print(f"{marker} {pid:<30} {sw}  {pal.name} [{prov}]")
        else:
            print(f"{marker} {pid:<30} {pal.name:<28} [{prov}]  {pal.description}")
    return 0


def _cmd_status(ctx: TargetContext) -> int:
    catalog, shared, local, effective = _load_state(ctx)
    rows, warnings = collect_status_diagnostics(ctx, effective, catalog)

    print(f"Shared config : {shared_config_path(ctx.repo_root)} (default={shared.default}, t3_base={shared.t3_base})")
    local_path = local_config_path(ctx.xdg_config_home)
    if local_path.exists():
        print(
            f"Local override: {local_path} "
            f"(default={local.default or '-'}, t3_base={local.t3_base or '-'}, apps={len(local.apps)})"
        )
    else:
        print(f"Local override: none ({local_path})")

    t3_pal = catalog.palettes[effective.per_app["t3"]]
    res_base_id, _base_data, origin, _bw = resolve_t3_base(ctx, effective.t3_base, t3_pal)
    print(f"T3 Code base  : {res_base_id} (config={effective.t3_base_source}, source={origin})")
    print("")
    print(f"  {'APP':<8} {'PALETTE':<30} {'SOURCE':<15} STATE")
    for app, pid, src, state in rows:
        print(f"  {app:<8} {pid:<30} {src:<15} {state}")
    if warnings:
        print("")
        _print_warnings(warnings)
    return 0


def _cmd_apply(ctx: TargetContext, app: Optional[str]) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, _shared, _local, effective = _load_state(ctx)
        _print_warnings(effective.warnings)
        apps = [app] if app else None
        results = apply_effective(ctx, effective, catalog, apps=apps)
        return _print_results(results)


def _cmd_set(ctx: TargetContext, palette_id: str, app: Optional[str], shared_flag: bool) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, shared, local, _effective = _load_state(ctx)
        validate_palette_for_save(palette_id, catalog, shared=shared_flag)

        if shared_flag:
            new_shared = with_updated_selection(shared, palette_id=palette_id, app=app)
            save_shared_config(ctx.repo_root, new_shared)
            shared = new_shared
        else:
            new_local = with_updated_selection(local, palette_id=palette_id, app=app)
            save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
            local = new_local

        effective = resolve_effective(shared, local, catalog)
        masks = detect_masked_warnings(
            effective,
            scope="shared" if shared_flag else "local",
            target_app=app,
            saved_palette=palette_id,
        )
        _print_warnings(list(effective.warnings) + masks)
        apps = [app] if app else None
        results = apply_effective(ctx, effective, catalog, apps=apps)
        return _print_results(results)


def _cmd_unset(ctx: TargetContext, app: Optional[str], shared_flag: bool) -> int:
    if shared_flag and app is None:
        raise ConfigError("cannot unset shared 'default' in themes/active.toml (specify --app)")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, shared, local, _effective = _load_state(ctx)
        if shared_flag:
            new_shared = with_updated_selection(shared, app=app, unset=True)
            save_shared_config(ctx.repo_root, new_shared)
            shared = new_shared
        else:
            new_local = with_updated_selection(local, app=app, unset=True)
            save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
            local = new_local

        effective = resolve_effective(shared, local, catalog)
        _print_warnings(effective.warnings)
        apps = [app] if app else None
        results = apply_effective(ctx, effective, catalog, apps=apps)
        return _print_results(results)


def _cmd_reset_local(ctx: TargetContext) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        removed = reset_local_config(ctx.xdg_config_home, ctx.repo_root)
        catalog, shared, local, effective = _load_state(ctx)
        if removed:
            print(f"Removed {local_config_path(ctx.xdg_config_home)}")
        else:
            print(f"No local override present at {local_config_path(ctx.xdg_config_home)}")
        _print_warnings(effective.warnings)
        results = apply_effective(ctx, effective, catalog)
        return _print_results(results)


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
            # Verify the base exists in repo or local T3 themes dir before saving
            in_repo = is_repo_t3_base(ctx, base_id)
            local_file = ctx.t3_themes_dir / f"{base_id}.json"
            if not in_repo and not (local_file.is_file() and not local_file.is_symlink()):
                raise ConfigError(
                    f"t3_base '{base_id}' not found in t3/themes/ or {ctx.t3_themes_dir}"
                )

        if shared_flag:
            new_shared = with_updated_selection(shared, t3_base=base_id)
            save_shared_config(ctx.repo_root, new_shared)
            shared = new_shared
        else:
            new_local = with_updated_selection(local, t3_base=base_id)
            save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
            local = new_local

        effective = resolve_effective(shared, local, catalog)
        warnings = list(effective.warnings)
        if shared_flag and local.t3_base is not None:
            warnings.append(
                f"note: saved shared t3_base = '{base_id}', "
                f"but machine-local t3_base ('{local.t3_base}') takes precedence here"
            )
        _print_warnings(warnings)
        results = apply_effective(ctx, effective, catalog, apps=["t3"])
        return _print_results(results)


def _cmd_pick(ctx: TargetContext, app: Optional[str], no_live: bool) -> int:
    try:
        from theme.picker import run_picker
    except ImportError:
        sys.stderr.write("error: interactive picker is not installed yet\n")
        return 2
    return run_picker(ctx, app=app, no_live=no_live)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="theme",
        description="Standalone cross-OS palette & theme engine.",
    )
    sub = p.add_subparsers(dest="cmd")

    p_pick = sub.add_parser("pick", help="Interactive arrow-key theme switcher (default)")
    p_pick.add_argument("--app", choices=VALID_APPS, help="Limit selection and preview to one app")
    p_pick.add_argument("--no-live", action="store_true", help="Disable live preview while browsing")

    p_set = sub.add_parser("set", help="Set active palette (machine-local by default)")
    p_set.add_argument("palette", help="Palette ID (e.g. monokai-pro, nosferatu-ember)")
    p_set.add_argument("--app", choices=VALID_APPS, help="Set override for a single app only")
    p_set.add_argument("--shared", action="store_true", help="Save to tracked themes/active.toml")

    p_unset = sub.add_parser("unset", help="Clear machine-local default or per-app override")
    p_unset.add_argument("--app", choices=VALID_APPS, help="Clear override for a single app")
    p_unset.add_argument("--shared", action="store_true", help="Clear shared [apps] override in themes/active.toml")

    sub.add_parser("reset-local", help="Remove ~/.config/dot/theme.toml and re-apply shared config")

    p_apply = sub.add_parser("apply", help="Render and write generated theme files")
    p_apply.add_argument("--app", choices=VALID_APPS, help="Apply only one app target")

    p_list = sub.add_parser("list", help="List available repo and private overlay palettes")
    p_list.add_argument("--swatch", action="store_true", help="Render inline truecolor swatches")

    sub.add_parser("status", help="Show effective per-app themes, T3 base, and drift diagnostics")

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
            return _cmd_list(ctx, swatch=getattr(args, "swatch", False))
        if cmd == "status":
            return _cmd_status(ctx)
        if cmd == "apply":
            return _cmd_apply(ctx, app=getattr(args, "app", None))
        if cmd == "set":
            return _cmd_set(ctx, args.palette, app=args.app, shared_flag=args.shared)
        if cmd == "unset":
            return _cmd_unset(ctx, app=args.app, shared_flag=args.shared)
        if cmd == "reset-local":
            return _cmd_reset_local(ctx)
        if cmd == "t3-base":
            return _cmd_t3_base(ctx, args.base, shared_flag=args.shared)
        if cmd == "pick":
            return _cmd_pick(ctx, app=getattr(args, "app", None), no_live=getattr(args, "no_live", False))
        parser.print_help()
        return 2
    except (ConfigError, PaletteError, ThemeLockError, ThemeIOError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
