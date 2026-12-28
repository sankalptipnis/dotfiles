"""Ubuntu Linux system & desktop handlers: DEB822 repos, APT, Flatpak, and GNOME extensions."""

from __future__ import annotations

import base64
import hashlib
import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dot.config import ConfigError, Context, ModuleSpec, load_toml
from dot.engine import (
    CONFLICT,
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
from dot.files import FileIdentity, SymlinkIdentity, conflict_detail, install_symlink
from dot.releases import http_get_bytes, verify_sha256_bytes

_APT_ENV_CMD = ("env", "DEBIAN_FRONTEND=noninteractive", "apt-get")
_APT_DPKG_OPTS = (
    "-o",
    "Dpkg::Options::=--force-confdef",
    "-o",
    "Dpkg::Options::=--force-confold",
)


@dataclass(frozen=True)
class _ModuleLoadAction:
    path: Path
    content: str


@dataclass(frozen=True)
class _Deb822RepoAction:
    repo: dict[str, Any]
    sources_content: str


@dataclass(frozen=True)
class _AptPkgAction:
    pkg: str


@dataclass(frozen=True)
class _BinSymlinkAction:
    dst: Path
    target: Path
    symlink_id: SymlinkIdentity | None = None
    conflict_id: FileIdentity | None = None


@dataclass(frozen=True)
class _FlatpakRemoteAction:
    name: str
    url: str


@dataclass(frozen=True)
class _FlatpakAppAction:
    remote: str
    app: str


@dataclass(frozen=True)
class _GnomeExtAction:
    action: str
    uuid: str


def dearmor_pgp_key(armored: str) -> bytes:
    """Decode ALL ASCII-armored PGP public-key blocks into concatenated binary keyring bytes."""
    chunks: list[bytes] = []
    in_block = False
    in_headers = False
    b64_lines: list[str] = []

    for raw in armored.splitlines():
        line = raw.strip()
        if line.startswith("-----BEGIN PGP "):
            if in_block:
                raise ValueError("Nested or unclosed PGP ASCII-armor block")
            in_block = True
            in_headers = True
            b64_lines = []
            continue
        if line.startswith("-----END PGP "):
            if in_block and b64_lines:
                chunks.append(base64.b64decode("".join(b64_lines), validate=True))
            in_block = False
            in_headers = False
            b64_lines = []
            continue
        if not in_block:
            continue
        if not line:
            in_headers = False
            continue
        if in_headers and ":" in line:
            continue
        in_headers = False
        if line.startswith("="):
            continue
        b64_lines.append(line)

    if in_block:
        raise ValueError("Truncated PGP ASCII-armor block (missing END marker)")
    if not chunks:
        raise ValueError("No PGP ASCII-armor base64 payload found")
    return b"".join(chunks)


def _require_repo_str(repo: dict[str, Any], key: str, label: str) -> str:
    val = repo.get(key)
    if not isinstance(val, str) or not val:
        raise ConfigError(f"{label}: missing required string field {key!r}")
    return val


def format_deb822_sources(repo: dict[str, Any]) -> str:
    """Format a DEB822 .sources entry (omitting Components: when absent, e.g. sublime-text)."""
    label = f"deb822_repos[{repo.get('name', '?')}]"
    lines = [
        "Types: deb",
        f"URIs: {_require_repo_str(repo, 'uris', label)}",
        f"Suites: {_require_repo_str(repo, 'suites', label)}",
    ]
    if repo.get("components"):
        lines.append(f"Components: {repo['components']}")
    if repo.get("architectures"):
        lines.append(f"Architectures: {repo['architectures']}")
    lines.append(f"Signed-By: {_require_repo_str(repo, 'keyring', label)}")
    return "\n".join(lines) + "\n"


def _keyring_matches(keyring: Path, expected_sha256: str | None) -> bool:
    if not keyring.is_file():
        return False
    try:
        data = keyring.read_bytes()
    except OSError:
        return False
    if not data:
        return False
    if expected_sha256:
        exp = expected_sha256.strip().lower().removeprefix("sha256:")
        return hashlib.sha256(data).hexdigest().lower() == exp
    return True


def _installed_dpkg_set(ctx: Context) -> set[str]:
    res = run_cmd(["dpkg-query", "-W", "-f=${Package}\t${db:Status-Status}\n"], ctx, check=True)
    pkgs: set[str] = set()
    for line in stdout_lines(res):
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1].strip() == "installed":
            pkgs.add(parts[0].strip())
    return pkgs


