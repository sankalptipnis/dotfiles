"""OS-scoped upgrade step registry, semantic groups, and Topgrade argv builder."""

from __future__ import annotations

import os
import platform
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


class UpError(Exception):
    """User-facing configuration or argument error."""


@dataclass(frozen=True)
class StepSpec:
    name: str
    os: str  # "macos" | "linux" | "both"
    description: str
    topgrade_steps: tuple[str, ...]
    custom_commands: tuple[str, ...] = ()
    requires_sudo: bool = False
    check_bin: str = ""
    slow_probe: bool = False


def detect_os() -> str:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        return "macos"
    if sys_name == "linux":
        return "linux"
    raise UpError(f"Unsupported OS: {sys_name!r}")


# Ordered canonically (matches Topgrade's logical dependency order)
STEPS: tuple[StepSpec, ...] = (
    StepSpec(
        name="apt",
        os="linux",
        description="Ubuntu APT system packages",
        topgrade_steps=("system",),
        requires_sudo=True,
        check_bin="apt-get",
    ),
    StepSpec(
        name="brew",
        os="macos",
        description="Homebrew CLI formulae",
        topgrade_steps=("brew_formula",),
        check_bin="brew",
    ),
    StepSpec(
        name="cask",
        os="macos",
        description="Homebrew GUI casks",
        topgrade_steps=("brew_cask",),
        check_bin="brew",
    ),
    StepSpec(
        name="mas",
        os="macos",
        description="Mac App Store apps",
        topgrade_steps=("mas",),
        check_bin="mas",
    ),
    StepSpec(
        name="flatpak",
        os="linux",
        description="Flatpak desktop apps",
        topgrade_steps=("flatpak",),
        check_bin="flatpak",
    ),
    StepSpec(
        name="bins",
        os="linux",
        description="Standalone Linux GitHub release binaries",
        topgrade_steps=("custom_commands",),
        custom_commands=("Linux standalone binaries",),
        check_bin="update-linux-binaries",
    ),
    StepSpec(
        name="uv",
        os="both",
        description="uv binary & installed uv tools",
        topgrade_steps=("uv", "custom_commands"),
        custom_commands=("uv tools",),
        check_bin="uv",
    ),
    StepSpec(
        name="npm",
        os="both",
        description="Global npm packages",
        topgrade_steps=("node",),
        check_bin="npm",
    ),
    StepSpec(
        name="gh",
        os="both",
        description="GitHub CLI extensions & skills",
        topgrade_steps=("github_cli_extensions", "github_cli_skills"),
        check_bin="gh",
    ),
    StepSpec(
        name="yazi",
        os="both",
        description="Yazi packages",
        topgrade_steps=("yazi",),
        check_bin="ya",
    ),
    StepSpec(
        name="tldr",
        os="both",
        description="tealdeer (tldr) cheatsheet cache",
        topgrade_steps=("tldr",),
        check_bin="tldr",
    ),
    StepSpec(
        name="gnome",
        os="linux",
        description="GNOME Shell extensions",
        topgrade_steps=("gnome_shell_extensions",),
        check_bin="gnome-extensions",
    ),
    StepSpec(
        name="opencode",
        os="linux",
        description="OpenCode local coding harness",
        topgrade_steps=("opencode",),
        check_bin="opencode",
    ),
    StepSpec(
        name="tailscale",
        os="macos",
        description="Tailscale CLI/app updater",
        topgrade_steps=("tailscale",),
        requires_sudo=True,
        check_bin="tailscale",
    ),
    StepSpec(
        name="tlmgr",
        os="macos",
        description="TeX Live (MacTeX) packages",
        topgrade_steps=("tlmgr",),
        requires_sudo=True,
        check_bin="tlmgr",
        slow_probe=True,
    ),
    StepSpec(
        name="os",
        os="macos",
        description="macOS system updates (softwareupdate)",
        topgrade_steps=("system",),
        requires_sudo=True,
        check_bin="softwareupdate",
        slow_probe=True,
    ),
    StepSpec(
        name="firmware",
        os="linux",
        description="LVFS hardware firmware (fwupdmgr)",
        topgrade_steps=("firmware",),
        requires_sudo=True,
        check_bin="fwupdmgr",
        slow_probe=True,
    ),
)

