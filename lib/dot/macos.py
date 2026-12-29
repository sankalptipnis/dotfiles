"""macOS system configuration: defaults.toml, system.toml, authoritative dock.toml, and duti/Dutifile."""

from __future__ import annotations

import contextlib
import itertools
import os
import plistlib
import re
import stat
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from dot.config import ConfigError, Context, ModuleSpec, expand_path, load_toml
from dot.engine import (
    DEFERRED,
    DRIFTED,
    MISSING,
    SKIPPED,
    SYNCED,
    Change,
    ModuleHandler,
    ModuleResult,
    apply_each,
    run_cmd,
    stdout_lines,
    sudo_cmd,
    sudo_write_bytes,
)
from dot.packages import config_lines

# ─── Typed Payloads ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _DefaultWriteAction:
    scope: str
    domain: str
    key: str
    value: Any


@dataclass(frozen=True)
class _SymbolicHotkeyAction:
    hotkey_id: str
    entry: dict[str, Any]


@dataclass(frozen=True)
class _FirewallAction:
    set_flag: str
    enabled: bool


@dataclass(frozen=True)
class _TouchIdAction:
    pass


@dataclass(frozen=True)
class _UnhideAction:
    path: Path
    need_sudo: bool


@dataclass(frozen=True)
class _DockFolder:
    path: str
    norm: str
    view: str
    display: str
    sort: str


@dataclass(frozen=True)
class _DockLayoutAction:
    apps: tuple[Path, ...]
    folders: tuple[_DockFolder, ...]


@dataclass(frozen=True)
class _DutiAction:
    bundle_id: str
    ext: str
    role: str


# ─── macOS `defaults` (`macos/defaults.toml`) ────────────────────────────────

_SYMBOLIC_HOTKEYS_DOMAIN = "com.apple.symbolichotkeys"
_SYMBOLIC_HOTKEYS_KEY = "AppleSymbolicHotKeys"
_SYMBOLIC_HOTKEY_FIELDS = frozenset({"enabled", "parameters", "type"})

_DOMAIN_RESTART_MAP: dict[str, str] = {
    "com.apple.dock": "Dock",
    "com.apple.WindowManager": "Dock",
    "com.apple.finder": "Finder",
    "com.apple.menuextra.clock": "ControlCenter",
    "com.apple.controlcenter": "ControlCenter",
    "com.apple.screencapture": "SystemUIServer",
}


def _is_path_string(value: str) -> bool:
    return value == "~" or value.startswith(("~/", "/"))


def defaults_equal(live: Any, desired: Any, home: Path | None = None) -> bool:
    """Compare live plist value vs desired TOML value with macOS type tolerances."""
    if isinstance(desired, bool) and isinstance(live, int) and not isinstance(live, bool):
        return live == (1 if desired else 0)
    if isinstance(live, bool) and isinstance(desired, int) and not isinstance(desired, bool):
        return desired == (1 if live else 0)
    if isinstance(desired, bool) or isinstance(live, bool):
        return type(live) is type(desired) and live == desired
    if isinstance(desired, (int, float)) and isinstance(live, (int, float)):
        return abs(float(live) - float(desired)) <= 1e-5
    if isinstance(desired, str) and isinstance(live, str):
        if live == desired:
            return True
        if _is_path_string(live) and _is_path_string(desired):
            norm_live = str(expand_path(live, home=home)).rstrip("/") or "/"
            norm_des = str(expand_path(desired, home=home)).rstrip("/") or "/"
            return norm_live == norm_des
        return False
    if isinstance(desired, list) and isinstance(live, list):
        return len(live) == len(desired) and all(
            defaults_equal(live[i], desired[i], home=home) for i in range(len(live))
        )
    if isinstance(desired, dict) and isinstance(live, dict):
        return live.keys() == desired.keys() and all(
            defaults_equal(live[k], desired[k], home=home) for k in desired
        )
    return live == desired


