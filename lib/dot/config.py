"""TOML loading, OS/environment detection, and manifest validation."""

from __future__ import annotations

import datetime
import os
import platform
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Optional, Set, Tuple

if TYPE_CHECKING:
    from dot.engine import RunLogger

if sys.version_info >= (3, 11):
    import tomllib as _toml
else:
    from dot.vendor import tomli as _toml  # type: ignore[no-redef]


VALID_OS_VALUES = ("both", "macos", "linux")
VALID_LINK_MODES = ("file", "dir", "external")
VALID_MODULE_KINDS = (
    "links",
    "brew",
    "mas",
    "vscode-ext",
    "linux-repos",
    "linux-apt",
    "linux-bins",
    "linux-desktop",
    "login-shell",
    "defaults",
    "system",
    "dock",
    "duti",
)

_MANIFEST_KEYS: FrozenSet[str] = frozenset({"modules", "groups"})
_LINK_KEYS: FrozenSet[str] = frozenset(
    {"src", "src_macos", "src_linux", "dst", "dst_macos", "dst_linux", "mode", "dir_mode", "os"}
)
_MODULE_KEYS: FrozenSet[str] = frozenset(
    {"os", "kind", "description", "links", "file", "test_file", "depends", "after", "opt_in"}
)


class ConfigError(Exception):
    """Raised when manifest.toml or a managed config file is invalid."""


