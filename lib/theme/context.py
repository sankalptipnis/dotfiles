"""Shared target execution context, render-input bundle, and result/diff types.

Leaf module above `palettes.py` so `discovery.py`, `targets.py`, `verify.py`,
`actions.py`, `gallery.py`, and `studio.py` share `TargetContext` without cycles.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from theme.palettes import Palette

    WhichFn = Callable[[str, tuple[Path, ...]], str | None]
    RunCmdFn = Callable[[Sequence[str]], subprocess.CompletedProcess]
    SpawnCmdFn = Callable[[Sequence[str]], None]


def default_which(name: str, extra_dirs: tuple[Path, ...] = ()) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for directory in extra_dirs:
        cand = directory / name
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def default_run_cmd(argv: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        check=False,
    )


def default_spawn_cmd(argv: Sequence[str]) -> None:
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
    which: WhichFn = default_which
    run_cmd: RunCmdFn = default_run_cmd
    spawn_cmd: SpawnCmdFn = default_spawn_cmd
    app_dirs: tuple[Path, ...] = ()

    @classmethod
    def from_env(cls, repo_root: Path) -> TargetContext:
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
    def starship_config_path(self) -> Path:
        return self.xdg_config_home / "dot" / "starship.toml"

    @property
    def starship_base_path(self) -> Path:
        return self.repo_root / "starship" / "starship.toml"

    @property
    def dircolors_sh_path(self) -> Path:
        return self.xdg_config_home / "dot" / "dircolors.sh"

    @property
    def dircolors_base_path(self) -> Path:
        return self.repo_root / "shell" / ".dircolors"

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


@dataclass(frozen=True)
class TargetRenderInput:
    """Uniform render parameters passed to every `TargetAdapter` hook."""

    palette: Palette
    t3_base: str = "t3-clawd-custom"
    terminal_bg_shift: int = 0
    surface_roles: Mapping[str, str] | None = None
    prompt_roles: Mapping[str, str] | None = None
    dircolor_roles: Mapping[str, str] | None = None


@dataclass
class TargetResult:
    app: str
    palette_id: str
    status: str  # "applied" | "unchanged" | "unmanaged" | "skipped" | "error"
    detail: str = ""
    warnings: tuple[str, ...] = ()
    hints: tuple[str, ...] = ()
    inactive_reason: str = ""
    changed: bool = False

    def __post_init__(self) -> None:
        if self.status == "applied":
            self.changed = True


@dataclass(frozen=True)
class DiffItem:
    app: str
    palette_id: str
    action: str  # "create" | "update" | "remove" | "unchanged" | "skipped" | "error"
    path: Path | None = None
    detail: str = ""