def _parse_symbolic_hotkey(hotkey_id: str, spec_tbl: Any) -> dict[str, Any]:
    """Validate and normalize a `[symbolic_hotkeys."<id>"]` entry into a macOS plist dict."""
    if not hotkey_id.isdigit():
        raise ConfigError(f"defaults.toml: symbolic_hotkeys ID must be numeric, got {hotkey_id!r}")
    if not isinstance(spec_tbl, dict):
        raise ConfigError(f"defaults.toml: [symbolic_hotkeys.{hotkey_id}] must be a table")
    unknown = sorted(set(spec_tbl.keys()) - _SYMBOLIC_HOTKEY_FIELDS)
    if unknown:
        raise ConfigError(
            f"defaults.toml: [symbolic_hotkeys.{hotkey_id}] has unknown field(s): {', '.join(unknown)}"
        )
    enabled = spec_tbl.get("enabled")
    if not isinstance(enabled, bool):
        raise ConfigError(f"defaults.toml: [symbolic_hotkeys.{hotkey_id}].enabled must be a boolean")
    params = spec_tbl.get("parameters")
    if (
        not isinstance(params, list)
        or len(params) != 3
        or any(isinstance(x, bool) or not isinstance(x, int) for x in params)
    ):
        raise ConfigError(
            f"defaults.toml: [symbolic_hotkeys.{hotkey_id}].parameters must be a list of 3 integers"
        )
    hk_type = spec_tbl.get("type", "standard")
    if not isinstance(hk_type, str) or not hk_type:
        raise ConfigError(f"defaults.toml: [symbolic_hotkeys.{hotkey_id}].type must be a non-empty string")
    return {"enabled": enabled, "value": {"parameters": list(params), "type": hk_type}}


def _plist_xml_fragment(value: Any) -> str:
    """Serialize a plist value to its inner XML element fragment for `defaults -dict-add`."""
    root = ElementTree.fromstring(plistlib.dumps(value, fmt=plistlib.FMT_XML))
    if len(root) != 1:
        raise RuntimeError(f"Unexpected plist XML structure for {value!r}")
    return ElementTree.tostring(root[0], encoding="unicode")


def _encode_defaults_scalar(value: Any) -> list[str]:
    """Encode a single TOML scalar into typed `defaults write` CLI flags (bool before int!)."""
    if isinstance(value, bool):
        return ["-bool", "true" if value else "false"]
    if isinstance(value, int):
        return ["-int", str(value)]
    if isinstance(value, float):
        return ["-float", repr(value)]
    if isinstance(value, str):
        return ["-string", value]
    raise ConfigError(f"Unsupported defaults scalar type: {type(value).__name__} ({value!r})")


def _defaults_write_args(value: Any) -> list[str]:
    """Encode a TOML scalar or 1D array into typed `defaults write` CLI flags."""
    if isinstance(value, list):
        return ["-array", *itertools.chain.from_iterable(_encode_defaults_scalar(elem) for elem in value)]
    return _encode_defaults_scalar(value)


def _defaults_argv(scope: str, verb: str, domain: str, *, use_sudo: bool = False) -> list[str]:
    if scope == "user":
        return ["defaults", verb, domain]
    if scope == "currentHost":
        return ["defaults", "-currentHost", verb, domain]
    if scope == "system":
        base = ["defaults", verb, f"/Library/Preferences/{domain}"]
        return sudo_cmd(*base) if use_sudo else base
    raise ConfigError(f"Unknown defaults scope: {scope!r}")


def _export_domain_plist(ctx: Context, scope: str, domain: str) -> dict[str, Any]:
    cmd = [*_defaults_argv(scope, "export", domain), "-"]
    res = run_cmd(cmd, ctx, capture=True, text=False)
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip() if res.stderr else ""
        raise RuntimeError(f"defaults export failed for {scope}.{domain} (rc={res.returncode}): {err}")
    return plistlib.loads(res.stdout) if res.stdout else {}


class DefaultsHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        valid_scopes = ("user", "currentHost", "system")
        valid_top_keys = (*valid_scopes, "symbolic_hotkeys")
        unknown_scopes = sorted(set(cfg.keys()) - set(valid_top_keys))
        if unknown_scopes:
            raise ConfigError(f"defaults.toml: unknown top-level scope(s): {', '.join(unknown_scopes)}")
        changes: list[Change] = []
        filters = ctx.defaults_domain_filters

        all_domains: set[str] = set()
        for scope in valid_scopes:
            domains = cfg.get(scope, {})
            if not isinstance(domains, dict):
                raise ConfigError(f"defaults.toml: [{scope}] must be a table")
            all_domains.update(domains.keys())

        symbolic_hotkeys = cfg.get("symbolic_hotkeys", {})
        if not isinstance(symbolic_hotkeys, dict):
            raise ConfigError("defaults.toml: [symbolic_hotkeys] must be a table")
        if symbolic_hotkeys:
            all_domains.add(_SYMBOLIC_HOTKEYS_DOMAIN)

        if filters:
            unknown = sorted(filters - all_domains)
            if unknown:
                raise ConfigError(f"Unknown defaults domain filter(s): {', '.join(unknown)}")

        for scope in valid_scopes:
            domains = cfg.get(scope, {})
            for domain, kv in domains.items():
                if filters and domain not in filters:
                    continue
                if not isinstance(kv, dict):
                    raise ConfigError(f"defaults.toml: [{scope}.{domain}] must be a table")
                live_plist = _export_domain_plist(ctx, scope, domain)
                for key, desired in kv.items():
                    # Validate value encoding during probe so invalid types fail fast on `dot diff`.
                    _defaults_write_args(desired)
                    label = f"{scope}.{domain}.{key}"
                    if key in live_plist and defaults_equal(live_plist[key], desired, home=ctx.home):
                        changes.append(Change(spec.name, label, SYNCED))
                    else:
                        st = DRIFTED if key in live_plist else MISSING
                        live_repr = repr(live_plist.get(key)) if key in live_plist else "<unset>"
                        changes.append(
                            Change(
                                spec.name,
                                label,
                                st,
                                detail=f"{live_repr} -> {desired!r}",
                                requires_sudo=(scope == "system"),
                                payload=_DefaultWriteAction(scope, domain, key, desired),
                            )
                        )

        if symbolic_hotkeys and (not filters or _SYMBOLIC_HOTKEYS_DOMAIN in filters):
            # Validate all declared symbolic hotkeys before probing live state.
            desired_hotkeys = {
                hk_id: _parse_symbolic_hotkey(hk_id, entry_cfg)
                for hk_id, entry_cfg in symbolic_hotkeys.items()
            }
            live_plist = _export_domain_plist(ctx, "user", _SYMBOLIC_HOTKEYS_DOMAIN)
            raw_live_hotkeys = live_plist.get(_SYMBOLIC_HOTKEYS_KEY)
            live_hotkeys = raw_live_hotkeys if isinstance(raw_live_hotkeys, dict) else {}
            for hk_id, desired_entry in desired_hotkeys.items():
                label = f"symbolic_hotkeys.{hk_id}"
                if hk_id in live_hotkeys and defaults_equal(live_hotkeys[hk_id], desired_entry, home=ctx.home):
                    changes.append(Change(spec.name, label, SYNCED))
                else:
                    st = DRIFTED if hk_id in live_hotkeys else MISSING
                    live_repr = repr(live_hotkeys.get(hk_id)) if hk_id in live_hotkeys else "<unset>"
                    changes.append(
                        Change(
                            spec.name,
                            label,
                            st,
                            detail=f"{live_repr} -> {desired_entry!r}",
                            payload=_SymbolicHotkeyAction(hk_id, desired_entry),
                        )
                    )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
        if run_cmd(["pgrep", "-xq", "System Settings"], ctx).returncode == 0:
            run_cmd(["killall", "System Settings"], ctx)

        touched_domains: set[str] = set()

        def _write_one(ch: Change) -> None:
            p = ch.payload
            if isinstance(p, _DefaultWriteAction):
                cmd = [
                    *_defaults_argv(p.scope, "write", p.domain, use_sudo=(p.scope == "system")),
                    p.key,
                    *_defaults_write_args(p.value),
                ]
                run_cmd(cmd, ctx, check=True)
                touched_domains.add(p.domain)
            elif isinstance(p, _SymbolicHotkeyAction):
                cmd = [
                    "defaults",
                    "write",
                    _SYMBOLIC_HOTKEYS_DOMAIN,
                    _SYMBOLIC_HOTKEYS_KEY,
                    "-dict-add",
                    p.hotkey_id,
                    _plist_xml_fragment(p.entry),
                ]
                run_cmd(cmd, ctx, check=True)
                touched_domains.add(_SYMBOLIC_HOTKEYS_DOMAIN)
            else:
                raise TypeError(f"Unexpected payload in defaults: {type(p).__name__}")

        res = apply_each(spec, changes, _write_one)
        for dom in touched_domains:
            proc = _DOMAIN_RESTART_MAP.get(dom)
            if proc:
                ctx.pending_restarts.add(proc)

        activate_bin = Path("/System/Library/PrivateFrameworks/SystemAdministration.framework/Resources/activateSettings")
        if res.applied > 0 and activate_bin.is_file():
            run_cmd([str(activate_bin), "-u"], ctx)
        return res


