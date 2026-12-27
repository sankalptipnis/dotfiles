"""Unified, transaction-safe theme mutation service shared by CLI and Theme Studio.

Centralizes FileLock acquisition, input validation before history mutation,
peek-then-consume undo safety, retry-without-history-pollution, structured
per-app outcomes, and complete public-mode redaction so CLI and Studio never drift.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from theme.config import (
    APP_GROUPS,
    UNMANAGED_VALUE,
    VALID_APPS,
    VALID_APP_SET,
    ConfigError,
    EffectiveSelection,
    SelectionDoc,
    load_state,
    local_config_path,
    materialize_local,
    peek_history,
    pop_history,
    push_history,
    reset_local_config,
    resolve_effective,
    save_local_config,
    snapshot_to_doc,
    validate_palette_for_save,
    with_updated_selection,
)
from theme.io_safety import FileLock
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
    results: Tuple[TargetResult, ...]
    errors: Tuple[str, ...]
    warnings: Tuple[str, ...]
    hints: Tuple[str, ...]
    attention: Tuple[Dict[str, str], ...]
    failed_apps: Tuple[str, ...]
    changed_apps: Tuple[str, ...]
    noop: bool = False


def _redact_id(pid: str, catalog: PaletteCatalog, *, public_only: bool) -> str:
    if not public_only or pid == UNMANAGED_VALUE:
        return pid
    pal = catalog.get(pid)
    if pal is not None and pal.source != "repo":
        return "(private)"
    return pid


def _redact_text(text: str, catalog: PaletteCatalog, *, public_only: bool) -> str:
    if not public_only or not text:
        return text
    out = text
    for pid in sorted(catalog.private_ids, key=len, reverse=True):
        if pid in out:
            out = out.replace(pid, "(private)")
    return out


def build_state_payload(
    ctx: TargetContext,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
    *,
    public_only: bool = False,
) -> Dict[str, Any]:
    """Build a JSON-serializable state snapshot respecting public-mode privacy."""
    installed = detect_installed_apps(ctx)
    inactive = detect_inactive_apps(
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

    return {
        "main": _redact_id(effective.main_palette, catalog, public_only=public_only),
        "exceptions": exceptions_safe,
        "perApp": per_app_safe,
        "perAppSource": dict(effective.per_app_source),
        "installed": installed,
        "inactive": inactive,
        "osName": ctx.os_name,
        "historyCount": len(peek_history(ctx.xdg_state_home)),
        "localMalformed": effective.local_malformed,
    }


def _summarize_results(
    results: Sequence[TargetResult],
    catalog: PaletteCatalog,
    *,
    public_only: bool = False,
) -> Tuple[
    Tuple[str, ...],
    Tuple[str, ...],
    Tuple[str, ...],
    Tuple[Dict[str, str], ...],
    Tuple[str, ...],
    Tuple[str, ...],
]:
    errors: List[str] = []
    warnings: List[str] = []
    hints: List[str] = []
    attention: List[Dict[str, str]] = []
    failed_apps: List[str] = []
    changed: List[str] = []

    for r in results:
        if r.status in ("applied", "unmanaged"):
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


def resolve_scope_apps(scope: str) -> Optional[Tuple[str, ...]]:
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


def set_theme_action(
    ctx: TargetContext,
    palette_id: str,
    *,
    apps: Optional[Tuple[str, ...]] = None,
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

        base_local = materialize_local(seed, local)
        if apps is None:
            new_local = with_updated_selection(
                base_local,
                palette_id=palette_id,
                clear_apps=clear_all_exceptions,
            )
            safe_id = _redact_id(palette_id, catalog, public_only=public_only)
            desc = f"Main → {safe_id}" + (" (all apps)" if clear_all_exceptions else "")
        else:
            new_local = with_updated_selection(base_local, palette_id=palette_id, apps=apps)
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
        results = tuple(apply_effective(ctx, effective, catalog, apps=apps))
        errors, warnings, hints, attention, failed_apps, changed = _summarize_results(
            results, catalog, public_only=public_only
        )

        if errors:
            msg = f"Saved {desc}, but {len(errors)} app(s) failed"
        elif any(a["kind"] == "inactive" for a in attention):
            inact_n = sum(1 for a in attention if a["kind"] == "inactive")
            msg = f"Saved {desc} · {inact_n} app(s) need setup"
        elif changed:
            msg = f"Applied {desc}"
        else:
            msg = f"{desc} (already up to date)"

        return ActionOutcome(
            ok=len(errors) == 0,
            message=msg,
            effective=effective,
            catalog=catalog,
            results=results,
            errors=errors,
            warnings=tuple(
                _redact_text(w, catalog, public_only=public_only)
                for w in list(effective.warnings) + list(warnings)
            ),
            hints=hints,
            attention=attention,
            failed_apps=failed_apps,
            changed_apps=changed,
        )


def follow_theme_action(
    ctx: TargetContext,
    *,
    apps: Optional[Tuple[str, ...]] = None,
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

        if follow_all:
            new_local = with_updated_selection(local, clear_apps=True)
            apply_apps: Optional[Tuple[str, ...]] = None
            label = "all apps"
        else:
            assert apps is not None
            new_local = with_updated_selection(local, apps=apps, unset=True)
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
        results = tuple(apply_effective(ctx, effective, catalog, apps=apply_apps))
        errors, warnings, hints, attention, failed_apps, changed = _summarize_results(
            results, catalog, public_only=public_only
        )

        safe_main = _redact_id(effective.main_palette, catalog, public_only=public_only)
        desc = f"{label} → Main ({safe_main})"
        msg = f"Saved {desc}, but {len(errors)} app(s) failed" if errors else f"Updated {desc}"

        return ActionOutcome(
            ok=len(errors) == 0,
            message=msg,
            effective=effective,
            catalog=catalog,
            results=results,
            errors=errors,
            warnings=tuple(
                _redact_text(w, catalog, public_only=public_only)
                for w in list(effective.warnings) + list(warnings)
            ),
            hints=hints,
            attention=attention,
            failed_apps=failed_apps,
            changed_apps=changed,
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
        results = tuple(apply_effective(ctx, effective, catalog))
        errors, warnings, hints, attention, failed_apps, changed = _summarize_results(
            results, catalog, public_only=public_only
        )

        raw_lbl = str(entry.get("label") or "")
        safe_lbl = _redact_text(raw_lbl, catalog, public_only=public_only)
        lbl = f" (before {safe_lbl})" if (safe_lbl and not public_only) else ""
        safe_main = _redact_id(effective.main_palette, catalog, public_only=public_only)
        if errors:
            msg = f"Restored config{lbl}, but {len(errors)} app(s) failed"
        else:
            msg = f"Undid change{lbl} → {safe_main}"

        return ActionOutcome(
            ok=len(errors) == 0,
            message=msg,
            effective=effective,
            catalog=catalog,
            results=results,
            errors=errors,
            warnings=tuple(
                _redact_text(w, catalog, public_only=public_only)
                for w in list(effective.warnings) + list(warnings)
            ),
            hints=hints,
            attention=attention,
            failed_apps=failed_apps,
            changed_apps=changed,
        )


def retry_targets_action(
    ctx: TargetContext,
    apps: Optional[Sequence[str]] = None,
    *,
    public_only: bool = False,
) -> ActionOutcome:
    """Re-apply current config to specific target(s) without mutating theme.toml or history."""
    clean_apps: Optional[Tuple[str, ...]] = None
    if apps:
        valid = [a for a in apps if a in VALID_APP_SET]
        if not valid:
            raise ConfigError("no valid app targets to retry")
        clean_apps = tuple(a for a in VALID_APPS if a in valid)

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
        results = tuple(apply_effective(ctx, effective, catalog, apps=clean_apps))
        errors, warnings, hints, attention, failed_apps, changed = _summarize_results(
            results, catalog, public_only=public_only
        )
        scope_lbl = ", ".join(clean_apps) if clean_apps else "all apps"
        if errors:
            msg = f"Retry failed for {len(errors)} app(s)"
        else:
            msg = f"Retried {scope_lbl} successfully"

        return ActionOutcome(
            ok=len(errors) == 0,
            message=msg,
            effective=effective,
            catalog=catalog,
            results=results,
            errors=errors,
            warnings=tuple(
                _redact_text(w, catalog, public_only=public_only)
                for w in list(effective.warnings) + list(warnings)
            ),
            hints=hints,
            attention=attention,
            failed_apps=failed_apps,
            changed_apps=changed,
        )
