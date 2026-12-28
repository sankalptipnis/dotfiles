"""Unified, transaction-safe theme mutation service shared by CLI and Theme Studio.

Centralizes FileLock acquisition, input validation before history mutation,
peek-then-consume undo safety, retry-without-history-pollution, structured
per-app outcomes, and complete public-mode redaction so CLI and Studio never drift.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from theme.config import (
    APP_GROUPS,
    DIRCOLOR_PRESET_MAP,
    DIRCOLOR_SEGMENT_IDS,
    DIRCOLOR_SEGMENT_SET,
    PROMPT_PRESET_MAP,
    PROMPT_SEGMENT_IDS,
    PROMPT_SEGMENT_SET,
    SURFACE_SEGMENT_SET,
    UNMANAGED_VALUE,
    VALID_APP_SET,
    VALID_APPS,
    ConfigError,
    EffectiveSelection,
    SelectionDoc,
    load_state,
    local_config_path,
    materialize_local,
    normalize_prompt_style,
    normalize_surface_token,
    peek_history,
    pop_history,
    push_history,
    reset_local_config,
    resolve_effective,
    save_local_config,
    snapshot_to_doc,
    validate_palette_for_save,
    validate_terminal_bg_shift,
    with_updated_selection,
)
from theme.io_safety import FileLock
from theme.looks import (
    delete_private_look,
    load_looks,
    save_private_look,
    slugify_look_name,
)
from theme.output import short_path
from theme.palettes import PaletteCatalog
from theme.targets import (
    TargetContext,
    TargetResult,
    apply_effective,
    detect_inactive_apps,
    detect_installed_apps,
)


@dataclass(frozen=True)
class ActionOutcome:
    ok: bool
    message: str
    effective: EffectiveSelection
    catalog: PaletteCatalog
    results: tuple[TargetResult, ...]
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    hints: tuple[str, ...]
    attention: tuple[dict[str, str], ...]
    failed_apps: tuple[str, ...]
    changed_apps: tuple[str, ...]
    noop: bool = False


def _redact_id(pid: str, catalog: PaletteCatalog, *, public_only: bool) -> str:
    if not public_only or pid == UNMANAGED_VALUE or not pid:
        return pid
    if pid not in catalog.repo_ids:
        return "(private)"
    pal = catalog.get(pid)
    if pal is not None and pal.source != "repo":
        return "(private)"
    return pid


def _redact_text(
    text: str,
    catalog: PaletteCatalog,
    *,
    public_only: bool,
    extra_secrets: Sequence[str] = (),
) -> str:
    if not public_only or not text:
        return text
    import re as _re

    out = _re.sub(r"[^\s'\"]*/dot/(?:palettes|looks)/[^\s'\"]+", "(private-path)", text)
    tokens = list(catalog.private_ids) + [s for s in extra_secrets if s]
    for tok in sorted(set(tokens), key=len, reverse=True):
        out = _re.sub(rf"(?<![A-Za-z0-9_-]){_re.escape(tok)}(?![A-Za-z0-9_-])", "(private)", out)
    return out


def build_state_payload(
    ctx: TargetContext,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
    *,
    public_only: bool = False,
) -> dict[str, Any]:
    """Build a JSON-serializable state snapshot respecting public-mode privacy."""
    installed = detect_installed_apps(ctx)
    raw_inactive = detect_inactive_apps(
        ctx,
        installed=installed,
        unmanaged=effective.unmanaged_apps(),
    )

    exceptions_safe = {
        a: _redact_id(v, catalog, public_only=public_only) for a, v in effective.exceptions.items()
    }
    per_app_safe = {
        a: _redact_id(v, catalog, public_only=public_only) for a, v in effective.per_app.items()
    }

    look_cat = load_looks(ctx.repo_root, ctx.xdg_config_home, catalog)
    priv_look_secrets = [
        tok
        for lid in look_cat.private_ids
        for tok in (lid, look_cat.looks[lid].name)
        if lid in look_cat.looks
    ]
    inactive = (
        {
            a: _redact_text(msg, catalog, public_only=True, extra_secrets=priv_look_secrets)
            for a, msg in raw_inactive.items()
        }
        if public_only
        else raw_inactive
    )
    visible_looks = []
    for lid in look_cat.ordered_ids():
        lk = look_cat.looks[lid]
        if public_only and (lk.source != "repo" or catalog.palettes[lk.palette].source != "repo"):
            continue
        visible_looks.append(lk.to_payload(catalog.palettes[lk.palette]))

    active_look = effective.terminal_look
    if active_look and public_only:
        lk_obj = look_cat.get(active_look)
        if lk_obj is None or lk_obj.source != "repo" or catalog.palettes[lk_obj.palette].source != "repo":
            active_look = "(private)"

    hist_entries = peek_history(ctx.xdg_state_home)
    last_undo = ""
    if hist_entries and not public_only:
        raw_lbl = str(hist_entries[-1].get("label") or "").strip()
        last_undo = _redact_text(raw_lbl, catalog, public_only=public_only)

    return {
        "main": _redact_id(effective.main_palette, catalog, public_only=public_only),
        "exceptions": exceptions_safe,
        "perApp": per_app_safe,
        "perAppSource": dict(effective.per_app_source),
        "installed": installed,
        "inactive": inactive,
        "osName": ctx.os_name,
        "historyCount": len(hist_entries),
        "lastUndoLabel": last_undo,
        "localMalformed": effective.local_malformed,
        "surface": dict(effective.surface_roles),
        "surfaceOverrides": dict(effective.surface_overrides),
        "prompt": dict(effective.prompt_roles),
        "promptOverrides": dict(effective.prompt_overrides),
        "dircolors": dict(effective.dircolor_roles),
        "dircolorOverrides": dict(effective.dircolor_overrides),
        "terminalBgShift": effective.terminal_bg_shift,
        "terminalLook": active_look,
        "looks": visible_looks,
    }


def _summarize_results(
    results: Sequence[TargetResult],
    catalog: PaletteCatalog,
    *,
    public_only: bool = False,
) -> tuple[
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[dict[str, str], ...],
    tuple[str, ...],
    tuple[str, ...],
]:
    errors: list[str] = []
    warnings: list[str] = []
    hints: list[str] = []
    attention: list[dict[str, str]] = []
    failed_apps: list[str] = []
    changed: list[str] = []

    for r in results:
        if r.changed:
            changed.append(r.app)
        if r.status == "error":
            detail = _redact_text(r.detail, catalog, public_only=public_only)
            errors.append(f"{r.app}: {detail}")
            failed_apps.append(r.app)
            attention.append({"app": r.app, "kind": "error", "detail": detail})
        elif r.inactive_reason:
            attention.append({"app": r.app, "kind": "inactive", "detail": r.inactive_reason})
        for w in r.warnings:
            clean_w = _redact_text(w, catalog, public_only=public_only)
            if clean_w not in warnings:
                warnings.append(clean_w)
        for h in r.hints:
            if h not in hints:
                hints.append(h)

    return (
        tuple(errors),
        tuple(warnings),
        tuple(hints),
        tuple(attention),
        tuple(failed_apps),
        tuple(changed),
    )


def _assert_writable(ctx: TargetContext, local: SelectionDoc) -> None:
    if local.malformed:
        lpath = short_path(local_config_path(ctx.xdg_config_home), ctx.home)
        raise ConfigError(
            f"refusing to overwrite malformed {lpath}; fix it manually or run 'theme reset'"
        )


def resolve_scope_apps(scope: str) -> tuple[str, ...] | None:
    """Map Studio scope (`main`, `terminal`, or single app) to canonical app tuple or None for Main."""
    s = scope.strip().lower()
    if s == "main":
        return None
    if s in APP_GROUPS:
        return APP_GROUPS[s]
    if s in VALID_APP_SET:
        return (s,)
    raise ConfigError(
        f"unknown scope '{scope}' (valid: main, {', '.join(sorted(APP_GROUPS))}, {', '.join(VALID_APPS)})"
    )


def _build_outcome(
    *,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
    results: Sequence[TargetResult],
    message_fn,
    public_only: bool = False,
    noop: bool = False,
) -> ActionOutcome:
    errors, warnings, hints, attention, failed_apps, changed = _summarize_results(
        results, catalog, public_only=public_only
    )
    msg = message_fn(errors, attention, changed)
    all_warnings = tuple(
        _redact_text(w, catalog, public_only=public_only)
        for w in list(effective.warnings) + list(warnings)
    )
    return ActionOutcome(
        ok=len(errors) == 0,
        message=msg,
        effective=effective,
        catalog=catalog,
        results=tuple(results),
        errors=errors,
        warnings=all_warnings,
        hints=hints,
        attention=attention,
        failed_apps=failed_apps,
        changed_apps=changed,
        noop=noop,
    )


def set_theme_action(
    ctx: TargetContext,
    palette_id: str,
    *,
    apps: tuple[str, ...] | None = None,
    clear_all_exceptions: bool = False,
    label_prefix: str = "set",
    public_only: bool = False,
) -> ActionOutcome:
    """Validate, record history, persist local config, and apply target(s) atomically under FileLock."""
    if clear_all_exceptions and apps is not None:
        raise ConfigError("cannot combine --all with --app")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, cur_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
        _assert_writable(ctx, local)

        is_unmanaged = palette_id == UNMANAGED_VALUE
        if is_unmanaged:
            if apps is None:
                raise ConfigError(
                    "'default' (unmanaged mode) requires --app (e.g. 'theme set default --app zed')"
                )
        else:
            pal = validate_palette_for_save(palette_id, catalog, shared=False)
            if public_only and pal.source != "repo":
                raise ConfigError(f"palette '{palette_id}' is private and hidden in --public mode")

        base_local = materialize_local(seed, local, effective=cur_eff)
        if apps is None:
            following = cur_eff.following_apps()
            clears_look = clear_all_exceptions or (
                any(a in APP_GROUPS["terminal"] for a in following) and palette_id != cur_eff.main_palette
            )
            new_local = with_updated_selection(
                base_local,
                palette_id=palette_id,
                clear_apps=clear_all_exceptions,
                terminal_look=None if clears_look else base_local.terminal_look,
            )
            safe_id = _redact_id(palette_id, catalog, public_only=public_only)
            desc = f"Main → {safe_id}" + (" (all apps)" if clear_all_exceptions else "")
        else:
            touches_terminal = any(a in APP_GROUPS["terminal"] for a in apps)
            new_local = with_updated_selection(
                base_local,
                palette_id=palette_id,
                apps=apps,
                terminal_look=None if touches_terminal else base_local.terminal_look,
            )
            target_lbl = "Terminal" if apps == APP_GROUPS.get("terminal") else ", ".join(apps)
            safe_id = _redact_id(palette_id, catalog, public_only=public_only)
            desc = f"{target_lbl} → App default" if is_unmanaged else f"{target_lbl} → {safe_id}"

        push_history(
            ctx.xdg_state_home,
            ctx.repo_root,
            local,
            local_existed=cur_eff.local_exists,
            label=f"{label_prefix} {palette_id}",
        )
        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
        effective = resolve_effective(seed, new_local, catalog, local_exists=True)
        results = apply_effective(ctx, effective, catalog, apps=apps)

        def _msg(errors, attention, changed) -> str:
            if errors:
                return f"Saved {desc}, but {len(errors)} app(s) failed"
            inact_n = sum(1 for a in attention if a["kind"] == "inactive")
            if inact_n:
                return f"Saved {desc} · {inact_n} app(s) need setup"
            return f"Applied {desc}" if changed else f"{desc} (already up to date)"

        return _build_outcome(
            effective=effective,
            catalog=catalog,
            results=results,
            message_fn=_msg,
            public_only=public_only,
        )


def follow_theme_action(
    ctx: TargetContext,
    *,
    apps: tuple[str, ...] | None = None,
    follow_all: bool = False,
    label_prefix: str = "follow",
    public_only: bool = False,
) -> ActionOutcome:
    """Clear app exception(s) so target(s) follow Main, matching CLI & Studio behavior identically."""
    if not follow_all and not apps:
        raise ConfigError("specify one or more apps (e.g. 'theme follow shell') or --all")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, cur_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
        _assert_writable(ctx, local)

        base_local = materialize_local(seed, local, effective=cur_eff) if (not cur_eff.local_exists and cur_eff.terminal_look) else local
        if follow_all:
            new_local = with_updated_selection(base_local, clear_apps=True, terminal_look=None)
            apply_apps: tuple[str, ...] | None = None
            label = "all apps"
        else:
            assert apps is not None
            touches_terminal = any(a in APP_GROUPS["terminal"] for a in apps)
            new_local = with_updated_selection(
                base_local,
                apps=apps,
                unset=True,
                terminal_look=None if touches_terminal else base_local.terminal_look,
            )
            apply_apps = apps
            label = "Terminal" if apps == APP_GROUPS.get("terminal") else ", ".join(apps)

        push_history(
            ctx.xdg_state_home,
            ctx.repo_root,
            local,
            local_existed=cur_eff.local_exists,
            label=label_prefix,
        )
        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
        effective = resolve_effective(
            seed,
            new_local,
            catalog,
            local_exists=local_config_path(ctx.xdg_config_home).exists(),
        )
        results = apply_effective(ctx, effective, catalog, apps=apply_apps)
        safe_main = _redact_id(effective.main_palette, catalog, public_only=public_only)
        desc = f"{label} → Main ({safe_main})"

        return _build_outcome(
            effective=effective,
            catalog=catalog,
            results=results,
            message_fn=lambda errs, _a, _c: f"Saved {desc}, but {len(errs)} app(s) failed" if errs else f"Updated {desc}",
            public_only=public_only,
        )


def undo_theme_action(ctx: TargetContext, *, public_only: bool = False) -> ActionOutcome:
    """Peek latest history snapshot, restore config FIRST, and pop history ONLY after persistence succeeds."""
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        entries = peek_history(ctx.xdg_state_home)
        if not entries:
            catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
            return ActionOutcome(
                ok=True,
                message="Nothing to undo",
                effective=effective,
                catalog=catalog,
                results=(),
                errors=(),
                warnings=tuple(
                    _redact_text(w, catalog, public_only=public_only) for w in effective.warnings
                ),
                hints=(),
                attention=(),
                failed_apps=(),
                changed_apps=(),
                noop=True,
            )

        entry = entries[-1]
        prev_doc, existed = snapshot_to_doc(entry)
        if existed and not prev_doc.is_empty():
            save_local_config(ctx.xdg_config_home, ctx.repo_root, prev_doc)
        else:
            reset_local_config(ctx.xdg_config_home, ctx.repo_root)

        pop_history(ctx.xdg_state_home, ctx.repo_root)

        catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
        results = apply_effective(ctx, effective, catalog)

        raw_lbl = str(entry.get("label") or "")
        safe_lbl = _redact_text(raw_lbl, catalog, public_only=public_only)
        lbl = f" (before {safe_lbl})" if (safe_lbl and not public_only) else ""
        safe_main = _redact_id(effective.main_palette, catalog, public_only=public_only)

        return _build_outcome(
            effective=effective,
            catalog=catalog,
            results=results,
            message_fn=lambda errs, _a, _c: f"Restored config{lbl}, but {len(errs)} app(s) failed" if errs else f"Undid change{lbl} → {safe_main}",
            public_only=public_only,
        )


def retry_targets_action(
    ctx: TargetContext,
    apps: Sequence[str],
    *,
    public_only: bool = False,
) -> ActionOutcome:
    """Re-apply current config to specific target(s) without mutating theme.toml or history."""
    if not apps:
        raise ConfigError("specify at least one app target to retry")
    invalid = [a for a in apps if a not in VALID_APP_SET]
    if invalid:
        raise ConfigError(f"unknown app target(s) to retry: {', '.join(invalid)}")
    clean_apps = tuple(a for a in VALID_APPS if a in apps)

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
        results = apply_effective(ctx, effective, catalog, apps=clean_apps)
        scope_lbl = ", ".join(clean_apps)
        return _build_outcome(
            effective=effective,
            catalog=catalog,
            results=results,
            message_fn=lambda errs, _a, _c: f"Retry failed for {len(errs)} app(s)" if errs else f"Retried {scope_lbl} successfully",
            public_only=public_only,
        )


def set_prompt_action(
    ctx: TargetContext,
    prompt_updates: Mapping[str, str] | None = None,
    *,
    preset: str | None = None,
    reset: bool = False,
    label_prefix: str = "prompt",
    public_only: bool = False,
) -> ActionOutcome:
    """Update local `[prompt]` Starship segment styles, record history, and regenerate starship.toml."""
    if sum(bool(x) for x in (reset, preset is not None, prompt_updates is not None)) != 1:
        raise ConfigError("specify exactly one of prompt_updates, preset, or reset")

    updates: dict[str, str] | None = None
    if preset is not None:
        preset_key = preset.strip().lower()
        if preset_key not in PROMPT_PRESET_MAP:
            valid = ", ".join(PROMPT_PRESET_MAP.keys())
            raise ConfigError(f"unknown prompt preset {preset!r} (valid: {valid})")
        updates = dict(PROMPT_PRESET_MAP[preset_key])
    elif prompt_updates is not None:
        if not prompt_updates:
            raise ConfigError("specify at least one prompt segment to update")
        updates = {}
        for seg, spec in prompt_updates.items():
            seg_k = str(seg).strip().lower()
            if seg_k not in PROMPT_SEGMENT_SET:
                raise ConfigError(
                    f"unknown prompt segment {seg!r} (valid: {', '.join(PROMPT_SEGMENT_IDS)})"
                )
            updates[seg_k] = normalize_prompt_style(spec, label=f"prompt.{seg_k}")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, cur_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
        _assert_writable(ctx, local)

        if reset:
            base_local = materialize_local(seed, local, effective=cur_eff) if (not cur_eff.local_exists and cur_eff.terminal_look) else local
            new_local = with_updated_selection(base_local, reset_prompt=True, terminal_look=None)
            lbl = f"{label_prefix} reset"
            desc = "Prompt colors → Palette Default"
        else:
            assert updates is not None
            base_local = materialize_local(seed, local, effective=cur_eff) if (preset != "default" or cur_eff.local_exists or cur_eff.terminal_look) else local
            if preset is not None:
                new_local = with_updated_selection(base_local, reset_prompt=True, prompt_updates=updates, terminal_look=None)
                lbl = f"{label_prefix} {preset.strip().lower()}"
                desc = f"Prompt colors → {preset.strip().lower()}"
            else:
                new_local = with_updated_selection(base_local, prompt_updates=updates, terminal_look=None)
                lbl = f"{label_prefix} custom"
                n = len(updates)
                desc = f"Updated {n} prompt segment" + ("" if n == 1 else "s")

        push_history(
            ctx.xdg_state_home,
            ctx.repo_root,
            local,
            local_existed=cur_eff.local_exists,
            label=lbl,
        )
        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
        effective = resolve_effective(
            seed,
            new_local,
            catalog,
            local_exists=local_config_path(ctx.xdg_config_home).exists(),
        )
        results = apply_effective(ctx, effective, catalog, apps=("shell",))

        extra_warns: list[str] = []
        if effective.per_app["shell"] == UNMANAGED_VALUE:
            extra_warns.append(
                "shell is currently unmanaged (App default) — re-enable shell to write ~/.config/dot/starship.toml"
            )
            effective = EffectiveSelection(
                main_palette=effective.main_palette,
                main_source=effective.main_source,
                per_app=effective.per_app,
                per_app_source=effective.per_app_source,
                exceptions=effective.exceptions,
                t3_base=effective.t3_base,
                t3_base_source=effective.t3_base_source,
                seed=effective.seed,
                local=effective.local,
                local_exists=effective.local_exists,
                local_malformed=effective.local_malformed,
                warnings=tuple(list(effective.warnings) + extra_warns),
                surface_roles=effective.surface_roles,
                surface_overrides=effective.surface_overrides,
                prompt_roles=effective.prompt_roles,
                prompt_overrides=effective.prompt_overrides,
                dircolor_roles=effective.dircolor_roles,
                dircolor_overrides=effective.dircolor_overrides,
                terminal_bg_shift=effective.terminal_bg_shift,
                terminal_look=effective.terminal_look,
            )

        return _build_outcome(
            effective=effective,
            catalog=catalog,
            results=results,
            message_fn=lambda errs, _a, changed: (
                f"Saved {desc}, but shell apply failed"
                if errs
                else (f"{desc} (Starship synced)" if changed else f"{desc} (already up to date)")
            ),
            public_only=public_only,
        )


def set_dircolors_action(
    ctx: TargetContext,
    dircolor_updates: Mapping[str, str] | None = None,
    *,
    preset: str | None = None,
    reset: bool = False,
    label_prefix: str = "dircolors",
    public_only: bool = False,
) -> ActionOutcome:
    """Update local `[dircolors]` LS_COLORS category styles, record history, and regenerate dircolors.sh."""
    if sum(bool(x) for x in (reset, preset is not None, dircolor_updates is not None)) != 1:
        raise ConfigError("specify exactly one of dircolor_updates, preset, or reset")

    updates: dict[str, str] | None = None
    if preset is not None:
        preset_key = preset.strip().lower()
        if preset_key not in DIRCOLOR_PRESET_MAP:
            valid = ", ".join(DIRCOLOR_PRESET_MAP.keys())
            raise ConfigError(f"unknown dircolors preset {preset!r} (valid: {valid})")
        updates = dict(DIRCOLOR_PRESET_MAP[preset_key])
    elif dircolor_updates is not None:
        if not dircolor_updates:
            raise ConfigError("specify at least one dircolors category to update")
        updates = {}
        for seg, spec in dircolor_updates.items():
            seg_k = str(seg).strip().lower()
            if seg_k not in DIRCOLOR_SEGMENT_SET:
                raise ConfigError(
                    f"unknown dircolors category {seg!r} (valid: {', '.join(DIRCOLOR_SEGMENT_IDS)})"
                )
            updates[seg_k] = normalize_prompt_style(spec, label=f"dircolors.{seg_k}")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, cur_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
        _assert_writable(ctx, local)

        if reset:
            base_local = materialize_local(seed, local, effective=cur_eff) if (not cur_eff.local_exists and cur_eff.terminal_look) else local
            new_local = with_updated_selection(base_local, reset_dircolors=True, terminal_look=None)
            lbl = f"{label_prefix} reset"
            desc = "File colors → Classic"
        else:
            assert updates is not None
            base_local = materialize_local(seed, local, effective=cur_eff) if (preset != "default" or cur_eff.local_exists or cur_eff.terminal_look) else local
            if preset is not None:
                new_local = with_updated_selection(base_local, reset_dircolors=True, dircolor_updates=updates, terminal_look=None)
                lbl = f"{label_prefix} {preset.strip().lower()}"
                desc = f"File colors → {preset.strip().lower()}"
            else:
                new_local = with_updated_selection(base_local, dircolor_updates=updates, terminal_look=None)
                lbl = f"{label_prefix} custom"
                n = len(updates)
                desc = f"Updated {n} file color" + ("" if n == 1 else "s")

        push_history(
            ctx.xdg_state_home,
            ctx.repo_root,
            local,
            local_existed=cur_eff.local_exists,
            label=lbl,
        )
        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
        effective = resolve_effective(
            seed,
            new_local,
            catalog,
            local_exists=local_config_path(ctx.xdg_config_home).exists(),
        )
        results = apply_effective(ctx, effective, catalog, apps=("shell",))

        if effective.per_app["shell"] == UNMANAGED_VALUE:
            effective = EffectiveSelection(
                main_palette=effective.main_palette,
                main_source=effective.main_source,
                per_app=effective.per_app,
                per_app_source=effective.per_app_source,
                exceptions=effective.exceptions,
                t3_base=effective.t3_base,
                t3_base_source=effective.t3_base_source,
                seed=effective.seed,
                local=effective.local,
                local_exists=effective.local_exists,
                local_malformed=effective.local_malformed,
                warnings=tuple(
                    list(effective.warnings)
                    + ["shell is currently unmanaged (App default) — re-enable shell to write ~/.config/dot/dircolors.sh"]
                ),
                surface_roles=effective.surface_roles,
                surface_overrides=effective.surface_overrides,
                prompt_roles=effective.prompt_roles,
                prompt_overrides=effective.prompt_overrides,
                dircolor_roles=effective.dircolor_roles,
                dircolor_overrides=effective.dircolor_overrides,
                terminal_bg_shift=effective.terminal_bg_shift,
                terminal_look=effective.terminal_look,
            )

        return _build_outcome(
            effective=effective,
            catalog=catalog,
            results=results,
            message_fn=lambda errs, _a, changed: (
                f"Saved {desc}, but shell apply failed"
                if errs
                else (f"{desc} (LS_COLORS synced)" if changed else f"{desc} (already up to date)")
            ),
            public_only=public_only,
        )


def set_terminal_bg_action(
    ctx: TargetContext,
    shift: int,
    *,
    label_prefix: str = "terminal-bg",
    public_only: bool = False,
) -> ActionOutcome:
    """Update local `terminal_bg_shift` (-100..100), record history, and re-apply terminal-bearing targets."""
    val = validate_terminal_bg_shift(shift, label="shift")
    affected_apps: tuple[str, ...] = ("ghostty", "zed", "vscode", "t3")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, cur_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
        _assert_writable(ctx, local)

        if val == 0:
            base_local = materialize_local(seed, local, effective=cur_eff) if (not cur_eff.local_exists and cur_eff.terminal_look) else local
            new_local = with_updated_selection(base_local, terminal_bg_shift=0, terminal_look=None)
            desc = "Terminal background → Palette default (0%)"
            lbl = f"{label_prefix} reset"
        else:
            base_local = materialize_local(seed, local, effective=cur_eff)
            new_local = with_updated_selection(base_local, terminal_bg_shift=val, terminal_look=None)
            sign_lbl = f"{val}% darker" if val < 0 else f"+{val}% lighter"
            desc = f"Terminal background → {sign_lbl}"
            lbl = f"{label_prefix} {val:+d}%"

        push_history(
            ctx.xdg_state_home,
            ctx.repo_root,
            local,
            local_existed=cur_eff.local_exists,
            label=lbl,
        )
        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
        effective = resolve_effective(
            seed,
            new_local,
            catalog,
            local_exists=local_config_path(ctx.xdg_config_home).exists(),
        )
        results = apply_effective(ctx, effective, catalog, apps=affected_apps)

        return _build_outcome(
            effective=effective,
            catalog=catalog,
            results=results,
            message_fn=lambda errs, _a, changed: (
                f"Saved {desc}, but {len(errs)} app(s) failed"
                if errs
                else (f"{desc}" if changed else f"{desc} (already up to date)")
            ),
            public_only=public_only,
        )


def apply_terminal_action(
    ctx: TargetContext,
    *,
    palette_id: str | None = None,
    bg_shift: int | None = None,
    surface_roles: Mapping[str, str] | None = None,
    prompt_roles: Mapping[str, str] | None = None,
    dircolor_roles: Mapping[str, str] | None = None,
    look_id: str | None = None,
    follow_main: bool = False,
    label_prefix: str = "terminal",
    public_only: bool = False,
) -> ActionOutcome:
    """Atomically apply an entire Terminal Look (palette + surface + prompt + dircolors) in one transaction."""
    affected_apps: tuple[str, ...] = ("ghostty", "shell", "zed", "vscode", "t3")

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, cur_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
        _assert_writable(ctx, local)
        look_cat = load_looks(ctx.repo_root, ctx.xdg_config_home, catalog)

        resolved_look_id: str | None = None
        resolved_look_name: str | None = None
        if look_id is not None and palette_id is None and not follow_main:
            lk = look_cat.get(look_id)
            if lk is None:
                raise ConfigError(f"unknown terminal look {look_id!r} (run 'theme look' to list saved looks)")
            if public_only and (lk.source != "repo" or catalog.palettes[lk.palette].source != "repo"):
                raise ConfigError(f"terminal look {look_id!r} is private and hidden in --public mode")
            palette_id = lk.palette
            bg_shift = lk.bg_shift
            surface_roles = lk.resolved_surface()
            prompt_roles = lk.resolved_prompt()
            dircolor_roles = lk.resolved_dircolors()
            resolved_look_id = lk.id
            resolved_look_name = lk.name
        elif look_id is not None:
            lk = look_cat.get(look_id)
            if lk is not None:
                if public_only and (lk.source != "repo" or catalog.palettes[lk.palette].source != "repo"):
                    raise ConfigError(f"terminal look {look_id!r} is private and hidden in --public mode")
                resolved_look_id = lk.id
                resolved_look_name = lk.name

        shift_val = validate_terminal_bg_shift(
            cur_eff.terminal_bg_shift if bg_shift is None else bg_shift,
            label="bg_shift",
        )

        clean_surface: dict[str, str] | None = None
        if surface_roles is not None:
            clean_surface = {}
            for seg, tok in surface_roles.items():
                sk = str(seg).strip().lower()
                if sk not in SURFACE_SEGMENT_SET:
                    raise ConfigError(f"unknown surface key {seg!r}")
                clean_surface[sk] = normalize_surface_token(tok, label=f"surface.{sk}")

        clean_prompt: dict[str, str] | None = None
        if prompt_roles is not None:
            clean_prompt = {}
            for seg, spec in prompt_roles.items():
                sk = str(seg).strip().lower()
                if sk not in PROMPT_SEGMENT_SET:
                    raise ConfigError(f"unknown prompt segment {seg!r}")
                clean_prompt[sk] = normalize_prompt_style(spec, label=f"prompt.{sk}")

        clean_dc: dict[str, str] | None = None
        if dircolor_roles is not None:
            clean_dc = {}
            for seg, spec in dircolor_roles.items():
                sk = str(seg).strip().lower()
                if sk not in DIRCOLOR_SEGMENT_SET:
                    raise ConfigError(f"unknown dircolors category {seg!r}")
                clean_dc[sk] = normalize_prompt_style(spec, label=f"dircolors.{sk}")

        base_local = materialize_local(seed, local, effective=cur_eff)
        if follow_main:
            new_local = with_updated_selection(
                base_local,
                apps=("ghostty", "shell"),
                unset=True,
                terminal_look=None,
                terminal_bg_shift=shift_val,
                reset_surface=clean_surface is not None,
                surface_updates=clean_surface,
                reset_prompt=clean_prompt is not None,
                prompt_updates=clean_prompt,
                reset_dircolors=clean_dc is not None,
                dircolor_updates=clean_dc,
            )
            desc = f"Terminal → follow Main ({_redact_id(cur_eff.main_palette, catalog, public_only=public_only)})"
            lbl = f"{label_prefix} follow"
        else:
            if not palette_id:
                raise ConfigError("missing 'palette' or 'lookId'")
            pal = validate_palette_for_save(palette_id, catalog, shared=False)
            if public_only and pal.source != "repo":
                raise ConfigError(f"palette '{palette_id}' is private and hidden in --public mode")
            new_local = with_updated_selection(
                base_local,
                palette_id=palette_id,
                apps=("ghostty", "shell"),
                terminal_look=resolved_look_id,
                terminal_bg_shift=shift_val,
                reset_surface=clean_surface is not None,
                surface_updates=clean_surface,
                reset_prompt=clean_prompt is not None,
                prompt_updates=clean_prompt,
                reset_dircolors=clean_dc is not None,
                dircolor_updates=clean_dc,
            )
            if resolved_look_name:
                desc = f"Terminal → {resolved_look_name}"
                lbl = f"{label_prefix} look {resolved_look_id}"
            else:
                safe_pid = _redact_id(palette_id, catalog, public_only=public_only)
                desc = f"Terminal → {safe_pid}"
                lbl = f"{label_prefix} {palette_id}"

        push_history(
            ctx.xdg_state_home,
            ctx.repo_root,
            local,
            local_existed=cur_eff.local_exists,
            label=lbl,
        )
        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
        effective = resolve_effective(
            seed,
            new_local,
            catalog,
            local_exists=local_config_path(ctx.xdg_config_home).exists(),
        )
        results = apply_effective(ctx, effective, catalog, apps=affected_apps)

        return _build_outcome(
            effective=effective,
            catalog=catalog,
            results=results,
            message_fn=lambda errs, _a, changed: (
                f"Saved {desc}, but {len(errs)} app(s) failed"
                if errs
                else (f"Applied {desc}" if changed else f"{desc} (already up to date)")
            ),
            public_only=public_only,
        )


def save_look_action(
    ctx: TargetContext,
    *,
    name: str,
    look_id: str | None = None,
    palette_id: str | None = None,
    bg_shift: int | None = None,
    surface_roles: Mapping[str, str] | None = None,
    prompt_roles: Mapping[str, str] | None = None,
    dircolor_roles: Mapping[str, str] | None = None,
    description: str = "",
    apply_now: bool = True,
    public_only: bool = False,
) -> ActionOutcome:
    """Save a private Terminal Look to `~/.config/dot/looks/<id>.toml` and optionally apply it."""
    if public_only:
        raise ConfigError("saving private looks is disabled in --public mode")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError("look name is required")
    lid = look_id.strip().lower() if isinstance(look_id, str) and look_id.strip() else slugify_look_name(name)

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, cur_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
        _assert_writable(ctx, local)

        use_pal = palette_id
        if not use_pal:
            gh = cur_eff.per_app["ghostty"]
            use_pal = gh if gh in catalog.palettes else cur_eff.main_palette
        pal = validate_palette_for_save(use_pal, catalog, shared=False)
        if public_only and pal.source != "repo":
            raise ConfigError(f"palette '{use_pal}' is private and hidden in --public mode")

        use_shift = cur_eff.terminal_bg_shift if bg_shift is None else validate_terminal_bg_shift(bg_shift)
        use_surface = dict(cur_eff.surface_roles) if surface_roles is None else dict(surface_roles)
        use_prompt = dict(cur_eff.prompt_roles) if prompt_roles is None else dict(prompt_roles)
        use_dc = dict(cur_eff.dircolor_roles) if dircolor_roles is None else dict(dircolor_roles)

        saved = save_private_look(
            ctx.xdg_config_home,
            ctx.repo_root,
            catalog,
            look_id=lid,
            name=name.strip(),
            palette_id=use_pal,
            bg_shift=use_shift,
            surface_roles=use_surface,
            prompt_roles=use_prompt,
            dircolor_roles=use_dc,
            description=description,
        )

        if not apply_now:
            return ActionOutcome(
                ok=True,
                message=f"Saved look '{saved.name}' ({saved.id})",
                effective=cur_eff,
                catalog=catalog,
                results=(),
                errors=(),
                warnings=tuple(_redact_text(w, catalog, public_only=public_only) for w in cur_eff.warnings),
                hints=(),
                attention=(),
                failed_apps=(),
                changed_apps=(),
            )

        base_local = materialize_local(seed, local, effective=cur_eff)
        new_local = with_updated_selection(
            base_local,
            palette_id=saved.palette,
            apps=("ghostty", "shell"),
            terminal_look=saved.id,
            terminal_bg_shift=saved.bg_shift,
            reset_surface=True,
            surface_updates=saved.resolved_surface(),
            reset_prompt=True,
            prompt_updates=saved.resolved_prompt(),
            reset_dircolors=True,
            dircolor_updates=saved.resolved_dircolors(),
        )
        push_history(
            ctx.xdg_state_home,
            ctx.repo_root,
            local,
            local_existed=cur_eff.local_exists,
            label=f"save look {saved.id}",
        )
        save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
        effective = resolve_effective(
            seed,
            new_local,
            catalog,
            local_exists=local_config_path(ctx.xdg_config_home).exists(),
        )
        results = apply_effective(ctx, effective, catalog, apps=("ghostty", "shell", "zed", "vscode", "t3"))

        return _build_outcome(
            effective=effective,
            catalog=catalog,
            results=results,
            message_fn=lambda errs, _a, _c: (
                f"Saved look '{saved.name}', but {len(errs)} app(s) failed"
                if errs
                else f"Saved & applied look '{saved.name}'"
            ),
            public_only=public_only,
        )


def delete_look_action(
    ctx: TargetContext,
    look_id: str,
    *,
    public_only: bool = False,
) -> ActionOutcome:
    """Delete a private Terminal Look from `~/.config/dot/looks/<id>.toml`."""
    if public_only:
        raise ConfigError("deleting private looks is disabled in --public mode")
    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, cur_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
        delete_private_look(ctx.xdg_config_home, ctx.repo_root, look_id)
        if local.terminal_look == look_id and not local.malformed:
            new_local = with_updated_selection(local, terminal_look=None)
            save_local_config(ctx.xdg_config_home, ctx.repo_root, new_local)
            effective = resolve_effective(
                seed,
                new_local,
                catalog,
                local_exists=local_config_path(ctx.xdg_config_home).exists(),
            )
        else:
            effective = cur_eff

        return ActionOutcome(
            ok=True,
            message=f"Deleted look '{look_id}'",
            effective=effective,
            catalog=catalog,
            results=(),
            errors=(),
            warnings=tuple(_redact_text(w, catalog, public_only=public_only) for w in effective.warnings),
            hints=(),
            attention=(),
            failed_apps=(),
            changed_apps=(),
        )
