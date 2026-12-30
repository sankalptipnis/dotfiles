"""CLI entrypoint for standalone `bin/theme`."""

from __future__ import annotations

import argparse
import difflib
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from theme.actions import (
    apply_terminal_action,
    delete_look_action,
    follow_theme_action,
    save_look_action,
    set_dircolors_action,
    set_prompt_action,
    set_terminal_bg_action,
    set_theme_action,
    undo_theme_action,
)
from theme.config import (
    APP_GROUPS,
    DIRCOLOR_SEGMENT_IDS,
    DIRCOLOR_SEGMENTS,
    PROMPT_SEGMENT_IDS,
    PROMPT_SEGMENTS,
    PROMPT_TOKENS,
    UNMANAGED_VALUE,
    VALID_APP_SET,
    VALID_APPS,
    ConfigError,
    EffectiveSelection,
    SelectionDoc,
    adjust_terminal_bg,
    load_state,
    local_config_path,
    materialize_local,
    parse_prompt_style,
    reset_local_config,
    resolve_effective,
    resolve_prompt_token_hex,
    save_local_config,
    save_seed_config,
    shared_config_path,
    validate_palette_for_save,
    validate_t3_base_id,
    with_updated_selection,
)
from theme.history import push_history
from theme.io_safety import FileLock, ThemeIOError, ThemeLockError
from theme.output import BOLD as _BOLD
from theme.output import CYAN as _CYAN
from theme.output import DIM as _DIM
from theme.output import GREEN as _GREEN
from theme.output import RED as _RED
from theme.output import YELLOW as _YELLOW
from theme.output import format_palette_swatches as _format_palette_swatches
from theme.output import friendly_source as _friendly_source
from theme.output import print_results as _print_results
from theme.output import print_warnings as _print_warnings
from theme.output import short_path as _short_path
from theme.output import style as _style
from theme.output import use_color as _use_color
from theme.palettes import PaletteCatalog, PaletteError, lint_catalog, lint_palette
from theme.renderers import RenderError, render_t3
from theme.targets import (
    TargetContext,
    TargetResult,
    apply_effective,
    collect_status_diagnostics,
    explain_targets,
    is_repo_t3_base,
    plan_target_diffs,
    resolve_t3_base,
)


def _parse_app_args(raw_apps: Sequence[str] | None) -> tuple[str, ...] | None:
    """Parse repeatable and/or comma-separated app names and groups (`terminal`) in canonical order."""
    if not raw_apps:
        return None
    chosen: list[str] = []
    valid_choices = list(VALID_APPS) + sorted(APP_GROUPS.keys())
    for item in raw_apps:
        for part in item.split(","):
            name = part.strip().lower()
            if not name:
                continue
            if name in APP_GROUPS:
                for member in APP_GROUPS[name]:
                    if member not in chosen:
                        chosen.append(member)
                continue
            if name not in VALID_APP_SET:
                close = difflib.get_close_matches(name, valid_choices, n=2, cutoff=0.5)
                hint = f" — did you mean: {', '.join(close)}?" if close else ""
                raise ConfigError(
                    f"unknown app target '{name}'{hint} (valid: {', '.join(VALID_APPS)}; groups: {', '.join(sorted(APP_GROUPS))})"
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
        print()
        _render_group(f"Private palettes ({_short_path(ctx.xdg_config_home / 'dot' / 'palettes', ctx.home)})", priv_ids)
    if _use_color():
        print()
        print(_style("  * active main theme   •   run 'theme' to preview interactively, or 'theme set <id>'", _DIM))
    return 0


def _cmd_status(ctx: TargetContext) -> int:
    catalog, seed, _local, effective = _load_state(ctx)
    rows, warnings = collect_status_diagnostics(ctx, effective, catalog)

    def _pal_badge(pid: str | None) -> str:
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

    t3_pid = effective.per_app["t3"]
    t3_pal = catalog.palettes[t3_pid] if t3_pid in catalog.palettes else catalog.palettes[effective.main_palette]
    res_base_id, _base_data, origin, _bw = resolve_t3_base(ctx, effective.t3_base, t3_pal)
    t3_pad = "      " if _use_color() else ""
    print(f"  T3 UI   {t3_pad}{_style(res_base_id, _CYAN)}  {_style(f'({effective.t3_base_source}, {origin})', _DIM)}")
    if effective.terminal_look:
        print(f"  Look    {t3_pad}{_style(effective.terminal_look, _CYAN, _BOLD)}  {_style('(saved Terminal Look)', _DIM)}")
    if effective.prompt_overrides:
        ovr_keys = ", ".join(effective.prompt_overrides.keys())
        print(
            f"  Prompt  {t3_pad}{_style(f'{len(effective.prompt_overrides)} custom segment(s)', _YELLOW)}  "
            f"{_style(f'({ovr_keys})', _DIM)}"
        )
    else:
        print(f"  Prompt  {t3_pad}{_style('default', _DIM)}  {_style('(Starship)', _DIM)}")
    if effective.dircolor_overrides:
        dc_keys = ", ".join(effective.dircolor_overrides.keys())
        print(
            f"  Files   {t3_pad}{_style(f'{len(effective.dircolor_overrides)} custom category(s)', _YELLOW)}  "
            f"{_style(f'({dc_keys})', _DIM)}"
        )
    if effective.surface_overrides:
        sf_keys = ", ".join(effective.surface_overrides.keys())
        print(
            f"  Surface {t3_pad}{_style(f'{len(effective.surface_overrides)} custom slot(s)', _YELLOW)}  "
            f"{_style(f'({sf_keys})', _DIM)}"
        )
    if effective.terminal_bg_shift != 0:
        sh = effective.terminal_bg_shift
        sh_lbl = f"{sh}% darker" if sh < 0 else f"+{sh}% lighter"
        gh_pid = effective.per_app["ghostty"]
        gh_pal = catalog.palettes.get(gh_pid) or catalog.palettes[effective.main_palette]
        orig_bg = gh_pal.ui["bg"]
        adj = adjust_terminal_bg(orig_bg, sh)
        print(
            f"  Term BG {t3_pad}{_style(sh_lbl, _YELLOW)}  "
            f"{_style(f'({orig_bg} → {adj} on {gh_pal.id})', _DIM)}"
        )

    print()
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
        elif state == "unmanaged":
            st_col = _style("○ unmanaged", _DIM)
        elif state == "inactive":
            st_col = _style("! inactive", _YELLOW, _BOLD)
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
        print()
        print(_style("Notes", _BOLD))
        _print_warnings(warnings, indent="  ", home=ctx.home)
    return 0


def _emit_live_osc_if_tty(
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
    results: Sequence[TargetResult],
) -> None:
    """Emit OSC palette sequences to the current TTY after non-interactive CLI apply."""
    if not sys.stdout.isatty():
        return
    applied_apps = tuple(r.app for r in results if r.status == "applied")
    if not applied_apps:
        return
    from theme.picker import build_osc_palette_seq, detect_osc_mode

    mode = detect_osc_mode(os.environ, applied_apps)
    if mode == "none":
        return
    pal_id = effective.per_app["ghostty"] if mode == "ghostty" else effective.per_app["shell"]
    if pal_id not in catalog.palettes:
        return
    seq = build_osc_palette_seq(
        catalog.palettes[pal_id],
        mode,
        terminal_bg_shift=effective.terminal_bg_shift,
        surface_roles=effective.surface_roles,
    )
    if not seq:
        return
    try:
        sys.stdout.write(seq)
        sys.stdout.flush()
    except OSError:
        pass


def _cmd_apply(ctx: TargetContext, apps: tuple[str, ...] | None, *, verbose: bool = False) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, _seed, _local, effective = _load_state(ctx)
        _print_warnings(effective.warnings, home=ctx.home)
        scope_label = ", ".join(apps) if apps else f"all {len(VALID_APPS)} targets"
        print(_style(f"Applying theme ({scope_label})", _BOLD))
        results = apply_effective(ctx, effective, catalog, apps=apps)
        _emit_live_osc_if_tty(effective, catalog, results)
        return _print_results(results, home=ctx.home, catalog=catalog, effective=effective, verbose=verbose)


def _cmd_set(
    ctx: TargetContext,
    palette_id: str,
    apps: tuple[str, ...] | None,
    clear_all_exceptions: bool,
) -> int:
    outcome = set_theme_action(
        ctx,
        palette_id,
        apps=apps,
        clear_all_exceptions=clear_all_exceptions,
        label_prefix="set",
    )
    pal = outcome.catalog.get(palette_id)
    sw = (_format_palette_swatches(pal, compact=True) + " ") if (pal and _use_color()) else ""
    if apps is None:
        suffix = " (all apps)" if clear_all_exceptions else ""
        print(f"{_style('Main theme', _BOLD)} → {sw}{_style(palette_id, _BOLD)}{suffix}")
    elif palette_id == UNMANAGED_VALUE:
        print(f"{_style(', '.join(apps), _BOLD)} → {_style('App default (unmanaged)', _DIM)}")
    else:
        print(f"{_style(', '.join(apps), _BOLD)} → {sw}{_style(palette_id, _BOLD)}")

    _print_warnings(outcome.effective.warnings, indent="  ", home=ctx.home)
    _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
    return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)