STEP_MAP: dict[str, StepSpec] = {s.name: s for s in STEPS}

# OS-specific semantic groups
GROUPS_BY_OS: dict[str, dict[str, tuple[str, ...]]] = {
    "macos": {
        "quick": ("brew", "cask", "mas", "uv", "npm", "gh", "yazi", "tldr"),
        "all": ("brew", "cask", "mas", "uv", "npm", "gh", "yazi", "tldr", "tailscale", "tlmgr", "os"),
        "pkgs": ("brew", "cask", "mas"),
        "apps": ("cask", "mas"),
        "cli": ("brew", "uv", "npm", "gh", "yazi", "tldr"),
        "system": ("os", "tailscale"),
        "tex": ("tlmgr",),
    },
    "linux": {
        "quick": ("flatpak", "bins", "uv", "npm", "gh", "yazi", "tldr", "gnome", "opencode"),
        "all": ("apt", "flatpak", "bins", "uv", "npm", "gh", "yazi", "tldr", "gnome", "opencode", "firmware"),
        "pkgs": ("apt", "flatpak", "bins"),
        "apps": ("flatpak",),
        "cli": ("bins", "uv", "npm", "gh", "yazi", "tldr", "opencode"),
        "system": ("apt", "firmware"),
    },
}

GROUP_DESCRIPTIONS: dict[str, str] = {
    "quick": "Fast daily user-space updates (skips OS / TeX / firmware)",
    "all": "Every upgrade step available for this OS",
    "pkgs": "Primary package managers & apps",
    "apps": "Desktop GUI apps",
    "cli": "CLI tools, runtimes & caches",
    "system": "OS & privileged system updates",
    "tex": "TeX Live packages",
}


def steps_for_os(current_os: str) -> list[StepSpec]:
    return [s for s in STEPS if s.os in ("both", current_os)]


def groups_for_os(current_os: str) -> dict[str, tuple[str, ...]]:
    if current_os not in GROUPS_BY_OS:
        raise UpError(f"Unsupported OS: {current_os!r}")
    return GROUPS_BY_OS[current_os]


def step_available(step: StepSpec, which_fn=shutil.which) -> bool:
    if not step.check_bin:
        return True
    return which_fn(step.check_bin) is not None


