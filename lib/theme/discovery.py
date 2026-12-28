"""Cross-OS binary, app bundle, JSONC, and bat/delta path discovery helpers."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from theme.context import TargetContext
from theme.io_safety import strip_jsonc


def common_bin_dirs(ctx: TargetContext, *extra: Path) -> tuple[Path, ...]:
    base: list[Path] = list(extra)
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


def has_macos_app(ctx: TargetContext, app_bundle: str) -> bool:
    if ctx.os_name != "macos":
        return False
    return any((d / app_bundle).is_dir() for d in ctx.app_dirs)


def find_bat(ctx: TargetContext) -> str | None:
    dirs = common_bin_dirs(ctx)
    return ctx.which("bat", dirs) or ctx.which("batcat", dirs)


def find_delta(ctx: TargetContext) -> str | None:
    return ctx.which("delta", common_bin_dirs(ctx))


def find_vscode(ctx: TargetContext) -> str | None:
    app_bins = tuple(
        d / "Visual Studio Code.app" / "Contents" / "Resources" / "app" / "bin" for d in ctx.app_dirs
    )
    return ctx.which("code", common_bin_dirs(ctx, *app_bins))


def find_ghostty(ctx: TargetContext) -> str | None:
    app_bins = tuple(d / "Ghostty.app" / "Contents" / "MacOS" for d in ctx.app_dirs)
    return ctx.which("ghostty", common_bin_dirs(ctx, *app_bins))


def find_zed(ctx: TargetContext) -> str | None:
    app_bins = tuple(d / "Zed.app" / "Contents" / "MacOS" for d in ctx.app_dirs)
    dirs = common_bin_dirs(ctx, *app_bins)
    found = ctx.which("zed", dirs) or ctx.which("zeditor", dirs)
    if found:
        return found
    for bdir in app_bins:
        cand = bdir / "cli"
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def find_sublime(ctx: TargetContext) -> str | None:
    app_bins = tuple(
        d / "Sublime Text.app" / "Contents" / "SharedSupport" / "bin" for d in ctx.app_dirs
    )
    extra = app_bins + ((Path("/opt/sublime_text"),) if ctx.os_name != "macos" else ())
    dirs = common_bin_dirs(ctx, *extra)
    return ctx.which("subl", dirs) or ctx.which("sublime_text", dirs)


def find_t3(ctx: TargetContext) -> str | None:
    return ctx.which("t3", common_bin_dirs(ctx))


def is_ghostty_installed(ctx: TargetContext) -> bool:
    return bool(find_ghostty(ctx) or has_macos_app(ctx, "Ghostty.app"))


def is_zed_installed(ctx: TargetContext) -> bool:
    if find_zed(ctx):
        return True
    if has_macos_app(ctx, "Zed.app"):
        return True
    return ctx.os_name != "macos" and (ctx.home / ".local" / "zed.app").is_dir()


def is_sublime_installed(ctx: TargetContext) -> bool:
    if find_sublime(ctx):
        return True
    if has_macos_app(ctx, "Sublime Text.app"):
        return True
    return ctx.os_name != "macos" and Path("/opt/sublime_text/sublime_text").is_file()


def is_vscode_installed(ctx: TargetContext) -> bool:
    return bool(find_vscode(ctx) or has_macos_app(ctx, "Visual Studio Code.app"))


def ghostty_supports_sigusr2(ctx: TargetContext) -> bool:
    """Return True only on Linux Ghostty >= 1.2 (SIGUSR2 config reload is Linux-only)."""
    if ctx.os_name != "linux":
        return False
    gbin = find_ghostty(ctx)
    if not gbin:
        return False
    res = ctx.run_cmd([gbin, "+version"])
    if res.returncode != 0:
        return False
    m = re.search(r"(\d+)\.(\d+)", res.stdout or "")
    if not m:
        return False
    return (int(m.group(1)), int(m.group(2))) >= (1, 2)


def read_jsonc_dict(path: Path, label: str) -> tuple[dict[str, Any] | None, list[str]]:
    if not path.is_file():
        return None, []
    try:
        parsed = json.loads(strip_jsonc(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        return None, [f"{label}: could not parse {path} ({exc})"]
    if not isinstance(parsed, dict):
        return None, []
    return parsed, []


@dataclass(frozen=True)
class BatPaths:
    config_dir: Path
    tmtheme_path: Path
    config_file: Path
    cache_dir: Path | None


def resolve_bat_paths(
    ctx: TargetContext,
    bat_bin: str,
    *,
    need_cache: bool = False,
) -> tuple[BatPaths | None, str | None]:
    """Single source of truth for bat's config dir, tmTheme, config file, and optional cache dir."""
    cfg_dir_res = ctx.run_cmd([bat_bin, "--config-dir"])
    if cfg_dir_res.returncode != 0 or not cfg_dir_res.stdout.strip():
        return None, f"failed to query bat --config-dir: {cfg_dir_res.stderr.strip()}"
    cfg_dir = Path(cfg_dir_res.stdout.strip())

    cfg_file_res = ctx.run_cmd([bat_bin, "--config-file"])
    cfg_file = (
        Path(cfg_file_res.stdout.strip())
        if cfg_file_res.returncode == 0 and cfg_file_res.stdout.strip()
        else cfg_dir / "config"
    )

    cache_dir: Path | None = None
    if need_cache:
        cache_dir_res = ctx.run_cmd([bat_bin, "--cache-dir"])
        if cache_dir_res.returncode == 0 and cache_dir_res.stdout.strip():
            cache_dir = Path(cache_dir_res.stdout.strip())

    return (
        BatPaths(
            config_dir=cfg_dir,
            tmtheme_path=cfg_dir / "themes" / "global-theme.tmTheme",
            config_file=cfg_file,
            cache_dir=cache_dir,
        ),
        None,
    )