def _cmd_follow(ctx: TargetContext, apps: tuple[str, ...] | None, follow_all: bool) -> int:
    outcome = follow_theme_action(ctx, apps=apps, follow_all=follow_all, label_prefix="follow")
    label = "all apps" if follow_all else ", ".join(apps or ())
    pal = outcome.catalog.palettes[outcome.effective.main_palette]
    sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
    print(f"{_style(label, _BOLD)} → follows main ({sw}{_style(outcome.effective.main_palette, _BOLD)})")
    _print_warnings(outcome.effective.warnings, indent="  ", home=ctx.home)
    _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
    return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)


def _cmd_reset(ctx: TargetContext) -> int:
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        _cat0, _seed0, local0, eff0 = _load_state(ctx)
        if eff0.local_exists and not local0.malformed:
            push_history(
                ctx.xdg_state_home,
                ctx.repo_root,
                local0,
                local_existed=True,
                label="reset",
            )
        removed = reset_local_config(ctx.xdg_config_home, ctx.repo_root)
        catalog, _seed, _local, effective = _load_state(ctx)
        lpath = _short_path(local_config_path(ctx.xdg_config_home), ctx.home)
        if removed:
            print(f"{_style('Reset to repo seed', _BOLD)} {_style(f'(removed {lpath})', _DIM)}")
        else:
            print(f"{_style('Already following repo seed', _DIM)} {_style(f'({lpath} not present)', _DIM)}")
        _print_warnings(effective.warnings, indent="  ", home=ctx.home)
        results = apply_effective(ctx, effective, catalog)
        _emit_live_osc_if_tty(effective, catalog, results)
        return _print_results(results, home=ctx.home, catalog=catalog, effective=effective)


def _cmd_seed(
    ctx: TargetContext,
    palette_id: str | None,
    *,
    from_local: bool,
    t3_base: str | None,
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

        new_seed = SelectionDoc(
            default=chosen_pal_id, t3_base=new_t3_base, terminal_look=seed.terminal_look
        )
        save_seed_config(ctx.repo_root, new_seed)

        sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
        seed_p = _short_path(shared_config_path(ctx.repo_root), ctx.home)
        print(f"{_style('Updated repo seed', _BOLD)} ({seed_p}) → {sw}{_style(chosen_pal_id, _BOLD)}")
        if effective.local_exists:
            print(_style("  note: this machine has a local ~/.config/dot/theme.toml (run 'theme reset' to match seed)", _DIM))
            return 0

        # No local override on this machine -> apply the new seed immediately (preserving seed terminal_look)
        seed_look = None
        if new_seed.terminal_look:
            from theme.looks import load_looks

            seed_look = load_looks(ctx.repo_root, ctx.xdg_config_home, catalog).get(new_seed.terminal_look)
        new_eff = resolve_effective(new_seed, SelectionDoc(), catalog, local_exists=False, seed_look=seed_look)
        results = apply_effective(ctx, new_eff, catalog)
        _emit_live_osc_if_tty(new_eff, catalog, results)
        return _print_results(results, home=ctx.home, catalog=catalog, effective=new_eff)


def _cmd_prompt(
    ctx: TargetContext,
    action: str | None,
    rest: Sequence[str],
) -> int:
    if not action or action == "show":
        catalog, _seed, _local, effective = _load_state(ctx)
        _print_warnings(effective.warnings, home=ctx.home)
        shell_pid = effective.per_app["shell"]
        pal = catalog.palettes.get(shell_pid) or catalog.palettes[effective.main_palette]
        print(f"{_style('Starship Prompt Colors', _BOLD)}  {_style(f'(palette: {pal.id})', _DIM)}")
        from theme.palettes import hex_to_rgb

        for seg_id, label in PROMPT_SEGMENTS:
            spec = effective.prompt_roles[seg_id]
            token, bold, dimmed = parse_prompt_style(spec)
            hx = resolve_prompt_token_hex(pal, token)
            is_custom = seg_id in effective.prompt_overrides
            if _use_color():
                r, g, b = hex_to_rgb(hx)
                sw = f"\x1b[48;2;{r};{g};{b}m  \x1b[0m"
                mods = ("1;" if bold else "") + ("2;" if dimmed else "")
                sample = f"\x1b[{mods}38;2;{r};{g};{b}m{spec:<20}\x1b[0m"
            else:
                sw = "  "
                sample = f"{spec:<20}"
            tag = _style("custom", _YELLOW) if is_custom else _style("default", _DIM)
            print(f"  {sw} {_style(f'{seg_id:<14}', _BOLD)} {label:<16} {sample} {_style(hx, _DIM)}  {tag}")
        print()
        tokens_txt = ", ".join(tid for tid, _l, _t in PROMPT_TOKENS)
        print(_style("  Set one: 'theme prompt set directory bold cyan'   •   Reset: 'theme prompt reset'", _DIM))
        print(_style(f"  Colors : {tokens_txt}", _DIM))
        return 0

    if action == "reset":
        outcome = set_prompt_action(ctx, reset=True, label_prefix="prompt")
        print(f"{_style('✓', _GREEN, _BOLD)} {outcome.message}")
        _print_warnings(outcome.warnings, indent="  ", home=ctx.home)
        _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
        return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)

    if action == "set":
        if len(rest) < 2:
            raise ConfigError(
                f"usage: theme prompt set <segment> [bold] [dimmed] <token> (segments: {', '.join(PROMPT_SEGMENT_IDS)})"
            )
        seg = rest[0]
        style_spec = " ".join(rest[1:])
        outcome = set_prompt_action(ctx, {seg: style_spec}, label_prefix="prompt")
        print(f"{_style('✓', _GREEN, _BOLD)} {outcome.message}")
        _print_warnings(outcome.warnings, indent="  ", home=ctx.home)
        _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
        return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)

    raise ConfigError(f"unknown prompt subcommand {action!r} (valid: show, set, reset)")


