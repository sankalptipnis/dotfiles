"""Cross-OS package management: Brew, MAS, VS Code extensions, and Ubuntu linux/packages.toml."""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from dot.config import ConfigError, Context, ModuleSpec, default_homebrew_prefix, load_toml
from dot.engine import (
    DEFERRED,
    DRIFTED,
    MISSING,
    SKIPPED,
    SYNCED,
    UNTRACKED,
    Change,
    FileLock,
    ModuleHandler,
    ModuleResult,
    run_cmd,
)
from dot.files import backup_destination


# ─── Parsers (Brewfile, Masfile, Codefile) ───────────────────────────────────

_BREW_LINE_RE = re.compile(
    r"""^(tap|brew|cask)\s+(['"])([^'"]+)\2(?:\s*,\s*.*)?$"""
)
_MAS_LINE_RE = re.compile(
    r"""^mas\s+(['"])([^'"]+)\1\s*,\s*id:\s*(\d+)\s*$"""
)

_APT_NONINTERACTIVE_PREFIX = [
    "sudo",
    "-n",
    "env",
    "DEBIAN_FRONTEND=noninteractive",
    "apt-get",
]
_APT_DPKG_OPTS = [
    "-o",
    "Dpkg::Options::=--force-confdef",
    "-o",
    "Dpkg::Options::=--force-confold",
]


def _strip_comment(line: str) -> str:
    """Strip unquoted '#' comments from a Brewfile/Masfile line."""
    in_quote: Optional[str] = None
    for idx, ch in enumerate(line):
        if in_quote:
            if ch == in_quote:
                in_quote = None
        elif ch in ("'", '"'):
            in_quote = ch
        elif ch == "#":
            return line[:idx].strip()
    return line.strip()


def parse_brewfile(path: Path) -> Dict[str, List[str]]:
    """Parse taps, formulae, and casks from a Brewfile; reject unsupported directives."""
    taps: List[str] = []
    formulae: List[str] = []
    casks: List[str] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = _strip_comment(raw)
        if not line:
            continue
        m = _BREW_LINE_RE.match(line)
        if not m:
            raise ConfigError(f"{path}:{lineno}: unsupported Brewfile directive: {line!r}")
        kind, _, token = m.groups()
        if kind == "tap":
            taps.append(token)
        elif kind == "brew":
            formulae.append(token)
        elif kind == "cask":
            casks.append(token)
    return {"tap": taps, "brew": formulae, "cask": casks}


def short_brew_name(token: str) -> str:
    """Normalize tap-qualified token (`nikitabobko/tap/aerospace`) -> `aerospace`."""
    return token.split("/")[-1].lower()