# ─── macOS `system` (`macos/system.toml`) ────────────────────────────────────

_SOCKETFILTERFW = "/usr/libexec/ApplicationFirewall/socketfilterfw"
_SUDO_LOCAL = Path("/etc/pam.d/sudo_local")
_SUDO_LOCAL_TEMPLATE = Path("/etc/pam.d/sudo_local.template")
_PAM_TID_LINE = "auth       sufficient     pam_tid.so"
_COMMENTED_PAM_TID_RE = re.compile(r"^\s*#\s*auth\s+sufficient\s+pam_tid\.so\b")
_FW_STATE_RE = re.compile(r"state\s*=\s*(\d+)", re.IGNORECASE)


def parse_firewall_global_state(stdout: str) -> bool:
    """Parse `socketfilterfw --getglobalstate` output across macOS versions."""
    low = stdout.lower()
    m = _FW_STATE_RE.search(stdout)
    if m:
        return int(m.group(1)) in (1, 2)
    if "enabled" in low or "block all" in low:
        return True
    if "disabled" in low:
        return False
    raise RuntimeError(f"Unrecognized socketfilterfw --getglobalstate output: {stdout.strip()!r}")


def parse_firewall_stealth_mode(stdout: str) -> bool:
    """Parse `socketfilterfw --getstealthmode` output (`is on`/`is off` and `enabled`/`disabled`)."""
    low = stdout.lower()
    if "is on" in low or "enabled" in low:
        return True
    if "is off" in low or "disabled" in low:
        return False
    raise RuntimeError(f"Unrecognized socketfilterfw --getstealthmode output: {stdout.strip()!r}")


_FIREWALL_SPECS: dict[str, tuple[str, str, Callable[[str], bool]]] = {
    "enabled": ("--getglobalstate", "--setglobalstate", parse_firewall_global_state),
    "stealth_mode": ("--getstealthmode", "--setstealthmode", parse_firewall_stealth_mode),
}


def has_active_pam_tid(content: str) -> bool:
    """Return True if an uncommented `auth sufficient pam_tid.so` line is present."""
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tokens = line.split()
        if len(tokens) >= 3 and tokens[0] == "auth" and tokens[1] == "sufficient" and tokens[2] == "pam_tid.so":
            return True
    return False


def render_sudo_local(existing: str | None, template: str | None) -> str:
    """Produce `/etc/pam.d/sudo_local` content with Touch ID enabled while preserving custom lines."""
    if existing is not None:
        if has_active_pam_tid(existing):
            return existing
        stripped = existing.rstrip("\n")
        return f"{stripped}\n{_PAM_TID_LINE}\n" if stripped else f"{_PAM_TID_LINE}\n"
    if template is not None:
        lines = [
            _PAM_TID_LINE if _COMMENTED_PAM_TID_RE.match(line) else line
            for line in template.splitlines()
        ]
        if not has_active_pam_tid("\n".join(lines)):
            lines.append(_PAM_TID_LINE)
        return "\n".join(lines) + "\n"
    return f"# Managed by ./dot\n{_PAM_TID_LINE}\n"


class SystemHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        unknown_sections = sorted(set(cfg.keys()) - {"firewall", "sudo", "visibility"})
        if unknown_sections:
            raise ConfigError(f"system.toml: unknown top-level section(s): {', '.join(unknown_sections)}")
        changes: list[Change] = []

        fw = cfg.get("firewall", {})
        for key, (get_flag, set_flag, parser) in _FIREWALL_SPECS.items():
            if key not in fw:
                continue
            r = run_cmd([_SOCKETFILTERFW, get_flag], ctx, check=True)
            is_on = parser(r.stdout or "")
            want = bool(fw[key])
            st = SYNCED if is_on == want else DRIFTED
            changes.append(
                Change(
                    spec.name,
                    f"firewall.{key}",
                    st,
                    detail=f"{is_on} -> {want}",
                    requires_sudo=(st != SYNCED),
                    payload=_FirewallAction(set_flag, want),
                )
            )

        if cfg.get("sudo", {}).get("touch_id"):
            ok = _SUDO_LOCAL.is_file() and has_active_pam_tid(_SUDO_LOCAL.read_text(encoding="utf-8"))
            st = SYNCED if ok else (DRIFTED if _SUDO_LOCAL.is_file() else MISSING)
            changes.append(
                Change(spec.name, "sudo.touch_id", st, detail=str(_SUDO_LOCAL), requires_sudo=(st != SYNCED), payload=_TouchIdAction())
            )

        for raw_path in cfg.get("visibility", {}).get("unhide_paths", []):
            p = ctx.expand(raw_path)
            if not p.exists():
                continue
            pst = os.stat(str(p))
            hidden = bool(getattr(pst, "st_flags", 0) & getattr(stat, "UF_HIDDEN", 0x8000))
            st = SYNCED if not hidden else DRIFTED
            need_sudo = pst.st_uid != os.geteuid()
            changes.append(
                Change(
                    spec.name,
                    f"unhide:{raw_path}",
                    st,
                    requires_sudo=(st != SYNCED and need_sudo),
                    payload=_UnhideAction(p, need_sudo),
                )
            )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
        def _apply_one(ch: Change) -> None:
            p = ch.payload
            if isinstance(p, _FirewallAction):
                run_cmd(sudo_cmd(_SOCKETFILTERFW, p.set_flag, "on" if p.enabled else "off"), ctx, check=True)
            elif isinstance(p, _TouchIdAction):
                existing = _SUDO_LOCAL.read_text(encoding="utf-8") if _SUDO_LOCAL.is_file() else None
                template = _SUDO_LOCAL_TEMPLATE.read_text(encoding="utf-8") if _SUDO_LOCAL_TEMPLATE.is_file() else None
                new_content = render_sudo_local(existing, template)
                sudo_write_bytes(ctx, _SUDO_LOCAL, new_content.encode("utf-8"), mode="0444")
            elif isinstance(p, _UnhideAction):
                cmd = sudo_cmd("chflags", "nohidden", str(p.path)) if p.need_sudo else ["chflags", "nohidden", str(p.path)]
                run_cmd(cmd, ctx, check=True)
            else:
                raise TypeError(f"Unexpected payload in system: {type(p).__name__}")

        return apply_each(spec, changes, _apply_one)


# ─── macOS Authoritative Dock (`macos/dock.toml`) ────────────────────────────

_DOCK_SHOWAS = {0: "auto", 1: "fan", 2: "grid", 3: "list"}
_DOCK_DISPLAYAS = {0: "stack", 1: "folder"}
_DOCK_ARRANGEMENT = {1: "name", 2: "dateadded", 3: "datemodified", 4: "datecreated", 5: "kind"}


def normalize_dock_path(raw: str, home: Path | None = None) -> str:
    """Normalize a file:// URL or filesystem path for Cryptex-safe Dock comparison."""
    if raw.startswith("file://"):
        s = urllib.parse.unquote(urllib.parse.urlparse(raw).path)
    else:
        s = str(expand_path(raw, home=home))
    s = s.rstrip("/") or "/"
    try:
        resolved = os.path.realpath(s)
    except OSError:
        resolved = s
    return resolved.rstrip("/") or "/"


def _read_live_dock(ctx: Context) -> tuple[list[str], list[tuple[str, str, str, str]]]:
    plist = _export_domain_plist(ctx, "user", "com.apple.dock")
    live_apps: list[str] = []
    for item in plist.get("persistent-apps", []):
        url = item.get("tile-data", {}).get("file-data", {}).get("_CFURLString", "")
        if url:
            live_apps.append(normalize_dock_path(url, home=ctx.home))

    live_folders: list[tuple[str, str, str, str]] = []
    for item in plist.get("persistent-others", []):
        td = item.get("tile-data", {})
        url = td.get("file-data", {}).get("_CFURLString", "")
        if url:
            live_folders.append(
                (
                    normalize_dock_path(url, home=ctx.home),
                    _DOCK_SHOWAS.get(td.get("showas", 0), "auto"),
                    _DOCK_DISPLAYAS.get(td.get("displayas", 1), "folder"),
                    _DOCK_ARRANGEMENT.get(td.get("arrangement", 1), "name"),
                )
            )
    return live_apps, live_folders


class DockHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        unknown_keys = sorted(set(cfg.keys()) - {"apps", "folders"})
        if unknown_keys:
            raise ConfigError(f"dock.toml: unknown top-level key(s): {', '.join(unknown_keys)}")

        valid_views = set(_DOCK_SHOWAS.values())
        valid_displays = set(_DOCK_DISPLAYAS.values())
        valid_sorts = set(_DOCK_ARRANGEMENT.values())

        desired_apps: list[Path] = []
        skipped_changes: list[Change] = []
        for raw in cfg.get("apps", []):
            p = ctx.expand(raw)
            if p.exists():
                desired_apps.append(p)
            else:
                skipped_changes.append(Change(spec.name, f"app:{raw}", SKIPPED, detail="not installed"))

        desired_folders: list[_DockFolder] = []
        for folder in cfg.get("folders", []):
            if not isinstance(folder, dict) or "path" not in folder:
                raise ConfigError("dock.toml: each [[folders]] entry must be a table with 'path'")
            view = str(folder.get("view", "auto"))
            display = str(folder.get("display", "folder"))
            sort = str(folder.get("sort", "name"))
            if view not in valid_views:
                raise ConfigError(f"dock.toml: invalid folder view {view!r} (valid: {', '.join(sorted(valid_views))})")
            if display not in valid_displays:
                raise ConfigError(
                    f"dock.toml: invalid folder display {display!r} (valid: {', '.join(sorted(valid_displays))})"
                )
            if sort not in valid_sorts:
                raise ConfigError(f"dock.toml: invalid folder sort {sort!r} (valid: {', '.join(sorted(valid_sorts))})")
            p = ctx.expand(folder["path"])
            if not p.exists():
                if folder.get("optional", False):
                    continue
                raise ConfigError(f"dock.toml: required folder does not exist: {folder['path']!r}")
            desired_folders.append(
                _DockFolder(
                    path=str(p),
                    norm=normalize_dock_path(str(p), home=ctx.home),
                    view=view,
                    display=display,
                    sort=sort,
                )
            )

        if not ctx.which_brew_tool("dockutil"):
            return [Change(spec.name, "dockutil", DEFERRED, detail="deferred until dockutil is installed; run './dot apply brew' first")]

        live_apps, live_folders = _read_live_dock(ctx)
        des_app_norms = [normalize_dock_path(str(p), home=ctx.home) for p in desired_apps]
        des_folder_tuples = [(f.norm, f.view, f.display, f.sort) for f in desired_folders]

        if live_apps == des_app_norms and live_folders == des_folder_tuples:
            return [
                Change(spec.name, "dock-layout", SYNCED, detail=f"{len(desired_apps)} apps, {len(desired_folders)} folders"),
                *skipped_changes,
            ]

        return [
            Change(
                spec.name,
                "dock-layout",
                DRIFTED,
                detail=f"live ({len(live_apps)} apps, {len(live_folders)} folders) -> desired ({len(desired_apps)} apps, {len(desired_folders)} folders)",
                payload=_DockLayoutAction(tuple(desired_apps), tuple(desired_folders)),
            ),
            *skipped_changes,
        ]

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
        dockutil = ctx.which_brew_tool("dockutil")
        if not dockutil:
            return ModuleResult(module=spec.name, ok=False, errors=["dockutil not found"])

        actionable = [c for c in changes if c.actionable]
        if not actionable:
            return ModuleResult(module=spec.name, ok=True, applied=0)
        layout = actionable[0].require_payload(_DockLayoutAction)
        try:
            run_cmd([dockutil, "--remove", "all", "--no-restart"], ctx, check=True)
            for app in layout.apps:
                run_cmd([dockutil, "--add", str(app), "--no-restart"], ctx, check=True)
            for folder in layout.folders:
                run_cmd(
                    [
                        dockutil,
                        "--add",
                        folder.path,
                        "--view",
                        folder.view,
                        "--display",
                        folder.display,
                        "--sort",
                        folder.sort,
                        "--no-restart",
                    ],
                    ctx,
                    check=True,
                )
            ctx.pending_restarts.add("Dock")
        except (OSError, RuntimeError) as exc:
            return ModuleResult(module=spec.name, ok=False, errors=[str(exc)])
        return ModuleResult(module=spec.name, ok=True, applied=1)