def _cmd_dircolors(
    ctx: TargetContext,
    action: str | None,
    rest: Sequence[str],
) -> int:
    if not action or action == "show":
        catalog, _seed, _local, effective = _load_state(ctx)
        _print_warnings(effective.warnings, home=ctx.home)
        shell_pid = effective.per_app["shell"]
        pal = catalog.palettes.get(shell_pid) or catalog.palettes[effective.main_palette]
        print(f"{_style('File & Directory Colors (LS_COLORS / eza)', _BOLD)}  {_style(f'(palette: {pal.id})', _DIM)}")
        from theme.palettes import hex_to_rgb

        for seg_id, label in DIRCOLOR_SEGMENTS:
            spec = effective.dircolor_roles[seg_id]
            token, bold, dimmed = parse_prompt_style(spec)
            hx = resolve_prompt_token_hex(pal, token)
            is_custom = seg_id in effective.dircolor_overrides
            if _use_color():
                r, g, b = hex_to_rgb(hx)
                sw = f"\x1b[48;2;{r};{g};{b}m  \x1b[0m"
                mods = ("1;" if bold else "") + ("2;" if dimmed else "")
                sample = f"\x1b[{mods}38;2;{r};{g};{b}m{spec:<20}\x1b[0m"
            else:
                sw = "  "
                sample = f"{spec:<20}"
            tag = _style("custom", _YELLOW) if is_custom else _style("default", _DIM)
            print(f"  {sw} {_style(f'{seg_id:<14}', _BOLD)} {label:<16} {sample} {_style(hx, _DIM)}  {tag}")
        print()
        tokens_txt = ", ".join(tid for tid, _l, _t in PROMPT_TOKENS)
        print(_style("  Set one: 'theme dircolors set dir bold cyan'   •   Reset: 'theme dircolors reset'", _DIM))
        print(_style(f"  Colors : {tokens_txt}", _DIM))
        return 0

    if action == "reset":
        outcome = set_dircolors_action(ctx, reset=True, label_prefix="dircolors")
        print(f"{_style('✓', _GREEN, _BOLD)} {outcome.message}")
        _print_warnings(outcome.warnings, indent="  ", home=ctx.home)
        _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
        return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)

    if action == "set":
        if len(rest) < 2:
            raise ConfigError(
                f"usage: theme dircolors set <category> [bold] [dimmed] <color> (categories: {', '.join(DIRCOLOR_SEGMENT_IDS)})"
            )
        seg = rest[0]
        style_spec = " ".join(rest[1:])
        outcome = set_dircolors_action(ctx, {seg: style_spec}, label_prefix="dircolors")
        print(f"{_style('✓', _GREEN, _BOLD)} {outcome.message}")
        _print_warnings(outcome.warnings, indent="  ", home=ctx.home)
        _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
        return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)

    raise ConfigError(f"unknown dircolors subcommand {action!r} (valid: show, set, reset)")


def _cmd_terminal_bg(ctx: TargetContext, value: str | None) -> int:
    if not value or value == "show":
        catalog, _seed, _local, effective = _load_state(ctx)
        _print_warnings(effective.warnings, home=ctx.home)
        sh = effective.terminal_bg_shift
        lbl = "default (0%)" if sh == 0 else (f"{sh}% darker" if sh < 0 else f"+{sh}% lighter")
        print(f"{_style('Terminal Background Shift', _BOLD)} → {_style(lbl, _CYAN, _BOLD)}")
        for app in ("ghostty", "zed", "vscode", "t3"):
            pid = effective.per_app[app]
            if pid not in catalog.palettes:
                continue
            pal = catalog.palettes[pid]
            orig = pal.ui["bg"]
            adj = adjust_terminal_bg(orig, sh)
            print(f"  {app:<8} {pid:<24} {orig} → {_style(adj, _BOLD)}")
        print(_style("  Set with: 'theme terminal-bg -40' (darker), 'theme terminal-bg +20' (lighter), or 'theme terminal-bg reset'", _DIM))
        return 0

    if value.strip().lower() == "reset":
        shift = 0
    else:
        raw = value.strip().rstrip("%")
        try:
            shift = int(raw)
        except ValueError as exc:
            raise ConfigError(
                f"invalid terminal-bg shift {value!r} — pass an integer from -100 to +100 or 'reset'"
            ) from exc

    outcome = set_terminal_bg_action(ctx, shift, label_prefix="terminal-bg")
    print(f"{_style('✓', _GREEN, _BOLD)} {outcome.message}")
    _print_warnings(outcome.warnings, indent="  ", home=ctx.home)
    _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
    return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)


