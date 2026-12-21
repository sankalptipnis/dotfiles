"""macOS system configuration: defaults.toml, system.toml, authoritative dock.toml, and duti/Dutifile."""

from __future__ import annotations

import os
import plistlib
import re
import stat
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from dot.config import ConfigError, Context, ModuleSpec, default_homebrew_prefix, load_toml
from dot.engine import (
    DEFERRED,
    DRIFTED,
    MISSING,
    SYNCED,
    Change,
    ModuleHandler,
    ModuleResult,
    run_cmd,
)


# ─── macOS `defaults` (`macos/defaults.toml`) ────────────────────────────────

_DOMAIN_RESTART_MAP: Dict[str, str] = {
    "com.apple.dock": "Dock",
    "com.apple.WindowManager": "Dock",
    "com.apple.finder": "Finder",
    "com.apple.menuextra.clock": "ControlCenter",
    "com.apple.controlcenter": "ControlCenter",
    "com.apple.screencapture": "SystemUIServer",
}


def defaults_equal(live: Any, desired: Any, home: Optional[Path] = None) -> bool:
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
        base_home = str(home if home is not None else Path.home()).rstrip("/")
        norm_live = live.rstrip("/")
        norm_des = desired.rstrip("/")
        if norm_live.startswith("~/"):
            norm_live = base_home + norm_live[1:]
        if norm_des.startswith("~/"):
            norm_des = base_home + norm_des[1:]
        return norm_live == norm_des

    if isinstance(desired, list) and isinstance(live, list):
        return len(live) == len(desired) and all(defaults_equal(a, b, home=home) for a, b in zip(live, desired))

    return live == desired


def _defaults_write_args(value: Any) -> List[str]:
    """Encode a TOML scalar or 1D array into typed `defaults write` CLI flags."""
    if isinstance(value, bool):
        return ["-bool", "true" if value else "false"]
    if isinstance(value, int):
        return ["-int", str(value)]
    if isinstance(value, float):
        return ["-float", repr(value)]
    if isinstance(value, str):
        return ["-string", value]
    if isinstance(value, list):
        args = ["-array"]
        for elem in value:
            if isinstance(elem, bool):
                args.extend(["-bool", "true" if elem else "false"])
            elif isinstance(elem, int):
                args.extend(["-int", str(elem)])
            elif isinstance(elem, float):
                args.extend(["-float", repr(elem)])
            elif isinstance(elem, str):
                args.extend(["-string", elem])
            else:
                raise ConfigError(f"Unsupported nested defaults array element: {elem!r}")
        return args
    raise ConfigError(f"Unsupported defaults value type: {type(value).__name__}")


def _export_domain_plist(ctx: Context, scope: str, domain: str) -> Dict[str, Any]:
    if scope == "user":
        cmd = ["defaults", "export", domain, "-"]
    elif scope == "currentHost":
        cmd = ["defaults", "-currentHost", "export", domain, "-"]
    elif scope == "system":
        cmd = ["defaults", "export", f"/Library/Preferences/{domain}", "-"]
    else:
        raise ConfigError(f"Unknown defaults scope: {scope!r}")

    res = run_cmd(cmd, ctx, capture=True, input_data=b"")
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace") if isinstance(res.stderr, bytes) else (res.stderr or "")
        low = err.lower()
        if "does not exist" in low or "could not be found" in low or "domain/default pair" in low:
            return {}
        raise RuntimeError(f"defaults export failed for {scope}.{domain} (rc={res.returncode}): {err.strip()}")
    if not res.stdout:
        return {}
    raw_bytes = res.stdout if isinstance(res.stdout, bytes) else res.stdout.encode("utf-8")
    return plistlib.loads(raw_bytes)


class DefaultsHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        changes: List[Change] = []
        filters = ctx.defaults_domain_filters

        all_domains = set()
        for scope in ("user", "currentHost", "system"):
            domains = cfg.get(scope, {})
            if isinstance(domains, dict):
                all_domains.update(domains.keys())

        if filters:
            unknown = sorted(filters - all_domains)
            if unknown:
                raise ConfigError(f"Unknown defaults domain filter(s): {', '.join(unknown)}")

        for scope in ("user", "currentHost", "system"):
            domains = cfg.get(scope, {})
            if not isinstance(domains, dict):
                continue
            for domain, kv in domains.items():
                if filters and domain not in filters:
                    continue
                if not isinstance(kv, dict):
                    raise ConfigError(f"defaults.toml: [{scope}.{domain}] must be a table")
                live_plist = _export_domain_plist(ctx, scope, domain)
                for key, desired in kv.items():
                    label = f"{scope}.{domain}.{key}"
                    if key in live_plist and defaults_equal(live_plist[key], desired, home=ctx.home):
                        changes.append(Change(module=spec.name, item=label, status=SYNCED))
                    else:
                        st = DRIFTED if key in live_plist else MISSING
                        live_repr = repr(live_plist.get(key)) if key in live_plist else "<unset>"
                        changes.append(
                            Change(
                                module=spec.name,
                                item=label,
                                status=st,
                                detail=f"{live_repr} -> {desired!r}",
                                requires_sudo=(scope == "system"),
                                meta={"scope": scope, "domain": domain, "key": key, "value": desired},
                            )
                        )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        # Quit System Settings without AppleEvents/TCC prompts
        chk = run_cmd(["pgrep", "-xq", "System Settings"], ctx)
        if chk.returncode == 0:
            run_cmd(["killall", "System Settings"], ctx)

        applied = 0
        errors: List[str] = []
        touched_domains: set = set()

        for ch in changes:
            scope = str(ch.meta["scope"])
            domain = str(ch.meta["domain"])
            key = str(ch.meta["key"])
            val = ch.meta["value"]
            try:
                val_args = _defaults_write_args(val)
                if scope == "user":
                    cmd = ["defaults", "write", domain, key, *val_args]
                elif scope == "currentHost":
                    cmd = ["defaults", "-currentHost", "write", domain, key, *val_args]
                elif scope == "system":
                    cmd = ["sudo", "-n", "defaults", "write", f"/Library/Preferences/{domain}", key, *val_args]
                else:
                    raise ConfigError(f"Unknown scope {scope!r}")

                res = run_cmd(cmd, ctx)
                if res.returncode != 0:
                    errors.append(f"{ch.item}: {(res.stderr or '').strip()}")
                else:
                    applied += 1
                    touched_domains.add(domain)
            except Exception as exc:
                errors.append(f"{ch.item}: {exc}")

        for dom in touched_domains:
            proc = _DOMAIN_RESTART_MAP.get(dom)
            if proc:
                ctx.pending_restarts.add(proc)

        activate_bin = Path("/System/Library/PrivateFrameworks/SystemAdministration.framework/Resources/activateSettings")
        if applied > 0 and activate_bin.is_file():
            run_cmd([str(activate_bin), "-u"], ctx)

        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)


# ─── macOS `system` (`macos/system.toml`) ────────────────────────────────────

_SOCKETFILTERFW = "/usr/libexec/ApplicationFirewall/socketfilterfw"
_SUDO_LOCAL = Path("/etc/pam.d/sudo_local")
_SUDO_LOCAL_TEMPLATE = Path("/etc/pam.d/sudo_local.template")
_PAM_TID_LINE = "auth       sufficient     pam_tid.so"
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


class SystemHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        changes: List[Change] = []

        fw = cfg.get("firewall", {})
        if "enabled" in fw:
            r = run_cmd([_SOCKETFILTERFW, "--getglobalstate"], ctx)
            if r.returncode != 0:
                raise RuntimeError(f"socketfilterfw --getglobalstate failed (rc={r.returncode}): {(r.stderr or '').strip()}")
            is_on = parse_firewall_global_state(r.stdout or "")
            want = bool(fw["enabled"])
            st = SYNCED if is_on == want else DRIFTED
            changes.append(
                Change(
                    module=spec.name,
                    item="firewall.enabled",
                    status=st,
                    detail=f"{is_on} -> {want}",
                    requires_sudo=(st != SYNCED),
                    meta={"kind": "fw_enabled", "value": want},
                )
            )
        if "stealth_mode" in fw:
            r = run_cmd([_SOCKETFILTERFW, "--getstealthmode"], ctx)
            if r.returncode != 0:
                raise RuntimeError(f"socketfilterfw --getstealthmode failed (rc={r.returncode}): {(r.stderr or '').strip()}")
            is_on = parse_firewall_stealth_mode(r.stdout or "")
            want = bool(fw["stealth_mode"])
            st = SYNCED if is_on == want else DRIFTED
            changes.append(
                Change(
                    module=spec.name,
                    item="firewall.stealth_mode",
                    status=st,
                    detail=f"{is_on} -> {want}",
                    requires_sudo=(st != SYNCED),
                    meta={"kind": "fw_stealth", "value": want},
                )
            )

        sudo_cfg = cfg.get("sudo", {})
        if sudo_cfg.get("touch_id"):
            ok = _SUDO_LOCAL.is_file() and has_active_pam_tid(_SUDO_LOCAL.read_text(encoding="utf-8"))
            st = SYNCED if ok else (DRIFTED if _SUDO_LOCAL.is_file() else MISSING)
            changes.append(
                Change(
                    module=spec.name,
                    item="sudo.touch_id",
                    status=st,
                    detail=str(_SUDO_LOCAL),
                    requires_sudo=(st != SYNCED),
                    meta={"kind": "touch_id"},
                )
            )

        vis = cfg.get("visibility", {})
        for raw_path in vis.get("unhide_paths", []):
            p = ctx.expand(raw_path)
            if not p.exists():
                continue
            pst = os.stat(str(p))
            flags = getattr(pst, "st_flags", 0)
            hidden = bool(flags & getattr(stat, "UF_HIDDEN", 0x8000))
            st = SYNCED if not hidden else DRIFTED
            need_sudo = pst.st_uid != os.geteuid()
            changes.append(
                Change(
                    module=spec.name,
                    item=f"unhide:{raw_path}",
                    status=st,
                    requires_sudo=(st != SYNCED and need_sudo),
                    meta={"kind": "unhide", "path": p, "need_sudo": need_sudo},
                )
            )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        applied = 0
        errors: List[str] = []
        for ch in changes:
            kind = ch.meta.get("kind")
            try:
                if kind == "fw_enabled":
                    flag = "on" if ch.meta["value"] else "off"
                    run_cmd(["sudo", "-n", _SOCKETFILTERFW, "--setglobalstate", flag], ctx, check=True)
                    applied += 1
                elif kind == "fw_stealth":
                    flag = "on" if ch.meta["value"] else "off"
                    run_cmd(["sudo", "-n", _SOCKETFILTERFW, "--setstealthmode", flag], ctx, check=True)
                    applied += 1
                elif kind == "touch_id":
                    if _SUDO_LOCAL.is_file():
                        cur = _SUDO_LOCAL.read_text(encoding="utf-8")
                        new_content = cur.rstrip("\n") + "\n" + _PAM_TID_LINE + "\n"
                    elif _SUDO_LOCAL_TEMPLATE.is_file():
                        tmpl = _SUDO_LOCAL_TEMPLATE.read_text(encoding="utf-8")
                        new_lines = [
                            _PAM_TID_LINE if line.lstrip().startswith("#") and "pam_tid.so" in line else line
                            for line in tmpl.splitlines()
                        ]
                        if not has_active_pam_tid("\n".join(new_lines)):
                            new_lines.append(_PAM_TID_LINE)
                        new_content = "\n".join(new_lines) + "\n"
                    else:
                        new_content = f"# Managed by ./dot\n{_PAM_TID_LINE}\n"
                    run_cmd(["sudo", "-n", "tee", str(_SUDO_LOCAL)], ctx, input_data=new_content.encode("utf-8"), check=True)
                    run_cmd(["sudo", "-n", "chmod", "0444", str(_SUDO_LOCAL)], ctx, check=True)
                    applied += 1
                elif kind == "unhide":
                    p: Path = ch.meta["path"]  # type: ignore[assignment]
                    cmd = (["sudo", "-n"] if ch.meta.get("need_sudo") else []) + ["chflags", "nohidden", str(p)]
                    run_cmd(cmd, ctx, check=True)
                    applied += 1
            except Exception as exc:
                errors.append(f"{ch.item}: {exc}")
        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)


