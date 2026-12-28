"""Network downloads, SHA-256 verification, safe archive extraction, GitHub binaries, and Nerd Fonts."""

from __future__ import annotations

import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
    entry: dict[str, Any]


@dataclass(frozen=True)
class _InstallerAction:
    entry: dict[str, Any]


@dataclass(frozen=True)
class _NerdFontAction:
    family: str
    version: str


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject any redirect to a non-HTTPS scheme (blocks HTTPS->HTTP downgrades)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not resolved.lower().startswith("https://"):
            raise RuntimeError(f"Refusing non-HTTPS redirect target: {resolved!r}")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


_HTTPS_OPENER = urllib.request.build_opener(_HttpsOnlyRedirectHandler())


_MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024


def http_get_bytes(
    url: str,
    *,
    timeout: int = 30,
    headers: dict[str, str] | None = None,
    max_bytes: int = _MAX_DOWNLOAD_BYTES,
) -> bytes:
    """Download bytes strictly over HTTPS (blocking non-HTTPS URLs, downgrade redirects, and oversized payloads)."""
    if not url.lower().startswith("https://"):
        raise RuntimeError(f"Refusing non-HTTPS URL: {url!r}")
    req = urllib.request.Request(url, headers={"User-Agent": "dot/2.0"})
    if headers:
        for k, v in headers.items():
            if k.lower() == "authorization":
                req.add_unredirected_header(k, v)
            else:
                req.add_header(k, v)
    with _HTTPS_OPENER.open(req, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise RuntimeError(f"Refusing oversized response from {url!r} (> {max_bytes} bytes)")
    return data


def verify_sha256_bytes(data: bytes, expected_hex: str, label: str) -> None:
    """Fail-closed SHA-256 verification of downloaded bytes."""
    got = hashlib.sha256(data).hexdigest().lower()
    exp = expected_hex.lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", exp):
        raise RuntimeError(f"{label}: invalid SHA-256 digest {expected_hex!r}")
    if got != exp:
        raise RuntimeError(f"{label}: SHA-256 mismatch (got {got}, expected {exp})")


def parse_sha256_manifest(text: str, asset_name: str, *, allow_bare: bool = False) -> str | None:
    """Extract a 64-hex SHA-256 digest matching `asset_name` from a checksum manifest."""
    for raw in text.splitlines():
        parts = raw.strip().split()
        if not parts:
            continue
        if len(parts) == 1 and allow_bare and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
        if (
            len(parts) >= 2
            and Path(parts[-1].lstrip("*")).name == asset_name
            and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0])
        ):
            return parts[0].lower()
    return None


def _validate_archive_path(name: str, kind: str) -> None:
    """Reject absolute paths or '..' traversal components independent of filesystem state."""
    if os.path.isabs(name) or name.startswith(("/", "\\")):
        raise RuntimeError(f"Refusing absolute path in {kind} archive: {name!r}")
    parts = Path(name).parts
    if ".." in parts:
        raise RuntimeError(f"Refusing {kind} path traversal entry: {name!r}")


def _validate_zip_info(info: zipfile.ZipInfo) -> None:
    if stat.S_ISLNK(info.external_attr >> 16):
        raise RuntimeError(f"Refusing symlink entry in zip archive: {info.filename!r}")
    _validate_archive_path(info.filename, "zip")


def _validate_tar_member(member: tarfile.TarInfo) -> None:
    if member.issym() or member.islnk():
        raise RuntimeError(f"Refusing symlink/hardlink entry in tar archive: {member.name!r}")
    if member.isdev() or member.isfifo() or not (member.isfile() or member.isdir()):
        raise RuntimeError(f"Refusing non-regular/non-dir entry in tar archive: {member.name!r}")
    _validate_archive_path(member.name, "tar")


def safe_extract_tar(tf: tarfile.TarFile, dest: Path) -> None:
    """Strictly validate every tar member (safe on Python 3.9 without tarfile.data_filter)."""
    root = dest.resolve()
    safe_members: list[tarfile.TarInfo] = []
    for member in tf.getmembers():
        _validate_tar_member(member)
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
        for m in safe_members:
            m.mode = (m.mode & 0o755) | (0o700 if m.isdir() else 0o600)
        tf.extractall(dest, members=safe_members)


def _extract_binaries_from_bytes(payload: bytes, fmt: str, binaries: Sequence[str], repo: str) -> dict[str, bytes]:
    """Read requested regular-file binaries straight from in-memory archive bytes (zero disk extraction)."""
    wanted = set(binaries)
    candidates: dict[str, list[tuple[bytes, bool, str]]] = {}

    if fmt == "raw":
        if len(binaries) != 1:
            raise RuntimeError(f"{repo}: raw format expects exactly 1 binary")
        return {binaries[0]: payload}

    if fmt == "zip":
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            for info in zf.infolist():
                _validate_zip_info(info)
                if info.is_dir():
                    continue
                bname = Path(info.filename).name
                if bname in wanted:
                    mode = info.external_attr >> 16
                    candidates.setdefault(bname, []).append((zf.read(info), bool(mode & 0o111), info.filename))
    elif fmt == "tar.gz":
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tf:
            for member in tf.getmembers():
                _validate_tar_member(member)
                if not member.isfile():
                    continue
                bname = Path(member.name).name
                if bname in wanted:
                    fp = tf.extractfile(member)
                    if fp is not None:
                        candidates.setdefault(bname, []).append((fp.read(), bool(member.mode & 0o111), member.name))
    else:
        raise ConfigError(f"{repo}: unsupported binary format {fmt!r}")

    found: dict[str, bytes] = {}
    for bname in binaries:
        matches = candidates.get(bname, [])
        if not matches:
            continue
        if len(matches) == 1:
            found[bname] = matches[0][0]
            continue
        exec_matches = [m for m in matches if m[1]]
        if len(exec_matches) == 1:
            found[bname] = exec_matches[0][0]
            continue
        names = ", ".join(repr(m[2]) for m in matches)
        raise RuntimeError(f"{repo}: ambiguous archive contains multiple entries for {bname!r}: {names}")

    missing = [n for n in binaries if n not in found]
    if missing:
        raise RuntimeError(f"Archive missing expected binaries: {', '.join(missing)}")
    return found