def _cmd_look(
    ctx: TargetContext,
    action: str | None,
    target_id: str | None,
    *,
    name: str | None,
    description: str | None,
) -> int:
    from theme.looks import load_looks, slugify_look_name

    if not action or action == "list":
        catalog, _seed, _local, effective = _load_state(ctx)
        look_cat = load_looks(ctx.repo_root, ctx.xdg_config_home, catalog)
        _print_warnings(tuple(list(effective.warnings) + list(look_cat.warnings)), home=ctx.home)
        if not look_cat.looks:
            print(_style("No saved Terminal Looks yet. Run 'theme look save <name>' or open 'theme studio'.", _DIM))
            return 0
        print(_style(f"Terminal Looks ({len(look_cat.looks)})", _BOLD))
        for lid in look_cat.ordered_ids():
            lk = look_cat.looks[lid]
            pal = catalog.palettes[lk.palette]
            is_act = effective.terminal_look == lid
            marker = _style("*", _GREEN, _BOLD) if is_act else " "
            sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
            bg_note = f", bg {lk.bg_shift:+d}%" if lk.bg_shift else ""
            src_tag = _style(f"[{lk.source}]", _DIM)
            id_col = _style(f"{lid:<22}", _BOLD) if is_act else f"{lid:<22}"
            print(f" {marker} {id_col} {sw}{lk.name:<22} {_style(f'({lk.palette}{bg_note})', _DIM)} {src_tag}")
        print(_style("\n  Use: 'theme look use <id>'  •  Save current: 'theme look save <name>'  •  Delete: 'theme look delete <id>'", _DIM))
        return 0

    if action == "use":
        if not target_id:
            raise ConfigError("usage: theme look use <id>")
        outcome = apply_terminal_action(ctx, look_id=target_id, label_prefix="look")
        print(f"{_style('✓', _GREEN, _BOLD)} {outcome.message}")
        _print_warnings(outcome.warnings, indent="  ", home=ctx.home)
        _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
        return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)

    if action == "save":
        if not target_id:
            raise ConfigError("usage: theme look save <id-or-name> [--name 'Display Name']")
        lid = slugify_look_name(target_id)
        disp_name = name.strip() if (name and name.strip()) else target_id.strip()
        outcome = save_look_action(
            ctx,
            name=disp_name,
            look_id=lid,
            description=description or "",
            apply_now=True,
        )
        print(f"{_style('✓', _GREEN, _BOLD)} {outcome.message}")
        _print_warnings(outcome.warnings, indent="  ", home=ctx.home)
        _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
        return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)

    if action == "delete":
        if not target_id:
            raise ConfigError("usage: theme look delete <id>")
        outcome = delete_look_action(ctx, target_id)
        print(f"{_style('✓', _GREEN, _BOLD)} {outcome.message}")
        return 0

    raise ConfigError(f"unknown look subcommand {action!r} (valid: list, use, save, delete)")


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
        t3_pid = effective_cur.per_app["t3"]
        t3_pal = catalog.palettes[t3_pid] if t3_pid in catalog.palettes else catalog.palettes[effective_cur.main_palette]
        res_id, base_data, _origin, resolve_warns = resolve_t3_base(ctx, base_id, t3_pal)
        if res_id != base_id or resolve_warns:
            detail = resolve_warns[0] if resolve_warns else f"t3_base '{base_id}' could not be loaded"
            raise ConfigError(detail)
        render_t3(
            t3_pal,
            base_data,
            base_id,
            terminal_bg_shift=effective_cur.terminal_bg_shift,
            surface_roles=effective_cur.surface_roles,
        )

        push_history(
            ctx.xdg_state_home,
            ctx.repo_root,
            local,
            local_existed=effective_cur.local_exists,
            label=f"t3-base {base_id}",
        )
        base_local = materialize_local(seed, local, effective=effective_cur)
        new_local = with_updated_selection(base_local, t3_base=base_id)
        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)

        effective = resolve_effective(seed, new_local, catalog, local_exists=True)
        print(f"{_style('T3 UI base', _BOLD)} → {_style(base_id, _CYAN, _BOLD)}")
        _print_warnings(effective.warnings, indent="  ", home=ctx.home)
        results = apply_effective(ctx, effective, catalog, apps=["t3"])
        return _print_results(results, home=ctx.home, catalog=catalog, effective=effective)


def _cmd_pick(ctx: TargetContext, app: str | None, no_live: bool) -> int:
    from theme.picker import run_picker

    return run_picker(ctx, app=app, no_live=no_live)


def _cmd_verify(
    ctx: TargetContext,
    file_path: str | None,
    apps: tuple[str, ...] | None,
    *,
    with_t3: bool,
    t3_new: bool,
    clean_t3: bool,
) -> int:
    from theme.verify import run_verify

    return run_verify(
        ctx,
        file_path=Path(file_path) if file_path else None,
        apps=apps,
        with_t3=with_t3,
        t3_new=t3_new,
        clean_t3=clean_t3,
    )


