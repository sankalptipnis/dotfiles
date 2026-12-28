"""Target discovery, execution, T3 base resolution, and status diagnostics."""

from __future__ import annotations

import contextlib
import json
import os
import stat
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from theme.config import (
    DEFAULT_T3_BASE,
    RESERVED_T3_BASE_IDS,
    UNMANAGED_VALUE,
    VALID_APPS,
    EffectiveSelection,
)
from theme.context import (
    DiffItem,
    TargetContext,
    TargetRenderInput,
    TargetResult,
)
from theme.discovery import (
    common_bin_dirs,
    find_bat,
    find_delta,
    find_vscode,
    ghostty_supports_sigusr2,
    has_macos_app,
    is_ghostty_installed,
    is_sublime_installed,
    is_vscode_installed,
    is_zed_installed,
    read_jsonc_dict,
    resolve_bat_paths,
)
from theme.io_safety import (
    ThemeIOError,
    assert_not_symlink_or_nonregular,
    ensure_not_under_repo,
    safe_atomic_write,
    safe_unlink,
)
from theme.palettes import T3_ID_RE, Palette, PaletteCatalog, load_toml_file
from theme.renderers import (
    VSCODE_EXTENSION_ID,
    RenderError,
    build_vscode_vsix,
    render_dircolors_sh,
    render_ghostty,
    render_shell,
    render_starship,
    render_sublime_prefs,
    render_sublime_scheme,
    render_t3,
    render_tmtheme,
    render_vscode_package_json,
    render_vscode_theme,
    render_zed,
    synthetic_t3_default_base,
)

BAT_MANAGED_HEADER = "# Managed by bin/theme"
T3_MAX_ENV_THEMES = 32


# ─── T3 Base Theme Resolution ────────────────────────────────────────────────


def _is_within_dir(path: Path, directory: Path) -> bool:
    real_dir = Path(os.path.realpath(str(directory)))
    real_path = Path(os.path.realpath(str(path)))
    return real_path.is_relative_to(real_dir)


def is_repo_t3_base(ctx: TargetContext, base_id: str) -> bool:
    if base_id == "default":
        return True
    if not T3_ID_RE.fullmatch(base_id) or base_id in RESERVED_T3_BASE_IDS:
        return False
    cand = ctx.repo_root / "t3" / "themes" / f"{base_id}.json"
    return cand.is_file() and not cand.is_symlink() and _is_within_dir(cand, ctx.repo_root / "t3" / "themes")


