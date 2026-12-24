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
    EffectiveSelection,
    SelectionDoc,
    load_state,
    local_config_path,
    materialize_local,
    reset_local_config,
    resolve_effective,
    save_local_config,
    save_seed_config,
    shared_config_path,
    validate_palette_for_save,
    validate_t3_base_id,
    with_updated_selection,
)
from theme.io_safety import FileLock, ThemeIOError, ThemeLockError
from theme.palettes import Palette, PaletteCatalog, PaletteError, hex_to_rgb
from theme.renderers import RenderError, render_t3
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


def _swatch_dot(hex_color: str) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"\x1b[38;2;{r};{g};{b}m●{_RST}"


def _format_palette_swatches(pal: Palette, *, compact: bool = False) -> str:
    colors = (
        (pal.ui["accent"], pal.syntax["keyword"], pal.syntax["function"], pal.syntax["string"], pal.syntax["type"])
        if compact
        else (
            pal.ui["accent"],
            pal.syntax["keyword"],
            pal.syntax["function"],
            pal.syntax["string"],
            pal.syntax["type"],
            pal.syntax["number"],
        )
    )
    if _use_color():
        sep = "" if compact else " "
        return sep.join(_swatch_dot(c) for c in colors)
    return "" if compact else " ".join(colors)


def _friendly_source(src: str) -> str:
    mapping = {
        "main": "follows main",
        "exception": "own theme",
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


def _unchanged_reason(
    r: TargetResult,
    *,
    effective: Optional[EffectiveSelection],
    multi_target: bool,
    home: Path,
) -> Tuple[str, str]:
    """Return `(category, reason_text)` for an unchanged or skipped target."""
    if r.status == "skipped":
        return ("skipped", _short_path(r.detail, home))
    if (
        effective is not None
        and multi_target
        and effective.per_app_source.get(r.app) == "exception"
    ):
        return ("exception", f"own theme: {r.palette_id}")
    return ("same", f"already on {r.palette_id}")


def _print_results(
    results: Sequence[TargetResult],
    *,
    home: Optional[Path] = None,
    catalog: Optional[PaletteCatalog] = None,
    effective: Optional[EffectiveSelection] = None,
    verbose: bool = False,
) -> int:
    had_error = False
    h = home if home is not None else Path.home()
    multi = len(results) > 1

    if verbose:
        applied_n = 0
        unchanged_n = 0
        inactive_n = 0
        error_n = 0
        for r in results:
            if r.status in ("applied", "unchanged") and r.inactive_reason:
                inactive_n += 1
                icon = _style("!", _YELLOW, _BOLD)
                tag = _style("inactive ", _YELLOW, _BOLD)
                detail_txt = f"{r.inactive_reason}  ({_short_path(r.detail, h)})"
            elif r.status == "applied":
                applied_n += 1
                icon = _style("✓", _GREEN, _BOLD)
                tag = _style("updated  ", _GREEN)
                detail_txt = _short_path(r.detail, h)
            elif r.status in ("unchanged", "skipped"):
                unchanged_n += 1
                icon = _style("●", _YELLOW, _BOLD)
                tag = _style("unchanged", _YELLOW)
                _cat, why = _unchanged_reason(r, effective=effective, multi_target=multi, home=h)
                detail_txt = f"{why}  ({_short_path(r.detail, h)})" if r.status == "unchanged" else why
            else:
                had_error = True
                error_n += 1
                icon = _style("✗", _RED, _BOLD)
                tag = _style("error    ", _RED, _BOLD)
                detail_txt = _short_path(r.detail, h)

            swatch = ""
            if catalog is not None and r.palette_id in catalog.palettes and _use_color():
                swatch = _format_palette_swatches(catalog.palettes[r.palette_id], compact=True) + " "

            app_col = _style(f"{r.app:<8}", _BOLD) if r.status in ("applied", "error") and not r.inactive_reason else _style(f"{r.app:<8}", _YELLOW)
            detail_col = _style(detail_txt, _RED) if r.status == "error" else _style(detail_txt, _DIM)
            print(f"  {icon} {app_col} {swatch}{r.palette_id:<28} {tag}  {detail_col}")
            if r.warnings:
                _print_warnings(r.warnings, indent="      ", home=h)
            for hint in r.hints:
                print(f"      {_style('→', _CYAN)} {_style(hint, _DIM)}")

        parts: List[str] = []
        if applied_n:
            parts.append(_style(f"{applied_n} updated", _GREEN))
        if unchanged_n:
            parts.append(_style(f"{unchanged_n} unchanged", _YELLOW))
        if inactive_n:
            parts.append(_style(f"{inactive_n} inactive", _YELLOW, _BOLD))
        if error_n:
            parts.append(_style(f"{error_n} error", _RED, _BOLD))
        if parts:
            print(f"\n  {', '.join(parts)}")
        return 1 if had_error else 0

    # Compact, calm default summary with yellow ● and explicit reasons for unchanged/inactive apps
    applied_apps: List[str] = []
    inactive_rows: List[Tuple[str, str]] = []
    exc_items: List[Tuple[str, str]] = []
    same_groups: List[Tuple[str, List[str]]] = []
    skip_groups: List[Tuple[str, List[str]]] = []
    error_rows: List[Tuple[str, str]] = []
    all_warnings: List[str] = []
    all_hints: List[str] = []

    def _add_group(groups: List[Tuple[str, List[str]]], key: str, app_name: str) -> None:
        for k, apps_list in groups:
            if k == key:
                apps_list.append(app_name)
                return
        groups.append((key, [app_name]))

    for r in results:
        if r.status in ("applied", "unchanged") and r.inactive_reason:
            inactive_rows.append((r.app, r.inactive_reason))
        elif r.status == "applied":
            applied_apps.append(r.app)
        elif r.status in ("unchanged", "skipped"):
            cat, why = _unchanged_reason(r, effective=effective, multi_target=multi, home=h)
            if cat == "exception":
                exc_items.append((r.app, why))
            elif cat == "same":
                _add_group(same_groups, why, r.app)
            else:
                _add_group(skip_groups, why, r.app)
        else:
            had_error = True
            error_rows.append((r.app, _short_path(r.detail, h)))
        for w in r.warnings:
            if w not in all_warnings:
                all_warnings.append(w)
        for hint in r.hints:
            if hint not in all_hints:
                all_hints.append(hint)

    if applied_apps:
        print(f"  {_style('✓', _GREEN, _BOLD)} {_style('Updated', _GREEN)}    {', '.join(applied_apps)}")

    unch_dot = _style("●", _YELLOW, _BOLD)
    unch_lbl = _style("Unchanged", _YELLOW)
    if exc_items:
        exc_txt = ", ".join(f"{a} {_style(f'({why})', _DIM)}" for a, why in exc_items)
        print(f"  {unch_dot} {unch_lbl}  {exc_txt}")
    for why, apps_list in same_groups:
        print(f"  {unch_dot} {unch_lbl}  {', '.join(apps_list)} {_style(f'({why})', _DIM)}")
    for why, apps_list in skip_groups:
        print(f"  {unch_dot} {unch_lbl}  {', '.join(apps_list)} {_style(f'({why})', _DIM)}")

    if inactive_rows:
        inact_names = ", ".join(a for a, _ in inactive_rows)
        inact_note = _style("(not on 'Global Theme')", _DIM)
        print(
            f"  {_style('!', _YELLOW, _BOLD)} {_style('Inactive', _YELLOW, _BOLD)}   "
            f"{inact_names} {inact_note}"
        )
        for app_name, reason in inactive_rows:
            app_pad = f"{app_name:<8}"
            print(f"      {_style(app_pad, _YELLOW)} {_style(reason, _DIM)}")

    for app_name, err_detail in error_rows:
        print(f"  {_style('✗', _RED, _BOLD)} {_style(app_name, _RED, _BOLD)}  {_style(err_detail, _RED)}")

    if all_warnings:
        _print_warnings(all_warnings, indent="  ", home=h)

    if all_hints:
        joined = " · ".join(all_hints)
        print(f"  {_style('→', _CYAN)} {_style('Reload', _DIM)}     {_style(joined, _DIM)}")

    return 1 if had_error else 0


def _parse_app_args(raw_apps: Optional[Sequence[str]]) -> Optional[Tuple[str, ...]]:
    """Parse repeatable and/or comma-separated app names in canonical order."""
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
    return load_state(ctx.repo_root, ctx.xdg_config_home)


def _assert_local_writable(ctx: TargetContext, local: SelectionDoc) -> None:
    if local.malformed:
        lpath = _short_path(local_config_path(ctx.xdg_config_home), ctx.home)
        raise ConfigError(
            f"refusing to overwrite malformed {lpath}; fix it manually or run 'theme reset'"
        )


# ─── Commands ────────────────────────────────────────────────────────────────


def _cmd_list(ctx: TargetContext, *, show_swatch: bool) -> int:
    catalog, _seed, _local, effective = _load_state(ctx)
    _print_warnings(effective.warnings, home=ctx.home)

    repo_ids = [pid for pid in catalog.ordered_ids() if catalog.palettes[pid].source == "repo"]
    priv_ids = [pid for pid in catalog.ordered_ids() if catalog.palettes[pid].source == "private"]

    def _render_group(title: str, ids: Sequence[str]) -> None:
        if not ids:
            return
        print(_style(f"{title} ({len(ids)})", _BOLD))
        for pid in ids:
            pal = catalog.palettes[pid]
            is_active = pid == effective.main_palette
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
        print(_style("  * active main theme   •   run 'theme' to preview interactively, or 'theme set <id>'", _DIM))
    return 0


def _cmd_status(ctx: TargetContext) -> int:
    catalog, seed, _local, effective = _load_state(ctx)
    rows, warnings = collect_status_diagnostics(ctx, effective, catalog)

    def _pal_badge(pid: Optional[str]) -> str:
        if not pid:
            return _style("none", _DIM)
        pal = catalog.get(pid)
        sw = (_format_palette_swatches(pal, compact=True) + " ") if (pal and _use_color()) else ""
        return f"{sw}{_style(pid, _BOLD)}"

    print(_style("Theme", _BOLD))
    src_note = (
        f"this machine ({_short_path(local_config_path(ctx.xdg_config_home), ctx.home)})"
        if effective.local_exists
        else f"repo seed ({_short_path(shared_config_path(ctx.repo_root), ctx.home)})"
    )
    print(f"  Main    {_pal_badge(effective.main_palette)}  {_style(src_note, _DIM)}")
    if effective.local_exists and seed.default and seed.default != effective.main_palette:
        print(
            f"  Seed    {_pal_badge(seed.default)}  "
            f"{_style('(repo starter differs — run `theme reset` to match)', _DIM)}"
        )

    t3_pal = catalog.palettes[effective.per_app["t3"]]
    res_base_id, _base_data, origin, _bw = resolve_t3_base(ctx, effective.t3_base, t3_pal)
    t3_pad = "      " if _use_color() else ""
    print(f"  T3 UI   {t3_pad}{_style(res_base_id, _CYAN)} {_style(f'({effective.t3_base_source}, {origin})', _DIM)}")

    print("")
    print(_style("Targets", _BOLD))
    hdr = f"  {'APP':<8} {'PALETTE':<36} {'MODE':<16} STATE"
    print(_style(hdr, _DIM))
    for app, pid, src, state in rows:
        pal = catalog.get(pid)
        sw = (_format_palette_swatches(pal, compact=True) + " ") if (pal and _use_color()) else ""
        pad_w = 30 if sw else 36
        src_txt = _friendly_source(src)
        src_col = _style(f"{src_txt:<16}", _YELLOW if src == "exception" else _DIM)
        if state == "synced":
            st_col = _style("✓ synced", _GREEN)
        elif state.startswith("missing"):
            st_col = _style(f"○ {state}", _YELLOW)
        elif state.startswith("drifted"):
            st_col = _style(f"~ {state}", _YELLOW)
        elif state.startswith("skipped"):
            reason = state[len("skipped") :].strip()
            if reason.startswith("(") and reason.endswith(")"):
                reason = reason[1:-1]
            st_col = _style(f"● {reason or 'skipped'}", _YELLOW)
        else:
            st_col = _style(f"✗ {state}", _RED, _BOLD)
        print(f"  {_style(f'{app:<8}', _BOLD)} {sw}{pid:<{pad_w}} {src_col} {st_col}")

    if warnings:
        print("")
        print(_style("Notes", _BOLD))
        _print_warnings(warnings, indent="  ", home=ctx.home)
    return 0


def _cmd_apply(ctx: TargetContext, apps: Optional[Tuple[str, ...]], *, verbose: bool = False) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, _seed, _local, effective = _load_state(ctx)
        _print_warnings(effective.warnings, home=ctx.home)
        scope_label = ", ".join(apps) if apps else "all 7 targets"
        print(_style(f"Applying theme ({scope_label})", _BOLD))
        results = apply_effective(ctx, effective, catalog, apps=apps)
        return _print_results(results, home=ctx.home, catalog=catalog, effective=effective, verbose=verbose)


def _cmd_set(
    ctx: TargetContext,
    palette_id: str,
    apps: Optional[Tuple[str, ...]],
    clear_all_exceptions: bool,
) -> int:
    if clear_all_exceptions and apps is not None:
        raise ConfigError("cannot combine --all with --app")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, _effective = _load_state(ctx)
        _assert_local_writable(ctx, local)
        pal = validate_palette_for_save(palette_id, catalog, shared=False)

        base_local = materialize_local(seed, local)
        if apps is None:
            new_local = with_updated_selection(
                base_local,
                palette_id=palette_id,
                clear_apps=clear_all_exceptions,
            )
        else:
            new_local = with_updated_selection(base_local, palette_id=palette_id, apps=apps)

        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
        effective = resolve_effective(seed, new_local, catalog, local_exists=True)

        sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
        if apps is None:
            suffix = " (all apps)" if clear_all_exceptions else ""
            print(f"{_style('Main theme', _BOLD)} → {sw}{_style(palette_id, _BOLD)}{suffix}")
        else:
            print(f"{_style(', '.join(apps), _BOLD)} → {sw}{_style(palette_id, _BOLD)}")

        _print_warnings(effective.warnings, indent="  ", home=ctx.home)
        results = apply_effective(ctx, effective, catalog, apps=apps)
        return _print_results(results, home=ctx.home, catalog=catalog, effective=effective)


def _cmd_follow(ctx: TargetContext, apps: Optional[Tuple[str, ...]], follow_all: bool) -> int:
    if not follow_all and not apps:
        raise ConfigError("specify one or more apps (e.g. 'theme follow shell') or --all")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, _effective = _load_state(ctx)
        _assert_local_writable(ctx, local)
        if follow_all:
            new_local = with_updated_selection(local, clear_apps=True)
            apply_apps = None
            label = "all apps"
        else:
            assert apps is not None
            new_local = with_updated_selection(local, apps=apps, unset=True)
            apply_apps = apps
            label = ", ".join(apps)

        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
        effective = resolve_effective(
            seed,
            new_local,
            catalog,
            local_exists=local_config_path(ctx.xdg_config_home).exists(),
        )
        pal = catalog.palettes[effective.main_palette]
        sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
        print(f"{_style(label, _BOLD)} → follows main ({sw}{_style(effective.main_palette, _BOLD)})")
        _print_warnings(effective.warnings, indent="  ", home=ctx.home)
        results = apply_effective(ctx, effective, catalog, apps=apply_apps)
        return _print_results(results, home=ctx.home, catalog=catalog, effective=effective)


def _cmd_reset(ctx: TargetContext) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        removed = reset_local_config(ctx.xdg_config_home, ctx.repo_root)
        catalog, _seed, _local, effective = _load_state(ctx)
        lpath = _short_path(local_config_path(ctx.xdg_config_home), ctx.home)
        if removed:
            print(f"{_style('Reset to repo seed', _BOLD)} {_style(f'(removed {lpath})', _DIM)}")
        else:
            print(f"{_style('Already following repo seed', _DIM)} {_style(f'({lpath} not present)', _DIM)}")
        _print_warnings(effective.warnings, indent="  ", home=ctx.home)
        results = apply_effective(ctx, effective, catalog)
        return _print_results(results, home=ctx.home, catalog=catalog, effective=effective)


def _cmd_seed(
    ctx: TargetContext,
    palette_id: Optional[str],
    *,
    from_local: bool,
    t3_base: Optional[str],
) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, _local, effective = _load_state(ctx)
        chosen_pal_id = palette_id
        if chosen_pal_id is None:
            if from_local:
                chosen_pal_id = effective.main_palette
            elif t3_base is not None:
                chosen_pal_id = seed.default
            else:
                raise ConfigError("specify a repo palette ID (e.g. 'theme seed monokai-pro') or --from-local")

        assert chosen_pal_id is not None
        pal = validate_palette_for_save(chosen_pal_id, catalog, shared=True)

        new_t3_base = t3_base if t3_base is not None else seed.t3_base
        if new_t3_base is not None:
            validate_t3_base_id(new_t3_base, "t3_base")
            if not is_repo_t3_base(ctx, new_t3_base):
                raise ConfigError(
                    f"cannot save local-only or missing t3_base '{new_t3_base}' to repo seed themes/active.toml "
                    "(must exist in t3/themes/ or be 'default')"
                )

        new_seed = SelectionDoc(default=chosen_pal_id, t3_base=new_t3_base)
        save_seed_config(ctx.repo_root, new_seed)

        sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
        seed_p = _short_path(shared_config_path(ctx.repo_root), ctx.home)
        print(f"{_style('Updated repo seed', _BOLD)} ({seed_p}) → {sw}{_style(chosen_pal_id, _BOLD)}")
        if effective.local_exists:
            print(_style("  note: this machine has a local ~/.config/dot/theme.toml (run 'theme reset' to match seed)", _DIM))
            return 0

        # No local override on this machine -> apply the new seed immediately
        new_eff = resolve_effective(new_seed, SelectionDoc(), catalog, local_exists=False)
        results = apply_effective(ctx, new_eff, catalog)
        return _print_results(results, home=ctx.home, catalog=catalog, effective=new_eff)


def _cmd_t3_base(ctx: TargetContext, base_id: str) -> int:
    validate_t3_base_id(base_id, "t3_base")
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, effective_cur = _load_state(ctx)
        _assert_local_writable(ctx, local)
        if base_id != "default":
            in_repo = is_repo_t3_base(ctx, base_id)
            local_file = ctx.t3_themes_dir / f"{base_id}.json"
            if not in_repo and not (local_file.is_file() and not local_file.is_symlink()):
                raise ConfigError(
                    f"t3_base '{base_id}' not found in t3/themes/ or {ctx.t3_themes_dir}"
                )
        # Validate base JSON + composition before persisting to theme.toml
        t3_pal = catalog.palettes[effective_cur.per_app["t3"]]
        res_id, base_data, _origin, resolve_warns = resolve_t3_base(ctx, base_id, t3_pal)
        if res_id != base_id or resolve_warns:
            detail = resolve_warns[0] if resolve_warns else f"t3_base '{base_id}' could not be loaded"
            raise ConfigError(detail)
        render_t3(t3_pal, base_data, base_id)

        base_local = materialize_local(seed, local)
        new_local = with_updated_selection(base_local, t3_base=base_id)
        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)

        effective = resolve_effective(seed, new_local, catalog, local_exists=True)
        print(f"{_style('T3 UI base', _BOLD)} → {_style(base_id, _CYAN, _BOLD)}")
        _print_warnings(effective.warnings, indent="  ", home=ctx.home)
        results = apply_effective(ctx, effective, catalog, apps=["t3"])
        return _print_results(results, home=ctx.home, catalog=catalog, effective=effective)