def _cmd_lint(
    ctx: TargetContext,
    *,
    palette_ids: Sequence[str] | None,
    raw_ansi: bool,
    strict: bool,
) -> int:
    catalog, _seed, _local, effective = _load_state(ctx)
    _print_warnings(effective.warnings, home=ctx.home)

    if palette_ids:
        for pid in palette_ids:
            if pid not in catalog.palettes:
                raise PaletteError(f"unknown palette '{pid}' (run 'theme list' to see available palettes)")
        ids = list(palette_ids)
    else:
        ids = list(catalog.ordered_ids())

    results = lint_catalog(catalog, palette_ids=ids, use_terminal=not raw_ansi)
    mode_lbl = "raw [ansi]" if raw_ansi else "effective [terminal]/[ansi]"
    print(_style(f"Palette ANSI lint ({mode_lbl})", _BOLD))

    err_count = 0
    warn_count = 0
    for pid in ids:
        pal = catalog.palettes[pid]
        issues = results[pid]
        tag = _style(" [terminal]", _CYAN) if (pal.has_terminal_overrides and not raw_ansi) else ""
        if not issues:
            print(f"  {_style('✓', _GREEN)} {pid:<28} {_style('clean', _GREEN)}{tag}")
            continue
        has_err = any(i.severity == "error" for i in issues)
        icon = _style("✗", _RED, _BOLD) if has_err else _style("!", _YELLOW, _BOLD)
        print(f"  {icon} {pid:<28} {len(issues)} issue(s){tag}")
        for issue in issues:
            if issue.severity == "error":
                err_count += 1
                col = _RED
            else:
                warn_count += 1
                col = _YELLOW
            print(f"      {_style(issue.severity, col)} [{issue.code}] {issue.message}")

    # Also check effective mixed pairs: embedded terminals (vscode, zed, t3) pair host bg with shell ANSI
    if not palette_ids:
        shell_pid = effective.per_app["shell"]
        if shell_pid in catalog.palettes:
            shell_pal = catalog.palettes[shell_pid]
            pair_issues = []
            for host_app in ("vscode", "zed", "t3"):
                host_pid = effective.per_app[host_app]
                if host_pid == shell_pid or host_pid not in catalog.palettes:
                    continue
                host_pal = catalog.palettes[host_pid]
                eff_host_bg = adjust_terminal_bg(host_pal.ui["bg"], effective.terminal_bg_shift)
                p_issues = lint_palette(
                    shell_pal,
                    bg_override=eff_host_bg,
                    use_terminal=not raw_ansi,
                )
                pair_issues.append((host_app, host_pid, shell_pid, p_issues))
            if pair_issues:
                print()
                print(_style("Embedded terminal pairs (shell ANSI × host bg)", _BOLD))
                for host_app, host_pid, sh_pid, p_issues in pair_issues:
                    pair_lbl = f"{host_app}({host_pid}) + shell({sh_pid})"
                    if not p_issues:
                        print(f"  {_style('✓', _GREEN)} {pair_lbl:<44} {_style('clean', _GREEN)}")
                    else:
                        has_err = any(i.severity == "error" for i in p_issues)
                        icon = _style("✗", _RED, _BOLD) if has_err else _style("!", _YELLOW, _BOLD)
                        print(f"  {icon} {pair_lbl:<44} {len(p_issues)} issue(s)")
                        for issue in p_issues:
                            if issue.severity == "error":
                                err_count += 1
                                col = _RED
                            else:
                                warn_count += 1
                                col = _YELLOW
                            print(f"      {_style(issue.severity, col)} [{issue.code}] {issue.message}")

    print()
    if err_count == 0 and warn_count == 0:
        print(_style(f"All {len(ids)} palette(s) passed ANSI contrast & hue checks.", _GREEN, _BOLD))
        return 0
    summary = f"{err_count} error(s), {warn_count} warning(s)"
    print(_style(summary, _RED if err_count else _YELLOW, _BOLD))
    if err_count > 0 or (strict and warn_count > 0):
        return 1
    return 0


def _cmd_undo(ctx: TargetContext) -> int:
    outcome = undo_theme_action(ctx)
    if outcome.noop:
        print(_style("Nothing to undo (history is empty).", _DIM))
        return 0
    pal = outcome.catalog.palettes[outcome.effective.main_palette]
    sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
    print(f"{_style(outcome.message, _BOLD)}" + (f"  {sw}" if sw else ""))
    _print_warnings(outcome.effective.warnings, indent="  ", home=ctx.home)
    _emit_live_osc_if_tty(outcome.effective, outcome.catalog, outcome.results)
    return _print_results(outcome.results, home=ctx.home, catalog=outcome.catalog, effective=outcome.effective)


def _cmd_diff(ctx: TargetContext, apps: tuple[str, ...] | None) -> int:
    catalog, _seed, _local, effective = _load_state(ctx)
    _print_warnings(effective.warnings, home=ctx.home)
    items = plan_target_diffs(ctx, effective, catalog, apps=apps)
    print(_style("Theme dry-run diff", _BOLD))
    changes = 0
    errors = 0
    for it in items:
        p_txt = _short_path(it.path, ctx.home) if it.path else it.detail
        if it.action == "create":
            changes += 1
            sym = _style("+", _GREEN, _BOLD)
            tag = _style("create   ", _GREEN)
        elif it.action == "update":
            changes += 1
            sym = _style("~", _YELLOW, _BOLD)
            tag = _style("update   ", _YELLOW)
        elif it.action == "remove":
            changes += 1
            sym = _style("-", _RED, _BOLD)
            tag = _style("remove   ", _RED)
        elif it.action == "error":
            errors += 1
            sym = _style("✗", _RED, _BOLD)
            tag = _style("error    ", _RED, _BOLD)
        elif it.action == "skipped":
            sym = _style("·", _DIM)
            tag = _style("skipped  ", _DIM)
        else:
            sym = _style("✓", _GREEN)
            tag = _style("unchanged", _DIM)
        print(f"  {sym} {it.app:<8} {it.palette_id:<24} {tag}  {_style(p_txt, _DIM)}")
    print()
    if errors:
        print(_style(f"{changes} pending change(s), {errors} error(s).", _RED, _BOLD))
        return 1
    if changes == 0:
        print(_style("Already synced — 0 file changes needed.", _GREEN))
    else:
        print(_style(f"{changes} pending file change(s) (run 'theme apply' to converge).", _YELLOW, _BOLD))
    return 0


def _cmd_explain(ctx: TargetContext, apps: tuple[str, ...] | None) -> int:
    catalog, _seed, _local, effective = _load_state(ctx)
    _print_warnings(effective.warnings, home=ctx.home)
    exps = explain_targets(ctx, effective, catalog, apps=apps)
    print(_style("Theme provenance & artifacts", _BOLD))
    for ex in exps:
        pal = catalog.get(ex.palette_id)
        sw = (_format_palette_swatches(pal, compact=True) + " ") if (pal and _use_color()) else ""
        src_lbl = _friendly_source(ex.source)
        term_tag = _style(" [terminal]", _CYAN) if ex.uses_terminal_overrides else ""
        print(f"  {_style(f'{ex.app:<8}', _BOLD)} {sw}{_style(ex.palette_id, _BOLD)}  ({_style(src_lbl, _DIM)}, {ex.state}){term_tag}")
        if ex.paths:
            joined = ", ".join(_short_path(p, ctx.home) for p in ex.paths)
            print(f"      {_style('files:', _DIM)} {joined}")
        if ex.embedded_shell_pair:
            print(f"      {_style('term :', _DIM)} {ex.embedded_shell_pair}")
        if ex.inactive_reason:
            print(f"      {_style('note :', _YELLOW)} {ex.inactive_reason}")
    return 0