def load_toml(path: Path) -> Dict[str, Any]:
    """Parse a TOML 1.0 file into a dictionary."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    try:
        return _toml.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc


def detect_os() -> str:
    """Return canonical OS identifier: 'macos', 'linux', or raw sys.platform."""
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def detect_arch() -> str:
    """Return normalized CPU architecture ('arm64' or 'x86_64')."""
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("x86_64", "amd64"):
        return "x86_64"
    return machine


def default_homebrew_prefix(arch: Optional[str] = None) -> Path:
    """Return canonical Homebrew prefix for macOS architecture."""
    resolved = arch or detect_arch()
    return Path("/opt/homebrew") if resolved == "arm64" else Path("/usr/local")


def expand_path(raw: str, home: Optional[Path] = None) -> Path:
    """Expand leading '~' against an explicit home directory (test-friendly)."""
    base_home = home if home is not None else Path.home()
    if raw == "~":
        return base_home
    if raw.startswith("~/"):
        return base_home / raw[2:]
    return Path(os.path.expandvars(raw))


@dataclass(frozen=True)
class LinkSpec:
    src: str
    dst: str
    mode: str = "file"
    dir_mode: Optional[int] = None


@dataclass(frozen=True)
class ModuleSpec:
    name: str
    os: str
    kind: str
    description: str
    links: Tuple[LinkSpec, ...] = ()
    file: Optional[str] = None
    test_file: Optional[str] = None
    depends: Tuple[str, ...] = ()
    after: Tuple[str, ...] = ()
    opt_in: bool = False

    def applies_to(self, current_os: str) -> bool:
        return self.os == "both" or self.os == current_os


@dataclass(frozen=True)
class Manifest:
    modules: Dict[str, ModuleSpec]
    groups: Dict[str, Tuple[str, ...]]
    module_order: Tuple[str, ...]


def _reject_unknown(table: Dict[str, Any], allowed: FrozenSet[str], label: str) -> None:
    unknown = sorted(set(table.keys()) - allowed)
    if unknown:
        raise ConfigError(f"{label}: unknown key(s): {', '.join(unknown)}")


def _parse_str_list(raw: Any, label: str) -> Tuple[str, ...]:
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ConfigError(f"{label} must be a list of strings")
    return tuple(raw)


def _parse_octal_mode(raw: Any, label: str) -> Optional[int]:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw or not all(ch in "01234567" for ch in raw):
        raise ConfigError(f"{label}: dir_mode must be an octal string like '0700', got {raw!r}")
    val = int(raw, 8)
    if val > 0o777:
        raise ConfigError(f"{label}: dir_mode must be <= 0777 (no special bits), got {raw!r}")
    return val


def _parse_link_spec(lk: Any, current_os: str, mod_os: str, label: str) -> Optional[LinkSpec]:
    if not isinstance(lk, dict):
        raise ConfigError(f"{label} must be a table")
    _reject_unknown(lk, _LINK_KEYS, label)

    lk_os = lk.get("os", "both")
    if lk_os not in VALID_OS_VALUES:
        raise ConfigError(f"{label}.os invalid: {lk_os!r}")
    mode = lk.get("mode", "file")
    if mode not in VALID_LINK_MODES:
        raise ConfigError(f"{label}.mode invalid: {mode!r}")

    effective_os = lk_os if lk_os != "both" else mod_os
    if effective_os != "both" and effective_os != current_os:
        return None

    src = lk.get(f"src_{current_os}") or lk.get("src")
    dst = lk.get(f"dst_{current_os}") or lk.get("dst")
    if not isinstance(src, str) or not src:
        raise ConfigError(f"{label}: missing src")
    if not isinstance(dst, str) or not dst:
        raise ConfigError(f"{label}: missing dst for OS {current_os!r}")
    dir_mode = _parse_octal_mode(lk.get("dir_mode"), label)
    return LinkSpec(src=src, dst=dst, mode=mode, dir_mode=dir_mode)


def _parse_module_spec(mod_name: str, entry: Any, current_os: str, manifest_path: Path) -> ModuleSpec:
    prefix = f"{manifest_path}: [modules.{mod_name}]"
    if not isinstance(entry, dict):
        raise ConfigError(f"{prefix} must be a table")
    _reject_unknown(entry, _MODULE_KEYS, prefix)

    mod_os = entry.get("os", "both")
    if mod_os not in VALID_OS_VALUES:
        raise ConfigError(f"{prefix}.os invalid: {mod_os!r}")

    kind = entry.get("kind", "links")
    if kind not in VALID_MODULE_KINDS:
        raise ConfigError(f"{prefix}.kind invalid: {kind!r}")

    depends = _parse_str_list(entry.get("depends", []), f"{prefix}.depends")
    after = _parse_str_list(entry.get("after", []), f"{prefix}.after")

    file_rel = entry.get("file")
    test_file_rel = entry.get("test_file")
    if file_rel is not None and not isinstance(file_rel, str):
        raise ConfigError(f"{prefix}.file must be a string")
    if test_file_rel is not None and not isinstance(test_file_rel, str):
        raise ConfigError(f"{prefix}.test_file must be a string")

    raw_links = entry.get("links", [])
    if not isinstance(raw_links, list):
        raise ConfigError(f"{prefix}.links must be a list")

    parsed_links: List[LinkSpec] = []
    for idx, lk in enumerate(raw_links):
        spec = _parse_link_spec(lk, current_os, mod_os, f"{prefix}.links[{idx}]")
        if spec is not None:
            parsed_links.append(spec)

    opt_in = entry.get("opt_in", False)
    if not isinstance(opt_in, bool):
        raise ConfigError(f"{prefix}.opt_in must be a boolean")

    return ModuleSpec(
        name=mod_name,
        os=mod_os,
        kind=kind,
        description=str(entry.get("description", "")),
        links=tuple(parsed_links),
        file=file_rel,
        test_file=test_file_rel,
        depends=depends,
        after=after,
        opt_in=opt_in,
    )


def load_manifest(repo_root: Path, current_os: str) -> Manifest:
    """Load and validate manifest.toml."""
    manifest_path = repo_root / "manifest.toml"
    data = load_toml(manifest_path)
    _reject_unknown(data, _MANIFEST_KEYS, str(manifest_path))

    raw_modules = data.get("modules")
    if not isinstance(raw_modules, dict) or not raw_modules:
        raise ConfigError(f"{manifest_path}: missing or empty [modules] table")

    modules: Dict[str, ModuleSpec] = {}
    order: List[str] = []
    for mod_name, entry in raw_modules.items():
        modules[mod_name] = _parse_module_spec(mod_name, entry, current_os, manifest_path)
        order.append(mod_name)

    for mod in modules.values():
        for dep in mod.depends + mod.after:
            if dep not in modules:
                raise ConfigError(f"{manifest_path}: [modules.{mod.name}] references unknown module {dep!r}")

    raw_groups = data.get("groups", {})
    if not isinstance(raw_groups, dict):
        raise ConfigError(f"{manifest_path}: [groups] must be a table")

    groups: Dict[str, Tuple[str, ...]] = {}
    for gname, raw_members in raw_groups.items():
        if gname == "all":
            raise ConfigError(f"{manifest_path}: group name 'all' is reserved")
        if gname in modules:
            raise ConfigError(f"{manifest_path}: group {gname!r} collides with module name")
        members = _parse_str_list(raw_members, f"{manifest_path}: [groups.{gname}]")
        for m in members:
            if m not in modules:
                raise ConfigError(f"{manifest_path}: [groups.{gname}] references unknown module {m!r}")
        groups[gname] = members

    return Manifest(modules=modules, groups=groups, module_order=tuple(order))


@dataclass
class Context:
    repo_root: Path
    current_os: str
    arch: str
    home: Path = field(default_factory=Path.home)
    state_dir: Path = field(init=False)
    test_mode: bool = False
    verbose: bool = False
    patch: bool = False
    assume_yes: bool = False
    defaults_domain_filters: Set[str] = field(default_factory=set)
    run_id: str = field(init=False)
    logger: Optional[RunLogger] = None
    pending_restarts: Set[str] = field(default_factory=set)
    apt_updated: bool = False

    def __post_init__(self) -> None:
        xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
        if xdg_state and Path(xdg_state).is_absolute():
            self.state_dir = Path(xdg_state) / "dot"
        else:
            self.state_dir = self.home / ".local" / "state" / "dot"
        self.run_id = f"{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"

    def expand(self, raw: str) -> Path:
        return expand_path(raw, home=self.home)

    def short_path(self, path: Path) -> str:
        """Render paths under `self.home` with a leading `~` for readable CLI output."""
        for base in (self.home, self.home.resolve()):
            try:
                rel = path.relative_to(base)
                return "~" if str(rel) == "." else f"~/{rel}"
            except ValueError:
                continue
        return str(path)

    def repo_file(self, spec: ModuleSpec) -> Path:
        rel = spec.test_file if (self.test_mode and spec.test_file) else spec.file
        if not rel:
            raise ConfigError(f"Module {spec.name!r} has no configured file")
        return self.repo_root / rel

    def homebrew_bin_dirs(self) -> Tuple[Path, ...]:
        """Deduplicated Homebrew bin directories with native architecture prefix first."""
        dirs = (
            default_homebrew_prefix(self.arch) / "bin",
            Path("/opt/homebrew/bin"),
            Path("/usr/local/bin"),
        )
        return tuple(dict.fromkeys(dirs))

    def which(self, binary: str, extra_dirs: Tuple[Path, ...] = ()) -> Optional[str]:
        """Locate an executable on PATH or extra well-known directories."""
        found = shutil.which(binary)
        if found:
            return found
        for directory in extra_dirs:
            candidate = directory / binary
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return str(candidate)
        return None

    def which_brew_tool(self, binary: str) -> Optional[str]:
        """Locate a Homebrew-installed binary (PATH first, then Homebrew prefixes)."""
        return self.which(binary, extra_dirs=self.homebrew_bin_dirs())