def _cmd_pick(ctx: TargetContext, app: Optional[str], no_live: bool) -> int:
    from theme.picker import run_picker

    return run_picker(ctx, app=app, no_live=no_live)


# ─── Argument Parser ─────────────────────────────────────────────────────────

_HELP_EPILOG = f"""\
targets:
  {', '.join(VALID_APPS)}

how it works:
  1. Every app follows your Main theme, unless you give that app its own theme.
  2. Interactive `theme` and `theme set` only write `~/.config/dot/theme.toml` (never dirty Git).
  3. `themes/active.toml` is the repo starter seed for fresh machines (`theme seed` updates it).

examples:
  theme                              Open interactive switcher (↑/↓ palette, ←/→ app, Space select, Enter apply)
  theme pick --app t3                Open interactive switcher directly on the T3 Code tab
  theme list                         List all built-in and private palettes with color swatches
  theme status                       Show main theme, per-app exceptions, and sync state
  theme set dark-modern              Change the main theme (keeps existing app exceptions)
  theme set dark-modern --all        Change the main theme AND clear all app exceptions
  theme set classic --app shell      Keep shell on 'classic' while other apps follow main
  theme follow shell                 Make shell follow the main theme again
  theme follow --all                 Make every app follow the main theme
  theme reset                        Delete ~/.config/dot/theme.toml and follow repo seed
  theme seed monokai-pro             Update tracked themes/active.toml starter (repo palettes only)
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="theme",
        description="Unified cross-OS theme & palette switcher for terminal, editors, bat/delta, and T3 Code.",
        epilog=_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(
        dest="cmd",
        metavar="{pick,set,follow,reset,seed,apply,list,status,t3-base}",
    )

    p_pick = sub.add_parser("pick", help="Open interactive full-window theme switcher (default)")
    p_pick.add_argument("--app", choices=VALID_APPS, help="Open directly on one app's tab")
    p_pick.add_argument("--no-live", action="store_true", help="Disable live preview while browsing")

    p_set = sub.add_parser("set", help="Set main theme or give specific app(s) their own theme")
    p_set.add_argument("palette", help="Palette ID (run 'theme list' to see all)")
    p_set.add_argument("--app", action="append", metavar="APP[,APP...]", help="Apply only to specific app(s)")
    p_set.add_argument("--all", dest="all_apps", action="store_true", help="Set main theme and clear all exceptions")

    p_follow = sub.add_parser("follow", help="Make app(s) follow the main theme again")
    p_follow.add_argument("apps", nargs="*", metavar="APP", help="App name(s) to make follow main")
    p_follow.add_argument("--all", dest="all_apps", action="store_true", help="Make all apps follow main")

    sub.add_parser("reset", help="Remove ~/.config/dot/theme.toml and follow repo seed")

    p_seed = sub.add_parser("seed", help="Update tracked repo starter themes/active.toml (CLI-only)")
    p_seed.add_argument("palette", nargs="?", help="Repo palette ID for new machines")
    p_seed.add_argument("--from-local", action="store_true", help="Use this machine's current main theme")
    p_seed.add_argument("--t3-base", help="Set starter T3 UI base theme (in t3/themes/ or 'default')")

    p_apply = sub.add_parser("apply", help="Re-render generated theme files without changing config")
    p_apply.add_argument("--app", action="append", metavar="APP[,APP...]", help="Apply only specific app(s)")
    p_apply.add_argument("-v", "--verbose", action="store_true", help="Show per-target output file paths")

    p_list = sub.add_parser("list", help="List available built-in and private palettes")
    p_list.add_argument("--swatch", action="store_true", help="Show inline color swatches (default in a terminal)")
    p_list.add_argument("--no-swatch", action="store_true", help="Show plain text descriptions without swatches")

    sub.add_parser("status", help="Show main theme, per-app exceptions, T3 UI base, and diagnostics")

    p_t3 = sub.add_parser("t3-base", help="Set T3 Code UI base theme JSON (or 'default') locally")
    p_t3.add_argument("base", help="T3 theme ID in t3/themes/ or ~/.t3/userdata/themes/, or 'default'")

    return p


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    repo_root: Optional[str] = None,
    ctx: Optional[TargetContext] = None,
) -> int:
    if ctx is None:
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
            return _cmd_apply(
                ctx,
                apps=_parse_app_args(getattr(args, "app", None)),
                verbose=getattr(args, "verbose", False),
            )
        if cmd == "set":
            return _cmd_set(
                ctx,
                args.palette,
                apps=_parse_app_args(args.app),
                clear_all_exceptions=args.all_apps,
            )
        if cmd == "follow":
            return _cmd_follow(ctx, apps=_parse_app_args(args.apps), follow_all=args.all_apps)
        if cmd == "reset":
            return _cmd_reset(ctx)
        if cmd == "seed":
            return _cmd_seed(ctx, args.palette, from_local=args.from_local, t3_base=args.t3_base)
        if cmd == "t3-base":
            return _cmd_t3_base(ctx, args.base)
        if cmd == "pick":
            return _cmd_pick(ctx, app=getattr(args, "app", None), no_live=getattr(args, "no_live", False))
        parser.print_help()
        return 2
    except (ConfigError, PaletteError, RenderError, ThemeLockError, ThemeIOError) as exc:
        err_prefix = _style("error:", _RED, _BOLD, stream=sys.stderr)
        sys.stderr.write(f"{err_prefix} {exc}\n")
        return 1