# ─── macOS Default App Handlers (`duti/Dutifile`) ────────────────────────────


def parse_dutifile(path: Path) -> list[tuple[str, str, str]]:
    """Parse (bundle_id, extension, role) tuples from Dutifile."""
    rules: list[tuple[str, str, str]] = []
    for lineno, line in config_lines(path):
        parts = line.split()
        if len(parts) != 3:
            raise ConfigError(f"{path}:{lineno}: expected '<bundle_id> <ext> <role>', got {line!r}")
        rules.append((parts[0], parts[1].lstrip("."), parts[2]))
    return rules


def scan_installed_bundle_ids(ctx: Context) -> set[str]:
    """Scan /Applications, /System/Applications, and ~/Applications Info.plist files."""
    found: set[str] = set()
    for root in (Path("/Applications"), Path("/System/Applications"), ctx.home / "Applications"):
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.suffix != ".app":
                continue
            info_plist = entry / "Contents" / "Info.plist"
            if not info_plist.is_file():
                continue
            with contextlib.suppress(OSError, ValueError, plistlib.InvalidFileException):
                bid = plistlib.loads(info_plist.read_bytes()).get("CFBundleIdentifier")
                if isinstance(bid, str) and bid:
                    found.add(bid.lower())
    return found


def _is_uti(target: str) -> bool:
    """Return True when a Dutifile target is an explicit UTI (e.g. `public.zip-archive`)."""
    return "." in target


def _duti_current_bundle(ctx: Context, duti_bin: str, target: str) -> str | None:
    if _is_uti(target):
        res = run_cmd([duti_bin, "-d", target], ctx)
        if res.returncode != 0:
            return None
        lines = stdout_lines(res)
        return lines[0] if lines else None
    res = run_cmd([duti_bin, "-x", target], ctx)
    if res.returncode != 0:
        return None
    lines = stdout_lines(res)
    return lines[2] if len(lines) >= 3 else None


class DutiHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        rules = parse_dutifile(ctx.repo_file(spec))
        duti_bin = ctx.which_brew_tool("duti")
        if not duti_bin:
            return [
                Change(
                    spec.name,
                    "duti",
                    DEFERRED,
                    detail=f"deferred until duti is installed ({len(rules)} rules); run './dot apply brew' first",
                )
            ]

        installed_bids = scan_installed_bundle_ids(ctx)
        changes: list[Change] = []
        for bundle_id, target, role in rules:
            if bundle_id.lower() not in installed_bids:
                continue
            label = target if _is_uti(target) else f".{target}"
            current = _duti_current_bundle(ctx, duti_bin, target)
            if current and current.lower() == bundle_id.lower():
                changes.append(Change(spec.name, label, SYNCED, detail=bundle_id))
            else:
                st = DRIFTED if current else MISSING
                changes.append(
                    Change(
                        spec.name,
                        label,
                        st,
                        detail=f"{current or '<unset>'} -> {bundle_id} ({role})",
                        payload=_DutiAction(bundle_id, target, role),
                    )
                )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
        duti_bin = ctx.which_brew_tool("duti")
        if not duti_bin:
            return ModuleResult(module=spec.name, ok=False, errors=["duti not found"])

        def _set_one(ch: Change) -> None:
            act = ch.require_payload(_DutiAction)
            duti_target = act.ext if _is_uti(act.ext) else f".{act.ext}"
            run_cmd([duti_bin, "-s", act.bundle_id, duti_target, act.role], ctx, check=True)

        return apply_each(spec, changes, _set_one)


def flush_macos_restarts(ctx: Context) -> None:
    """Coalesce and execute queued macOS UI process restarts (never cfprefsd/Ghostty/Terminal)."""
    for proc in sorted(ctx.pending_restarts):
        run_cmd(["killall", proc], ctx)
    ctx.pending_restarts.clear()