def _github_latest_release(repo: str, ctx: Context) -> dict[str, Any]:
    """Fetch latest GitHub release JSON (preferring authenticated `gh api` when available)."""
    gh_bin = ctx.which("gh")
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


def _find_checksum_in_release(release: dict[str, Any], asset: dict[str, Any]) -> str | None:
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


def _atomic_write_executable(dst: Path, data: bytes) -> None:
    """Stage bytes into a fresh private sibling temp file (`O_EXCL`), chmod 0755, and os.replace."""
    fd, stage_str = tempfile.mkstemp(prefix=f".{dst.name}.dot-tmp-", dir=str(dst.parent))
    installed = False
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
        os.chmod(stage_str, 0o755)
        os.replace(stage_str, str(dst))
        installed = True
    finally:
        if not installed:
            try:
                os.unlink(stage_str)
            except OSError:
                pass


def install_github_binary_entry(entry: dict[str, Any], local_bin: Path, ctx: Context) -> str:
    """Download, fail-closed SHA-256 verify, extract in memory, and atomically install a GitHub release."""
    repo = entry["repo"]
    pattern = entry["asset_pattern"]
    fmt = entry["format"]
    binaries: list[str] = list(entry["binaries"])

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
    extracted = _extract_binaries_from_bytes(payload, fmt, binaries, repo)

    local_bin.mkdir(parents=True, exist_ok=True)
    for bname, data in extracted.items():
        _atomic_write_executable(local_bin / bname, data)
    return tag


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(str(path), ignore_errors=True)
    elif path.exists() or path.is_symlink():
        try:
            path.unlink()
        except OSError:
            pass


def _swap_staged_directory(stage_dir: Path, target_dir: Path) -> None:
    """Reversibly swap `stage_dir` into `target_dir` using a unique private backup slot."""
    backup_slot: Path | None = None
    backup_item: Path | None = None
    if target_dir.exists() or target_dir.is_symlink():
        backup_slot = Path(tempfile.mkdtemp(prefix=f".{target_dir.name}.dot-prev-", dir=str(target_dir.parent)))
        backup_item = backup_slot / target_dir.name
        try:
            os.rename(str(target_dir), str(backup_item))
        except Exception:
            _remove_path(backup_slot)
            raise

    try:
        os.rename(str(stage_dir), str(target_dir))
    except Exception as swap_exc:
        if backup_item is not None and (backup_item.exists() or backup_item.is_symlink()):
            try:
                os.rename(str(backup_item), str(target_dir))
                if backup_slot is not None:
                    _remove_path(backup_slot)
            except OSError as rb_exc:
                raise RuntimeError(
                    f"Swap into {target_dir} failed ({swap_exc}) AND rollback failed ({rb_exc}); "
                    f"previous installation preserved at {backup_item}"
                ) from swap_exc
        raise

    if backup_slot is not None:
        _remove_path(backup_slot)


def install_nerd_font(family: str, version: str, fonts_root: Path) -> None:
    """Download, SHA-256 verify, stage from memory, and reversibly swap a Nerd Font family."""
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
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:xz") as tf:
            safe_extract_tar(tf, stage_dir)
        (stage_dir / ".dot-version").write_text(f"{version}\n", encoding="utf-8")
        os.chmod(str(stage_dir), 0o755)
        _swap_staged_directory(stage_dir, target_dir)
    except Exception:
        _remove_path(stage_dir)
        raise


class LinuxBinsHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        cfg = load_toml(ctx.repo_file(spec))
        local_bin = ctx.home / ".local" / "bin"
        changes: list[Change] = []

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
        nf_families = nf.get("families", [])
        nf_version = nf.get("version")
        if nf_families and not nf_version:
            raise ConfigError(f"{ctx.repo_file(spec)}: [nerd_fonts] declares families without a version")
        fonts_root = ctx.home / ".local" / "share" / "fonts" / "NerdFonts"
        for family in nf_families:
            marker = fonts_root / family / ".dot-version"
            if marker.is_file() and marker.read_text(encoding="utf-8").strip() == str(nf_version):
                st = SYNCED
            else:
                st = DRIFTED if (fonts_root / family).exists() else MISSING
            changes.append(
                Change(spec.name, f"nerd-font:{family}", st, detail=str(nf_version), payload=_NerdFontAction(family, str(nf_version)))
            )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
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
                    env={"HOME": str(ctx.home), "TERM": os.environ.get("TERM") or "xterm-256color"},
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
        fc_cache = ctx.which("fc-cache")
        if fonts_changed and fc_cache:
            run_cmd([fc_cache, "-f", str(fonts_root)], ctx)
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
            except (OSError, RuntimeError, ValueError, ConfigError, KeyError) as exc:
                print(f"[fail] {name}: {exc}")
                failures += 1
        return 1 if failures else 0
