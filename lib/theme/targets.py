"""Target discovery, execution, T3 base resolution, and status diagnostics."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from theme.config import (
    DEFAULT_T3_BASE,
    RESERVED_T3_BASE_IDS,
    VALID_APPS,
    EffectiveSelection,
)
from theme.io_safety import (
    ThemeIOError,
    assert_not_symlink_or_nonregular,
    ensure_not_under_repo,
    safe_atomic_write,
    safe_unlink,
    strip_jsonc,
)
from theme.palettes import T3_ID_RE, Palette, PaletteCatalog
from theme.renderers import (
    VSCODE_EXTENSION_ID,
    RenderError,
    build_vscode_vsix,
    render_ghostty,
    render_shell,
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
LIVE_PREVIEW_APPS = frozenset({"zed", "sublime", "t3"})

WhichFn = Callable[[str, Tuple[Path, ...]], Optional[str]]
RunCmdFn = Callable[[Sequence[str]], subprocess.CompletedProcess]
SpawnCmdFn = Callable[[Sequence[str]], None]


def _default_which(name: str, extra_dirs: Tuple[Path, ...] = ()) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    for directory in extra_dirs:
        cand = directory / name
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def _default_run_cmd(argv: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(argv),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


def _default_spawn_cmd(argv: Sequence[str]) -> None:
    subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


@dataclass
class TargetContext:
    repo_root: Path
    home: Path
    xdg_config_home: Path
    xdg_state_home: Path
    t3code_home: Path
    os_name: str  # "macos" or "linux"
    which: WhichFn = _default_which
    run_cmd: RunCmdFn = _default_run_cmd
    spawn_cmd: SpawnCmdFn = _default_spawn_cmd
    app_dirs: Tuple[Path, ...] = ()

    @classmethod
    def from_env(cls, repo_root: Path) -> "TargetContext":
        home = Path.home()
        xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        xdg_state = Path(os.environ.get("XDG_STATE_HOME") or (home / ".local" / "state"))
        t3_home = Path(os.environ.get("T3CODE_HOME") or (home / ".t3"))
        os_name = "macos" if platform.system().lower() == "darwin" else "linux"
        app_dirs = (Path("/Applications"), home / "Applications") if os_name == "macos" else ()
        return cls(
            repo_root=repo_root,
            home=home,
            xdg_config_home=xdg_cfg,
            xdg_state_home=xdg_state,
            t3code_home=t3_home,
            os_name=os_name,
            app_dirs=app_dirs,
        )

    @property
    def lock_path(self) -> Path:
        return self.xdg_state_home / "dot" / "theme.lock"

    @property
    def ghostty_theme_path(self) -> Path:
        # ghostty/config includes `?~/.config/ghostty/themes/global-theme` (expands ~, not XDG).
        return self.home / ".config" / "ghostty" / "themes" / "global-theme"

    @property
    def shell_palette_path(self) -> Path:
        return self.xdg_config_home / "dot" / "palette.sh"

    @property
    def delta_gitconfig_path(self) -> Path:
        # Git's `[include] path = ~/.config/dot/delta.gitconfig` expands ~, not XDG_CONFIG_HOME.
        return self.home / ".config" / "dot" / "delta.gitconfig"

    @property
    def zed_theme_path(self) -> Path:
        return self.xdg_config_home / "zed" / "themes" / "global-theme.json"

    @property
    def zed_settings_path(self) -> Path:
        return self.xdg_config_home / "zed" / "settings.json"

    @property
    def vscode_settings_path(self) -> Path:
        if self.os_name == "macos":
            return self.home / "Library" / "Application Support" / "Code" / "User" / "settings.json"
        return self.xdg_config_home / "Code" / "User" / "settings.json"

    @property
    def sublime_packages_dir(self) -> Path:
        if self.os_name == "macos":
            return self.home / "Library" / "Application Support" / "Sublime Text" / "Packages"
        return self.xdg_config_home / "sublime-text" / "Packages"

    @property
    def sublime_dot_dir(self) -> Path:
        return self.sublime_packages_dir / "Dot"

    @property
    def sublime_scheme_path(self) -> Path:
        return self.sublime_dot_dir / "global-theme.sublime-color-scheme"

    @property
    def sublime_prefs_path(self) -> Path:
        return self.sublime_dot_dir / "Preferences.sublime-settings"

    @property
    def t3_userdata_dir(self) -> Path:
        return self.t3code_home / "userdata"

    @property
    def t3_themes_dir(self) -> Path:
        return self.t3_userdata_dir / "themes"

    @property
    def t3_active_path(self) -> Path:
        return self.t3_themes_dir / "global-theme.json"

    @property
    def t3_settings_path(self) -> Path:
        return self.t3_userdata_dir / "settings.json"


@dataclass
class TargetResult:
    app: str
    palette_id: str
    status: str  # "applied" | "unchanged" | "skipped" | "error"
    detail: str = ""
    warnings: Tuple[str, ...] = ()
    hints: Tuple[str, ...] = ()
    inactive_reason: str = ""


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


def _load_t3_base_file(path: Path, allowed_dir: Path) -> Dict[str, Any]:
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
        raise ValueError(f"T3 base {path} must be a JSON object")
    if raw.get("appearance", "dark") != "dark":
        raise ValueError(f"T3 base {path} has non-dark appearance {raw.get('appearance')!r}")
    return raw


def resolve_t3_base(
    ctx: TargetContext,
    base_id: str,
    palette: Palette,
) -> Tuple[str, Dict[str, Any], str, List[str]]:
    """Resolve `base_id` to `(resolved_id, base_dict, origin, warnings)`.

    Search order: repo `t3/themes/<id>.json` -> `${T3CODE_HOME:-~/.t3}/userdata/themes/<id>.json`.
    Falls back softly: requested -> `t3-clawd-custom` -> synthetic `"default"`.
    """
    warnings: List[str] = []

    def _try_id(bid: str) -> Optional[Tuple[Dict[str, Any], str]]:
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
    except Exception as exc:
        warnings.append(f"invalid t3_base '{base_id}' ({exc}); falling back")

    if base_id != DEFAULT_T3_BASE:
        try:
            fb = _try_id(DEFAULT_T3_BASE)
            if fb is not None:
                return DEFAULT_T3_BASE, fb[0], fb[1], warnings
        except Exception as exc:
            warnings.append(f"fallback t3_base '{DEFAULT_T3_BASE}' failed ({exc}); using synthetic default")

    return "default", synthetic_t3_default_base(palette), "synthetic", warnings


# ─── Binary & App Discovery ──────────────────────────────────────────────────


def _common_bin_dirs(ctx: TargetContext, *extra: Path) -> Tuple[Path, ...]:
    base: List[Path] = list(extra)
    base.extend(
        [
            Path("/opt/homebrew/bin"),
            Path("/usr/local/bin"),
            ctx.home / ".local" / "bin",
        ]
    )
    if ctx.os_name != "macos":
        base.append(Path("/snap/bin"))
    base.append(Path("/usr/bin"))
    return tuple(base)


def _has_macos_app(ctx: TargetContext, app_bundle: str) -> bool:
    if ctx.os_name != "macos":
        return False
    return any((d / app_bundle).is_dir() for d in ctx.app_dirs)


def _find_bat(ctx: TargetContext) -> Optional[str]:
    dirs = _common_bin_dirs(ctx)
    return ctx.which("bat", dirs) or ctx.which("batcat", dirs)


def _find_delta(ctx: TargetContext) -> Optional[str]:
    return ctx.which("delta", _common_bin_dirs(ctx))


def _find_vscode(ctx: TargetContext) -> Optional[str]:
    app_bins = tuple(d / "Visual Studio Code.app" / "Contents" / "Resources" / "app" / "bin" for d in ctx.app_dirs)
    return ctx.which("code", _common_bin_dirs(ctx, *app_bins))


def _find_ghostty(ctx: TargetContext) -> Optional[str]:
    app_bins = tuple(d / "Ghostty.app" / "Contents" / "MacOS" for d in ctx.app_dirs)
    return ctx.which("ghostty", _common_bin_dirs(ctx, *app_bins))


def _find_zed(ctx: TargetContext) -> Optional[str]:
    app_bins = tuple(d / "Zed.app" / "Contents" / "MacOS" for d in ctx.app_dirs)
    dirs = _common_bin_dirs(ctx, *app_bins)
    found = ctx.which("zed", dirs) or ctx.which("zeditor", dirs)
    if found:
        return found
    for bdir in app_bins:
        cand = bdir / "cli"
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def _find_sublime(ctx: TargetContext) -> Optional[str]:
    app_bins = tuple(d / "Sublime Text.app" / "Contents" / "SharedSupport" / "bin" for d in ctx.app_dirs)
    extra = app_bins + ((Path("/opt/sublime_text"),) if ctx.os_name != "macos" else ())
    dirs = _common_bin_dirs(ctx, *extra)
    return ctx.which("subl", dirs) or ctx.which("sublime_text", dirs)


def _find_t3(ctx: TargetContext) -> Optional[str]:
    return ctx.which("t3", _common_bin_dirs(ctx))


def _is_ghostty_installed(ctx: TargetContext) -> bool:
    return bool(_find_ghostty(ctx) or _has_macos_app(ctx, "Ghostty.app"))


def _is_zed_installed(ctx: TargetContext) -> bool:
    if _find_zed(ctx):
        return True
    if _has_macos_app(ctx, "Zed.app"):
        return True
    return ctx.os_name != "macos" and (ctx.home / ".local" / "zed.app").is_dir()


def _is_sublime_installed(ctx: TargetContext) -> bool:
    if _find_sublime(ctx):
        return True
    if _has_macos_app(ctx, "Sublime Text.app"):
        return True
    return ctx.os_name != "macos" and Path("/opt/sublime_text/sublime_text").is_file()


def _is_vscode_installed(ctx: TargetContext) -> bool:
    return bool(_find_vscode(ctx) or _has_macos_app(ctx, "Visual Studio Code.app"))


def detect_installed_apps(ctx: TargetContext) -> Dict[str, bool]:
    """Return `{app: is_installed}` for all 7 targets (lightweight, zero subprocesses)."""
    return {
        "ghostty": _is_ghostty_installed(ctx),
        "shell": True,
        "bat": bool(_find_bat(ctx)),
        "zed": _is_zed_installed(ctx),
        "sublime": _is_sublime_installed(ctx),
        "vscode": _is_vscode_installed(ctx),
        "t3": ctx.t3_userdata_dir.is_dir(),
    }


def _ghostty_supports_sigusr2(ctx: TargetContext) -> bool:
    """Return True only on Linux Ghostty >= 1.2 (SIGUSR2 config reload is Linux-only)."""
    if ctx.os_name != "linux":
        return False
    gbin = _find_ghostty(ctx)
    if not gbin:
        return False
    res = ctx.run_cmd([gbin, "+version"])
    if res.returncode != 0:
        return False
    m = re.search(r"(\d+)\.(\d+)", res.stdout or "")
    if not m:
        return False
    return (int(m.group(1)), int(m.group(2))) >= (1, 2)


# ─── Active-Theme Drift Detection (Single Source of Truth) ───────────────────


def _read_jsonc_dict(path: Path, label: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    if not path.is_file():
        return None, []
    try:
        parsed = json.loads(strip_jsonc(path.read_text(encoding="utf-8")))
    except Exception as exc:
        return None, [f"{label}: could not parse {path} ({exc})"]
    if not isinstance(parsed, dict):
        return None, []
    return parsed, []


def _detect_app_inactive(ctx: TargetContext, app: str) -> Tuple[str, List[str]]:
    """Return `(short_inactive_reason, parse_warnings)` for `app`."""
    if app == "bat":
        if not _find_delta(ctx) or not ctx.delta_gitconfig_path.is_file():
            return "", []
        git_bin = ctx.which("git", _common_bin_dirs(ctx))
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
        parsed, warns = _read_jsonc_dict(ctx.zed_settings_path, "Zed")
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
        parsed, warns = _read_jsonc_dict(user_prefs, "Sublime")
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
        parsed, warns = _read_jsonc_dict(ctx.vscode_settings_path, "VS Code")
        if parsed is None:
            return "", warns
        ct = parsed.get("workbench.colorTheme")
        if ct == "Global Theme":
            return "", []
        if ct is None:
            return "workbench.colorTheme not set — select 'Global Theme' in VS Code", []
        return f"using {ct!r} — select 'Global Theme' in VS Code", []

    if app == "t3":
        parsed, _warns = _read_jsonc_dict(ctx.t3_settings_path, "T3 Code")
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
    installed: Optional[Dict[str, bool]] = None,
) -> Dict[str, str]:
    """Return `{app: short_reason}` for installed apps currently not configured for 'Global Theme'."""
    inst = installed if installed is not None else detect_installed_apps(ctx)
    inactive: Dict[str, str] = {}
    for app in ("bat", "zed", "sublime", "vscode", "t3"):
        if not inst.get(app):
            continue
        reason, _ = _detect_app_inactive(ctx, app)
        if reason:
            inactive[app] = reason
    return inactive


# ─── Shared Artifact Generation (Live Preview, Apply & Status) ───────────────


def render_preview_artifacts(
    ctx: TargetContext,
    app: str,
    palette: Palette,
    t3_base: str = DEFAULT_T3_BASE,
) -> Tuple[List[Tuple[Path, bytes]], str, List[str]]:
    """Return `(file_writes, detail_str, warnings)` for live-preview targets (`zed`, `sublime`, `t3`)."""
    if app == "zed":
        data = render_zed(palette).encode("utf-8")
        return [(ctx.zed_theme_path, data)], str(ctx.zed_theme_path), []
    if app == "sublime":
        # Write color scheme first, then package Preferences referencing it
        scheme = render_sublime_scheme(palette).encode("utf-8")
        prefs = render_sublime_prefs().encode("utf-8")
        return [
            (ctx.sublime_scheme_path, scheme),
            (ctx.sublime_prefs_path, prefs),
        ], str(ctx.sublime_scheme_path), []
    if app == "t3":
        resolved_id, base_data, _origin, warns = resolve_t3_base(ctx, t3_base, palette)
        rendered, rwarns = render_t3(palette, base_data, resolved_id)
        warns.extend(rwarns)
        return [(ctx.t3_active_path, rendered.encode("utf-8"))], f"{ctx.t3_active_path} (base: {resolved_id})", warns
    raise ValueError(f"unsupported preview artifact target: {app!r}")


# ─── Individual Target Applicators ───────────────────────────────────────────


def _apply_ghostty(ctx: TargetContext, palette: Palette, *, reload_app: bool = True) -> TargetResult:
    if not _is_ghostty_installed(ctx):
        return TargetResult(app="ghostty", palette_id=palette.id, status="skipped", detail="not installed")
    content = render_ghostty(palette).encode("utf-8")
    changed = safe_atomic_write(ctx.ghostty_theme_path, content, repo_root=ctx.repo_root)
    hints: List[str] = []
    if reload_app and changed:
        reloaded = False
        if _ghostty_supports_sigusr2(ctx):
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


def _apply_shell(ctx: TargetContext, palette: Palette) -> TargetResult:
    content = render_shell(palette).encode("utf-8")

    def _validate_bash(tmp_path: Path) -> None:
        bash = ctx.which("bash", (Path("/opt/homebrew/bin"), Path("/bin"), Path("/usr/bin")))
        if not bash:
            return
        res = ctx.run_cmd([bash, "-n", str(tmp_path)])
        if res.returncode != 0:
            raise ThemeIOError(f"generated palette.sh failed bash -n: {res.stderr.strip()}")

    changed = safe_atomic_write(
        ctx.shell_palette_path,
        content,
        repo_root=ctx.repo_root,
        validator=_validate_bash,
    )
    return TargetResult(
        app="shell",
        palette_id=palette.id,
        status="applied" if changed else "unchanged",
        detail=str(ctx.shell_palette_path),
    )


def _apply_artifact_target(
    ctx: TargetContext,
    app: str,
    palette: Palette,
    *,
    t3_base: str = DEFAULT_T3_BASE,
    include_hints: bool = True,
) -> TargetResult:
    installed_map = {
        "zed": _is_zed_installed,
        "sublime": _is_sublime_installed,
        "t3": lambda c: c.t3_userdata_dir.is_dir(),
    }
    if not installed_map[app](ctx):
        return TargetResult(app=app, palette_id=palette.id, status="skipped", detail="not installed")

    artifacts, detail, warnings = render_preview_artifacts(ctx, app, palette, t3_base)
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
    except Exception:
        return False
    if not isinstance(actual, dict):
        return False
    return all(actual.get(k) == expected.get(k) for k in ("name", "publisher", "version", "contributes"))


def _locate_vscode_ext_dir(
    ctx: TargetContext,
    code_bin: str,
    *,
    expected_pkg: Optional[str] = None,
) -> Optional[Path]:
    # Fast path: read ~/.vscode/extensions/extensions.json first (~1ms vs ~1s Electron CLI spawn)
    ext_json = ctx.home / ".vscode" / "extensions" / "extensions.json"
    if ext_json.is_file():
        try:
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
        except Exception:
            pass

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


def _apply_vscode(ctx: TargetContext, palette: Palette, *, include_hints: bool = True) -> TargetResult:
    code_bin = _find_vscode(ctx)
    if not code_bin:
        reason = "code CLI not in PATH" if _has_macos_app(ctx, "Visual Studio Code.app") else "not installed"
        return TargetResult(app="vscode", palette_id=palette.id, status="skipped", detail=reason)

    expected_pkg = render_vscode_package_json()
    ext_dir = _locate_vscode_ext_dir(ctx, code_bin, expected_pkg=expected_pkg)
    installed_now = False

    if ext_dir is None or not _vscode_manifest_matches(ext_dir, expected_pkg):
        vsix_bytes = build_vscode_vsix(palette)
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
    changed = safe_atomic_write(theme_path, render_vscode_theme(palette).encode("utf-8"), repo_root=ctx.repo_root)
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


def _bat_list_themes(ctx: TargetContext, bat_bin: str) -> Optional[set]:
    res = ctx.run_cmd([bat_bin, "--list-themes"])
    if res.returncode != 0:
        return None
    return {line.strip() for line in (res.stdout or "").splitlines() if line.strip()}


def _delta_list_themes(ctx: TargetContext, delta_bin: str) -> Optional[set]:
    res = ctx.run_cmd([delta_bin, "--list-syntax-themes"])
    if res.returncode != 0:
        return None
    names = set()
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
    warnings: List[str],
) -> bool:
    if path.exists() or path.is_symlink():
        assert_not_symlink_or_nonregular(path)
        existing_text = path.read_text(encoding="utf-8", errors="replace")
        if not existing_text.startswith(BAT_MANAGED_HEADER):
            warnings.append(f"skipped writing unmanaged {path} ({unmanaged_hint})")
            return False
    return safe_atomic_write(path, content.encode("utf-8"), repo_root=repo_root)


def _apply_bat(ctx: TargetContext, palette: Palette, *, include_hints: bool = True) -> TargetResult:
    bat_bin = _find_bat(ctx)
    if not bat_bin:
        return TargetResult(app="bat", palette_id=palette.id, status="skipped", detail="not installed")

    cfg_dir_res = ctx.run_cmd([bat_bin, "--config-dir"])
    cfg_file_res = ctx.run_cmd([bat_bin, "--config-file"])
    cache_dir_res = ctx.run_cmd([bat_bin, "--cache-dir"])
    if cfg_dir_res.returncode != 0 or not cfg_dir_res.stdout.strip():
        return TargetResult(
            app="bat",
            palette_id=palette.id,
            status="error",
            detail=f"failed to query bat --config-dir: {cfg_dir_res.stderr.strip()}",
        )

    bat_config_dir = Path(cfg_dir_res.stdout.strip())
    bat_config_file = (
        Path(cfg_file_res.stdout.strip())
        if cfg_file_res.returncode == 0 and cfg_file_res.stdout.strip()
        else bat_config_dir / "config"
    )
    bat_cache_dir = (
        Path(cache_dir_res.stdout.strip())
        if cache_dir_res.returncode == 0 and cache_dir_res.stdout.strip()
        else None
    )

    tmtheme_path = bat_config_dir / "themes" / "global-theme.tmTheme"
    tm_changed = safe_atomic_write(tmtheme_path, render_tmtheme(palette), repo_root=ctx.repo_root)

    warnings: List[str] = []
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

    # Short-circuit pre-check when we already know a rebuild is required
    bat_themes: Optional[set] = None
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

    # Independently gate git-delta config on `delta --list-syntax-themes`
    delta_changed = False
    delta_bin = _find_delta(ctx)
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
                if existing_delta.startswith(BAT_MANAGED_HEADER):
                    if safe_unlink(ctx.delta_gitconfig_path, repo_root=ctx.repo_root):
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


def apply_single_target(
    ctx: TargetContext,
    app: str,
    palette: Palette,
    *,
    t3_base: str = DEFAULT_T3_BASE,
    reload_apps: bool = True,
    include_hints: bool = True,
) -> TargetResult:
    try:
        if app == "ghostty":
            return _apply_ghostty(ctx, palette, reload_app=reload_apps)
        if app == "shell":
            return _apply_shell(ctx, palette)
        if app == "bat":
            return _apply_bat(ctx, palette, include_hints=include_hints)
        if app in ("zed", "sublime", "t3"):
            return _apply_artifact_target(ctx, app, palette, t3_base=t3_base, include_hints=include_hints)
        if app == "vscode":
            return _apply_vscode(ctx, palette, include_hints=include_hints)
        raise ValueError(f"unknown app target: {app!r}")
    except Exception as exc:
        return TargetResult(app=app, palette_id=palette.id, status="error", detail=str(exc))


def theme_gen_path(ctx: TargetContext) -> Path:
    return ctx.xdg_state_home / "dot" / "theme.gen"


def bump_theme_generation(ctx: TargetContext) -> None:
    """Write a monotonic generation stamp so open shells auto-refresh palettes on next prompt."""
    gen_file = theme_gen_path(ctx)
    try:
        safe_atomic_write(gen_file, f"{time.time_ns()}\n".encode("utf-8"), repo_root=ctx.repo_root)
    except (ThemeIOError, OSError):
        pass


def apply_effective(
    ctx: TargetContext,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
    *,
    apps: Optional[Iterable[str]] = None,
    reload_apps: bool = True,
    include_hints: bool = True,
) -> List[TargetResult]:
    app_set = set(apps) if apps is not None else None
    selected = list(VALID_APPS) if app_set is None else [a for a in VALID_APPS if a in app_set]
    results: List[TargetResult] = []
    for app in selected:
        pid = effective.per_app[app]
        pal = catalog.palettes[pid]
        results.append(
            apply_single_target(
                ctx,
                app,
                pal,
                t3_base=effective.t3_base,
                reload_apps=reload_apps,
                include_hints=include_hints,
            )
        )

    if any(r.app in ("shell", "ghostty", "t3") and r.status == "applied" for r in results):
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


def live_preview_paths_for_apps(ctx: TargetContext, apps: Iterable[str]) -> List[Path]:
    """Return all file paths mutated during `theme pick` live preview for `apps`."""
    app_set = set(apps)
    paths: List[Path] = []
    if "zed" in app_set and _is_zed_installed(ctx):
        paths.append(ctx.zed_theme_path)
    if "sublime" in app_set and _is_sublime_installed(ctx):
        paths.extend([ctx.sublime_scheme_path, ctx.sublime_prefs_path])
    if "t3" in app_set and ctx.t3_userdata_dir.is_dir():
        paths.append(ctx.t3_active_path)
    return paths


# ─── Status Diagnostics ──────────────────────────────────────────────────────


def collect_status_diagnostics(
    ctx: TargetContext,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
) -> Tuple[List[Tuple[str, str, str, str]], List[str]]:
    """Return `(rows, warnings)` where each row is `(app, palette_id, source, state)`."""
    installed = detect_installed_apps(ctx)
    rows: List[Tuple[str, str, str, str]] = []
    warnings: List[str] = list(effective.warnings)

    # Active-theme drift checks (installed apps only, single source of truth)
    drift_labels = {
        "bat": ("delta", ctx.delta_gitconfig_path),
        "zed": ("Zed", ctx.zed_settings_path),
        "sublime": ("Sublime", ctx.sublime_packages_dir / "User" / "Preferences.sublime-settings"),
        "vscode": ("VS Code", ctx.vscode_settings_path),
        "t3": ("T3 Code", ctx.t3_settings_path),
    }
    inactive_reasons: Dict[str, str] = {}
    drift_warnings: List[str] = []
    for app, (label, path) in drift_labels.items():
        if not installed.get(app):
            continue
        reason, parse_warns = _detect_app_inactive(ctx, app)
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
        pal = catalog.palettes[pid]
        state = _probe_target_state(ctx, app, pal, effective.t3_base, warnings)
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
        server_default_theme: Optional[str] = None
        parsed_t3, _ = _read_jsonc_dict(ctx.t3_settings_path, "T3 Code")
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


def _probe_target_state(
    ctx: TargetContext,
    app: str,
    palette: Palette,
    t3_base: str,
    warnings: List[str],
) -> str:
    if app == "ghostty":
        if not _is_ghostty_installed(ctx):
            return "skipped (not installed)"
        return _bytes_state(ctx.ghostty_theme_path, render_ghostty(palette).encode("utf-8"))
    if app == "shell":
        return _bytes_state(ctx.shell_palette_path, render_shell(palette).encode("utf-8"))
    if app in ("zed", "sublime", "t3"):
        installed = {
            "zed": _is_zed_installed(ctx),
            "sublime": _is_sublime_installed(ctx),
            "t3": ctx.t3_userdata_dir.is_dir(),
        }[app]
        if not installed:
            return "skipped (not installed)"
        try:
            artifacts, _detail, bwarns = render_preview_artifacts(ctx, app, palette, t3_base)
            warnings.extend(bwarns)
        except (RenderError, ThemeIOError, ValueError, OSError) as exc:
            return f"error ({exc})"
        states = [_bytes_state(p, data) for p, data in artifacts]
        for st in states:
            if st != "synced":
                return st
        return "synced"
    if app == "vscode":
        code_bin = _find_vscode(ctx)
        if not code_bin:
            reason = "code CLI not in PATH" if _has_macos_app(ctx, "Visual Studio Code.app") else "not installed"
            return f"skipped ({reason})"
        expected_pkg = render_vscode_package_json()
        ext_dir = _locate_vscode_ext_dir(ctx, code_bin, expected_pkg=expected_pkg)
        if ext_dir is None:
            return "missing (VSIX not installed)"
        if not _vscode_manifest_matches(ext_dir, expected_pkg):
            return "drifted (manifest)"
        return _bytes_state(ext_dir / "themes" / "global-theme.json", render_vscode_theme(palette).encode("utf-8"))
    if app == "bat":
        bat_bin = _find_bat(ctx)
        if not bat_bin:
            return "skipped (not installed)"
        cfg_dir_res = ctx.run_cmd([bat_bin, "--config-dir"])
        if cfg_dir_res.returncode != 0 or not cfg_dir_res.stdout.strip():
            return "error (bat --config-dir)"
        tm_path = Path(cfg_dir_res.stdout.strip()) / "themes" / "global-theme.tmTheme"
        st = _bytes_state(tm_path, render_tmtheme(palette))
        if st != "synced":
            return st
        bat_themes = _bat_list_themes(ctx, bat_bin)
        if bat_themes is None or "global-theme" not in bat_themes:
            return "drifted (cache rebuild needed; run 'theme apply --app bat')"
        return "synced"
    return "unknown"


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