def _dir_has_entries(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        return any(not child.name.startswith(".") for child in path.iterdir())
    except OSError:
        return False


def _file_has_non_comment_lines(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = raw.strip()
            if s and not s.startswith("#"):
                return True
    except OSError:
        return False
    return False


def _config_home(home: Path) -> Path:
    env_cfg = os.environ.get("XDG_CONFIG_HOME")
    return Path(env_cfg).expanduser() if env_cfg and home == Path.home() else home / ".config"


def _data_home(home: Path) -> Path:
    env_data = os.environ.get("XDG_DATA_HOME")
    return Path(env_data).expanduser() if env_data and home == Path.home() else home / ".local" / "share"


def step_skip_reason(
    step: StepSpec,
    *,
    current_os: str,
    home: Path | None = None,
    which_fn=shutil.which,
) -> str | None:
    """Return a concise skip reason if `step` is unavailable or has nothing installed to update."""
    if not step_available(step, which_fn=which_fn):
        return f"{step.check_bin} not found"

    base_home = home or Path.home()
    cfg_home = _config_home(base_home)
    data_home = _data_home(base_home)

    if step.name == "yazi":
        pkg_toml = cfg_home / "yazi" / "package.toml"
        if not _file_has_non_comment_lines(pkg_toml):
            return "no yazi packages installed"

    elif step.name == "gh":
        candidates = (
            data_home / "gh" / "extensions",
            cfg_home / "gh" / "extensions",
            data_home / "gh" / "skills",
        )
        if not any(_dir_has_entries(p) for p in candidates):
            return "no gh extensions or skills installed"

    elif step.name == "uv" and current_os == "macos":
        # On macOS, Homebrew already updates the `uv` binary; only run when `uv tools` exist.
        env_tools = os.environ.get("UV_TOOL_DIR")
        tools_dir = Path(env_tools).expanduser() if env_tools and base_home == Path.home() else data_home / "uv" / "tools"
        if not _dir_has_entries(tools_dir):
            return "uv managed by brew; 0 uv tools installed"

    return None


def _expand_names(names: Sequence[str], current_os: str) -> list[str]:
    groups = groups_for_os(current_os)
    valid_steps = {s.name for s in steps_for_os(current_os)}
    expanded: list[str] = []
    for raw in names:
        name = raw.strip().lower()
        if not name:
            continue
        if name in groups:
            expanded.extend(groups[name])
        elif name in valid_steps:
            expanded.append(name)
        elif name in STEP_MAP:
            other_os = STEP_MAP[name].os
            raise UpError(f"Step {name!r} is {other_os}-only (current OS is {current_os!r}).")
        else:
            raise UpError(f"Unknown target {raw!r}. Run 'up list' to see valid groups and steps.")
    return expanded


def resolve_steps(
    targets: Sequence[str],
    *,
    current_os: str,
    excludes: Sequence[str] = (),
    only_active: bool = True,
    home: Path | None = None,
    which_fn=shutil.which,
) -> tuple[list[StepSpec], list[tuple[StepSpec, str]]]:
    """Resolve targets & excludes into (active_steps, skipped_with_reasons) in canonical order."""
    wanted = set(_expand_names(targets, current_os))
    excluded = set(_expand_names(excludes, current_os)) if excludes else set()
    selected_names = wanted - excluded

    active: list[StepSpec] = []
    skipped: list[tuple[StepSpec, str]] = []
    for step in steps_for_os(current_os):
        if step.name not in selected_names:
            continue
        if only_active:
            reason = step_skip_reason(step, current_os=current_os, home=home, which_fn=which_fn)
            if reason is not None:
                skipped.append((step, reason))
                continue
        active.append(step)
    return active, skipped


def build_topgrade_argv(
    steps: Sequence[StepSpec],
    *,
    current_os: str | None = None,
    topgrade_bin: str = "topgrade",
    config_path: str | None = None,
    interactive: bool = False,
    dry_run: bool = False,
    cleanup: bool = True,
) -> list[str]:
    """Build the exact `topgrade` CLI argv for the selected steps and mode."""
    argv = [topgrade_bin]
    if config_path:
        argv.extend(["--config", config_path])
    if dry_run:
        argv.append("--dry-run")
    if cleanup:
        argv.append("--cleanup")
    if not interactive:
        argv.extend(["--yes", "--no-ask-retry"])

    tg_steps: list[str] = []
    custom_cmds: list[str] = []
    for step in steps:
        # On macOS, Brew owns the `uv` binary — skip Topgrade's redundant `uv self update`.
        step_tg = (
            tuple(s for s in step.topgrade_steps if s != "uv")
            if step.name == "uv" and current_os == "macos"
            else step.topgrade_steps
        )
        for tgs in step_tg:
            if tgs not in tg_steps:
                tg_steps.append(tgs)
        for cmd in step.custom_commands:
            if cmd not in custom_cmds:
                custom_cmds.append(cmd)

    if tg_steps:
        argv.append("--only")
        argv.extend(tg_steps)
    if custom_cmds:
        argv.append("--custom-commands")
        argv.extend(custom_cmds)
    return argv