def _apt_update(ctx: Context, *, force: bool = False) -> None:
    if ctx.apt_updated and not force:
        return
    res = run_cmd(sudo_cmd(*_APT_ENV_CMD, "update"), ctx, capture=False)
    if res.returncode != 0:
        raise RuntimeError(f"apt-get update failed (rc={res.returncode})")
    ctx.apt_updated = True


def _apt_install(ctx: Context, packages: Sequence[str], *, label: str = "apt-get install") -> None:
    _apt_update(ctx)
    res = run_cmd(
        sudo_cmd(*_APT_ENV_CMD, "install", "-y", *_APT_DPKG_OPTS, *packages),
        ctx,
        capture=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"{label} failed (rc={res.returncode})")


class LinuxReposHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        changes: list[Change] = []

        for mod in cfg.get("modules_load", []):
            conf = Path(f"/etc/modules-load.d/{mod}.conf")
            desired = f"{mod}\n"
            if conf.is_file() and conf.read_text(encoding="utf-8") == desired:
                changes.append(Change(spec.name, str(conf), SYNCED))
            else:
                st = DRIFTED if conf.exists() else MISSING
                changes.append(
                    Change(spec.name, str(conf), st, requires_sudo=True, payload=_ModuleLoadAction(conf, desired))
                )

        for repo in cfg.get("deb822_repos", []):
            if not isinstance(repo, dict):
                raise ConfigError("linux/packages.toml: each [[deb822_repos]] entry must be a table")
            name = _require_repo_str(repo, "name", "deb822_repos")
            keyring = Path(_require_repo_str(repo, "keyring", f"deb822_repos[{name}]"))
            sources = Path(_require_repo_str(repo, "sources_file", f"deb822_repos[{name}]"))
            _require_repo_str(repo, "key_url", f"deb822_repos[{name}]")
            desired_src = format_deb822_sources(repo)

            key_ok = _keyring_matches(keyring, repo.get("key_sha256"))
            src_ok = sources.is_file() and sources.read_text(encoding="utf-8") == desired_src
            def_ok = True
            if repo.get("default_file"):
                df = Path(repo["default_file"])
                def_ok = df.is_file() and df.read_text(encoding="utf-8") == repo.get("default_content", "")

            if key_ok and src_ok and def_ok:
                changes.append(Change(spec.name, f"repo:{name}", SYNCED))
            else:
                st = MISSING if (not key_ok and not src_ok) else DRIFTED
                changes.append(
                    Change(
                        spec.name,
                        f"repo:{name}",
                        st,
                        detail=str(sources),
                        requires_sudo=True,
                        payload=_Deb822RepoAction(repo, desired_src),
                    )
                )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
        repo_changed = False

        def _apply_one(ch: Change) -> None:
            nonlocal repo_changed
            p = ch.payload
            if isinstance(p, _ModuleLoadAction):
                sudo_write_bytes(ctx, p.path, p.content.encode("utf-8"))
                mod_name = p.content.strip()
                if mod_name and ctx.which("modprobe", (Path("/sbin"), Path("/usr/sbin"))):
                    run_cmd(sudo_cmd("modprobe", mod_name), ctx)
            elif isinstance(p, _Deb822RepoAction):
                repo = p.repo
                keyring = Path(repo["keyring"])
                expected_sha = repo.get("key_sha256")
                if not _keyring_matches(keyring, expected_sha):
                    raw_key = http_get_bytes(repo["key_url"], timeout=20)
                    key_bytes = dearmor_pgp_key(raw_key.decode("utf-8")) if b"-----BEGIN PGP " in raw_key else raw_key
                    if expected_sha:
                        verify_sha256_bytes(key_bytes, expected_sha, label=f"APT keyring {repo['name']}")
                    sudo_write_bytes(ctx, keyring, key_bytes)
                sudo_write_bytes(ctx, Path(repo["sources_file"]), p.sources_content.encode("utf-8"))
                if repo.get("debconf_preseed"):
                    run_cmd(
                        sudo_cmd("debconf-set-selections"),
                        ctx,
                        input_data=(repo["debconf_preseed"] + "\n").encode("utf-8"),
                        check=True,
                    )
                if repo.get("default_file"):
                    sudo_write_bytes(ctx, Path(repo["default_file"]), repo.get("default_content", "").encode("utf-8"))
                ctx.apt_updated = False
                repo_changed = True
            else:
                raise TypeError(f"Unexpected payload in linux-repos: {type(p).__name__}")

        res = apply_each(spec, changes, _apply_one)
        if repo_changed and res.ok:
            try:
                _apt_update(ctx, force=True)
            except (OSError, RuntimeError) as exc:
                res.ok = False
                res.errors.append(str(exc))
        res.reprobe_downstream = repo_changed
        return res


class LinuxAptHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        installed = _installed_dpkg_set(ctx)
        changes: list[Change] = []

        for pkg in cfg.get("apt", []):
            st = SYNCED if pkg in installed else MISSING
            changes.append(Change(spec.name, f"apt:{pkg}", st, requires_sudo=(st == MISSING), payload=_AptPkgAction(pkg)))

        for repo in cfg.get("deb822_repos", []):
            if not isinstance(repo, dict):
                raise ConfigError("linux/packages.toml: each [[deb822_repos]] entry must be a table")
            name = _require_repo_str(repo, "name", "deb822_repos")
            sources_path = Path(_require_repo_str(repo, "sources_file", f"deb822_repos[{name}]"))
            keyring_path = Path(_require_repo_str(repo, "keyring", f"deb822_repos[{name}]"))
            repo_ready = sources_path.is_file() and _keyring_matches(keyring_path, repo.get("key_sha256"))
            for pkg in repo.get("packages", []):
                if pkg in installed:
                    changes.append(Change(spec.name, f"apt:{pkg}", SYNCED, payload=_AptPkgAction(pkg)))
                elif repo_ready:
                    changes.append(Change(spec.name, f"apt:{pkg}", MISSING, requires_sudo=True, payload=_AptPkgAction(pkg)))
                else:
                    changes.append(
                        Change(
                            spec.name,
                            f"apt:{pkg}",
                            DEFERRED,
                            detail=f"requires linux-repos ({name})",
                            requires_sudo=True,
                        )
                    )

        local_bin = ctx.home / ".local" / "bin"
        for name, target in cfg.get("local_bin_symlinks", {}).items():
            dst = local_bin / name
            label = f"symlink:~/.local/bin/{name}"
            try:
                st = os.lstat(str(dst))
            except FileNotFoundError:
                changes.append(
                    Change(spec.name, label, MISSING, detail=f"-> {target}", payload=_BinSymlinkAction(dst, Path(target)))
                )
                continue
            except NotADirectoryError as exc:
                raise RuntimeError(f"Parent path component of {dst} is not a directory: {exc}") from exc

            if stat.S_ISLNK(st.st_mode):
                raw_cur = os.readlink(str(dst))
                if raw_cur == target:
                    changes.append(Change(spec.name, label, SYNCED, payload=_BinSymlinkAction(dst, Path(target))))
                else:
                    ident = SymlinkIdentity(st.st_dev, st.st_ino, raw_cur)
                    changes.append(
                        Change(
                            spec.name,
                            label,
                            DRIFTED,
                            detail=f"symlink {raw_cur} -> {target}",
                            payload=_BinSymlinkAction(dst, Path(target), symlink_id=ident),
                        )
                    )
            else:
                conflict_id = FileIdentity(st.st_dev, st.st_ino, stat.S_ISDIR(st.st_mode))
                changes.append(
                    Change(
                        spec.name,
                        label,
                        CONFLICT,
                        detail=conflict_detail("entry", ctx.short_path(Path(target))),
                        payload=_BinSymlinkAction(dst, Path(target), conflict_id=conflict_id),
                    )
                )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
        apt_pkgs = [c.payload.pkg for c in changes if isinstance(c.payload, _AptPkgAction)]
        symlinks = [c for c in changes if isinstance(c.payload, _BinSymlinkAction)]
        errors: list[str] = []
        applied = 0

        if apt_pkgs:
            try:
                _apt_install(ctx, apt_pkgs)
                applied += len(apt_pkgs)
            except (OSError, RuntimeError) as exc:
                errors.append(str(exc))

        if not errors:
            for ch in symlinks:
                act = ch.require_payload(_BinSymlinkAction)
                try:
                    install_symlink(
                        ctx,
                        act.target,
                        act.dst,
                        expected_status=ch.status,
                        expected_symlink=act.symlink_id,
                        expected_conflict=act.conflict_id,
                    )
                    applied += 1
                except OSError as exc:
                    errors.append(f"{act.dst}: {exc}")

        return ModuleResult(
            module=spec.name,
            ok=not errors,
            applied=applied,
            errors=errors,
            reprobe_downstream=(applied > 0),
        )


