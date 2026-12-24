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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from theme.config import (
    DEFAULT_T3_BASE,
    RESERVED_T3_BASE_IDS,
    VALID_APPS,
    EffectiveSelection,
)
from theme.io_safety import (
    ThemeIOError,
    assert_not_symlink_or_nonregular,
    safe_atomic_write,
    safe_unlink,
    strip_jsonc,
)
from theme.palettes import T3_ID_RE, Palette, PaletteCatalog
from theme.renderers import (
    VSCODE_EXTENSION_ID,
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
COMMIT_ONLY_APPS = frozenset({"ghostty", "shell", "bat", "vscode"})

WhichFn = Callable[[str, Tuple[Path, ...]], Optional[str]]
RunCmdFn = Callable[[Sequence[str]], subprocess.CompletedProcess]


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
    app_dirs: Tuple[Path, ...] = ()

    @classmethod
    def from_env(cls, repo_root: Path) -> "TargetContext":
        home = Path.home()
        xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        xdg_state = Path(os.environ.get("XDG_STATE_HOME") or (home / ".local" / "state"))
        t3_home = Path(os.environ.get("T3CODE_HOME") or (home / ".t3"))
        sys_name = platform.system().lower()
        os_name = "macos" if sys_name == "darwin" else "linux"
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
        return self.xdg_config_home / "ghostty" / "themes" / "global-theme"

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
    try:
        real_path.relative_to(real_dir)
        return True
    except ValueError:
        return False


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
            # Reject if alias resolves to global-theme.json itself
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


# ─── Binary Discovery Helpers ────────────────────────────────────────────────


def _find_bat(ctx: TargetContext) -> Optional[str]:
    extra = (
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        ctx.home / ".local" / "bin",
        Path("/usr/bin"),
    )
    return ctx.which("bat", extra) or ctx.which("batcat", extra)


def _find_delta(ctx: TargetContext) -> Optional[str]:
    extra = (
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        ctx.home / ".local" / "bin",
        Path("/usr/bin"),
    )
    return ctx.which("delta", extra)


def _find_vscode(ctx: TargetContext) -> Optional[str]:
    extra = (
        Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin"),
        ctx.home / "Applications" / "Visual Studio Code.app" / "Contents" / "Resources" / "app" / "bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path("/usr/bin"),
    )
    return ctx.which("code", extra)


def _has_macos_app(ctx: TargetContext, app_bundle: str) -> bool:
    if ctx.os_name != "macos":
        return False
    return any((d / app_bundle).is_dir() for d in ctx.app_dirs)


def _has_linux_flatpak(ctx: TargetContext, app_id: str) -> bool:
    if ctx.os_name == "macos":
        return False
    return (
        (ctx.home / ".local" / "share" / "flatpak" / "app" / app_id).is_dir()
        or (Path("/var/lib/flatpak/app") / app_id).is_dir()
    )


def _find_ghostty(ctx: TargetContext) -> Optional[str]:
    extra = (
        *(d / "Ghostty.app" / "Contents" / "MacOS" for d in ctx.app_dirs),
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        ctx.home / ".local" / "bin",
        Path("/snap/bin"),
        Path("/usr/bin"),
    )
    return ctx.which("ghostty", extra)


def _is_ghostty_installed(ctx: TargetContext) -> bool:
    return bool(_find_ghostty(ctx) or _has_macos_app(ctx, "Ghostty.app"))


def _is_zed_installed(ctx: TargetContext) -> bool:
    extra = (
        *(d / "Zed.app" / "Contents" / "MacOS" for d in ctx.app_dirs),
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        ctx.home / ".local" / "bin",
        Path("/usr/bin"),
    )
    if ctx.which("zed", extra) or ctx.which("zeditor", extra):
        return True
    if _has_macos_app(ctx, "Zed.app"):
        return True
    if ctx.os_name != "macos" and (ctx.home / ".local" / "zed.app").is_dir():
        return True
    return _has_linux_flatpak(ctx, "dev.zed.Zed")


def _is_sublime_installed(ctx: TargetContext) -> bool:
    extra = (
        *(d / "Sublime Text.app" / "Contents" / "SharedSupport" / "bin" for d in ctx.app_dirs),
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        ctx.home / ".local" / "bin",
        Path("/opt/sublime_text"),
        Path("/usr/bin"),
    )
    if ctx.which("subl", extra) or ctx.which("sublime_text", extra):
        return True
    if _has_macos_app(ctx, "Sublime Text.app"):
        return True
    if ctx.os_name != "macos" and Path("/opt/sublime_text/sublime_text").is_file():
        return True
    return _has_linux_flatpak(ctx, "com.sublimetext.three")


def _ghostty_supports_sigusr2(ctx: TargetContext) -> bool:
    gbin = _find_ghostty(ctx)
    if not gbin:
        return False
    res = ctx.run_cmd([gbin, "+version"])
    if res.returncode != 0:
        return False
    m = re.search(r"(\d+)\.(\d+)", res.stdout or "")
    if not m:
        return False
    major, minor = int(m.group(1)), int(m.group(2))
    return (major, minor) >= (1, 2)


# ─── Individual Target Applicators ───────────────────────────────────────────


def _apply_ghostty(ctx: TargetContext, palette: Palette, *, reload_app: bool = True) -> TargetResult:
    if not _is_ghostty_installed(ctx):
        return TargetResult(
            app="ghostty",
            palette_id=palette.id,
            status="skipped",
            detail="not installed",
        )
    content = render_ghostty(palette).encode("utf-8")
    changed = safe_atomic_write(ctx.ghostty_theme_path, content, repo_root=ctx.repo_root)
    hints: List[str] = []
    if reload_app and changed:
        if _ghostty_supports_sigusr2(ctx):
            pkill = ctx.which("pkill", (Path("/usr/bin"), Path("/bin")))
            if pkill:
                ctx.run_cmd([pkill, "-USR2", "-x", "-U", str(os.getuid()), "ghostty"])
        else:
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


def _detect_zed_inactive(ctx: TargetContext) -> Tuple[str, List[str]]:
    """Return `(short_inactive_reason, parse_warnings)` for Zed."""
    settings_path = ctx.zed_settings_path
    if not settings_path.is_file():
        return "", []
    try:
        parsed = json.loads(strip_jsonc(settings_path.read_text(encoding="utf-8")))
    except Exception as exc:
        return "", [f"Zed: could not parse {settings_path} ({exc})"]
    if not isinstance(parsed, dict):
        return "", []
    theme = parsed.get("theme")
    if isinstance(theme, str):
        if theme != "Global Theme":
            return f"using {theme!r} — select 'Global Theme' in Zed", []
        return "", []
    if isinstance(theme, dict):
        mode = theme.get("mode", "system")
        if mode == "light":
            return "theme.mode is 'light' — switch Zed to 'Global Theme'", []
        dark = theme.get("dark")
        if dark != "Global Theme":
            return f"using {dark!r} — select 'Global Theme' in Zed", []
        return "", []
    return "theme not set to 'Global Theme' — select 'Global Theme' in Zed", []


def _detect_sublime_inactive(ctx: TargetContext) -> Tuple[str, List[str]]:
    """Return `(short_inactive_reason, parse_warnings)` for Sublime Text."""
    user_prefs = ctx.sublime_packages_dir / "User" / "Preferences.sublime-settings"
    if not user_prefs.is_file():
        return "", []
    try:
        parsed = json.loads(strip_jsonc(user_prefs.read_text(encoding="utf-8")))
    except Exception as exc:
        return "", [f"Sublime: could not parse {user_prefs} ({exc})"]
    if isinstance(parsed, dict) and "color_scheme" in parsed:
        cs = parsed["color_scheme"]
        if isinstance(cs, str) and cs.endswith("global-theme.sublime-color-scheme"):
            return "", []
        short_cs = (
            Path(cs).stem
            if isinstance(cs, str) and ("/" in cs or cs.endswith((".sublime-color-scheme", ".tmTheme")))
            else cs
        )
        return f"User/Preferences.sublime-settings overrides color_scheme ({short_cs!r})", []
    return "", []


def _detect_vscode_inactive(ctx: TargetContext) -> Tuple[str, List[str]]:
    """Return `(short_inactive_reason, parse_warnings)` for VS Code."""
    settings_path = ctx.vscode_settings_path
    if not settings_path.is_file():
        return "", []
    try:
        parsed = json.loads(strip_jsonc(settings_path.read_text(encoding="utf-8")))
    except Exception as exc:
        return "", [f"VS Code: could not parse {settings_path} ({exc})"]
    if not isinstance(parsed, dict):
        return "", []
    ct = parsed.get("workbench.colorTheme")
    if ct != "Global Theme":
        if ct is None:
            return "workbench.colorTheme not set — select 'Global Theme' in VS Code", []
        return f"using {ct!r} — select 'Global Theme' in VS Code", []
    return "", []


def _detect_t3_inactive(ctx: TargetContext) -> Tuple[str, List[str]]:
    """Return `(short_inactive_reason, parse_warnings)` for T3 Code."""
    if not ctx.t3_settings_path.is_file():
        return "", []
    try:
        settings = json.loads(ctx.t3_settings_path.read_text(encoding="utf-8"))
    except Exception:
        return "", []
    if isinstance(settings, dict) and settings.get("defaultTheme") != "global-theme":
        dt = settings.get("defaultTheme")
        return f"server defaultTheme is {dt!r} — select 'Global Theme' in T3 Settings -> Theme", []
    return "", []


def detect_inactive_apps(ctx: TargetContext) -> Dict[str, str]:
    """Return `{app: short_reason}` for installed apps currently not using 'Global Theme'."""
    inactive: Dict[str, str] = {}
    if _is_zed_installed(ctx):
        reason, _ = _detect_zed_inactive(ctx)
        if reason:
            inactive["zed"] = reason
    if _is_sublime_installed(ctx):
        reason, _ = _detect_sublime_inactive(ctx)
        if reason:
            inactive["sublime"] = reason
    if _find_vscode(ctx) or _has_macos_app(ctx, "Visual Studio Code.app"):
        reason, _ = _detect_vscode_inactive(ctx)
        if reason:
            inactive["vscode"] = reason
    if ctx.t3_userdata_dir.is_dir():
        reason, _ = _detect_t3_inactive(ctx)
        if reason:
            inactive["t3"] = reason
    return inactive


def _check_zed_active_theme(ctx: TargetContext) -> List[str]:
    reason, parse_warns = _detect_zed_inactive(ctx)
    if parse_warns:
        return parse_warns
    if reason:
        return [f"Zed: {ctx.zed_settings_path} ({reason})"]
    return []


def _check_sublime_active_theme(ctx: TargetContext) -> List[str]:
    reason, parse_warns = _detect_sublime_inactive(ctx)
    if parse_warns:
        return parse_warns
    if reason:
        user_prefs = ctx.sublime_packages_dir / "User" / "Preferences.sublime-settings"
        return [f"Sublime: {user_prefs} overrides Packages/Dot/Preferences.sublime-settings ({reason})"]
    return []


def _check_vscode_active_theme(ctx: TargetContext) -> List[str]:
    reason, parse_warns = _detect_vscode_inactive(ctx)
    if parse_warns:
        return parse_warns
    if reason:
        return [f"VS Code: {ctx.vscode_settings_path} ({reason})"]
    return []


def _apply_zed(ctx: TargetContext, palette: Palette, *, include_hints: bool = True) -> TargetResult:
    if not _is_zed_installed(ctx):
        return TargetResult(
            app="zed",
            palette_id=palette.id,
            status="skipped",
            detail="not installed",
        )
    content = render_zed(palette).encode("utf-8")
    changed = safe_atomic_write(ctx.zed_theme_path, content, repo_root=ctx.repo_root)
    inactive_reason, warnings = _detect_zed_inactive(ctx) if include_hints else ("", [])
    return TargetResult(
        app="zed",
        palette_id=palette.id,
        status="applied" if changed else "unchanged",
        detail=str(ctx.zed_theme_path),
        warnings=tuple(warnings),
        inactive_reason=inactive_reason,
    )


def _apply_sublime(ctx: TargetContext, palette: Palette, *, include_hints: bool = True) -> TargetResult:
    if not _is_sublime_installed(ctx):
        return TargetResult(
            app="sublime",
            palette_id=palette.id,
            status="skipped",
            detail="not installed",
        )
    scheme_bytes = render_sublime_scheme(palette).encode("utf-8")
    prefs_bytes = render_sublime_prefs().encode("utf-8")
    # Write color scheme FIRST, then package Preferences referencing it
    c1 = safe_atomic_write(ctx.sublime_scheme_path, scheme_bytes, repo_root=ctx.repo_root)
    c2 = safe_atomic_write(ctx.sublime_prefs_path, prefs_bytes, repo_root=ctx.repo_root)
    inactive_reason, warnings = _detect_sublime_inactive(ctx) if include_hints else ("", [])
    return TargetResult(
        app="sublime",
        palette_id=palette.id,
        status="applied" if (c1 or c2) else "unchanged",
        detail=str(ctx.sublime_scheme_path),
        warnings=tuple(warnings),
        inactive_reason=inactive_reason,
    )


def _apply_t3(
    ctx: TargetContext,
    palette: Palette,
    base_id: str,
    *,
    include_hints: bool = True,
) -> TargetResult:
    if not ctx.t3_userdata_dir.is_dir():
        return TargetResult(
            app="t3",
            palette_id=palette.id,
            status="skipped",
            detail="not installed",
        )

    resolved_base_id, base_data, _origin, warnings = resolve_t3_base(ctx, base_id, palette)
    rendered, render_warns = render_t3(palette, base_data, resolved_base_id)
    warnings.extend(render_warns)

    changed = safe_atomic_write(
        ctx.t3_active_path,
        rendered.encode("utf-8"),
        repo_root=ctx.repo_root,
    )

    inactive_reason, _ = _detect_t3_inactive(ctx) if include_hints else ("", [])

    return TargetResult(
        app="t3",
        palette_id=palette.id,
        status="applied" if changed else "unchanged",
        detail=f"{ctx.t3_active_path} (base: {resolved_base_id})",
        warnings=tuple(warnings),
        inactive_reason=inactive_reason,
    )


def _locate_vscode_ext_dir(ctx: TargetContext, code_bin: str) -> Optional[Path]:
    res = ctx.run_cmd([code_bin, "--locate-extension", VSCODE_EXTENSION_ID])
    if res.returncode == 0:
        for line in (res.stdout or "").splitlines():
            cand = line.strip()
            if cand:
                p = Path(cand)
                if (p / "package.json").is_file():
                    return p

    # Fallback: ~/.vscode/extensions/extensions.json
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
                            if (p / "package.json").is_file():
                                return p
        except Exception:
            pass
    return None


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
    for key in ("name", "publisher", "version", "contributes"):
        if actual.get(key) != expected.get(key):
            return False
    return True


def _apply_vscode(ctx: TargetContext, palette: Palette, *, include_hints: bool = True) -> TargetResult:
    code_bin = _find_vscode(ctx)
    if not code_bin:
        reason = "code CLI not in PATH" if _has_macos_app(ctx, "Visual Studio Code.app") else "not installed"
        return TargetResult(
            app="vscode",
            palette_id=palette.id,
            status="skipped",
            detail=reason,
        )

    expected_pkg = render_vscode_package_json()
    ext_dir = _locate_vscode_ext_dir(ctx, code_bin)
    installed_now = False

    if ext_dir is None or not _vscode_manifest_matches(ext_dir, expected_pkg):
        vsix_bytes = build_vscode_vsix(palette)
        fd, tmp_vsix = tempfile.mkstemp(prefix="dot-theme-", suffix=".vsix")
        try:
            try:
                os.write(fd, vsix_bytes)
            finally:
                os.close(fd)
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
        ext_dir = _locate_vscode_ext_dir(ctx, code_bin)
        if ext_dir is None:
            return TargetResult(
                app="vscode",
                palette_id=palette.id,
                status="error",
                detail="installed dot.dot-theme VSIX, but could not locate installed extension directory",
            )

    # Validate publisher/name before writing theme JSON into ext_dir
    if not _vscode_manifest_matches(ext_dir, expected_pkg):
        return TargetResult(
            app="vscode",
            palette_id=palette.id,
            status="error",
            detail=f"located extension at {ext_dir} does not match expected {VSCODE_EXTENSION_ID} manifest",
        )

    theme_path = ext_dir / "themes" / "global-theme.json"
    theme_bytes = render_vscode_theme(palette).encode("utf-8")
    changed = safe_atomic_write(theme_path, theme_bytes, repo_root=ctx.repo_root)
    inactive_reason, warnings = _detect_vscode_inactive(ctx) if include_hints else ("", [])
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


def _apply_bat(ctx: TargetContext, palette: Palette) -> TargetResult:
    bat_bin = _find_bat(ctx)
    if not bat_bin:
        return TargetResult(
            app="bat",
            palette_id=palette.id,
            status="skipped",
            detail="not installed",
        )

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
    tmtheme_bytes = render_tmtheme(palette)
    tm_changed = safe_atomic_write(tmtheme_path, tmtheme_bytes, repo_root=ctx.repo_root)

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

    bat_themes = _bat_list_themes(ctx, bat_bin)
    needs_rebuild = tm_changed or cache_stale or bat_themes is None or "global-theme" not in bat_themes
    rebuilt = False
    if needs_rebuild:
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
        can_write_bat_cfg = True
        if bat_config_file.exists() or bat_config_file.is_symlink():
            assert_not_symlink_or_nonregular(bat_config_file)
            existing_text = bat_config_file.read_text(encoding="utf-8", errors="replace")
            if not existing_text.startswith(BAT_MANAGED_HEADER):
                can_write_bat_cfg = False
                warnings.append(
                    f"skipped writing unmanaged {bat_config_file} "
                    f"(add '--theme=\"global-theme\"' manually or prepend '{BAT_MANAGED_HEADER}')"
                )
        if can_write_bat_cfg:
            cfg_changed = safe_atomic_write(
                bat_config_file,
                bat_cfg_text.encode("utf-8"),
                repo_root=ctx.repo_root,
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
            delta_changed = safe_atomic_write(
                ctx.delta_gitconfig_path,
                delta_text.encode("utf-8"),
                repo_root=ctx.repo_root,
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
    return TargetResult(
        app="bat",
        palette_id=palette.id,
        status="applied" if any_change else "unchanged",
        detail=str(tmtheme_path),
        warnings=tuple(warnings),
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
            return _apply_bat(ctx, palette)
        if app == "zed":
            return _apply_zed(ctx, palette, include_hints=include_hints)
        if app == "sublime":
            return _apply_sublime(ctx, palette, include_hints=include_hints)
        if app == "vscode":
            return _apply_vscode(ctx, palette, include_hints=include_hints)
        if app == "t3":
            return _apply_t3(ctx, palette, t3_base, include_hints=include_hints)
        raise ValueError(f"unknown app target: {app!r}")
    except Exception as exc:
        return TargetResult(app=app, palette_id=palette.id, status="error", detail=str(exc))


def apply_effective(
    ctx: TargetContext,
    effective: EffectiveSelection,
    catalog: PaletteCatalog,
    *,
    apps: Optional[Iterable[str]] = None,
    reload_apps: bool = True,
    include_hints: bool = True,
) -> List[TargetResult]:
    selected = list(VALID_APPS) if apps is None else [a for a in VALID_APPS if a in set(apps)]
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
    rows: List[Tuple[str, str, str, str]] = []
    warnings: List[str] = list(effective.warnings)

    for app in VALID_APPS:
        pid = effective.per_app[app]
        src = effective.per_app_source[app]
        pal = catalog.palettes[pid]
        state = _probe_target_state(ctx, app, pal, effective.t3_base, warnings)
        rows.append((app, pid, src, state))

    # Ghostty macOS competing config check
    if ctx.os_name == "macos":
        app_sup = ctx.home / "Library" / "Application Support" / "com.mitchellh.ghostty"
        for fname in ("config", "config.ghostty"):
            competing = app_sup / fname
            if competing.exists():
                warnings.append(
                    f"Ghostty: macOS config {competing} exists and may override XDG ~/.config/ghostty/config"
                )
        for fname in ("config.ghostty",):
            xdg_alt = ctx.xdg_config_home / "ghostty" / fname
            if xdg_alt.exists():
                warnings.append(
                    f"Ghostty: {xdg_alt} exists alongside ~/.config/ghostty/config"
                )

    # Active-theme drift checks across Zed, Sublime, and VS Code
    warnings.extend(_check_zed_active_theme(ctx))
    warnings.extend(_check_sublime_active_theme(ctx))
    warnings.extend(_check_vscode_active_theme(ctx))

    # T3 Code checks: defaultTheme, 32-theme cap, legacy symlink / active drift
    if ctx.t3_userdata_dir.is_dir():
        server_default_theme: Optional[str] = None
        if ctx.t3_settings_path.is_file():
            try:
                settings = json.loads(ctx.t3_settings_path.read_text(encoding="utf-8"))
                if isinstance(settings, dict):
                    raw_dt = settings.get("defaultTheme")
                    if isinstance(raw_dt, str):
                        server_default_theme = raw_dt
                    if server_default_theme != "global-theme":
                        warnings.append(
                            f"T3 Code: server defaultTheme is {server_default_theme!r} "
                            "(per-device UI choice may differ; select 'Global Theme' in Settings -> Theme)"
                        )
            except Exception:
                pass

        if ctx.t3_themes_dir.is_dir():
            theme_files = [p for p in ctx.t3_themes_dir.glob("*.json")]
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
                        warnings.append(
                            f"T3 Code: unmanaged {local_clawd} differs from repo {repo_clawd}"
                        )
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
    if app == "zed":
        if not _is_zed_installed(ctx):
            return "skipped (not installed)"
        return _bytes_state(ctx.zed_theme_path, render_zed(palette).encode("utf-8"))
    if app == "sublime":
        if not _is_sublime_installed(ctx):
            return "skipped (not installed)"
        s1 = _bytes_state(ctx.sublime_scheme_path, render_sublime_scheme(palette).encode("utf-8"))
        s2 = _bytes_state(ctx.sublime_prefs_path, render_sublime_prefs().encode("utf-8"))
        return "synced" if (s1 == "synced" and s2 == "synced") else (s1 if s1 != "synced" else s2)
    if app == "t3":
        if not ctx.t3_userdata_dir.is_dir():
            return "skipped (not installed)"
        resolved_id, base_data, _origin, bwarns = resolve_t3_base(ctx, t3_base, palette)
        warnings.extend(bwarns)
        rendered, _rwarns = render_t3(palette, base_data, resolved_id)
        return _bytes_state(ctx.t3_active_path, rendered.encode("utf-8"))
    if app == "vscode":
        code_bin = _find_vscode(ctx)
        if not code_bin:
            reason = "code CLI not in PATH" if _has_macos_app(ctx, "Visual Studio Code.app") else "not installed"
            return f"skipped ({reason})"
        ext_dir = _locate_vscode_ext_dir(ctx, code_bin)
        if ext_dir is None:
            return "missing (VSIX not installed)"
        if not _vscode_manifest_matches(ext_dir, render_vscode_package_json()):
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