def parse_masfile(path: Path) -> List[Tuple[str, str]]:
    """Parse (name, numeric_id) pairs from Masfile."""
    entries: List[Tuple[str, str]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = _strip_comment(raw)
        if not line:
            continue
        m = _MAS_LINE_RE.match(line)
        if not m:
            raise ConfigError(f"{path}:{lineno}: unsupported Masfile directive: {line!r}")
        entries.append((m.group(2), m.group(3)))
    return entries


def parse_codefile(path: Path) -> List[str]:
    """Parse VS Code extension IDs from Codefile."""
    exts: List[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            exts.append(line)
    return exts


def _http_get_bytes(url: str, *, timeout: int = 30, headers: Optional[Dict[str, str]] = None) -> bytes:
    hdrs = {"User-Agent": "dot/2.0"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# ─── macOS Homebrew, MAS & VS Code Handlers ──────────────────────────────────


def _find_brew(ctx: Context) -> Optional[str]:
    prefix = default_homebrew_prefix(ctx.arch)
    return ctx.which("brew", extra_dirs=(prefix / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")))


class BrewHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        bf_path = ctx.repo_file(spec)
        declared = parse_brewfile(bf_path)
        brew_bin = _find_brew(ctx)

        if not brew_bin:
            total = len(declared["tap"]) + len(declared["brew"]) + len(declared["cask"])
            return [
                Change(
                    module=spec.name,
                    item="homebrew",
                    status=MISSING,
                    detail=f"install Homebrew + {total} Brewfile items",
                    requires_sudo=True,
                    meta={"install_homebrew": True, "brewfile": bf_path},
                )
            ]

        env = {"HOMEBREW_NO_AUTO_UPDATE": "1"}
        r_form = run_cmd([brew_bin, "list", "--formula", "-1"], ctx, env=env)
        r_cask = run_cmd([brew_bin, "list", "--cask", "-1"], ctx, env=env)
        r_taps = run_cmd([brew_bin, "tap"], ctx, env=env)
        r_leaves = run_cmd([brew_bin, "leaves", "--installed-on-request"], ctx, env=env)

        for label, res in (("list --formula", r_form), ("list --cask", r_cask), ("tap", r_taps)):
            if res.returncode != 0:
                raise RuntimeError(
                    f"brew {label} failed (rc={res.returncode}): {(res.stderr or '').strip()}"
                )

        inst_formulae = {short_brew_name(x.strip()) for x in r_form.stdout.splitlines() if x.strip()}
        inst_casks = {short_brew_name(x.strip()) for x in r_cask.stdout.splitlines() if x.strip()}
        inst_taps = {x.strip().lower() for x in r_taps.stdout.splitlines() if x.strip()}
        leaves = (
            {short_brew_name(x.strip()) for x in r_leaves.stdout.splitlines() if x.strip()}
            if r_leaves.returncode == 0
            else set()
        )

        changes: List[Change] = []
        decl_taps = {t.lower() for t in declared["tap"]}
        decl_formulae = {short_brew_name(f) for f in declared["brew"]}
        decl_casks = {short_brew_name(c) for c in declared["cask"]}

        for tap in declared["tap"]:
            st = SYNCED if tap.lower() in inst_taps else MISSING
            changes.append(Change(module=spec.name, item=f"tap:{tap}", status=st, requires_sudo=(st == MISSING), meta={"brewfile": bf_path}))

        for formula in declared["brew"]:
            st = SYNCED if short_brew_name(formula) in inst_formulae else MISSING
            changes.append(Change(module=spec.name, item=f"brew:{formula}", status=st, requires_sudo=(st == MISSING), meta={"brewfile": bf_path}))

        for cask in declared["cask"]:
            st = SYNCED if short_brew_name(cask) in inst_casks else MISSING
            changes.append(Change(module=spec.name, item=f"cask:{cask}", status=st, requires_sudo=(st == MISSING), meta={"brewfile": bf_path}))

        for extra in sorted(leaves - decl_formulae):
            changes.append(Change(module=spec.name, item=f"brew:{extra}", status=UNTRACKED))
        for extra in sorted(inst_casks - decl_casks):
            changes.append(Change(module=spec.name, item=f"cask:{extra}", status=UNTRACKED))
        for extra in sorted(inst_taps - decl_taps):
            if not extra.startswith("homebrew/"):
                changes.append(Change(module=spec.name, item=f"tap:{extra}", status=UNTRACKED))

        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        bf_path = ctx.repo_file(spec)
        brew_bin = _find_brew(ctx)
        errors: List[str] = []

        if not brew_bin:
            # Download installer completely before executing (no silent `$(curl)` failure)
            try:
                script_bytes = _http_get_bytes(
                    "https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh",
                    timeout=30,
                )
            except Exception as exc:
                return ModuleResult(module=spec.name, ok=False, errors=[f"Failed downloading Homebrew installer: {exc}"])

            with tempfile.TemporaryDirectory(prefix="dot-brew-") as td:
                script_path = Path(td) / "install.sh"
                script_path.write_bytes(script_bytes)
                res = run_cmd(["/bin/bash", str(script_path)], ctx, capture=False, env={"NONINTERACTIVE": "1"})
            if res.returncode != 0:
                return ModuleResult(module=spec.name, ok=False, errors=[f"Homebrew installer failed (rc={res.returncode})"])

            prefix = default_homebrew_prefix(ctx.arch)
            os.environ["PATH"] = f"{prefix / 'bin'}:{prefix / 'sbin'}:{os.environ.get('PATH', '')}"
            brew_bin = _find_brew(ctx)
            if not brew_bin:
                return ModuleResult(module=spec.name, ok=False, errors=["brew still not found after install"])

        env = {"HOMEBREW_NO_AUTO_UPDATE": "1"}
        res = run_cmd([brew_bin, "bundle", "install", f"--file={bf_path}", "--no-upgrade"], ctx, capture=False, env=env)
        if res.returncode != 0:
            errors.append(f"brew bundle install failed (rc={res.returncode})")
        return ModuleResult(
            module=spec.name,
            ok=not errors,
            applied=len(changes),
            errors=errors,
            reprobe_downstream=True,
        )


class MasHandler(ModuleHandler):
    best_effort = True

    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        mf_path = ctx.repo_file(spec)
        declared = parse_masfile(mf_path)
        prefix = default_homebrew_prefix(ctx.arch)
        mas_bin = ctx.which("mas", extra_dirs=(prefix / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")))
        if not mas_bin:
            if ctx.test_mode:
                return [
                    Change(
                        module=spec.name,
                        item="mas",
                        status=SKIPPED,
                        detail="skipped under --test (mas omitted from Brewfile.test)",
                    )
                ]
            return [
                Change(
                    module=spec.name,
                    item="mas",
                    status=DEFERRED,
                    detail=f"deferred until mas is installed ({len(declared)} apps); run './dot apply brew' first",
                    requires_sudo=True,
                )
            ]

        res = run_cmd([mas_bin, "list"], ctx)
        if res.returncode != 0:
            return [
                Change(
                    module=spec.name,
                    item="mas",
                    status=SKIPPED,
                    detail=f"mas list failed (rc={res.returncode}); skipping best-effort MAS check",
                )
            ]

        installed: Dict[str, str] = {}
        for line in res.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if parts and parts[0].isdigit():
                installed[parts[0]] = parts[1].strip() if len(parts) > 1 else parts[0]

        changes: List[Change] = []
        decl_ids = {app_id for _, app_id in declared}
        for name, app_id in declared:
            st = SYNCED if app_id in installed else MISSING
            changes.append(
                Change(
                    module=spec.name,
                    item=f"{name} ({app_id})",
                    status=st,
                    requires_sudo=(st == MISSING),
                    meta={"id": app_id, "name": name},
                )
            )
        for app_id, label in sorted(installed.items()):
            if app_id not in decl_ids:
                changes.append(Change(module=spec.name, item=f"{label} ({app_id})", status=UNTRACKED))
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        prefix = default_homebrew_prefix(ctx.arch)
        mas_bin = ctx.which("mas", extra_dirs=(prefix / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")))
        if not mas_bin:
            return ModuleResult(module=spec.name, ok=True, skipped=True, best_effort=True, warnings=["mas not installed"])

        applied = 0
        warnings: List[str] = []
        for ch in changes:
            app_id = str(ch.meta["id"])
            name = str(ch.meta["name"])
            res = run_cmd([mas_bin, "install", app_id], ctx)
            if res.returncode == 0:
                applied += 1
            else:
                msg = (res.stderr or res.stdout or "").strip()
                warnings.append(f"Best-effort MAS install skipped/failed for {name} ({app_id}): {msg}")
        return ModuleResult(
            module=spec.name,
            ok=True,
            applied=applied,
            warnings=warnings,
            best_effort=True,
            reprobe_downstream=(applied > 0),
        )


def find_vscode_bin(ctx: Context) -> Optional[str]:
    extra: Tuple[Path, ...] = (
        Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin"),
        ctx.home / "Applications/Visual Studio Code.app/Contents/Resources/app/bin",
        Path("/usr/bin"),
        Path("/usr/local/bin"),
    )
    return ctx.which("code", extra_dirs=extra)


class VscodeExtHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        cf_path = ctx.repo_file(spec)
        declared = parse_codefile(cf_path)
        code_bin = find_vscode_bin(ctx)
        if not code_bin:
            if ctx.test_mode:
                return [
                    Change(
                        module=spec.name,
                        item="code",
                        status=SKIPPED,
                        detail="skipped under --test (VS Code omitted from Brewfile.test)",
                    )
                ]
            hint = "run './dot apply brew' first" if ctx.current_os == "macos" else "run './dot apply linux-repos linux-apt' first"
            return [
                Change(
                    module=spec.name,
                    item="code",
                    status=DEFERRED,
                    detail=f"deferred until VS Code ('code') is installed ({len(declared)} extensions); {hint}",
                )
            ]

        res = run_cmd([code_bin, "--list-extensions"], ctx)
        if res.returncode != 0:
            raise RuntimeError(f"code --list-extensions failed (rc={res.returncode}): {(res.stderr or '').strip()}")

        installed_lower = {x.strip().lower(): x.strip() for x in res.stdout.splitlines() if x.strip()}
        decl_lower = {x.lower() for x in declared}

        changes: List[Change] = []
        for ext in declared:
            st = SYNCED if ext.lower() in installed_lower else MISSING
            changes.append(Change(module=spec.name, item=ext, status=st, meta={"ext": ext}))
        for lower_id, orig_id in sorted(installed_lower.items()):
            if lower_id not in decl_lower:
                changes.append(Change(module=spec.name, item=orig_id, status=UNTRACKED))
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        code_bin = find_vscode_bin(ctx)
        if not code_bin:
            return ModuleResult(module=spec.name, ok=False, errors=["VS Code CLI ('code') not found"])
        applied = 0
        errors: List[str] = []
        for ch in changes:
            ext = str(ch.meta["ext"])
            res = run_cmd([code_bin, "--install-extension", ext], ctx)
            if res.returncode == 0:
                applied += 1
            else:
                errors.append(f"{ext}: {(res.stderr or res.stdout or '').strip()}")
        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)


# ─── Ubuntu Linux Helpers & Handlers (`linux/packages.toml`) ─────────────────


def dearmor_pgp_key(armored: str) -> bytes:
    """Decode ALL ASCII-armored PGP public-key blocks into concatenated binary keyring bytes."""
    chunks: List[bytes] = []
    in_block = False
    in_headers = False
    b64_lines: List[str] = []

    for raw in armored.splitlines():
        line = raw.strip()
        if line.startswith("-----BEGIN PGP "):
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
            # CRC24 line
            continue
        b64_lines.append(line)

    if not chunks:
        raise ValueError("No PGP ASCII-armor base64 payload found")
    return b"".join(chunks)


def format_deb822_sources(repo: Dict[str, Any]) -> str:
    """Format a DEB822 .sources entry (omitting Components: when absent, e.g. sublime-text)."""
    lines = [
        "Types: deb",
        f"URIs: {repo['uris']}",
        f"Suites: {repo['suites']}",
    ]
    if repo.get("components"):
        lines.append(f"Components: {repo['components']}")
    if repo.get("architectures"):
        lines.append(f"Architectures: {repo['architectures']}")
    lines.append(f"Signed-By: {repo['keyring']}")
    return "\n".join(lines) + "\n"


def _installed_dpkg_set(ctx: Context) -> set:
    res = run_cmd(["dpkg-query", "-W", "-f=${Package}\t${db:Status-Status}\n"], ctx)
    if res.returncode != 0:
        raise RuntimeError(f"dpkg-query failed (rc={res.returncode}): {(res.stderr or '').strip()}")
    pkgs = set()
    for line in res.stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1].strip() == "installed":
            pkgs.add(parts[0].strip())
    return pkgs


def _sudo_write_bytes(ctx: Context, dst: Path, content: bytes, mode: str = "0644") -> None:
    run_cmd(["sudo", "-n", "install", "-d", "-m", "0755", str(dst.parent)], ctx, check=True)
    run_cmd(["sudo", "-n", "tee", str(dst)], ctx, input_data=content, check=True)
    run_cmd(["sudo", "-n", "chmod", mode, str(dst)], ctx, check=True)


class LinuxReposHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        changes: List[Change] = []

        for mod in cfg.get("modules_load", []):
            conf = Path(f"/etc/modules-load.d/{mod}.conf")
            desired = f"{mod}\n"
            if conf.is_file() and conf.read_text(encoding="utf-8") == desired:
                changes.append(Change(module=spec.name, item=str(conf), status=SYNCED))
            else:
                st = DRIFTED if conf.exists() else MISSING
                changes.append(
                    Change(
                        module=spec.name,
                        item=str(conf),
                        status=st,
                        requires_sudo=True,
                        meta={"kind": "module_load", "path": conf, "content": desired},
                    )
                )

        for repo in cfg.get("deb822_repos", []):
            name = repo["name"]
            keyring = Path(repo["keyring"])
            sources = Path(repo["sources_file"])
            desired_src = format_deb822_sources(repo)

            key_ok = keyring.is_file() and keyring.stat().st_size > 0
            src_ok = sources.is_file() and sources.read_text(encoding="utf-8") == desired_src
            def_ok = True
            if repo.get("default_file"):
                df = Path(repo["default_file"])
                def_ok = df.is_file() and df.read_text(encoding="utf-8") == repo.get("default_content", "")

            if key_ok and src_ok and def_ok:
                changes.append(Change(module=spec.name, item=f"repo:{name}", status=SYNCED))
            else:
                st = MISSING if (not key_ok and not src_ok) else DRIFTED
                changes.append(
                    Change(
                        module=spec.name,
                        item=f"repo:{name}",
                        status=st,
                        detail=str(sources),
                        requires_sudo=True,
                        meta={"kind": "deb822", "repo": repo, "sources_content": desired_src},
                    )
                )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        applied = 0
        errors: List[str] = []
        repo_changed = False

        for ch in changes:
            kind = ch.meta.get("kind")
            try:
                if kind == "module_load":
                    path: Path = ch.meta["path"]  # type: ignore[assignment]
                    content: str = ch.meta["content"]  # type: ignore[assignment]
                    _sudo_write_bytes(ctx, path, content.encode("utf-8"))
                    applied += 1
                elif kind == "deb822":
                    repo: Dict[str, Any] = ch.meta["repo"]  # type: ignore[assignment]
                    keyring = Path(repo["keyring"])
                    sources = Path(repo["sources_file"])
                    if not (keyring.is_file() and keyring.stat().st_size > 0):
                        raw_key = _http_get_bytes(repo["key_url"], timeout=20)
                        if b"-----BEGIN PGP " in raw_key:
                            key_bytes = dearmor_pgp_key(raw_key.decode("utf-8"))
                        else:
                            key_bytes = raw_key
                        _sudo_write_bytes(ctx, keyring, key_bytes)

                    src_content: str = ch.meta["sources_content"]  # type: ignore[assignment]
                    _sudo_write_bytes(ctx, sources, src_content.encode("utf-8"))

                    if repo.get("debconf_preseed"):
                        run_cmd(
                            ["sudo", "-n", "debconf-set-selections"],
                            ctx,
                            input_data=(repo["debconf_preseed"] + "\n").encode("utf-8"),
                            check=True,
                        )
                    if repo.get("default_file"):
                        _sudo_write_bytes(ctx, Path(repo["default_file"]), repo.get("default_content", "").encode("utf-8"))

                    repo_changed = True
                    applied += 1
            except Exception as exc:
                errors.append(f"{ch.item}: {exc}")

        if repo_changed and not errors:
            res = run_cmd([*_APT_NONINTERACTIVE_PREFIX, "update"], ctx, capture=False)
            if res.returncode != 0:
                errors.append(f"apt-get update failed (rc={res.returncode})")

        return ModuleResult(
            module=spec.name,
            ok=not errors,
            applied=applied,
            errors=errors,
            reprobe_downstream=repo_changed,
        )


class LinuxAptHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        installed = _installed_dpkg_set(ctx)
        changes: List[Change] = []

        desired_pkgs: List[str] = list(cfg.get("apt", []))
        for repo in cfg.get("deb822_repos", []):
            if Path(repo["sources_file"]).is_file():
                desired_pkgs.extend(repo.get("packages", []))

        for pkg in desired_pkgs:
            st = SYNCED if pkg in installed else MISSING
            changes.append(
                Change(
                    module=spec.name,
                    item=f"apt:{pkg}",
                    status=st,
                    requires_sudo=(st == MISSING),
                    meta={"kind": "apt", "pkg": pkg},
                )
            )

        local_bin = ctx.home / ".local" / "bin"
        for name, target in cfg.get("local_bin_symlinks", {}).items():
            dst = local_bin / name
            if os.path.islink(str(dst)) and os.readlink(str(dst)) == target:
                changes.append(Change(module=spec.name, item=f"symlink:~/.local/bin/{name}", status=SYNCED))
            else:
                st = DRIFTED if (dst.exists() or dst.is_symlink()) else MISSING
                changes.append(
                    Change(
                        module=spec.name,
                        item=f"symlink:~/.local/bin/{name}",
                        status=st,
                        detail=f"-> {target}",
                        meta={"kind": "bin_symlink", "dst": dst, "target": target},
                    )
                )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        apt_pkgs = [str(c.meta["pkg"]) for c in changes if c.meta.get("kind") == "apt"]
        symlinks = [c for c in changes if c.meta.get("kind") == "bin_symlink"]
        errors: List[str] = []
        applied = 0

        if apt_pkgs:
            r_upd = run_cmd([*_APT_NONINTERACTIVE_PREFIX, "update"], ctx, capture=False)
            if r_upd.returncode != 0:
                errors.append(f"apt-get update failed (rc={r_upd.returncode})")
            else:
                r_ins = run_cmd([*_APT_NONINTERACTIVE_PREFIX, "install", "-y", *_APT_DPKG_OPTS, *apt_pkgs], ctx, capture=False)
                if r_ins.returncode != 0:
                    errors.append(f"apt-get install failed (rc={r_ins.returncode})")
                else:
                    applied += len(apt_pkgs)

        if not errors:
            for ch in symlinks:
                dst: Path = ch.meta["dst"]  # type: ignore[assignment]
                target: str = ch.meta["target"]  # type: ignore[assignment]
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if os.path.islink(str(dst)):
                        os.unlink(str(dst))
                    elif dst.exists():
                        backup_destination(ctx, dst)
                    os.symlink(target, str(dst))
                    applied += 1
                except OSError as exc:
                    errors.append(f"{dst}: {exc}")

        return ModuleResult(
            module=spec.name,
            ok=not errors,
            applied=applied,
            errors=errors,
            reprobe_downstream=(applied > 0),
        )


def _github_latest_release(repo: str, ctx: Optional[Context] = None) -> Dict[str, Any]:
    """Fetch latest GitHub release JSON (preferring authenticated `gh api` when available)."""
    gh_bin = shutil.which("gh")
    if gh_bin:
        res = run_cmd([gh_bin, "api", "--hostname", "github.com", f"repos/{repo}/releases/latest"], ctx)
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return json.loads(_http_get_bytes(url, timeout=20, headers=headers).decode("utf-8"))


def _verify_sha256_bytes(data: bytes, expected_hex: str, label: str) -> None:
    got = hashlib.sha256(data).hexdigest().lower()
    exp = expected_hex.lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", exp):
        raise RuntimeError(f"{label}: invalid SHA-256 digest {expected_hex!r}")
    if got != exp:
        raise RuntimeError(f"{label}: SHA-256 mismatch (got {got}, expected {exp})")


def _find_checksum_in_release(release: Dict[str, Any], asset: Dict[str, Any]) -> Optional[str]:
    """Extract SHA-256 hex digest from GitHub's native asset `digest` field or companion checksum file."""
    digest = asset.get("digest")
    if isinstance(digest, str) and digest.startswith("sha256:"):
        return digest
    asset_name = asset["name"]
    asset_specific = f"{asset_name.lower()}.sha256"
    for cand in release.get("assets", []):
        cname = cand["name"].lower()
        if any(tok in cname for tok in ("checksums", "sha256sum", asset_specific)):
            text = _http_get_bytes(cand["browser_download_url"], timeout=20).decode("utf-8", errors="replace")
            for line in text.splitlines():
                parts = line.strip().split()
                if not parts:
                    continue
                if len(parts) == 1 and cname == asset_specific and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
                    return parts[0].lower()
                if len(parts) >= 2 and Path(parts[-1].lstrip("*")).name == asset_name:
                    if re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
                        return parts[0].lower()
    return None


def _safe_extract_zip(zf: zipfile.ZipFile, dest: Path) -> None:
    root = dest.resolve()
    for info in zf.infolist():
        # Reject zip symlinks (external_attr Unix mode bits in upper 16 bits)
        unix_mode = info.external_attr >> 16
        if stat.S_ISLNK(unix_mode):
            raise RuntimeError(f"Refusing symlink entry in zip archive: {info.filename!r}")
        if os.path.isabs(info.filename):
            raise RuntimeError(f"Refusing absolute path in zip archive: {info.filename!r}")
        target = (root / info.filename).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise RuntimeError(f"Refusing zip path traversal entry: {info.filename!r}") from exc
    zf.extractall(dest)


def _safe_extract_tar(tf: tarfile.TarFile, dest: Path) -> None:
    """Strictly validate every tar member (safe on Python 3.9 without tarfile.data_filter)."""
    root = dest.resolve()
    safe_members: List[tarfile.TarInfo] = []
    for member in tf.getmembers():
        if member.issym() or member.islnk():
            raise RuntimeError(f"Refusing symlink/hardlink entry in tar archive: {member.name!r}")
        if member.isdev() or member.isfifo() or not (member.isfile() or member.isdir()):
            raise RuntimeError(f"Refusing non-regular/non-dir entry in tar archive: {member.name!r}")
        if os.path.isabs(member.name):
            raise RuntimeError(f"Refusing absolute path in tar archive: {member.name!r}")
        target = (root / member.name).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise RuntimeError(f"Refusing tar path traversal entry: {member.name!r}") from exc
        member.mode &= 0o777
        safe_members.append(member)

    if hasattr(tarfile, "data_filter"):
        tf.extractall(dest, members=safe_members, filter="data")
    else:
        tf.extractall(dest, members=safe_members)


def _locate_extracted_binaries(root: Path, names: Sequence[str]) -> Dict[str, Path]:
    found: Dict[str, Path] = {}
    wanted = set(names)
    for dirpath, _, filenames in os.walk(str(root)):
        for fn in filenames:
            if fn in wanted and fn not in found:
                cand = Path(dirpath) / fn
                if cand.is_file() and not cand.is_symlink():
                    found[fn] = cand
    missing = [n for n in names if n not in found]
    if missing:
        raise RuntimeError(f"Archive missing expected binaries: {', '.join(missing)}")
    return found


def install_github_binary_entry(entry: Dict[str, Any], local_bin: Path, ctx: Optional[Context] = None) -> str:
    """Download, fail-closed SHA-256 verify, extract, and atomically install a GitHub release entry."""
    repo = entry["repo"]
    pattern = entry["asset_pattern"]
    fmt = entry["format"]
    binaries: List[str] = list(entry["binaries"])

    release = _github_latest_release(repo, ctx)
    tag = str(release.get("tag_name", "unknown"))
    matched = [a for a in release.get("assets", []) if fnmatch.fnmatch(a["name"], pattern)]
    if len(matched) != 1:
        raise RuntimeError(f"{repo}: expected 1 asset matching {pattern!r}, found {len(matched)}")
    asset = matched[0]

    expected_sha = _find_checksum_in_release(release, asset)
    if not expected_sha:
        raise RuntimeError(f"{repo} ({asset['name']}): no SHA-256 digest or checksum asset found (fail-closed)")

    payload = _http_get_bytes(asset["browser_download_url"], timeout=60)
    _verify_sha256_bytes(payload, expected_sha, asset["name"])

    local_bin.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dot-bin-") as tmp_str:
        tmp = Path(tmp_str)
        if fmt == "raw":
            if len(binaries) != 1:
                raise RuntimeError(f"{repo}: raw format expects exactly 1 binary")
            src = tmp / binaries[0]
            src.write_bytes(payload)
            found_map = {binaries[0]: src}
        elif fmt == "zip":
            archive = tmp / "archive.zip"
            archive.write_bytes(payload)
            out_dir = tmp / "out"
            out_dir.mkdir()
            with zipfile.ZipFile(archive) as zf:
                _safe_extract_zip(zf, out_dir)
            found_map = _locate_extracted_binaries(out_dir, binaries)
        elif fmt == "tar.gz":
            archive = tmp / "archive.tar.gz"
            archive.write_bytes(payload)
            out_dir = tmp / "out"
            out_dir.mkdir()
            with tarfile.open(archive, "r:gz") as tf:
                _safe_extract_tar(tf, out_dir)
            found_map = _locate_extracted_binaries(out_dir, binaries)
        else:
            raise ConfigError(f"{repo}: unsupported binary format {fmt!r}")

        for bname, bpath in found_map.items():
            dst = local_bin / bname
            stage = local_bin / f".{bname}.dot-tmp-{os.getpid()}"
            shutil.copy2(str(bpath), str(stage))
            os.chmod(str(stage), 0o755)
            os.replace(str(stage), str(dst))

    return tag


class LinuxBinsHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        local_bin = ctx.home / ".local" / "bin"
        changes: List[Change] = []

        for entry in cfg.get("github_binaries", []):
            bins = list(entry.get("binaries", []))
            missing_bins = [b for b in bins if not (local_bin / b).is_file() or not os.access(str(local_bin / b), os.X_OK)]
            st = SYNCED if not missing_bins else MISSING
            detail = f"missing {', '.join(missing_bins)}" if missing_bins else ", ".join(bins)
            changes.append(
                Change(
                    module=spec.name,
                    item=f"gh-bin:{entry['name']}",
                    status=st,
                    detail=detail,
                    meta={"kind": "github_binary", "entry": entry},
                )
            )

        for inst in cfg.get("installers", []):
            check_path = local_bin / inst["check_bin"]
            ok = check_path.is_file() and os.access(str(check_path), os.X_OK)
            st = SYNCED if ok else MISSING
            changes.append(
                Change(
                    module=spec.name,
                    item=f"installer:{inst['name']}",
                    status=st,
                    detail=str(check_path),
                    meta={"kind": "installer", "entry": inst},
                )
            )

        nf = cfg.get("nerd_fonts", {})
        nf_version = nf.get("version")
        fonts_root = ctx.home / ".local" / "share" / "fonts" / "NerdFonts"
        for family in nf.get("families", []):
            marker = fonts_root / family / ".dot-version"
            if marker.is_file() and marker.read_text(encoding="utf-8").strip() == str(nf_version):
                st = SYNCED
            else:
                st = DRIFTED if (fonts_root / family).exists() else MISSING
            changes.append(
                Change(
                    module=spec.name,
                    item=f"nerd-font:{family}",
                    status=st,
                    detail=str(nf_version),
                    meta={"kind": "nerd_font", "family": family, "version": nf_version},
                )
            )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        if ctx.arch != "x86_64" and any(c.meta.get("kind") == "github_binary" for c in changes):
            return ModuleResult(
                module=spec.name,
                ok=False,
                errors=[f"linux-bins github_binaries target x86_64, but host arch is {ctx.arch!r}"],
            )

        local_bin = ctx.home / ".local" / "bin"
        fonts_root = ctx.home / ".local" / "share" / "fonts" / "NerdFonts"
        applied = 0
        errors: List[str] = []
        fonts_changed = False

        for ch in changes:
            kind = ch.meta.get("kind")
            try:
                if kind == "github_binary":
                    install_github_binary_entry(ch.meta["entry"], local_bin, ctx)  # type: ignore[arg-type]
                    applied += 1
                elif kind == "installer":
                    entry: Dict[str, Any] = ch.meta["entry"]  # type: ignore[assignment]
                    res = run_cmd(
                        ["/bin/bash", "-euo", "pipefail", "-c", entry["command"]],
                        ctx,
                        capture=False,
                        env={"HOME": str(ctx.home)},
                    )
                    if res.returncode != 0:
                        raise RuntimeError(f"installer {entry['name']} exited {res.returncode}")
                    check_path = local_bin / entry["check_bin"]
                    if not (check_path.is_file() and os.access(str(check_path), os.X_OK)):
                        raise RuntimeError(f"installer {entry['name']} finished but {check_path} is missing/not executable")
                    applied += 1
                elif kind == "nerd_font":
                    family = str(ch.meta["family"])
                    version = str(ch.meta["version"])
                    _install_nerd_font(family, version, fonts_root, ctx)
                    fonts_changed = True
                    applied += 1
            except Exception as exc:
                errors.append(f"{ch.item}: {exc}")

        if fonts_changed and shutil.which("fc-cache"):
            run_cmd(["fc-cache", "-f", str(fonts_root)], ctx)

        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)


def _install_nerd_font(family: str, version: str, fonts_root: Path, ctx: Context) -> None:
    asset_name = f"{family}.tar.xz"
    url = f"https://github.com/ryanoasis/nerd-fonts/releases/download/{version}/{asset_name}"
    sha_url = f"https://github.com/ryanoasis/nerd-fonts/releases/download/{version}/SHA-256.txt"
    sha_text = _http_get_bytes(sha_url, timeout=20).decode("utf-8", errors="replace")
    expected_sha: Optional[str] = None
    for line in sha_text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and Path(parts[-1].lstrip("*")).name == asset_name:
            expected_sha = parts[0]
            break
    if not expected_sha:
        raise RuntimeError(f"Nerd Font {asset_name}: no SHA-256 entry in {version}/SHA-256.txt")

    payload = _http_get_bytes(url, timeout=60)
    _verify_sha256_bytes(payload, expected_sha, asset_name)

    fonts_root.mkdir(parents=True, exist_ok=True)
    target_dir = fonts_root / family
    stage_dir = fonts_root / f".{family}.dot-stage-{os.getpid()}"
    if stage_dir.exists():
        shutil.rmtree(str(stage_dir))
    stage_dir.mkdir(parents=True)

    try:
        with tempfile.TemporaryDirectory(prefix="dot-nf-") as tmp_str:
            arc = Path(tmp_str) / asset_name
            arc.write_bytes(payload)
            with tarfile.open(arc, "r:xz") as tf:
                _safe_extract_tar(tf, stage_dir)
        (stage_dir / ".dot-version").write_text(f"{version}\n", encoding="utf-8")
        if target_dir.exists() or target_dir.is_symlink():
            if target_dir.is_dir() and not target_dir.is_symlink():
                shutil.rmtree(str(target_dir))
            else:
                target_dir.unlink()
        os.rename(str(stage_dir), str(target_dir))
    except Exception:
        if stage_dir.exists():
            shutil.rmtree(str(stage_dir), ignore_errors=True)
        raise


def update_all_linux_binaries(ctx: Context, packages_toml: Path) -> int:
    """Update all declared [[github_binaries]] on Linux x86_64 (safe no-op on macOS)."""
    if ctx.current_os != "linux":
        print(f"update-linux-binaries: skipped (OS is {ctx.current_os!r}, not 'linux')")
        return 0
    if ctx.arch != "x86_64":
        print(f"update-linux-binaries: unsupported Linux architecture {ctx.arch!r} (expected x86_64)")
        return 1

    with FileLock(ctx.state_dir / "lock"):
        cfg = load_toml(packages_toml)
        local_bin = ctx.home / ".local" / "bin"
        failures = 0
        for entry in cfg.get("github_binaries", []):
            name = entry["name"]
            try:
                tag = install_github_binary_entry(entry, local_bin, ctx)
                print(f"[ok] {name} -> {tag}")
            except Exception as exc:
                print(f"[fail] {name}: {exc}")
                failures += 1
        return 1 if failures else 0


class LinuxDesktopHandler(ModuleHandler):
    def _probe_user_desktop_items(self, ctx: Context, spec: ModuleSpec, cfg: Dict[str, Any]) -> List[Change]:
        """Probe user-scoped Flatpaks and GNOME extensions (reused after fresh apt_desktop install)."""
        changes: List[Change] = []

        fp = cfg.get("flatpak", {})
        flatpak_bin = ctx.which("flatpak")
        if fp:
            if not flatpak_bin:
                changes.append(
                    Change(
                        module=spec.name,
                        item="flatpak",
                        status=DEFERRED,
                        detail=f"deferred until flatpak is installed ({len(fp.get('apps', []))} apps)",
                    )
                )
            else:
                # Query --user remotes specifically so system-only Flathub never masks missing --user remote
                r_rem = run_cmd([flatpak_bin, "remotes", "--user", "--columns=name"], ctx)
                remotes = {x.strip() for x in r_rem.stdout.splitlines() if x.strip()} if r_rem.returncode == 0 else set()
                rname = fp.get("remote_name", "flathub")
                st_rem = SYNCED if rname in remotes else MISSING
                changes.append(
                    Change(
                        module=spec.name,
                        item=f"flatpak-remote:{rname}",
                        status=st_rem,
                        meta={"kind": "flatpak_remote", "name": rname, "url": fp.get("remote_url", "")},
                    )
                )

                # Check installed apps across both user & system scopes so system installs aren't duplicated
                r_apps = run_cmd([flatpak_bin, "list", "--app", "--columns=application"], ctx)
                inst_apps = {x.strip() for x in r_apps.stdout.splitlines() if x.strip()} if r_apps.returncode == 0 else set()
                for app in fp.get("apps", []):
                    st_app = SYNCED if app in inst_apps else MISSING
                    changes.append(
                        Change(
                            module=spec.name,
                            item=f"flatpak:{app}",
                            status=st_app,
                            meta={"kind": "flatpak_app", "remote": rname, "app": app},
                        )
                    )

        ge = cfg.get("gnome_extensions", {})
        if ge:
            ge_bin = ctx.which("gnome-extensions")
            has_dbus = bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
            if not ge_bin or not has_dbus:
                changes.append(
                    Change(
                        module=spec.name,
                        item="gnome-extensions",
                        status=SKIPPED,
                        detail="no active GNOME Shell D-Bus session (log into GNOME desktop and re-run)",
                    )
                )
            else:
                r_all = run_cmd([ge_bin, "list"], ctx)
                r_en = run_cmd([ge_bin, "list", "--enabled"], ctx)
                if r_all.returncode != 0:
                    changes.append(
                        Change(
                            module=spec.name,
                            item="gnome-extensions",
                            status=SKIPPED,
                            detail="GNOME Shell unavailable over D-Bus",
                        )
                    )
                else:
                    all_ext = {x.strip() for x in r_all.stdout.splitlines() if x.strip()}
                    en_ext = {x.strip() for x in r_en.stdout.splitlines() if x.strip()}
                    for ext in ge.get("enable", []):
                        if ext not in all_ext:
                            changes.append(Change(module=spec.name, item=f"gnome-ext:{ext}", status=SKIPPED, detail="not installed yet"))
                        else:
                            st = SYNCED if ext in en_ext else DRIFTED
                            changes.append(Change(module=spec.name, item=f"gnome-ext:{ext}", status=st, detail="enable", meta={"kind": "gnome_ext", "action": "enable", "uuid": ext}))
                    for ext in ge.get("disable", []):
                        if ext in all_ext:
                            st = SYNCED if ext not in en_ext else DRIFTED
                            changes.append(Change(module=spec.name, item=f"gnome-ext:{ext}", status=st, detail="disable", meta={"kind": "gnome_ext", "action": "disable", "uuid": ext}))
        return changes

    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        changes: List[Change] = []

        installed_apt = _installed_dpkg_set(ctx)
        for pkg in cfg.get("apt_desktop", []):
            st = SYNCED if pkg in installed_apt else MISSING
            changes.append(
                Change(
                    module=spec.name,
                    item=f"apt-desktop:{pkg}",
                    status=st,
                    requires_sudo=(st == MISSING),
                    meta={"kind": "apt_desktop", "pkg": pkg},
                )
            )
        changes.extend(self._probe_user_desktop_items(ctx, spec, cfg))
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        apt_pkgs = [str(c.meta["pkg"]) for c in changes if c.meta.get("kind") == "apt_desktop"]
        applied = 0
        errors: List[str] = []
        had_flatpak_before = bool(ctx.which("flatpak"))

        if apt_pkgs:
            r_upd = run_cmd([*_APT_NONINTERACTIVE_PREFIX, "update"], ctx, capture=False)
            if r_upd.returncode != 0:
                errors.append(f"apt-get update failed (rc={r_upd.returncode})")
            else:
                r_ins = run_cmd([*_APT_NONINTERACTIVE_PREFIX, "install", "-y", *_APT_DPKG_OPTS, *apt_pkgs], ctx, capture=False)
                if r_ins.returncode != 0:
                    errors.append(f"apt-get install (desktop) failed (rc={r_ins.returncode})")
                else:
                    applied += len(apt_pkgs)

        # If apt_desktop just installed flatpak, re-probe user desktop items so Flatpak converges in 1 pass
        user_changes = [c for c in changes if c.meta.get("kind") != "apt_desktop"]
        if not errors and apt_pkgs and not had_flatpak_before and ctx.which("flatpak"):
            cfg = load_toml(ctx.repo_file(spec))
            user_changes = [c for c in self._probe_user_desktop_items(ctx, spec, cfg) if c.actionable]

        flatpak_bin = ctx.which("flatpak")
        for ch in user_changes:
            kind = ch.meta.get("kind")
            if kind == "flatpak_remote" and flatpak_bin:
                res = run_cmd([flatpak_bin, "remote-add", "--user", "--if-not-exists", str(ch.meta["name"]), str(ch.meta["url"])], ctx)
                if res.returncode == 0:
                    applied += 1
                else:
                    errors.append(f"{ch.item}: {(res.stderr or '').strip()}")
            elif kind == "flatpak_app" and flatpak_bin:
                res = run_cmd([flatpak_bin, "install", "--user", "-y", str(ch.meta["remote"]), str(ch.meta["app"])], ctx, capture=False)
                if res.returncode == 0:
                    applied += 1
                else:
                    errors.append(f"{ch.item}: flatpak install failed")
            elif kind == "gnome_ext":
                ge_bin = ctx.which("gnome-extensions")
                if ge_bin:
                    res = run_cmd([ge_bin, str(ch.meta["action"]), str(ch.meta["uuid"])], ctx)
                    if res.returncode == 0:
                        applied += 1
                    else:
                        errors.append(f"{ch.item}: {(res.stderr or '').strip()}")

        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)
