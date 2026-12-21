"""Symlink engine: file, dir, external links, atomic backups with EXDEV rollback, --patch, safe unlink."""

from __future__ import annotations

import difflib
import errno
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from dot.config import Context, LinkSpec, ModuleSpec
from dot.engine import (
    CONFLICT,
    DRIFTED,
    MISSING,
    SYNCED,
    Change,
    ModuleHandler,
    ModuleResult,
)


def _resolve_target(ctx: Context, link: LinkSpec) -> Path:
    if link.mode == "external":
        return ctx.expand(link.src)
    return (ctx.repo_root / link.src).resolve()


def _is_repo_owned_target(ctx: Context, target_raw: str, dst: Path) -> bool:
    """Return True if a symlink target resolves inside ctx.repo_root."""
    resolved_target = Path(target_raw)
    if not resolved_target.is_absolute():
        resolved_target = (dst.parent / resolved_target).resolve()
    else:
        resolved_target = resolved_target.resolve()
    repo_root = ctx.repo_root.resolve()
    try:
        resolved_target.relative_to(repo_root)
        return True
    except ValueError:
        return False


def _unified_diff(src: Path, dst: Path) -> str:
    """Generate a unified diff between an existing regular file and the desired repo file."""
    if not src.is_file() or not dst.is_file():
        return ""
    try:
        dst_lines = dst.read_text(encoding="utf-8").splitlines()
        src_lines = src.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return "(binary or unreadable file — diff omitted)"
    diff = difflib.unified_diff(
        dst_lines,
        src_lines,
        fromfile=str(dst),
        tofile=str(src),
        lineterm="",
    )
    return "\n".join(diff)


def backup_destination(ctx: Context, dst: Path) -> Path:
    """Move a conflicting real file/dir into a unique 0700 backup directory."""
    try:
        rel = dst.relative_to(ctx.home)
    except ValueError:
        rel = Path(str(dst).lstrip("/"))

    backups_root = ctx.state_dir / "backups"
    backups_root.mkdir(parents=True, exist_ok=True)
    os.chmod(str(backups_root), 0o700)

    run_dir = backups_root / ctx.backup_stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(str(run_dir), 0o700)

    backup_path = run_dir / rel
    if backup_path.exists() or backup_path.is_symlink():
        idx = 1
        while True:
            cand = backup_path.with_name(f"{backup_path.name}.{idx}")
            if not cand.exists() and not cand.is_symlink():
                backup_path = cand
                break
            idx += 1

    backup_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(str(dst), str(backup_path))
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            shutil.move(str(dst), str(backup_path))
        else:
            raise
    return backup_path


def _restore_backup(backup_path: Path, dst: Path) -> None:
    """Restore backup only when dst is still vacant; never clobber a newly created file."""
    try:
        os.lstat(str(dst))
        # Something appeared at dst — preserve backup intact instead of overwriting!
        return
    except FileNotFoundError:
        pass

    if backup_path.exists() or backup_path.is_symlink():
        try:
            os.rename(str(backup_path), str(dst))
        except OSError as exc:
            if exc.errno == errno.EXDEV:
                shutil.move(str(backup_path), str(dst))
            else:
                raise


def _atomic_replace_symlink(desired: Path, dst: Path) -> None:
    """Atomically swap an existing symlink at dst using a sibling temp link + os.replace."""
    tmp_link = dst.parent / f".{dst.name}.dot-link-{os.getpid()}"
    idx = 0
    while tmp_link.exists() or tmp_link.is_symlink():
        idx += 1
        tmp_link = dst.parent / f".{dst.name}.dot-link-{os.getpid()}-{idx}"
    os.symlink(str(desired), str(tmp_link))
    try:
        os.replace(str(tmp_link), str(dst))
    except OSError:
        try:
            os.unlink(str(tmp_link))
        except OSError:
            pass
        raise