class LinuxDesktopHandler(ModuleHandler):
    def _probe_user_desktop_items(self, ctx: Context, spec: ModuleSpec, cfg: dict[str, Any]) -> list[Change]:
        changes: list[Change] = []

        fp = cfg.get("flatpak", {})
        flatpak_bin = ctx.which("flatpak")
        if fp:
            if not flatpak_bin:
                changes.append(
                    Change(
                        spec.name,
                        "flatpak",
                        DEFERRED,
                        detail=f"deferred until flatpak is installed ({len(fp.get('apps', []))} apps)",
                    )
                )
            else:
                r_rem = run_cmd([flatpak_bin, "remotes", "--user", "--columns=name"], ctx, check=True)
                remotes = set(stdout_lines(r_rem))
                rname = fp.get("remote_name", "flathub")
                st_rem = SYNCED if rname in remotes else MISSING
                changes.append(
                    Change(spec.name, f"flatpak-remote:{rname}", st_rem, payload=_FlatpakRemoteAction(rname, fp.get("remote_url", "")))
                )

                r_apps = run_cmd([flatpak_bin, "list", "--user", "--app", "--columns=application"], ctx, check=True)
                inst_apps = set(stdout_lines(r_apps))
                for app in fp.get("apps", []):
                    st_app = SYNCED if app in inst_apps else MISSING
                    changes.append(Change(spec.name, f"flatpak:{app}", st_app, payload=_FlatpakAppAction(rname, app)))

        ge = cfg.get("gnome_extensions", {})
        if ge:
            ge_bin = ctx.which("gnome-extensions")
            if not ge_bin or not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
                changes.append(
                    Change(
                        spec.name,
                        "gnome-extensions",
                        SKIPPED,
                        detail="no active GNOME Shell D-Bus session (log into GNOME desktop and re-run)",
                    )
                )
            else:
                r_all = run_cmd([ge_bin, "list"], ctx)
                r_en = run_cmd([ge_bin, "list", "--enabled"], ctx)
                if r_all.returncode != 0 or r_en.returncode != 0:
                    changes.append(Change(spec.name, "gnome-extensions", SKIPPED, detail="GNOME Shell unavailable over D-Bus"))
                else:
                    all_ext = set(stdout_lines(r_all))
                    en_ext = set(stdout_lines(r_en))
                    for ext in ge.get("enable", []):
                        if ext not in all_ext:
                            changes.append(Change(spec.name, f"gnome-ext:{ext}", SKIPPED, detail="not installed yet"))
                        else:
                            st = SYNCED if ext in en_ext else DRIFTED
                            changes.append(Change(spec.name, f"gnome-ext:{ext}", st, detail="enable", payload=_GnomeExtAction("enable", ext)))
                    for ext in ge.get("disable", []):
                        if ext in all_ext:
                            st = SYNCED if ext not in en_ext else DRIFTED
                            changes.append(Change(spec.name, f"gnome-ext:{ext}", st, detail="disable", payload=_GnomeExtAction("disable", ext)))
        return changes

    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        installed_apt = _installed_dpkg_set(ctx)
        changes: list[Change] = []
        for pkg in cfg.get("apt_desktop", []):
            st = SYNCED if pkg in installed_apt else MISSING
            changes.append(Change(spec.name, f"apt-desktop:{pkg}", st, requires_sudo=(st == MISSING), payload=_AptPkgAction(pkg)))
        changes.extend(self._probe_user_desktop_items(ctx, spec, cfg))
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
        apt_pkgs = [c.payload.pkg for c in changes if isinstance(c.payload, _AptPkgAction)]
        applied = 0
        errors: list[str] = []
        had_flatpak_before = bool(ctx.which("flatpak"))

        if apt_pkgs:
            try:
                _apt_install(ctx, apt_pkgs, label="apt-get install (desktop)")
                applied += len(apt_pkgs)
            except (OSError, RuntimeError) as exc:
                errors.append(str(exc))

        user_changes = [c for c in changes if not isinstance(c.payload, _AptPkgAction)]
        if not errors and apt_pkgs and not had_flatpak_before and ctx.which("flatpak"):
            cfg = load_toml(ctx.repo_file(spec))
            user_changes = [c for c in self._probe_user_desktop_items(ctx, spec, cfg) if c.actionable]

        flatpak_bin = ctx.which("flatpak")
        ge_bin = ctx.which("gnome-extensions")
        failed_remotes: set[str] = set()

        for ch in user_changes:
            p = ch.payload
            try:
                if isinstance(p, _FlatpakRemoteAction):
                    if not flatpak_bin:
                        raise RuntimeError("flatpak binary not found")
                    res = run_cmd([flatpak_bin, "remote-add", "--user", "--if-not-exists", p.name, p.url], ctx)
                    if res.returncode != 0:
                        failed_remotes.add(p.name)
                        raise RuntimeError((res.stderr or "").strip() or f"rc={res.returncode}")
                    chk = run_cmd([flatpak_bin, "remotes", "--user", "--columns=name"], ctx)
                    if chk.returncode == 0 and p.name not in set(stdout_lines(chk)):
                        en = run_cmd([flatpak_bin, "remote-modify", "--user", "--enable", p.name], ctx)
                        if en.returncode != 0:
                            failed_remotes.add(p.name)
                            raise RuntimeError((en.stderr or "").strip() or f"rc={en.returncode}")
                    applied += 1
                elif isinstance(p, _FlatpakAppAction):
                    if p.remote in failed_remotes:
                        raise RuntimeError(f"skipped because remote {p.remote!r} failed to add")
                    if not flatpak_bin:
                        raise RuntimeError("flatpak binary not found")
                    res = run_cmd([flatpak_bin, "install", "--user", "-y", p.remote, p.app], ctx, capture=False)
                    if res.returncode != 0:
                        raise RuntimeError(f"flatpak install failed (rc={res.returncode})")
                    applied += 1
                elif isinstance(p, _GnomeExtAction):
                    if not ge_bin:
                        raise RuntimeError("gnome-extensions binary not found")
                    run_cmd([ge_bin, p.action, p.uuid], ctx, check=True)
                    applied += 1
                else:
                    raise TypeError(f"Unexpected payload in linux-desktop: {type(p).__name__}")
            except (OSError, RuntimeError, TypeError) as exc:
                errors.append(f"{ch.item}: {exc}")

        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)