def _load_t3_base_file(path: Path, allowed_dir: Path) -> dict[str, Any]:
    try:
        st = os.lstat(str(path))
    except FileNotFoundError as exc:
        raise FileNotFoundError(str(path)) from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ThemeIOError(f"refusing symlink or non-regular T3 base file: {path}")
    if not _is_within_dir(path, allowed_dir):
        raise ThemeIOError(f"T3 base path escapes themes directory: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError(f"T3 base {path} must be a JSON object")
    if raw.get("appearance", "dark") != "dark":
        raise ValueError(f"T3 base {path} has non-dark appearance {raw.get('appearance')!r}")
    return raw


def resolve_t3_base(
    ctx: TargetContext,
    base_id: str,
    palette: Palette,
) -> tuple[str, dict[str, Any], str, list[str]]:
    """Resolve `base_id` to `(resolved_id, base_dict, origin, warnings)`.

    Search order: repo `t3/themes/<id>.json` -> `${T3CODE_HOME:-~/.t3}/userdata/themes/<id>.json`.
    Falls back softly: requested -> `t3-clawd-custom` -> synthetic `"default"`.
    """
    warnings: list[str] = []

    def _try_id(bid: str) -> tuple[dict[str, Any], str] | None:
        if bid == "default":
            return synthetic_t3_default_base(palette), "synthetic"
        if not T3_ID_RE.fullmatch(bid) or bid in RESERVED_T3_BASE_IDS:
            raise ValueError(f"invalid t3_base ID {bid!r}")

        repo_themes = ctx.repo_root / "t3" / "themes"
        repo_cand = repo_themes / f"{bid}.json"
        if repo_cand.exists() or repo_cand.is_symlink():
            return _load_t3_base_file(repo_cand, repo_themes), "repo"

        local_cand = ctx.t3_themes_dir / f"{bid}.json"
        if local_cand.exists() or local_cand.is_symlink():
            if os.path.realpath(str(local_cand)) == os.path.realpath(str(ctx.t3_active_path)):
                raise ValueError("t3_base cannot resolve to global-theme.json")
            return _load_t3_base_file(local_cand, ctx.t3_themes_dir), "local"
        return None

    try:
        found = _try_id(base_id)
        if found is not None:
            return base_id, found[0], found[1], warnings
        warnings.append(f"t3_base '{base_id}' not found; falling back")
    except (OSError, ThemeIOError, ValueError, TypeError) as exc:
        warnings.append(f"invalid t3_base '{base_id}' ({exc}); falling back")

    if base_id != DEFAULT_T3_BASE:
        try:
            fb = _try_id(DEFAULT_T3_BASE)
            if fb is not None:
                return DEFAULT_T3_BASE, fb[0], fb[1], warnings
        except (OSError, ThemeIOError, ValueError, TypeError) as exc:
            warnings.append(f"fallback t3_base '{DEFAULT_T3_BASE}' failed ({exc}); using synthetic default")

    return "default", synthetic_t3_default_base(palette), "synthetic", warnings


# ─── Binary & App Discovery ──────────────────────────────────────────────────


def detect_installed_apps(ctx: TargetContext) -> dict[str, bool]:
    """Return `{app: is_installed}` for all registered targets (lightweight, zero subprocesses)."""
    return {app: TARGET_REGISTRY[app].is_installed(ctx) for app in VALID_APPS}


# ─── Active-Theme Drift Detection (Single Source of Truth) ───────────────────


def _detect_app_inactive(ctx: TargetContext, app: str) -> tuple[str, list[str]]:
    """Return `(short_inactive_reason, parse_warnings)` for `app`."""
    if app == "bat":
        if not find_delta(ctx) or not ctx.delta_gitconfig_path.is_file():
            return "", []
        git_bin = ctx.which("git", common_bin_dirs(ctx))
        if not git_bin:
            return "", []
        res = ctx.run_cmd([git_bin, "config", "--global", "--includes", "--get", "delta.syntax-theme"])
        val = (res.stdout or "").strip() if res.returncode == 0 else ""
        if val == "global-theme":
            return "", []
        if not val:
            return "delta.syntax-theme not set in Git config — include ~/.config/dot/delta.gitconfig", []
        return f"delta.syntax-theme is {val!r} — include ~/.config/dot/delta.gitconfig", []

    if app == "zed":
        parsed, warns = read_jsonc_dict(ctx.zed_settings_path, "Zed")
        if parsed is None:
            return "", warns
        theme = parsed.get("theme")
        if isinstance(theme, str):
            return ("" if theme == "Global Theme" else f"using {theme!r} — select 'Global Theme' in Zed"), []
        if isinstance(theme, dict):
            if theme.get("mode", "system") == "light":
                return "theme.mode is 'light' — switch Zed to 'Global Theme'", []
            dark = theme.get("dark")
            if dark == "Global Theme":
                return "", []
            if dark is None:
                return "theme.dark not set — select 'Global Theme' in Zed", []
            return f"using {dark!r} — select 'Global Theme' in Zed", []
        return "theme not set to 'Global Theme' — select 'Global Theme' in Zed", []

    if app == "sublime":
        user_prefs = ctx.sublime_packages_dir / "User" / "Preferences.sublime-settings"
        parsed, warns = read_jsonc_dict(user_prefs, "Sublime")
        if parsed is None or "color_scheme" not in parsed:
            return "", warns
        cs = parsed["color_scheme"]
        if isinstance(cs, str) and cs.endswith("global-theme.sublime-color-scheme"):
            return "", []
        short_cs = (
            Path(cs).stem
            if isinstance(cs, str) and ("/" in cs or cs.endswith((".sublime-color-scheme", ".tmTheme")))
            else cs
        )
        return f"User/Preferences.sublime-settings overrides color_scheme ({short_cs!r})", []

    if app == "vscode":
        parsed, warns = read_jsonc_dict(ctx.vscode_settings_path, "VS Code")
        if parsed is None:
            return "", warns
        ct = parsed.get("workbench.colorTheme")
        if ct == "Global Theme":
            return "", []
        if ct is None:
            return "workbench.colorTheme not set — select 'Global Theme' in VS Code", []
        return f"using {ct!r} — select 'Global Theme' in VS Code", []

    if app == "t3":
        parsed, _warns = read_jsonc_dict(ctx.t3_settings_path, "T3 Code")
        if parsed is None:
            return "", []
        dt = parsed.get("defaultTheme")
        if dt != "global-theme":
            state_desc = "unset" if dt is None else repr(dt)
            return f"server defaultTheme is {state_desc} — run 't3 theme set global-theme' (client UI may differ)", []
        return "", []

    return "", []


def detect_inactive_apps(
    ctx: TargetContext,
    *,
    installed: dict[str, bool] | None = None,
    unmanaged: Iterable[str] | None = None,
) -> dict[str, str]:
    """Return `{app: short_reason}` for installed managed apps not configured for 'Global Theme'."""
    inst = installed if installed is not None else detect_installed_apps(ctx)
    unmanaged_set = set(unmanaged or ())
    inactive: dict[str, str] = {}
    for app in VALID_APPS:
        if app in unmanaged_set or not inst.get(app):
            continue
        reason, _ = TARGET_REGISTRY[app].detect_inactive(ctx)
        if reason:
            inactive[app] = reason
    return inactive


# ─── Shared Artifact Generation (Live Preview, Apply & Status) ───────────────


def render_preview_artifacts(
    ctx: TargetContext,
    app: str,
    palette: Palette,
    t3_base: str = DEFAULT_T3_BASE,
    *,
    terminal_bg_shift: int = 0,
    surface_roles: Mapping[str, str] | None = None,
) -> tuple[list[tuple[Path, bytes]], str, list[str]]:
    """Return `(file_writes, detail_str, warnings)` for live-preview targets (`zed`, `sublime`, `t3`)."""
    if app == "zed":
        data = render_zed(
            palette, terminal_bg_shift=terminal_bg_shift, surface_roles=surface_roles
        ).encode("utf-8")
        return [(ctx.zed_theme_path, data)], str(ctx.zed_theme_path), []
    if app == "sublime":
        scheme = render_sublime_scheme(palette).encode("utf-8")
        prefs = render_sublime_prefs().encode("utf-8")
        return [
            (ctx.sublime_scheme_path, scheme),
            (ctx.sublime_prefs_path, prefs),
        ], str(ctx.sublime_scheme_path), []
    if app == "t3":
        resolved_id, base_data, _origin, warns = resolve_t3_base(ctx, t3_base, palette)
        rendered, rwarns = render_t3(
            palette,
            base_data,
            resolved_id,
            terminal_bg_shift=terminal_bg_shift,
            surface_roles=surface_roles,
        )
        warns.extend(rwarns)
        return [(ctx.t3_active_path, rendered.encode("utf-8"))], f"{ctx.t3_active_path} (base: {resolved_id})", warns
    raise ValueError(f"unsupported preview artifact target: {app!r}")


# ─── Individual Target Applicators ───────────────────────────────────────────


def _apply_ghostty(
    ctx: TargetContext,
    spec: TargetRenderInput,
    reload_app: bool = True,
    _include_hints: bool = True,
) -> TargetResult:
    palette = spec.palette
    if not is_ghostty_installed(ctx):
        return TargetResult(app="ghostty", palette_id=palette.id, status="skipped", detail="not installed")
    content = render_ghostty(
        palette, terminal_bg_shift=spec.terminal_bg_shift, surface_roles=spec.surface_roles
    ).encode("utf-8")
    changed = safe_atomic_write(ctx.ghostty_theme_path, content, repo_root=ctx.repo_root)
    hints: list[str] = []
    if reload_app and changed:
        reloaded = False
        if ghostty_supports_sigusr2(ctx):
            pkill = ctx.which("pkill", (Path("/usr/bin"), Path("/bin")))
            if pkill:
                res = ctx.run_cmd([pkill, "-USR2", "-x", "-U", str(os.getuid()), "ghostty"])
                reloaded = res.returncode == 0
        if not reloaded:
            shortcut = "Cmd+Shift+," if ctx.os_name == "macos" else "Ctrl+Shift+,"
            hints.append(f"Ghostty ({shortcut})")
    return TargetResult(
        app="ghostty",
        palette_id=palette.id,
        status="applied" if changed else "unchanged",
        detail=str(ctx.ghostty_theme_path),
        hints=tuple(hints),
    )


def _render_starship_bytes(
    ctx: TargetContext,
    palette: Palette,
    prompt_roles: Mapping[str, str] | None = None,
) -> bytes | None:
    if not ctx.starship_base_path.is_file():
        return None
    base_text = ctx.starship_base_path.read_text(encoding="utf-8")
    return render_starship(base_text, palette, prompt_roles).encode("utf-8")


def _render_dircolors_bytes(
    ctx: TargetContext,
    palette: Palette,
    dircolor_roles: Mapping[str, str] | None = None,
) -> bytes | None:
    if not ctx.dircolors_base_path.is_file():
        return None
    base_text = ctx.dircolors_base_path.read_text(encoding="utf-8")
    return render_dircolors_sh(base_text, palette, dircolor_roles).encode("utf-8")


def _apply_shell(
    ctx: TargetContext,
    spec: TargetRenderInput,
    _reload_app: bool = True,
    _include_hints: bool = True,
) -> TargetResult:
    palette = spec.palette
    content = render_shell(palette).encode("utf-8")

    def _validate_bash(tmp_path: Path) -> None:
        bash = ctx.which("bash", (Path("/opt/homebrew/bin"), Path("/bin"), Path("/usr/bin")))
        if not bash:
            return
        res = ctx.run_cmd([bash, "-n", str(tmp_path)])
        if res.returncode != 0:
            raise ThemeIOError(f"generated shell script failed bash -n: {res.stderr.strip()}")

    changed_pal = safe_atomic_write(
        ctx.shell_palette_path,
        content,
        repo_root=ctx.repo_root,
        validator=_validate_bash,
    )

    changed_ss = False
    ss_bytes = _render_starship_bytes(ctx, palette, spec.prompt_roles)
    if ss_bytes is not None:

        def _validate_toml(tmp_path: Path) -> None:
            try:
                load_toml_file(tmp_path)
            except Exception as exc:
                raise ThemeIOError(f"generated starship.toml failed TOML validation: {exc}") from exc

        changed_ss = safe_atomic_write(
            ctx.starship_config_path,
            ss_bytes,
            repo_root=ctx.repo_root,
            validator=_validate_toml,
        )

    changed_dc = False
    dc_bytes = _render_dircolors_bytes(ctx, palette, spec.dircolor_roles)
    if dc_bytes is not None:
        changed_dc = safe_atomic_write(
            ctx.dircolors_sh_path,
            dc_bytes,
            repo_root=ctx.repo_root,
            validator=_validate_bash,
        )

    parts = [str(ctx.shell_palette_path)]
    if ss_bytes is not None:
        parts.append(str(ctx.starship_config_path))
    if dc_bytes is not None:
        parts.append(str(ctx.dircolors_sh_path))
    return TargetResult(
        app="shell",
        palette_id=palette.id,
        status="applied" if (changed_pal or changed_ss or changed_dc) else "unchanged",
        detail=", ".join(parts),
    )


def _apply_artifact_target(
    ctx: TargetContext,
    app: str,
    installed_fn: Callable[[TargetContext], bool],
    spec: TargetRenderInput,
    *,
    include_hints: bool = True,
) -> TargetResult:
    palette = spec.palette
    if not installed_fn(ctx):
        return TargetResult(app=app, palette_id=palette.id, status="skipped", detail="not installed")

    artifacts, detail, warnings = render_preview_artifacts(
        ctx,
        app,
        palette,
        spec.t3_base,
        terminal_bg_shift=spec.terminal_bg_shift,
        surface_roles=spec.surface_roles,
    )
    any_changed = False
    for path, data in artifacts:
        if safe_atomic_write(path, data, repo_root=ctx.repo_root):
            any_changed = True

    inactive_reason = ""
    if include_hints:
        inactive_reason, parse_warns = _detect_app_inactive(ctx, app)
        warnings.extend(parse_warns)

    return TargetResult(
        app=app,
        palette_id=palette.id,
        status="applied" if any_changed else "unchanged",
        detail=detail,
        warnings=tuple(warnings),
        inactive_reason=inactive_reason,
    )


def _vscode_manifest_matches(ext_dir: Path, expected_pkg_json: str) -> bool:
    pkg_file = ext_dir / "package.json"
    if not pkg_file.is_file():
        return False
    try:
        actual = json.loads(pkg_file.read_text(encoding="utf-8"))
        expected = json.loads(expected_pkg_json)
    except (OSError, ValueError):
        return False
    if not isinstance(actual, dict):
        return False
    return all(actual.get(k) == expected.get(k) for k in ("name", "publisher", "version", "contributes"))


def _locate_vscode_ext_dir(
    ctx: TargetContext,
    code_bin: str,
    *,
    expected_pkg: str | None = None,
) -> Path | None:
    # Fast path: read ~/.vscode/extensions/extensions.json first (~1ms vs ~1s Electron CLI spawn)
    ext_json = ctx.home / ".vscode" / "extensions" / "extensions.json"
    if ext_json.is_file():
        with contextlib.suppress(OSError, ValueError):
            entries = json.loads(ext_json.read_text(encoding="utf-8"))
            if isinstance(entries, list):
                for entry in entries:
                    ident = entry.get("identifier", {}) if isinstance(entry, dict) else {}
                    if isinstance(ident, dict) and str(ident.get("id", "")).lower() == VSCODE_EXTENSION_ID:
                        loc = entry.get("location", {})
                        loc_path = loc.get("path") if isinstance(loc, dict) else None
                        if isinstance(loc_path, str):
                            p = Path(loc_path)
                            if (p / "package.json").is_file() and (
                                expected_pkg is None or _vscode_manifest_matches(p, expected_pkg)
                            ):
                                return p

    # Fallback: query VS Code CLI (handles custom --extensions-dir or stale extensions.json)
    res = ctx.run_cmd([code_bin, "--locate-extension", VSCODE_EXTENSION_ID])
    if res.returncode == 0:
        for line in (res.stdout or "").splitlines():
            cand = line.strip()
            if cand:
                p = Path(cand)
                if (p / "package.json").is_file():
                    return p
    return None


def _apply_vscode(
    ctx: TargetContext,
    spec: TargetRenderInput,
    _reload_app: bool = True,
    include_hints: bool = True,
) -> TargetResult:
    palette = spec.palette
    code_bin = find_vscode(ctx)
    if not code_bin:
        reason = "code CLI not in PATH" if has_macos_app(ctx, "Visual Studio Code.app") else "not installed"
        return TargetResult(app="vscode", palette_id=palette.id, status="skipped", detail=reason)

    expected_pkg = render_vscode_package_json()
    ext_dir = _locate_vscode_ext_dir(ctx, code_bin, expected_pkg=expected_pkg)
    installed_now = False

    if ext_dir is None or not _vscode_manifest_matches(ext_dir, expected_pkg):
        vsix_bytes = build_vscode_vsix(
            palette, terminal_bg_shift=spec.terminal_bg_shift, surface_roles=spec.surface_roles
        )
        fd, tmp_vsix = tempfile.mkstemp(prefix="dot-theme-", suffix=".vsix")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(vsix_bytes)
            os.chmod(tmp_vsix, 0o600)
            res = ctx.run_cmd([code_bin, "--install-extension", tmp_vsix, "--force"])
            if res.returncode != 0:
                return TargetResult(
                    app="vscode",
                    palette_id=palette.id,
                    status="error",
                    detail=f"code --install-extension failed: {(res.stderr or res.stdout).strip()}",
                )
            installed_now = True
        finally:
            try:
                os.unlink(tmp_vsix)
            except OSError:
                pass
        ext_dir = _locate_vscode_ext_dir(ctx, code_bin, expected_pkg=expected_pkg)
        if ext_dir is None:
            return TargetResult(
                app="vscode",
                palette_id=palette.id,
                status="error",
                detail="installed dot.dot-theme VSIX, but could not locate installed extension directory",
            )

    if not _vscode_manifest_matches(ext_dir, expected_pkg):
        return TargetResult(
            app="vscode",
            palette_id=palette.id,
            status="error",
            detail=f"located extension at {ext_dir} does not match expected {VSCODE_EXTENSION_ID} manifest",
        )

    theme_path = ext_dir / "themes" / "global-theme.json"
    changed = safe_atomic_write(
        theme_path,
        render_vscode_theme(
            palette, terminal_bg_shift=spec.terminal_bg_shift, surface_roles=spec.surface_roles
        ).encode("utf-8"),
        repo_root=ctx.repo_root,
    )
    inactive_reason, warnings = _detect_app_inactive(ctx, "vscode") if include_hints else ("", [])
    hints = ("VS Code (Reload Window)",) if ((changed or installed_now) and not inactive_reason) else ()
    return TargetResult(
        app="vscode",
        palette_id=palette.id,
        status="applied" if (changed or installed_now) else "unchanged",
        detail=str(theme_path),
        warnings=tuple(warnings),
        hints=hints,
        inactive_reason=inactive_reason,
    )


def _bat_list_themes(ctx: TargetContext, bat_bin: str) -> set[str] | None:
    res = ctx.run_cmd([bat_bin, "--list-themes"])
    if res.returncode != 0:
        return None
    return {line.strip() for line in (res.stdout or "").splitlines() if line.strip()}


def _delta_list_themes(ctx: TargetContext, delta_bin: str) -> set[str] | None:
    res = ctx.run_cmd([delta_bin, "--list-syntax-themes"])
    if res.returncode != 0:
        return None
    names: set[str] = set()
    for line in (res.stdout or "").splitlines():
        if "\t" in line:
            names.add(line.split("\t", 1)[1].strip())
        elif line.strip():
            names.add(line.strip())
    return names


def _write_managed_file(
    path: Path,
    content: str,
    *,
    repo_root: Path,
    unmanaged_hint: str,
    warnings: list[str],
) -> bool:
    if path.exists() or path.is_symlink():
        assert_not_symlink_or_nonregular(path)
        existing_text = path.read_text(encoding="utf-8", errors="replace")
        if not existing_text.startswith(BAT_MANAGED_HEADER):
            warnings.append(f"skipped writing unmanaged {path} ({unmanaged_hint})")
            return False
    return safe_atomic_write(path, content.encode("utf-8"), repo_root=repo_root)


def _apply_bat(
    ctx: TargetContext,
    spec: TargetRenderInput,
    _reload_app: bool = True,
    include_hints: bool = True,
) -> TargetResult:
    palette = spec.palette
    bat_bin = find_bat(ctx)
    if not bat_bin:
        return TargetResult(app="bat", palette_id=palette.id, status="skipped", detail="not installed")

    bat_paths, err = resolve_bat_paths(ctx, bat_bin, need_cache=True)
    if bat_paths is None:
        return TargetResult(app="bat", palette_id=palette.id, status="error", detail=err or "bat --config-dir failed")

    bat_config_file = bat_paths.config_file
    bat_cache_dir = bat_paths.cache_dir
    tmtheme_path = bat_paths.tmtheme_path
    tm_changed = safe_atomic_write(tmtheme_path, render_tmtheme(palette), repo_root=ctx.repo_root)

    warnings: list[str] = []
    themes_bin = (bat_cache_dir / "themes.bin") if bat_cache_dir else None
    cache_stale = False
    if themes_bin is not None:
        if not themes_bin.is_file():
            cache_stale = True
        else:
            try:
                if tmtheme_path.stat().st_mtime > themes_bin.stat().st_mtime:
                    cache_stale = True
            except OSError:
                cache_stale = True

    bat_themes: set[str] | None = None
    needs_rebuild = tm_changed or cache_stale
    if not needs_rebuild:
        bat_themes = _bat_list_themes(ctx, bat_bin)
        needs_rebuild = bat_themes is None or "global-theme" not in bat_themes

    rebuilt = False
    if needs_rebuild:
        if bat_cache_dir is not None:
            ensure_not_under_repo(bat_cache_dir, ctx.repo_root)
        build_res = ctx.run_cmd([bat_bin, "cache", "--build"])
        if build_res.returncode != 0:
            return TargetResult(
                app="bat",
                palette_id=palette.id,
                status="error",
                detail=f"bat cache --build failed: {(build_res.stderr or build_res.stdout).strip()}",
            )
        rebuilt = True
        bat_themes = _bat_list_themes(ctx, bat_bin)

    cfg_changed = False
    if bat_themes is not None and "global-theme" in bat_themes:
        bat_cfg_text = f'{BAT_MANAGED_HEADER}\n--theme="global-theme"\n'
        cfg_changed = _write_managed_file(
            bat_config_file,
            bat_cfg_text,
            repo_root=ctx.repo_root,
            unmanaged_hint=f"add '--theme=\"global-theme\"' manually or prepend '{BAT_MANAGED_HEADER}'",
            warnings=warnings,
        )
    else:
        warnings.append("bat --list-themes does not include 'global-theme'; skipped writing bat config")

    delta_changed = False
    delta_bin = find_delta(ctx)
    if delta_bin:
        delta_themes = _delta_list_themes(ctx, delta_bin)
        if delta_themes is not None and "global-theme" in delta_themes:
            delta_text = (
                f"{BAT_MANAGED_HEADER}\n"
                "[delta]\n"
                "\tsyntax-theme = global-theme\n"
                "\tdark = true\n"
            )
            delta_changed = _write_managed_file(
                ctx.delta_gitconfig_path,
                delta_text,
                repo_root=ctx.repo_root,
                unmanaged_hint=f"add 'syntax-theme = global-theme' manually or prepend '{BAT_MANAGED_HEADER}'",
                warnings=warnings,
            )
        else:
            warnings.append(
                "delta --list-syntax-themes does not include 'global-theme' (possible bat/delta syntect mismatch)"
            )
            if ctx.delta_gitconfig_path.is_file() and not ctx.delta_gitconfig_path.is_symlink():
                existing_delta = ctx.delta_gitconfig_path.read_text(encoding="utf-8", errors="replace")
                if existing_delta.startswith(BAT_MANAGED_HEADER) and safe_unlink(
                    ctx.delta_gitconfig_path, repo_root=ctx.repo_root
                ):
                    delta_changed = True
                    warnings.append(f"removed stale {ctx.delta_gitconfig_path} so git diff stays healthy")

    any_change = tm_changed or rebuilt or cfg_changed or delta_changed
    inactive_reason = ""
    if include_hints:
        inactive_reason, _ = _detect_app_inactive(ctx, "bat")
    return TargetResult(
        app="bat",
        palette_id=palette.id,
        status="applied" if any_change else "unchanged",
        detail=str(tmtheme_path),
        warnings=tuple(warnings),
        inactive_reason=inactive_reason,
    )


# ─── Unmanage, Managed Paths, Probe & Diff Helpers ───────────────────────────


def _unlink_if_regular(path: Path, *, repo_root: Path) -> bool:
    if not path.exists() or path.is_symlink():
        return False
    return safe_unlink(path, repo_root=repo_root)


def _unmanage_ghostty(ctx: TargetContext) -> TargetResult:
    removed = _unlink_if_regular(ctx.ghostty_theme_path, repo_root=ctx.repo_root)
    detail = f"removed {ctx.ghostty_theme_path}" if removed else "app default (unmanaged)"
    return TargetResult(
        app="ghostty", palette_id=UNMANAGED_VALUE, status="unmanaged", detail=detail, changed=removed
    )


def _unmanage_shell(ctx: TargetContext) -> TargetResult:
    r1 = _unlink_if_regular(ctx.shell_palette_path, repo_root=ctx.repo_root)
    r2 = _unlink_if_regular(ctx.starship_config_path, repo_root=ctx.repo_root)
    r3 = _unlink_if_regular(ctx.dircolors_sh_path, repo_root=ctx.repo_root)
    removed = [
        str(p)
        for p, ok in (
            (ctx.shell_palette_path, r1),
            (ctx.starship_config_path, r2),
            (ctx.dircolors_sh_path, r3),
        )
        if ok
    ]
    detail = f"removed {', '.join(removed)}" if removed else "app default (unmanaged)"
    return TargetResult(
        app="shell", palette_id=UNMANAGED_VALUE, status="unmanaged", detail=detail, changed=bool(removed)
    )


def _unmanage_zed(ctx: TargetContext) -> TargetResult:
    removed = _unlink_if_regular(ctx.zed_theme_path, repo_root=ctx.repo_root)
    detail = f"removed {ctx.zed_theme_path}" if removed else "app default (unmanaged)"
    return TargetResult(
        app="zed", palette_id=UNMANAGED_VALUE, status="unmanaged", detail=detail, changed=removed
    )


def _unmanage_sublime(ctx: TargetContext) -> TargetResult:
    r1 = _unlink_if_regular(ctx.sublime_scheme_path, repo_root=ctx.repo_root)
    r2 = _unlink_if_regular(ctx.sublime_prefs_path, repo_root=ctx.repo_root)
    detail = f"removed {ctx.sublime_dot_dir} artifacts" if (r1 or r2) else "app default (unmanaged)"
    return TargetResult(
        app="sublime", palette_id=UNMANAGED_VALUE, status="unmanaged", detail=detail, changed=bool(r1 or r2)
    )


def _unmanage_t3(ctx: TargetContext) -> TargetResult:
    removed = _unlink_if_regular(ctx.t3_active_path, repo_root=ctx.repo_root)
    detail = f"removed {ctx.t3_active_path}" if removed else "app default (unmanaged)"
    return TargetResult(
        app="t3", palette_id=UNMANAGED_VALUE, status="unmanaged", detail=detail, changed=removed
    )


def _unmanage_vscode(ctx: TargetContext) -> TargetResult:
    return TargetResult(
        app="vscode",
        palette_id=UNMANAGED_VALUE,
        status="unmanaged",
        detail="app default (unmanaged; VS Code keeps its chosen workbench.colorTheme)",
        changed=False,
    )


def _unmanage_bat(ctx: TargetContext) -> TargetResult:
    removed_any = False
    bat_bin = find_bat(ctx)
    if bat_bin:
        bat_paths, _err = resolve_bat_paths(ctx, bat_bin, need_cache=True)
        if bat_paths is not None:
            tm_removed = _unlink_if_regular(bat_paths.tmtheme_path, repo_root=ctx.repo_root)
            removed_any = removed_any or tm_removed
            if (
                bat_paths.config_file.is_file()
                and not bat_paths.config_file.is_symlink()
                and bat_paths.config_file.read_text(encoding="utf-8", errors="replace").startswith(BAT_MANAGED_HEADER)
            ):
                removed_any = safe_unlink(bat_paths.config_file, repo_root=ctx.repo_root) or removed_any
            if tm_removed:
                if bat_paths.cache_dir is not None:
                    ensure_not_under_repo(bat_paths.cache_dir, ctx.repo_root)
                ctx.run_cmd([bat_bin, "cache", "--build"])
    if (
        ctx.delta_gitconfig_path.is_file()
        and not ctx.delta_gitconfig_path.is_symlink()
        and ctx.delta_gitconfig_path.read_text(encoding="utf-8", errors="replace").startswith(BAT_MANAGED_HEADER)
    ):
        removed_any = safe_unlink(ctx.delta_gitconfig_path, repo_root=ctx.repo_root) or removed_any
    detail = "removed managed bat/delta theme files" if removed_any else "app default (unmanaged)"
    return TargetResult(
        app="bat", palette_id=UNMANAGED_VALUE, status="unmanaged", detail=detail, changed=removed_any
    )


def _bat_managed_paths(ctx: TargetContext) -> list[Path]:
    paths: list[Path] = []
    bat_bin = find_bat(ctx)
    if bat_bin:
        bat_paths, _err = resolve_bat_paths(ctx, bat_bin)
        if bat_paths is not None:
            paths.extend([bat_paths.tmtheme_path, bat_paths.config_file])
    if find_delta(ctx):
        paths.append(ctx.delta_gitconfig_path)
    return paths


def _bat_removable_paths(ctx: TargetContext) -> list[Path]:
    removable: list[Path] = []
    bat_bin = find_bat(ctx)
    if bat_bin:
        bat_paths, _err = resolve_bat_paths(ctx, bat_bin)
        if bat_paths is not None:
            if bat_paths.tmtheme_path.is_file() and not bat_paths.tmtheme_path.is_symlink():
                removable.append(bat_paths.tmtheme_path)
            if (
                bat_paths.config_file.is_file()
                and not bat_paths.config_file.is_symlink()
                and bat_paths.config_file.read_text(encoding="utf-8", errors="replace").startswith(BAT_MANAGED_HEADER)
            ):
                removable.append(bat_paths.config_file)
    if (
        ctx.delta_gitconfig_path.is_file()
        and not ctx.delta_gitconfig_path.is_symlink()
        and ctx.delta_gitconfig_path.read_text(encoding="utf-8", errors="replace").startswith(BAT_MANAGED_HEADER)
    ):
        removable.append(ctx.delta_gitconfig_path)
    return removable


def _default_removable_paths(managed_fn: Callable[[TargetContext], list[Path]]) -> Callable[[TargetContext], list[Path]]:
    return lambda ctx: [p for p in managed_fn(ctx) if p.is_file() and not p.is_symlink()]


def _shell_managed_paths(ctx: TargetContext) -> list[Path]:
    paths = [ctx.shell_palette_path]
    if ctx.starship_base_path.is_file():
        paths.append(ctx.starship_config_path)
    if ctx.dircolors_base_path.is_file():
        paths.append(ctx.dircolors_sh_path)
    return paths


def _vscode_managed_paths(_ctx: TargetContext) -> list[Path]:
    # `_unmanage_vscode` leaves the local VSIX extension intact so VS Code keeps its chosen workbench.colorTheme.
    return []


def _probe_ghostty(ctx: TargetContext, spec: TargetRenderInput, _warns: list[str]) -> str:
    if not is_ghostty_installed(ctx):
        return "skipped (not installed)"
    return _bytes_state(
        ctx.ghostty_theme_path,
        render_ghostty(
            spec.palette, terminal_bg_shift=spec.terminal_bg_shift, surface_roles=spec.surface_roles
        ).encode("utf-8"),
    )


def _probe_shell(ctx: TargetContext, spec: TargetRenderInput, _warns: list[str]) -> str:
    try:
        st = _bytes_state(ctx.shell_palette_path, render_shell(spec.palette).encode("utf-8"))
        if st != "synced":
            return st
        ss_bytes = _render_starship_bytes(ctx, spec.palette, spec.prompt_roles)
        if ss_bytes is not None:
            st_ss = _bytes_state(ctx.starship_config_path, ss_bytes)
            if st_ss != "synced":
                return st_ss
        dc_bytes = _render_dircolors_bytes(ctx, spec.palette, spec.dircolor_roles)
        if dc_bytes is not None:
            return _bytes_state(ctx.dircolors_sh_path, dc_bytes)
        return "synced"
    except (RenderError, ThemeIOError, ValueError, OSError) as exc:
        return f"error ({exc})"


def _probe_artifact_target(
    ctx: TargetContext,
    app: str,
    installed_fn: Callable[[TargetContext], bool],
    spec: TargetRenderInput,
    warnings: list[str],
) -> str:
    if not installed_fn(ctx):
        return "skipped (not installed)"
    try:
        artifacts, _detail, bwarns = render_preview_artifacts(
            ctx,
            app,
            spec.palette,
            spec.t3_base,
            terminal_bg_shift=spec.terminal_bg_shift,
            surface_roles=spec.surface_roles,
        )
        warnings.extend(bwarns)
    except (RenderError, ThemeIOError, ValueError, OSError) as exc:
        return f"error ({exc})"
    for p, data in artifacts:
        st = _bytes_state(p, data)
        if st != "synced":
            return st
    return "synced"


def _probe_vscode(ctx: TargetContext, spec: TargetRenderInput, _warns: list[str]) -> str:
    code_bin = find_vscode(ctx)
    if not code_bin:
        reason = "code CLI not in PATH" if has_macos_app(ctx, "Visual Studio Code.app") else "not installed"
        return f"skipped ({reason})"
    expected_pkg = render_vscode_package_json()
    ext_dir = _locate_vscode_ext_dir(ctx, code_bin, expected_pkg=expected_pkg)
    if ext_dir is None:
        return "missing (VSIX not installed)"
    if not _vscode_manifest_matches(ext_dir, expected_pkg):
        return "drifted (manifest)"
    return _bytes_state(
        ext_dir / "themes" / "global-theme.json",
        render_vscode_theme(
            spec.palette, terminal_bg_shift=spec.terminal_bg_shift, surface_roles=spec.surface_roles
        ).encode("utf-8"),
    )


def _probe_bat(ctx: TargetContext, spec: TargetRenderInput, _warns: list[str]) -> str:
    bat_bin = find_bat(ctx)
    if not bat_bin:
        return "skipped (not installed)"
    bat_paths, _err = resolve_bat_paths(ctx, bat_bin, need_cache=True)
    if bat_paths is None:
        return "error (bat --config-dir)"
    st = _bytes_state(bat_paths.tmtheme_path, render_tmtheme(spec.palette))
    if st != "synced":
        return st
    themes_bin = (bat_paths.cache_dir / "themes.bin") if bat_paths.cache_dir is not None else None
    if themes_bin is not None:
        try:
            if not themes_bin.is_file() or bat_paths.tmtheme_path.stat().st_mtime > themes_bin.stat().st_mtime:
                return "drifted (cache rebuild needed; run 'theme apply --app bat')"
        except OSError:
            return "drifted (cache rebuild needed; run 'theme apply --app bat')"
    bat_themes = _bat_list_themes(ctx, bat_bin)
    if bat_themes is None or "global-theme" not in bat_themes:
        return "drifted (cache rebuild needed; run 'theme apply --app bat')"
    if not bat_paths.config_file.exists() and not bat_paths.config_file.is_symlink():
        return "missing (bat config; run 'theme apply --app bat')"
    if bat_paths.config_file.is_file() and not bat_paths.config_file.is_symlink():
        expected_cfg = f'{BAT_MANAGED_HEADER}\n--theme="global-theme"\n'
        cur_cfg = bat_paths.config_file.read_text(encoding="utf-8", errors="replace")
        if cur_cfg.startswith(BAT_MANAGED_HEADER) and cur_cfg != expected_cfg:
            return "drifted (bat config; run 'theme apply --app bat')"
    delta_bin = find_delta(ctx)
    if delta_bin:
        delta_themes = _delta_list_themes(ctx, delta_bin)
        if delta_themes is not None and "global-theme" in delta_themes:
            expected_delta = (
                f"{BAT_MANAGED_HEADER}\n"
                "[delta]\n"
                "\tsyntax-theme = global-theme\n"
                "\tdark = true\n"
            )
            if not ctx.delta_gitconfig_path.exists() and not ctx.delta_gitconfig_path.is_symlink():
                return "missing (delta.gitconfig; run 'theme apply --app bat')"
            if ctx.delta_gitconfig_path.is_file() and not ctx.delta_gitconfig_path.is_symlink():
                cur_delta = ctx.delta_gitconfig_path.read_text(encoding="utf-8", errors="replace")
                if cur_delta.startswith(BAT_MANAGED_HEADER) and cur_delta != expected_delta:
                    return "drifted (delta.gitconfig; run 'theme apply --app bat')"
    return "synced"


def _diff_pairs(app: str, pid: str, pairs: list[tuple[Path, bytes]]) -> list[DiffItem]:
    items: list[DiffItem] = []
    for path, expected in pairs:
        st = _bytes_state(path, expected)
        if st == "synced":
            items.append(DiffItem(app=app, palette_id=pid, action="unchanged", path=path, detail="synced"))
        elif st == "missing":
            items.append(DiffItem(app=app, palette_id=pid, action="create", path=path, detail="new file"))
        elif st == "drifted":
            items.append(DiffItem(app=app, palette_id=pid, action="update", path=path, detail="content differs"))
        else:
            items.append(DiffItem(app=app, palette_id=pid, action="error", path=path, detail=st))
    return items


def _plan_ghostty_diff(ctx: TargetContext, spec: TargetRenderInput) -> list[DiffItem]:
    pairs = [
        (
            ctx.ghostty_theme_path,
            render_ghostty(
                spec.palette,
                terminal_bg_shift=spec.terminal_bg_shift,
                surface_roles=spec.surface_roles,
            ).encode("utf-8"),
        )
    ]
    return _diff_pairs("ghostty", spec.palette.id, pairs)


def _plan_shell_diff(ctx: TargetContext, spec: TargetRenderInput) -> list[DiffItem]:
    pid = spec.palette.id
    try:
        pairs = [(ctx.shell_palette_path, render_shell(spec.palette).encode("utf-8"))]
        ss_bytes = _render_starship_bytes(ctx, spec.palette, spec.prompt_roles)
        if ss_bytes is not None:
            pairs.append((ctx.starship_config_path, ss_bytes))
        dc_bytes = _render_dircolors_bytes(ctx, spec.palette, spec.dircolor_roles)
        if dc_bytes is not None:
            pairs.append((ctx.dircolors_sh_path, dc_bytes))
    except (OSError, ThemeIOError, RenderError, ValueError, TypeError) as exc:
        return [DiffItem(app="shell", palette_id=pid, action="error", detail=str(exc))]
    return _diff_pairs("shell", pid, pairs)


def _plan_artifact_diff(ctx: TargetContext, app: str, spec: TargetRenderInput) -> list[DiffItem]:
    pid = spec.palette.id
    try:
        pairs, _det, _w = render_preview_artifacts(
            ctx,
            app,
            spec.palette,
            spec.t3_base,
            terminal_bg_shift=spec.terminal_bg_shift,
            surface_roles=spec.surface_roles,
        )
    except (OSError, ThemeIOError, RenderError, ValueError, TypeError) as exc:
        return [DiffItem(app=app, palette_id=pid, action="error", detail=str(exc))]
    return _diff_pairs(app, pid, pairs)


def _plan_probe_diff(
    ctx: TargetContext,
    app: str,
    spec: TargetRenderInput,
    probe_fn: Callable[[TargetContext, TargetRenderInput, list[str]], str],
    managed_paths_fn: Callable[[TargetContext], list[Path]],
) -> list[DiffItem]:
    pid = spec.palette.id
    st = probe_fn(ctx, spec, [])
    paths = managed_paths_fn(ctx)
    first_path = paths[0] if paths else None
    if st == "synced":
        return [DiffItem(app=app, palette_id=pid, action="unchanged", path=first_path, detail="synced")]
    if st.startswith("missing"):
        return [DiffItem(app=app, palette_id=pid, action="create", path=first_path, detail=st)]
    if st.startswith("drifted"):
        return [DiffItem(app=app, palette_id=pid, action="update", path=first_path, detail=st)]
    if st.startswith("skipped"):
        return [DiffItem(app=app, palette_id=pid, action="skipped", detail=st)]
    return [DiffItem(app=app, palette_id=pid, action="error", path=first_path, detail=st)]


# ─── Target Adapter Registry ─────────────────────────────────────────────────


@dataclass(frozen=True)
class TargetAdapter:
    """Declarative plugin descriptor unifying install check, artifacts, apply, probe, diff, and unmanage."""

    name: str
    supports_live_preview: bool
    is_installed: Callable[[TargetContext], bool]
    preview_paths: Callable[[TargetContext], list[Path]]
    apply_fn: Callable[[TargetContext, TargetRenderInput, bool, bool], TargetResult]
    probe_state: Callable[[TargetContext, TargetRenderInput, list[str]], str]
    plan_diff: Callable[[TargetContext, TargetRenderInput], list[DiffItem]]
    detect_inactive: Callable[[TargetContext], tuple[str, list[str]]]
    unmanage: Callable[[TargetContext], TargetResult]
    managed_paths: Callable[[TargetContext], list[Path]]
    removable_paths: Callable[[TargetContext], list[Path]]


def _is_t3_installed(ctx: TargetContext) -> bool:
    return ctx.t3_userdata_dir.is_dir()


_GHOSTTY_PATHS: Callable[[TargetContext], list[Path]] = lambda ctx: [ctx.ghostty_theme_path]
_ZED_PATHS: Callable[[TargetContext], list[Path]] = lambda ctx: [ctx.zed_theme_path]
_SUBLIME_PATHS: Callable[[TargetContext], list[Path]] = lambda ctx: [ctx.sublime_scheme_path, ctx.sublime_prefs_path]
_T3_PATHS: Callable[[TargetContext], list[Path]] = lambda ctx: [ctx.t3_active_path]

TARGET_REGISTRY: dict[str, TargetAdapter] = {
    "ghostty": TargetAdapter(
        name="ghostty",
        supports_live_preview=False,
        is_installed=is_ghostty_installed,
        preview_paths=lambda _ctx: [],
        apply_fn=_apply_ghostty,
        probe_state=_probe_ghostty,
        plan_diff=_plan_ghostty_diff,
        detect_inactive=lambda _ctx: ("", []),
        unmanage=_unmanage_ghostty,
        managed_paths=_GHOSTTY_PATHS,
        removable_paths=_default_removable_paths(_GHOSTTY_PATHS),
    ),
    "shell": TargetAdapter(
        name="shell",
        supports_live_preview=False,
        is_installed=lambda _ctx: True,
        preview_paths=lambda _ctx: [],
        apply_fn=_apply_shell,
        probe_state=_probe_shell,
        plan_diff=_plan_shell_diff,
        detect_inactive=lambda _ctx: ("", []),
        unmanage=_unmanage_shell,
        managed_paths=_shell_managed_paths,
        removable_paths=_default_removable_paths(_shell_managed_paths),
    ),
    "bat": TargetAdapter(
        name="bat",
        supports_live_preview=False,
        is_installed=lambda ctx: bool(find_bat(ctx)),
        preview_paths=lambda _ctx: [],
        apply_fn=_apply_bat,
        probe_state=_probe_bat,
        plan_diff=lambda ctx, spec: _plan_probe_diff(ctx, "bat", spec, _probe_bat, _bat_managed_paths),
        detect_inactive=lambda ctx: _detect_app_inactive(ctx, "bat"),
        unmanage=_unmanage_bat,
        managed_paths=_bat_managed_paths,
        removable_paths=_bat_removable_paths,
    ),
    "zed": TargetAdapter(
        name="zed",
        supports_live_preview=True,
        is_installed=is_zed_installed,
        preview_paths=lambda ctx: [ctx.zed_theme_path] if is_zed_installed(ctx) else [],
        apply_fn=lambda ctx, spec, _reload, hints: _apply_artifact_target(
            ctx, "zed", is_zed_installed, spec, include_hints=hints
        ),
        probe_state=lambda ctx, spec, warns: _probe_artifact_target(ctx, "zed", is_zed_installed, spec, warns),
        plan_diff=lambda ctx, spec: _plan_artifact_diff(ctx, "zed", spec),
        detect_inactive=lambda ctx: _detect_app_inactive(ctx, "zed"),
        unmanage=_unmanage_zed,
        managed_paths=_ZED_PATHS,
        removable_paths=_default_removable_paths(_ZED_PATHS),
    ),
    "sublime": TargetAdapter(
        name="sublime",
        supports_live_preview=True,
        is_installed=is_sublime_installed,
        preview_paths=lambda ctx: [ctx.sublime_scheme_path, ctx.sublime_prefs_path] if is_sublime_installed(ctx) else [],
        apply_fn=lambda ctx, spec, _reload, hints: _apply_artifact_target(
            ctx, "sublime", is_sublime_installed, spec, include_hints=hints
        ),
        probe_state=lambda ctx, spec, warns: _probe_artifact_target(ctx, "sublime", is_sublime_installed, spec, warns),
        plan_diff=lambda ctx, spec: _plan_artifact_diff(ctx, "sublime", spec),
        detect_inactive=lambda ctx: _detect_app_inactive(ctx, "sublime"),
        unmanage=_unmanage_sublime,
        managed_paths=_SUBLIME_PATHS,
        removable_paths=_default_removable_paths(_SUBLIME_PATHS),
    ),
    "vscode": TargetAdapter(
        name="vscode",
        supports_live_preview=False,
        is_installed=is_vscode_installed,
        preview_paths=lambda _ctx: [],
        apply_fn=_apply_vscode,
        probe_state=_probe_vscode,
        plan_diff=lambda ctx, spec: _plan_probe_diff(ctx, "vscode", spec, _probe_vscode, _vscode_managed_paths),
        detect_inactive=lambda ctx: _detect_app_inactive(ctx, "vscode"),
        unmanage=_unmanage_vscode,
        managed_paths=_vscode_managed_paths,
        removable_paths=_default_removable_paths(_vscode_managed_paths),
    ),
    "t3": TargetAdapter(
        name="t3",
        supports_live_preview=True,
        is_installed=_is_t3_installed,
        preview_paths=lambda ctx: [ctx.t3_active_path] if _is_t3_installed(ctx) else [],
        apply_fn=lambda ctx, spec, _reload, hints: _apply_artifact_target(
            ctx, "t3", _is_t3_installed, spec, include_hints=hints
        ),
        probe_state=lambda ctx, spec, warns: _probe_artifact_target(ctx, "t3", _is_t3_installed, spec, warns),
        plan_diff=lambda ctx, spec: _plan_artifact_diff(ctx, "t3", spec),
        detect_inactive=lambda ctx: _detect_app_inactive(ctx, "t3"),
        unmanage=_unmanage_t3,
        managed_paths=_T3_PATHS,
        removable_paths=_default_removable_paths(_T3_PATHS),
    ),
}

LIVE_PREVIEW_APPS: frozenset[str] = frozenset(
    name for name, adapter in TARGET_REGISTRY.items() if adapter.supports_live_preview
)


def _spec_from_effective(effective: EffectiveSelection, palette: Palette) -> TargetRenderInput:
    return TargetRenderInput(
        palette=palette,
        t3_base=effective.t3_base,
        terminal_bg_shift=effective.terminal_bg_shift,
        surface_roles=effective.surface_roles,
        prompt_roles=effective.prompt_roles,
        dircolor_roles=effective.dircolor_roles,
    )


def apply_single_target(
    ctx: TargetContext,
    app: str,
    palette: Palette,
    *,
    t3_base: str = DEFAULT_T3_BASE,
    prompt_roles: Mapping[str, str] | None = None,
    dircolor_roles: Mapping[str, str] | None = None,
    terminal_bg_shift: int = 0,
    surface_roles: Mapping[str, str] | None = None,
    reload_apps: bool = True,
    include_hints: bool = True,
) -> TargetResult:
    try:
        adapter = TARGET_REGISTRY.get(app)
        if adapter is None:
            raise ValueError(f"unknown app target: {app!r}")
        spec = TargetRenderInput(
            palette=palette,
            t3_base=t3_base,
            terminal_bg_shift=terminal_bg_shift,
            surface_roles=surface_roles,
            prompt_roles=prompt_roles,
            dircolor_roles=dircolor_roles,
        )
        return adapter.apply_fn(ctx, spec, reload_apps, include_hints)
    except (OSError, ThemeIOError, RenderError, ValueError, TypeError) as exc:
        return TargetResult(app=app, palette_id=palette.id, status="error", detail=str(exc))


def theme_gen_path(ctx: TargetContext) -> Path:
    return ctx.xdg_state_home / "dot" / "theme.gen"


def bump_theme_generation(ctx: TargetContext) -> None:
    """Write a monotonic generation stamp so open shells auto-refresh palettes on next prompt."""
    gen_file = theme_gen_path(ctx)
    try:
        safe_atomic_write(gen_file, f"{time.time_ns()}\n".encode(), repo_root=ctx.repo_root)
    except (ThemeIOError, OSError):
        pass


def apply_effective(
    ctx: TargetContext,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
    *,
    apps: Iterable[str] | None = None,
    reload_apps: bool = True,
    include_hints: bool = True,
) -> list[TargetResult]:
    app_set = set(apps) if apps is not None else None
    selected = list(VALID_APPS) if app_set is None else [a for a in VALID_APPS if a in app_set]
    results: list[TargetResult] = []
    for app in selected:
        pid = effective.per_app[app]
        if pid == UNMANAGED_VALUE:
            try:
                results.append(TARGET_REGISTRY[app].unmanage(ctx))
            except (OSError, ThemeIOError, ValueError) as exc:
                results.append(TargetResult(app=app, palette_id=UNMANAGED_VALUE, status="error", detail=str(exc)))
            continue
        pal = catalog.palettes[pid]
        results.append(
            apply_single_target(
                ctx,
                app,
                pal,
                t3_base=effective.t3_base,
                prompt_roles=effective.prompt_roles,
                dircolor_roles=effective.dircolor_roles,
                terminal_bg_shift=effective.terminal_bg_shift,
                surface_roles=effective.surface_roles,
                reload_apps=reload_apps,
                include_hints=include_hints,
            )
        )

    if any(r.app in ("shell", "ghostty", "t3") and r.changed for r in results):
        bump_theme_generation(ctx)

    # T3's live reload of global-theme.json resets its embedded terminal ANSI colors ~100ms later
    if include_hints:
        by_app = {r.app: r for r in results}
        sh_res = by_app.get("shell")
        t3_res = by_app.get("t3")
        if (
            t3_res is not None
            and t3_res.status == "applied"
            and (sh_res is None or sh_res.status in ("applied", "unchanged"))
        ):
            target_res = sh_res if sh_res is not None else t3_res
            if "Shell (auto-syncs on next prompt or apply_palette)" not in target_res.hints:
                idx = results.index(target_res)
                results[idx] = replace(
                    target_res,
                    hints=target_res.hints + ("Shell (auto-syncs on next prompt or apply_palette)",),
                )

    return results


def live_preview_paths_for_apps(ctx: TargetContext, apps: Iterable[str]) -> list[Path]:
    """Return all file paths mutated during `theme pick` live preview for `apps`."""
    app_set = set(apps)
    paths: list[Path] = []
    for app in VALID_APPS:
        if app in app_set:
            paths.extend(TARGET_REGISTRY[app].preview_paths(ctx))
    return paths


# ─── Dry-Run Diff & Explain Introspection (`theme diff`, `theme explain`) ────


def plan_target_diffs(
    ctx: TargetContext,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
    *,
    apps: Iterable[str] | None = None,
) -> list[DiffItem]:
    """Compute a read-only dry-run plan of file creates/updates/removals for `theme diff`."""
    app_set = set(apps) if apps is not None else None
    selected = list(VALID_APPS) if app_set is None else [a for a in VALID_APPS if a in app_set]
    items: list[DiffItem] = []

    for app in selected:
        adapter = TARGET_REGISTRY[app]
        pid = effective.per_app[app]
        if pid == UNMANAGED_VALUE:
            removable = adapter.removable_paths(ctx)
            if not removable:
                items.append(DiffItem(app=app, palette_id=pid, action="unchanged", detail="already unmanaged"))
            else:
                for p in removable:
                    items.append(DiffItem(app=app, palette_id=pid, action="remove", path=p, detail="unmanage"))
            continue

        if not adapter.is_installed(ctx):
            items.append(DiffItem(app=app, palette_id=pid, action="skipped", detail="not installed"))
            continue

        pal = catalog.palettes[pid]
        items.extend(adapter.plan_diff(ctx, _spec_from_effective(effective, pal)))
    return items


@dataclass(frozen=True)
class TargetExplanation:
    app: str
    palette_id: str
    source: str
    installed: bool
    state: str
    uses_terminal_overrides: bool
    paths: tuple[Path, ...]
    inactive_reason: str = ""
    embedded_shell_pair: str = ""


def explain_targets(
    ctx: TargetContext,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
    *,
    apps: Iterable[str] | None = None,
) -> list[TargetExplanation]:
    """Return full provenance, paths, `[terminal]` status, and pair diagnostics per target."""
    app_set = set(apps) if apps is not None else None
    selected = list(VALID_APPS) if app_set is None else [a for a in VALID_APPS if a in app_set]
    rows, _warns = collect_status_diagnostics(ctx, effective, catalog)
    state_by_app = {r[0]: r[3] for r in rows}
    shell_pid = effective.per_app["shell"]

    out: list[TargetExplanation] = []
    for app in selected:
        adapter = TARGET_REGISTRY[app]
        pid = effective.per_app[app]
        src = effective.per_app_source[app]
        inst = adapter.is_installed(ctx)
        pal = catalog.get(pid) if pid != UNMANAGED_VALUE else None
        uses_term = bool(pal and app in ("ghostty", "shell") and pal.has_terminal_overrides)
        inact = ""
        if inst and pid != UNMANAGED_VALUE:
            inact, _ = adapter.detect_inactive(ctx)
        pair = ""
        if app in ("vscode", "zed", "t3") and pid != UNMANAGED_VALUE:
            if shell_pid == UNMANAGED_VALUE:
                pair = f"host bg ({pid}) + shell (unmanaged)"
            elif shell_pid != pid:
                pair = f"host bg ({pid}) + shell ANSI ({shell_pid})"
            else:
                pair = f"unified ({pid})"
        out.append(
            TargetExplanation(
                app=app,
                palette_id=pid,
                source=src,
                installed=inst,
                state=state_by_app.get(app, "unknown"),
                uses_terminal_overrides=uses_term,
                paths=tuple(adapter.managed_paths(ctx)),
                inactive_reason=inact,
                embedded_shell_pair=pair,
            )
        )
    return out


# ─── Status Diagnostics ──────────────────────────────────────────────────────


def collect_status_diagnostics(
    ctx: TargetContext,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
) -> tuple[list[tuple[str, str, str, str]], list[str]]:
    """Return `(rows, warnings)` where each row is `(app, palette_id, source, state)`."""
    installed = detect_installed_apps(ctx)
    rows: list[tuple[str, str, str, str]] = []
    warnings: list[str] = list(effective.warnings)

    drift_labels = {
        "bat": ("delta", ctx.delta_gitconfig_path),
        "zed": ("Zed", ctx.zed_settings_path),
        "sublime": ("Sublime", ctx.sublime_packages_dir / "User" / "Preferences.sublime-settings"),
        "vscode": ("VS Code", ctx.vscode_settings_path),
        "t3": ("T3 Code", ctx.t3_settings_path),
    }
    inactive_reasons: dict[str, str] = {}
    drift_warnings: list[str] = []
    unmanaged_set = effective.unmanaged_apps()
    for app, (label, path) in drift_labels.items():
        if app in unmanaged_set or not installed.get(app):
            continue
        reason, parse_warns = TARGET_REGISTRY[app].detect_inactive(ctx)
        drift_warnings.extend(parse_warns)
        if reason:
            inactive_reasons[app] = reason
            if path.name in reason:
                drift_warnings.append(f"{label}: {reason}")
            else:
                drift_warnings.append(f"{label}: {reason} ({path})")

    for app in VALID_APPS:
        pid = effective.per_app[app]
        src = effective.per_app_source[app]
        if pid == UNMANAGED_VALUE:
            rows.append((app, pid, src, "unmanaged"))
            continue
        pal = catalog.palettes[pid]
        state = TARGET_REGISTRY[app].probe_state(ctx, _spec_from_effective(effective, pal), warnings)
        if state == "synced" and app in inactive_reasons:
            state = "inactive"
        rows.append((app, pid, src, state))

    # Ghostty macOS competing config check
    if ctx.os_name == "macos" and installed["ghostty"]:
        app_sup = ctx.home / "Library" / "Application Support" / "com.mitchellh.ghostty"
        for fname in ("config", "config.ghostty"):
            competing = app_sup / fname
            if competing.exists():
                warnings.append(
                    f"Ghostty: macOS config {competing} exists and may override XDG ~/.config/ghostty/config"
                )
        xdg_alt = ctx.xdg_config_home / "ghostty" / "config.ghostty"
        if xdg_alt.exists():
            warnings.append(f"Ghostty: {xdg_alt} exists alongside ~/.config/ghostty/config")

    warnings.extend(drift_warnings)

    # T3-specific folder hygiene checks (32-theme cap, legacy symlink / active drift)
    if installed["t3"] and ctx.t3_themes_dir.is_dir():
        server_default_theme: str | None = None
        parsed_t3, _ = read_jsonc_dict(ctx.t3_settings_path, "T3 Code")
        if parsed_t3 and isinstance(parsed_t3.get("defaultTheme"), str):
            server_default_theme = parsed_t3["defaultTheme"]

        theme_files = list(ctx.t3_themes_dir.glob("*.json"))
        if len(theme_files) > T3_MAX_ENV_THEMES:
            warnings.append(
                f"T3 Code: {ctx.t3_themes_dir} has {len(theme_files)} theme files "
                f"(T3 Nightly caps published environment themes at {T3_MAX_ENV_THEMES})"
            )
        local_clawd = ctx.t3_themes_dir / "t3-clawd-custom.json"
        repo_clawd = ctx.repo_root / "t3" / "themes" / "t3-clawd-custom.json"
        if local_clawd.is_symlink():
            warnings.append(
                f"T3 Code: legacy symlink {local_clawd} exists (T3 ignores symlinks via O_NOFOLLOW; safe to remove)"
            )
        elif (
            server_default_theme == "t3-clawd-custom"
            and local_clawd.is_file()
            and repo_clawd.is_file()
        ):
            try:
                if local_clawd.read_bytes() != repo_clawd.read_bytes():
                    warnings.append(f"T3 Code: unmanaged {local_clawd} differs from repo {repo_clawd}")
            except OSError:
                pass

    return rows, warnings


def _bytes_state(path: Path, expected: bytes) -> str:
    if path.is_symlink():
        return "conflict (symlink)"
    if not path.exists():
        return "missing"
    if not path.is_file():
        return "conflict (non-regular)"
    try:
        return "synced" if path.read_bytes() == expected else "drifted"
    except OSError:
        return "error (unreadable)"