class LinksHandler(ModuleHandler):
    """Handles all symlink modules (`file`, `dir`, `external`)."""

    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        changes: List[Change] = []
        for link in spec.links:
            if link.os != "both" and link.os != ctx.current_os:
                continue

            desired = _resolve_target(ctx, link)
            dst = ctx.expand(link.dst)

            if link.mode != "external" and not desired.exists():
                raise RuntimeError(f"Manifest source missing in repo: {desired}")

            try:
                st = os.lstat(str(dst))
            except FileNotFoundError:
                changes.append(
                    Change(
                        module=spec.name,
                        item=link.dst,
                        status=MISSING,
                        detail=f"-> {desired}",
                        meta={"link": link, "desired": desired, "dst": dst},
                    )
                )
                continue
            except NotADirectoryError as exc:
                raise RuntimeError(f"Parent path component of {dst} is not a directory: {exc}") from exc

            if stat.S_ISLNK(st.st_mode):
                raw_current = os.readlink(str(dst))
                if link.mode == "external":
                    matches = raw_current == str(desired)
                else:
                    cur_path = Path(raw_current)
                    if not cur_path.is_absolute():
                        cur_path = (dst.parent / cur_path).resolve()
                    else:
                        cur_path = cur_path.resolve()
                    matches = cur_path == desired

                if matches:
                    if link.dir_mode is not None:
                        try:
                            pst = os.lstat(str(dst.parent))
                            if stat.S_ISDIR(pst.st_mode) and (pst.st_mode & 0o777) != link.dir_mode:
                                changes.append(
                                    Change(
                                        module=spec.name,
                                        item=link.dst,
                                        status=DRIFTED,
                                        detail=f"parent chmod {oct(pst.st_mode & 0o777)} -> {oct(link.dir_mode)}",
                                        meta={"link": link, "desired": desired, "dst": dst, "chmod_only": True},
                                    )
                                )
                                continue
                        except OSError:
                            pass
                    changes.append(
                        Change(
                            module=spec.name,
                            item=link.dst,
                            status=SYNCED,
                            detail=f"-> {desired}",
                            meta={"link": link, "desired": desired, "dst": dst},
                        )
                    )
                else:
                    changes.append(
                        Change(
                            module=spec.name,
                            item=link.dst,
                            status=DRIFTED,
                            detail=f"symlink {raw_current} -> {desired}",
                            meta={"link": link, "desired": desired, "dst": dst, "old_target": raw_current},
                        )
                    )
            else:
                kind_str = "directory" if stat.S_ISDIR(st.st_mode) else "file"
                patch_text = ""
                if ctx.patch and link.mode == "file" and kind_str == "file":
                    patch_text = _unified_diff(desired, dst)
                changes.append(
                    Change(
                        module=spec.name,
                        item=link.dst,
                        status=CONFLICT,
                        detail=f"existing {kind_str} will be backed up -> {desired}",
                        patch=patch_text,
                        meta={"link": link, "desired": desired, "dst": dst},
                    )
                )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        applied = 0
        errors: List[str] = []

        for ch in changes:
            link: LinkSpec = ch.meta["link"]  # type: ignore[assignment]
            desired: Path = ch.meta["desired"]  # type: ignore[assignment]
            dst: Path = ch.meta["dst"]  # type: ignore[assignment]

            try:
                if not dst.parent.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                if link.dir_mode is not None:
                    pst = os.lstat(str(dst.parent))
                    if stat.S_ISLNK(pst.st_mode) or not stat.S_ISDIR(pst.st_mode):
                        raise OSError(f"Refusing to chmod non-directory or symlink parent: {dst.parent}")
                    os.chmod(str(dst.parent), link.dir_mode)

                if ch.meta.get("chmod_only"):
                    applied += 1
                    continue

                if ch.status == DRIFTED:
                    _atomic_replace_symlink(desired, dst)
                else:
                    backup_path: Optional[Path] = None
                    if ch.status == CONFLICT:
                        backup_path = backup_destination(ctx, dst)
                        if ctx.logger:
                            ctx.logger.write(f"[backup] {dst} -> {backup_path}")
                    try:
                        os.symlink(str(desired), str(dst))
                    except OSError:
                        if backup_path is not None:
                            _restore_backup(backup_path, dst)
                        raise

                if ctx.logger:
                    ctx.logger.write(f"[symlink] {dst} -> {desired}")
                applied += 1
            except OSError as exc:
                errors.append(f"{link.dst}: {exc}")

        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)


@dataclass(frozen=True)
class UnlinkEntry:
    module: str
    dst: Path
    reason: str
    st_dev: int
    st_ino: int
    raw_target: str


def plan_unlink(ctx: Context, specs: List[ModuleSpec]) -> List[UnlinkEntry]:
    """Return ownership-verified symlink entries safe to unlink."""
    removable: List[UnlinkEntry] = []
    for spec in specs:
        if spec.kind != "links":
            continue
        for link in spec.links:
            if link.os != "both" and link.os != ctx.current_os:
                continue
            dst = ctx.expand(link.dst)
            try:
                st = os.lstat(str(dst))
            except OSError:
                continue
            if not stat.S_ISLNK(st.st_mode):
                continue
            raw_target = os.readlink(str(dst))
            desired = _resolve_target(ctx, link)
            if link.mode == "external":
                if raw_target == str(desired):
                    removable.append(
                        UnlinkEntry(spec.name, dst, f"external -> {raw_target}", st.st_dev, st.st_ino, raw_target)
                    )
            else:
                if _is_repo_owned_target(ctx, raw_target, dst):
                    removable.append(
                        UnlinkEntry(spec.name, dst, f"repo -> {raw_target}", st.st_dev, st.st_ino, raw_target)
                    )
    return removable


def execute_unlink(entry: UnlinkEntry) -> None:
    """Revalidate device, inode, symlink type, and raw target immediately before unlinking."""
    st = os.lstat(str(entry.dst))
    if not stat.S_ISLNK(st.st_mode):
        raise OSError(f"Refusing unlink: {entry.dst} is no longer a symlink")
    if st.st_dev != entry.st_dev or st.st_ino != entry.st_ino:
        raise OSError(f"Refusing unlink: {entry.dst} changed since planning (inode/device mismatch)")
    cur_target = os.readlink(str(entry.dst))
    if cur_target != entry.raw_target:
        raise OSError(f"Refusing unlink: {entry.dst} target changed ({cur_target!r} != {entry.raw_target!r})")
    os.unlink(str(entry.dst))