def _cmd_import(
    ctx: TargetContext,
    *,
    source_path: str,
    palette_id: str | None,
    name: str | None,
    force: bool,
    dry_run: bool,
) -> int:
    from theme.importer import ImportError_, import_palette_file

    try:
        pal, dest, fmt, issues = import_palette_file(
            Path(source_path).expanduser(),
            xdg_config_home=ctx.xdg_config_home,
            repo_root=ctx.repo_root,
            palette_id=palette_id,
            name=name,
            force=force,
            dry_run=dry_run,
        )
    except ImportError_ as exc:
        raise ConfigError(str(exc)) from exc

    sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
    action = "Validated (dry-run)" if dry_run else "Imported"
    print(f"{_style('✓', _GREEN, _BOLD)} {action} {sw}{_style(pal.id, _BOLD)} ({pal.name}) from {fmt}")
    print(f"  {_style('path:', _DIM)} {_short_path(dest, ctx.home)}")
    if not issues:
        print(f"  {_style('lint:', _GREEN)} clean (all ANSI contrast & hue checks passed)")
    else:
        print(f"  {_style('lint:', _YELLOW)} {len(issues)} issue(s) — consider adding a [terminal] table:")
        for issue in issues:
            col = _RED if issue.severity == "error" else _YELLOW
            print(f"      {_style(issue.severity, col)} [{issue.code}] {issue.message}")
    if not dry_run:
        print(_style(f"  run 'theme set {pal.id}' or 'theme' to try it out", _DIM))
    return 0


def _cmd_index(
    ctx: TargetContext,
    *,
    out_path: str | None,
    theme_id: str | None,
    no_open: bool,
    public_only: bool,
    include_private: bool,
    live: bool = False,
    port: int = 0,
) -> int:
    if live:
        from theme.studio import run_studio

        return run_studio(
            ctx,
            port=port,
            theme_id=theme_id,
            open_browser=not no_open,
            public_only=public_only,
        )

    from theme.gallery import run_index

    return run_index(
        ctx,
        out_path=Path(out_path) if out_path else None,
        theme_id=theme_id,
        open_browser=not no_open,
        public_only=public_only,
        include_private=include_private,
    )


# ─── Argument Parser ─────────────────────────────────────────────────────────

def _has_local_gui(
    env: dict[str, str] | os._Environ[str] | None = None,
    platform: str | None = None,
) -> bool:
    """Return True when a local browser GUI is available (not over SSH or headless Linux)."""
    env_map = os.environ if env is None else env
    if env_map.get("SSH_CONNECTION") or env_map.get("SSH_CLIENT") or env_map.get("SSH_TTY"):
        return False
    plat = sys.platform if platform is None else platform
    if plat == "darwin":
        return True
    if plat.startswith("linux"):
        return bool(env_map.get("DISPLAY") or env_map.get("WAYLAND_DISPLAY"))
    return False


