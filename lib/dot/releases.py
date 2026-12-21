"""Network downloads, SHA-256 verification, safe archive extraction, GitHub binaries, and Nerd Fonts."""

from __future__ import annotations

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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from dot.config import ConfigError, Context, ModuleSpec, load_toml
from dot.engine import (
    DRIFTED,
    MISSING,
    SKIPPED,
    SYNCED,
    Change,
    FileLock,
    ModuleHandler,
    ModuleResult,
    apply_each,
    run_cmd,
)

_SIGNATURE_SUFFIXES = (".sig", ".asc", ".pem", ".minisig")


@dataclass(frozen=True)
class _GithubBinaryAction:
    entry: Dict[str, Any]


@dataclass(frozen=True)
class _InstallerAction:
    entry: Dict[str, Any]


@dataclass(frozen=True)
class _NerdFontAction:
    family: str
    version: str


def http_get_bytes(url: str, *, timeout: int = 30, headers: Optional[Dict[str, str]] = None) -> bytes:
    """Download bytes over HTTPS with a consistent User-Agent and clean context-managed socket."""
    hdrs = {"User-Agent": "dot/2.0"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def verify_sha256_bytes(data: bytes, expected_hex: str, label: str) -> None:
    """Fail-closed SHA-256 verification of downloaded bytes."""
    got = hashlib.sha256(data).hexdigest().lower()
    exp = expected_hex.lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", exp):
        raise RuntimeError(f"{label}: invalid SHA-256 digest {expected_hex!r}")
    if got != exp:
        raise RuntimeError(f"{label}: SHA-256 mismatch (got {got}, expected {exp})")


def parse_sha256_manifest(text: str, asset_name: str, *, allow_bare: bool = False) -> Optional[str]:
    """Extract a 64-hex SHA-256 digest matching `asset_name` from a checksum manifest."""
    for raw in text.splitlines():
        parts = raw.strip().split()
        if not parts:
            continue
        if len(parts) == 1 and allow_bare and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
        if len(parts) >= 2 and Path(parts[-1].lstrip("*")).name == asset_name:
            if re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
                return parts[0].lower()
    return None


def safe_extract_zip(zf: zipfile.ZipFile, dest: Path) -> None:
    """Strictly validate zip entries (rejecting symlinks, absolute paths, and traversal)."""
    root = dest.resolve()
    for info in zf.infolist():
        if stat.S_ISLNK(info.external_attr >> 16):
            raise RuntimeError(f"Refusing symlink entry in zip archive: {info.filename!r}")
        if os.path.isabs(info.filename):
            raise RuntimeError(f"Refusing absolute path in zip archive: {info.filename!r}")
        target = (root / info.filename).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise RuntimeError(f"Refusing zip path traversal entry: {info.filename!r}") from exc
    zf.extractall(dest)


def safe_extract_tar(tf: tarfile.TarFile, dest: Path) -> None:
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


def _github_latest_release(repo: str, ctx: Optional[Context] = None) -> Dict[str, Any]:
    """Fetch latest GitHub release JSON (preferring authenticated `gh api` when available)."""
    gh_bin = ctx.which("gh") if ctx is not None else shutil.which("gh")
    if gh_bin:
        res = run_cmd([gh_bin, "api", "--hostname", "github.com", f"repos/{repo}/releases/latest"], ctx)
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return json.loads(http_get_bytes(url, timeout=20, headers=headers).decode("utf-8"))


def _find_checksum_in_release(release: Dict[str, Any], asset: Dict[str, Any]) -> Optional[str]:
    """Extract SHA-256 hex digest from GitHub's native asset `digest` field or companion checksum file."""
    digest = asset.get("digest")
    if isinstance(digest, str) and digest.startswith("sha256:"):
        return digest

    asset_name = asset["name"]
    asset_specific = f"{asset_name.lower()}.sha256"
    for cand in release.get("assets", []):
        cname = cand["name"].lower()
        if cname.endswith(_SIGNATURE_SUFFIXES):
            continue
        is_specific = cname == asset_specific
        is_manifest = ("checksums" in cname or "sha256sum" in cname)
        if not (is_specific or is_manifest):
            continue
        text = http_get_bytes(cand["browser_download_url"], timeout=20).decode("utf-8", errors="replace")
        found = parse_sha256_manifest(text, asset_name, allow_bare=is_specific)
        if found:
            return found
    return None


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

    payload = http_get_bytes(asset["browser_download_url"], timeout=60)
    verify_sha256_bytes(payload, expected_sha, asset["name"])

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
                safe_extract_zip(zf, out_dir)
            found_map = _locate_extracted_binaries(out_dir, binaries)
        elif fmt == "tar.gz":
            archive = tmp / "archive.tar.gz"
            archive.write_bytes(payload)
            out_dir = tmp / "out"
            out_dir.mkdir()
            with tarfile.open(archive, "r:gz") as tf:
                safe_extract_tar(tf, out_dir)
            found_map = _locate_extracted_binaries(out_dir, binaries)
        else:
            raise ConfigError(f"{repo}: unsupported binary format {fmt!r}")

        for bname, bpath in found_map.items():
            dst = local_bin / bname
            stage = local_bin / f".{bname}.dot-tmp-{os.getpid()}"
            installed = False
            try:
                shutil.copy2(str(bpath), str(stage))
                os.chmod(str(stage), 0o755)
                os.replace(str(stage), str(dst))
                installed = True
            finally:
                if not installed:
                    try:
                        os.unlink(str(stage))
                    except OSError:
                        pass
    return tag


def _swap_staged_directory(stage_dir: Path, target_dir: Path) -> None:
    """Reversibly swap `stage_dir` into `target_dir` (preserving old dir until swap succeeds)."""
    backup_dir: Optional[Path] = None
    if target_dir.exists() or target_dir.is_symlink():
        backup_dir = target_dir.parent / f".{target_dir.name}.dot-prev-{os.getpid()}"
        if backup_dir.exists() or backup_dir.is_symlink():
            shutil.rmtree(str(backup_dir)) if backup_dir.is_dir() and not backup_dir.is_symlink() else backup_dir.unlink()
        os.rename(str(target_dir), str(backup_dir))

    try:
        os.rename(str(stage_dir), str(target_dir))
    except Exception:
        if backup_dir is not None and (backup_dir.exists() or backup_dir.is_symlink()):
            try:
                os.rename(str(backup_dir), str(target_dir))
            except OSError:
                pass
        raise

    if backup_dir is not None and (backup_dir.exists() or backup_dir.is_symlink()):
        if backup_dir.is_dir() and not backup_dir.is_symlink():
            shutil.rmtree(str(backup_dir), ignore_errors=True)
        else:
            try:
                backup_dir.unlink()
            except OSError:
                pass


def install_nerd_font(family: str, version: str, fonts_root: Path) -> None:
    """Download, SHA-256 verify, stage, and reversibly swap a Nerd Font family."""
    asset_name = f"{family}.tar.xz"
    url = f"https://github.com/ryanoasis/nerd-fonts/releases/download/{version}/{asset_name}"
    sha_url = f"https://github.com/ryanoasis/nerd-fonts/releases/download/{version}/SHA-256.txt"
    sha_text = http_get_bytes(sha_url, timeout=20).decode("utf-8", errors="replace")
    expected_sha = parse_sha256_manifest(sha_text, asset_name)
    if not expected_sha:
        raise RuntimeError(f"Nerd Font {asset_name}: no SHA-256 entry in {version}/SHA-256.txt")

    payload = http_get_bytes(url, timeout=60)
    verify_sha256_bytes(payload, expected_sha, asset_name)

    fonts_root.mkdir(parents=True, exist_ok=True)
    target_dir = fonts_root / family
    stage_dir = Path(tempfile.mkdtemp(prefix=f".{family}.dot-stage-", dir=str(fonts_root)))

    try:
        with tempfile.TemporaryDirectory(prefix="dot-nf-") as tmp_str:
            arc = Path(tmp_str) / asset_name
            arc.write_bytes(payload)
            with tarfile.open(arc, "r:xz") as tf:
                safe_extract_tar(tf, stage_dir)
        (stage_dir / ".dot-version").write_text(f"{version}\n", encoding="utf-8")
        _swap_staged_directory(stage_dir, target_dir)
    except Exception:
        if stage_dir.exists():
            shutil.rmtree(str(stage_dir), ignore_errors=True)
        raise


class LinuxBinsHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        local_bin = ctx.home / ".local" / "bin"
        changes: List[Change] = []

        for entry in cfg.get("github_binaries", []):
            if ctx.arch != "x86_64":
                changes.append(
                    Change(
                        spec.name,
                        f"gh-bin:{entry['name']}",
                        SKIPPED,
                        detail=f"x86_64 only (host is {ctx.arch})",
                    )
                )
                continue
            bins = list(entry.get("binaries", []))
            missing_bins = [b for b in bins if not (local_bin / b).is_file() or not os.access(str(local_bin / b), os.X_OK)]
            st = SYNCED if not missing_bins else MISSING
            detail = f"missing {', '.join(missing_bins)}" if missing_bins else ", ".join(bins)
            changes.append(Change(spec.name, f"gh-bin:{entry['name']}", st, detail=detail, payload=_GithubBinaryAction(entry)))

        for inst in cfg.get("installers", []):
            check_path = local_bin / inst["check_bin"]
            ok = check_path.is_file() and os.access(str(check_path), os.X_OK)
            changes.append(
                Change(spec.name, f"installer:{inst['name']}", SYNCED if ok else MISSING, detail=str(check_path), payload=_InstallerAction(inst))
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
                Change(spec.name, f"nerd-font:{family}", st, detail=str(nf_version), payload=_NerdFontAction(family, str(nf_version)))
            )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        local_bin = ctx.home / ".local" / "bin"
        fonts_root = ctx.home / ".local" / "share" / "fonts" / "NerdFonts"
        fonts_changed = False

        def _apply_one(ch: Change) -> None:
            nonlocal fonts_changed
            p = ch.payload
            if isinstance(p, _GithubBinaryAction):
                install_github_binary_entry(p.entry, local_bin, ctx)
            elif isinstance(p, _InstallerAction):
                res = run_cmd(
                    ["/bin/bash", "-euo", "pipefail", "-c", p.entry["command"]],
                    ctx,
                    capture=False,
                    env={"HOME": str(ctx.home)},
                )
                if res.returncode != 0:
                    raise RuntimeError(f"installer {p.entry['name']} exited {res.returncode}")
                check_path = local_bin / p.entry["check_bin"]
                if not (check_path.is_file() and os.access(str(check_path), os.X_OK)):
                    raise RuntimeError(f"installer {p.entry['name']} finished but {check_path} is missing/not executable")
            elif isinstance(p, _NerdFontAction):
                install_nerd_font(p.family, p.version, fonts_root)
                fonts_changed = True
            else:
                raise TypeError(f"Unexpected payload in linux-bins: {type(p).__name__}")

        result = apply_each(spec, changes, _apply_one)
        if fonts_changed and ctx.which("fc-cache"):
            run_cmd(["fc-cache", "-f", str(fonts_root)], ctx)
        return result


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