# ─── macOS Authoritative Dock (`macos/dock.toml`) ────────────────────────────

_DOCK_SHOWAS = {0: "auto", 1: "fan", 2: "grid", 3: "list"}
_DOCK_DISPLAYAS = {0: "stack", 1: "folder"}
_DOCK_ARRANGEMENT = {1: "name", 2: "dateadded", 3: "datemodified", 4: "datecreated", 5: "kind"}


def normalize_dock_path(raw: str, home: Optional[Path] = None) -> str:
    """Normalize a file:// URL or filesystem path for Cryptex-safe Dock comparison."""
    s = raw
    if s.startswith("file://"):
        s = urllib.parse.unquote(urllib.parse.urlparse(s).path)
    elif s.startswith("~"):
        base = str(home if home is not None else Path.home())
        s = base + s[1:]
    s = s.rstrip("/") or "/"
    try:
        resolved = os.path.realpath(s)
    except OSError:
        resolved = s
    return resolved.rstrip("/") or "/"


def _read_live_dock(ctx: Context) -> Tuple[List[str], List[Tuple[str, str, str, str]]]:
    plist = _export_domain_plist(ctx, "user", "com.apple.dock")
    live_apps: List[str] = []
    for item in plist.get("persistent-apps", []):
        url = item.get("tile-data", {}).get("file-data", {}).get("_CFURLString", "")
        if url:
            live_apps.append(normalize_dock_path(url, home=ctx.home))

    live_folders: List[Tuple[str, str, str, str]] = []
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
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        prefix = default_homebrew_prefix(ctx.arch)
        dockutil = ctx.which("dockutil", extra_dirs=(prefix / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")))
        if not dockutil:
            return [
                Change(
                    module=spec.name,
                    item="dockutil",
                    status=DEFERRED,
                    detail="deferred until dockutil is installed; run './dot apply brew' first",
                )
            ]

        desired_apps: List[Path] = []
        for raw_app in cfg.get("apps", []):
            p = ctx.expand(raw_app)
            if p.exists():
                desired_apps.append(p)

        desired_folders: List[Dict[str, str]] = []
        for folder in cfg.get("folders", []):
            p = ctx.expand(folder["path"])
            if not p.exists():
                if folder.get("optional", False):
                    continue
                raise ConfigError(f"dock.toml: required folder does not exist: {folder['path']!r}")
            desired_folders.append(
                {
                    "path": str(p),
                    "norm": normalize_dock_path(str(p), home=ctx.home),
                    "view": str(folder.get("view", "auto")),
                    "display": str(folder.get("display", "folder")),
                    "sort": str(folder.get("sort", "name")),
                }
            )

        live_apps, live_folders = _read_live_dock(ctx)
        des_app_norms = [normalize_dock_path(str(p), home=ctx.home) for p in desired_apps]
        des_folder_tuples = [(f["norm"], f["view"], f["display"], f["sort"]) for f in desired_folders]

        if live_apps == des_app_norms and live_folders == des_folder_tuples:
            return [
                Change(
                    module=spec.name,
                    item="dock-layout",
                    status=SYNCED,
                    detail=f"{len(desired_apps)} apps, {len(desired_folders)} folders",
                )
            ]

        return [
            Change(
                module=spec.name,
                item="dock-layout",
                status=DRIFTED,
                detail=f"live ({len(live_apps)} apps, {len(live_folders)} folders) -> desired ({len(desired_apps)} apps, {len(desired_folders)} folders)",
                meta={"apps": desired_apps, "folders": desired_folders},
            )
        ]

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        prefix = default_homebrew_prefix(ctx.arch)
        dockutil = ctx.which("dockutil", extra_dirs=(prefix / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")))
        if not dockutil:
            return ModuleResult(module=spec.name, ok=False, errors=["dockutil not found"])

        ch = changes[0]
        apps: List[Path] = ch.meta["apps"]  # type: ignore[assignment]
        folders: List[Dict[str, str]] = ch.meta["folders"]  # type: ignore[assignment]

        try:
            run_cmd([dockutil, "--remove", "all", "--no-restart"], ctx, check=True)
            for app in apps:
                run_cmd([dockutil, "--add", str(app), "--no-restart"], ctx, check=True)
            for folder in folders:
                run_cmd(
                    [
                        dockutil,
                        "--add",
                        folder["path"],
                        "--view",
                        folder["view"],
                        "--display",
                        folder["display"],
                        "--sort",
                        folder["sort"],
                        "--no-restart",
                    ],
                    ctx,
                    check=True,
                )
            ctx.pending_restarts.add("Dock")
        except Exception as exc:
            return ModuleResult(module=spec.name, ok=False, errors=[str(exc)])
        return ModuleResult(module=spec.name, ok=True, applied=1)


# ─── macOS Default App Handlers (`duti/Dutifile`) ────────────────────────────


def parse_dutifile(path: Path) -> List[Tuple[str, str, str]]:
    """Parse (bundle_id, extension, role) tuples from Dutifile."""
    rules: List[Tuple[str, str, str]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 3:
            raise ConfigError(f"{path}:{lineno}: expected '<bundle_id> <ext> <role>', got {line!r}")
        rules.append((parts[0], parts[1].lstrip("."), parts[2]))
    return rules


def scan_installed_bundle_ids(ctx: Context) -> set:
    """Scan /Applications, /System/Applications, and ~/Applications Info.plist files."""
    found = set()
    roots = [Path("/Applications"), Path("/System/Applications"), ctx.home / "Applications"]
    for root in roots:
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
            try:
                data = plistlib.loads(info_plist.read_bytes())
                bid = data.get("CFBundleIdentifier")
                if isinstance(bid, str) and bid:
                    found.add(bid.lower())
            except Exception:
                continue
    return found


def _duti_current_bundle(ctx: Context, duti_bin: str, ext: str) -> Optional[str]:
    res = run_cmd([duti_bin, "-x", ext], ctx)
    if res.returncode != 0:
        return None
    lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]
    if len(lines) >= 3:
        return lines[2]
    return None


class DutiHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        rules = parse_dutifile(ctx.repo_file(spec))
        prefix = default_homebrew_prefix(ctx.arch)
        duti_bin = ctx.which("duti", extra_dirs=(prefix / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")))
        if not duti_bin:
            return [
                Change(
                    module=spec.name,
                    item="duti",
                    status=DEFERRED,
                    detail=f"deferred until duti is installed ({len(rules)} rules); run './dot apply brew' first",
                )
            ]

        installed_bids = scan_installed_bundle_ids(ctx)
        changes: List[Change] = []
        for bundle_id, ext, role in rules:
            if bundle_id.lower() not in installed_bids:
                continue
            current = _duti_current_bundle(ctx, duti_bin, ext)
            if current and current.lower() == bundle_id.lower():
                changes.append(Change(module=spec.name, item=f".{ext}", status=SYNCED, detail=bundle_id))
            else:
                st = DRIFTED if current else MISSING
                changes.append(
                    Change(
                        module=spec.name,
                        item=f".{ext}",
                        status=st,
                        detail=f"{current or '<unset>'} -> {bundle_id} ({role})",
                        meta={"bundle_id": bundle_id, "ext": ext, "role": role},
                    )
                )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        prefix = default_homebrew_prefix(ctx.arch)
        duti_bin = ctx.which("duti", extra_dirs=(prefix / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")))
        if not duti_bin:
            return ModuleResult(module=spec.name, ok=False, errors=["duti not found"])
        applied = 0
        errors: List[str] = []
        for ch in changes:
            res = run_cmd([duti_bin, "-s", str(ch.meta["bundle_id"]), str(ch.meta["ext"]), str(ch.meta["role"])], ctx)
            if res.returncode == 0:
                applied += 1
            else:
                errors.append(f"{ch.item}: {(res.stderr or res.stdout or '').strip()}")
        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)


def flush_macos_restarts(ctx: Context) -> None:
    """Coalesce and execute queued macOS UI process restarts (never cfprefsd/Ghostty/Terminal)."""
    for proc in sorted(ctx.pending_restarts):
        run_cmd(["killall", proc], ctx)
    ctx.pending_restarts.clear()