def _format_main_help() -> str:
    def _row(left: str, right: str, *, width: int = 32, color: str = _CYAN) -> str:
        return f"  {_style(f'{left:<{width}}', color)} {_style(right, _DIM)}"

    app_list = _style(", ", _DIM).join(_style(a, _CYAN) for a in VALID_APPS)
    group_lines = [
        f"  {_style(f'{g:<10}', _CYAN)} {_style(', '.join(members) + f' (group shorthand for `--app {g}`)', _DIM)}"
        for g, members in sorted(APP_GROUPS.items())
    ]

    lines = [
        _style("Usage:", _BOLD),
        f"  {_style('theme', _BOLD)}                            {_style('Open Theme Studio in browser (or TUI over SSH)', _DIM)}",
        f"  {_style('theme', _BOLD)} {_style('<command>', _CYAN)} {_style('[options]', _YELLOW)}        {_style('Run a subcommand below', _DIM)}",
        "",
        _style("Unified cross-OS theme & palette switcher for terminal, editors, bat/delta & T3 Code.", _DIM),
        "",
        _style("Switch & Inspect:", _BOLD),
        _row("studio [--theme ID]", "Launch live localhost Theme Studio workbench (default locally)"),
        _row("tui [--app APP|looks]", "Open interactive full-window terminal TUI (default over SSH)"),
        _row("status", "Show main theme, per-app exceptions & sync state"),
        _row("list [--no-swatch]", "List built-in & private palettes with color swatches"),
        _row("set <palette> [--app APP]", "Set main theme, or pin app(s) (`--all` clears pins)"),
        _row("follow [apps... | --all]", "Make pinned app(s) follow the main theme again"),
        _row("undo", "Revert the previous theme change from local history"),
        _row("reset", "Delete ~/.config/dot/theme.toml and follow repo seed"),
        "",
        _style("Customize Terminal & UI:", _BOLD),
        _row("look [list|use|save|delete]", "Manage Terminal Looks (palette+surface+prompt+files)"),
        _row("prompt [show|set|reset]", "Customize Starship prompt segment colors"),
        _row("dircolors [show|set|reset]", "Customize ls/eza file & directory colors"),
        _row("terminal-bg [SHIFT|show|reset]", "Shift terminal background darker (-100..0) or lighter (+100)"),
        _row("t3-base <id|default>", "Set T3 Code UI base theme JSON locally"),
        "",
        _style("Apply, Verify & Maintain:", _BOLD),
        _row("apply [--app APP] [-v]", "Re-render generated theme files without changing config"),
        _row("diff [--app APP]", "Dry-run preview of files `theme apply` would change"),
        _row("explain [--app APP]", "Show per-app palette provenance & output file paths"),
        _row("verify [--with-t3|--clean-t3]", "Open showcase file across installed apps"),
        _row("index [--out PATH] [--live]", "Generate self-contained HTML gallery (9 langs + Shell)"),
        _row("lint [--strict] [--raw-ansi]", "Audit ANSI contrast (WCAG), brights & blue hue"),
        _row("import <file> [--id SLUG]", "Import VS Code, iTerm2, Ghostty or Zed theme privately"),
        _row("seed [palette | --from-local]", "Update tracked themes/active.toml starter for new machines"),
        "",
        _style("Targets:", _BOLD),
        *group_lines,
        "",
        f"  {_style('Or any individual app (`--app`):', _DIM)}",
        f"  {app_list}",
        "",
        _style("How It Works:", _BOLD),
        f"  {_style('1.', _CYAN)} {_style('Every app follows Main unless pinned (`--app`) or using a Terminal Look (`theme look`).', _DIM)}",
        f"  {_style('2.', _CYAN)} {_style('`theme` and `theme set` only write `~/.config/dot/theme.toml` (never dirty Git).', _DIM)}",
        f"  {_style('3.', _CYAN)} {_style('`themes/active.toml` is the repo starter seed for fresh machines (`theme seed`).', _DIM)}",
        "",
        _style("Examples:", _BOLD),
        _row("theme", "Open Theme Studio locally, or terminal TUI over SSH", color=_GREEN),
        _row("theme tui", "Force interactive terminal TUI (Main, Looks & per-app tabs)", color=_GREEN),
        _row("theme tui --app looks", "Open terminal TUI directly on the Terminal Looks tab", color=_GREEN),
        _row("theme status", "Show main theme, per-app pins & sync state", color=_GREEN),
        _row("theme list", "Browse all palettes with inline color swatches", color=_GREEN),
        _row("theme set dark-modern", "Change main theme (keeps existing app pins)", color=_GREEN),
        _row("theme set dark-modern --all", "Change main theme and clear all app pins", color=_GREEN),
        _row("theme set velvet-dream --app t3", "Pin T3 Code while other apps follow main", color=_GREEN),
        _row("theme follow --all", "Make every app follow the main theme again", color=_GREEN),
        _row("theme verify", "Open showcase in Sublime, VS Code, Zed & Ghostty", color=_GREEN),
        "",
        _style("Use `theme <command> -h` for full options on any command.", _DIM),
    ]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="theme",
        description="Unified cross-OS theme & palette switcher for terminal, editors, bat/delta, and T3 Code.",
    )
    sub = p.add_subparsers(
        dest="cmd",
        title="commands",
        metavar="<command>",
    )

    p_tui = sub.add_parser(
        "tui",
        aliases=["pick"],
        help="Open interactive full-window terminal TUI switcher (default over SSH)",
    )
    p_tui.add_argument(
        "--app",
        type=str.lower,
        choices=(*VALID_APPS, "looks", "terminal"),
        help="Open directly on one editor tab or 'looks' (terminal)",
    )
    p_tui.add_argument("--no-live", action="store_true", help="Disable live preview while browsing")

    p_set = sub.add_parser("set", help="Set main theme or give specific app(s) their own theme")
    p_set.add_argument("palette", help="Palette ID (run 'theme list' to see all; or 'default' with --app to unmanage)")
    p_set.add_argument("--app", action="append", metavar="APP[,APP...]", help="Apply only to specific app(s) or group ('terminal')")
    p_set.add_argument("--all", dest="all_apps", action="store_true", help="Set main theme and clear all exceptions")

    p_follow = sub.add_parser("follow", help="Make app(s) follow the main theme again")
    p_follow.add_argument("apps", nargs="*", metavar="APP", help="App name(s) or group ('terminal') to make follow main")
    p_follow.add_argument("--all", dest="all_apps", action="store_true", help="Make all apps follow main")

    sub.add_parser("undo", help="Revert the previous theme change from local history")

    sub.add_parser("reset", help="Remove ~/.config/dot/theme.toml and follow repo seed")

    p_seed = sub.add_parser("seed", help="Update tracked repo starter themes/active.toml (CLI-only)")
    p_seed.add_argument("palette", nargs="?", help="Repo palette ID for new machines")
    p_seed.add_argument("--from-local", action="store_true", help="Use this machine's current main theme")
    p_seed.add_argument("--t3-base", help="Set starter T3 UI base theme (in t3/themes/ or 'default')")

    p_apply = sub.add_parser("apply", help="Re-render generated theme files without changing config")
    p_apply.add_argument("--app", action="append", metavar="APP[,APP...]", help="Apply only specific app(s) or group ('terminal')")
    p_apply.add_argument("-v", "--verbose", action="store_true", help="Show per-target output file paths")

    p_diff = sub.add_parser("diff", help="Dry-run preview of files that 'theme apply' would create, update, or remove")
    p_diff.add_argument("--app", action="append", metavar="APP[,APP...]", help="Limit diff to specific app(s) or group ('terminal')")

    p_explain = sub.add_parser("explain", help="Show per-app palette provenance, artifact paths, and embedded-terminal pairs")
    p_explain.add_argument("--app", action="append", metavar="APP[,APP...]", help="Limit explain to specific app(s) or group ('terminal')")

    p_list = sub.add_parser("list", help="List available built-in and private palettes")
    p_list.add_argument("--swatch", action="store_true", help="Show inline color swatches (default in a terminal)")
    p_list.add_argument("--no-swatch", action="store_true", help="Show plain text descriptions without swatches")

    sub.add_parser("status", help="Show main theme, per-app exceptions, T3 UI base, and diagnostics")

    p_lint = sub.add_parser(
        "lint",
        aliases=["audit"],
        help="Audit ANSI contrast (WCAG), bright distinctness, blue hue, and embedded terminal pairs",
    )
    p_lint.add_argument("--palette", action="append", metavar="ID", help="Lint only specific palette ID(s)")
    p_lint.add_argument("--raw-ansi", action="store_true", help="Audit raw upstream [ansi] ignoring [terminal] overrides")
    p_lint.add_argument("--strict", action="store_true", help="Exit non-zero on warnings as well as errors")

    p_import = sub.add_parser(
        "import",
        help="Import a VS Code JSON, iTerm2 .itermcolors, Ghostty, or Zed theme into ~/.config/dot/palettes/",
    )
    p_import.add_argument("file", help="Path to source theme file (.json, .itermcolors, Ghostty config)")
    p_import.add_argument("--id", dest="palette_id", help="Palette slug ID (defaults to slugified theme name)")
    p_import.add_argument("--name", help="Display name override")
    p_import.add_argument("--force", action="store_true", help="Overwrite an existing private palette with the same ID")
    p_import.add_argument("--dry-run", action="store_true", help="Validate and lint without writing to disk")

    p_verify = sub.add_parser(
        "verify",
        help="Open showcase file in new windows across installed apps (pass --with-t3 for T3 sandbox)",
    )
    p_verify.add_argument("file", nargs="?", help="Optional file to open (defaults to themes/showcase.py)")
    p_verify.add_argument("--app", action="append", metavar="APP[,APP...]", help="Verify only specific app(s)")
    p_verify.add_argument("--with-t3", action="store_true", help="Include agent-backed T3 Code sandbox verification")
    p_verify.add_argument("--t3-new", action="store_true", help="Start a fresh 'Theme verify' thread in T3 sandbox (implies --with-t3)")
    p_verify.add_argument("--clean-t3", action="store_true", help="Remove the T3 Code 'sandbox' project and threads")

    p_index = sub.add_parser(
        "index",
        help="Generate self-contained HTML gallery comparing all themes across 9 languages + Shell (or --live studio)",
    )
    p_index.add_argument("--out", metavar="PATH", help="Output HTML path (defaults to ~/.local/state/dot/theme-index.html)")
    p_index.add_argument("--theme", metavar="ID", help="Pre-select a specific palette ID (defaults to active main)")
    p_index.add_argument("--no-open", action="store_true", help="Write HTML file (or start studio) without opening a browser")
    p_index.add_argument("--public", action="store_true", help="Exclude private palettes (~/.config/dot/palettes/) from output HTML")
    p_index.add_argument("--include-private", action="store_true", help="Allow embedding private palettes when --out writes outside state dir")
    p_index.add_argument("--live", action="store_true", help="Serve live localhost Theme Studio workbench with 1-click Apply/Pin/Undo")
    p_index.add_argument("--port", type=int, default=0, help="Port for --live studio server (default: ephemeral free port)")

    p_studio = sub.add_parser(
        "studio",
        help="Launch ephemeral localhost Theme Studio workbench (alias for 'theme index --live')",
    )
    p_studio.add_argument("--theme", metavar="ID", help="Pre-select a specific palette ID")
    p_studio.add_argument("--port", type=int, default=0, help="Port to bind on 127.0.0.1 (default: ephemeral free port)")
    p_studio.add_argument("--no-open", action="store_true", help="Start server without opening browser")
    p_studio.add_argument("--public", action="store_true", help="Exclude private palettes")

    p_prompt = sub.add_parser(
        "prompt",
        help="Show or customize Starship prompt segment colors (saved locally in theme.toml)",
    )
    p_prompt.add_argument(
        "prompt_action",
        nargs="?",
        choices=("show", "set", "reset"),
        help="Action: show (default), set <segment> <style>, or reset",
    )
    p_prompt.add_argument("prompt_args", nargs="*", help="Arguments for 'set'")

    p_dc = sub.add_parser(
        "dircolors",
        help="Show or customize ls/eza file & directory colors (saved locally in theme.toml)",
    )
    p_dc.add_argument(
        "dc_action",
        nargs="?",
        choices=("show", "set", "reset"),
        help="Action: show (default), set <category> <style>, or reset",
    )
    p_dc.add_argument("dc_args", nargs="*", help="Arguments for 'set'")

    p_tbg = sub.add_parser(
        "terminal-bg",
        help="Shift terminal background darker (-100..0) or lighter (0..+100) across Ghostty, Zed, VS Code & T3",
    )
    p_tbg.add_argument(
        "shift",
        nargs="?",
        help="Integer shift from -100 to +100 (e.g. -50, +20), 'show', or 'reset'",
    )

    p_look = sub.add_parser(
        "look",
        help="List, apply, save, or delete bundled Terminal Looks (palette + surface + prompt + dircolors)",
    )
    p_look.add_argument(
        "look_action",
        nargs="?",
        choices=("list", "use", "save", "delete"),
        help="Action: list (default), use <id>, save <id>, or delete <id>",
    )
    p_look.add_argument("look_target", nargs="?", help="Look ID (or display name for 'save')")
    p_look.add_argument("--name", help="Display name when saving a look")
    p_look.add_argument("--description", help="Short description when saving a look")

    p_t3 = sub.add_parser("t3-base", help="Set T3 Code UI base theme JSON (or 'default') locally")
    p_t3.add_argument("base", help="T3 theme ID in t3/themes/ or ~/.t3/userdata/themes/, or 'default'")

    return p


def main(
    argv: Sequence[str] | None = None,
    *,
    repo_root: str | None = None,
    ctx: TargetContext | None = None,
) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv in (["-h"], ["--help"]):
        print(_format_main_help())
        return 0

    if ctx is None:
        root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
        ctx = TargetContext.from_env(root)
    # Allow `theme terminal-bg -40%` (argparse only auto-recognizes bare `-40`, not `-40%`)
    if len(raw_argv) == 2 and raw_argv[0] == "terminal-bg" and raw_argv[1].startswith("-") and raw_argv[1].endswith("%"):
        raw_argv = [raw_argv[0], "--", raw_argv[1]]
    parser = build_parser()
    args = parser.parse_args(raw_argv)

    cmd = args.cmd or ("studio" if _has_local_gui() else "tui")
    try:
        if cmd == "list":
            no_sw = getattr(args, "no_swatch", False)
            req_sw = getattr(args, "swatch", False)
            show_swatch = False if no_sw else (True if req_sw else _use_color())
            return _cmd_list(ctx, show_swatch=show_swatch)
        if cmd == "status":
            return _cmd_status(ctx)
        if cmd in ("lint", "audit"):
            return _cmd_lint(
                ctx,
                palette_ids=args.palette,
                raw_ansi=args.raw_ansi,
                strict=args.strict,
            )
        if cmd == "verify":
            return _cmd_verify(
                ctx,
                file_path=args.file,
                apps=_parse_app_args(args.app),
                with_t3=args.with_t3,
                t3_new=args.t3_new,
                clean_t3=args.clean_t3,
            )
        if cmd == "index":
            return _cmd_index(
                ctx,
                out_path=args.out,
                theme_id=args.theme,
                no_open=args.no_open,
                public_only=args.public,
                include_private=args.include_private,
                live=args.live,
                port=args.port,
            )
        if cmd == "studio":
            return _cmd_index(
                ctx,
                out_path=None,
                theme_id=getattr(args, "theme", None),
                no_open=getattr(args, "no_open", False),
                public_only=getattr(args, "public", False),
                include_private=False,
                live=True,
                port=getattr(args, "port", 0),
            )
        if cmd == "apply":
            return _cmd_apply(
                ctx,
                apps=_parse_app_args(getattr(args, "app", None)),
                verbose=getattr(args, "verbose", False),
            )
        if cmd == "diff":
            return _cmd_diff(ctx, apps=_parse_app_args(getattr(args, "app", None)))
        if cmd == "explain":
            return _cmd_explain(ctx, apps=_parse_app_args(getattr(args, "app", None)))
        if cmd == "undo":
            return _cmd_undo(ctx)
        if cmd == "import":
            return _cmd_import(
                ctx,
                source_path=args.file,
                palette_id=args.palette_id,
                name=args.name,
                force=args.force,
                dry_run=args.dry_run,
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
        if cmd == "prompt":
            return _cmd_prompt(ctx, args.prompt_action, args.prompt_args)
        if cmd == "dircolors":
            return _cmd_dircolors(ctx, args.dc_action, args.dc_args)
        if cmd == "look":
            return _cmd_look(
                ctx,
                args.look_action,
                args.look_target,
                name=args.name,
                description=args.description,
            )
        if cmd == "terminal-bg":
            return _cmd_terminal_bg(ctx, args.shift)
        if cmd == "t3-base":
            return _cmd_t3_base(ctx, args.base)
        if cmd in ("tui", "pick"):
            return _cmd_pick(ctx, app=getattr(args, "app", None), no_live=getattr(args, "no_live", False))
        parser.print_help()
        return 2
    except (ConfigError, PaletteError, RenderError, ThemeLockError, ThemeIOError) as exc:
        err_prefix = _style("error:", _RED, _BOLD, stream=sys.stderr)
        sys.stderr.write(f"{err_prefix} {exc}\n")
        return 1
