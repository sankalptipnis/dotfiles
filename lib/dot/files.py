"""Symlink engine: file, dir, external links, atomic backups with EXDEV rollback, --patch, unlink."""

from __future__ import annotations

import datetime
import difflib
import errno
import os
import shutil
from pathlib import Path
from typing import List, Optional, Tuple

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


def _backup_destination(ctx: Context, dst: Path, backup_stamp: str) -> Path:
    """Move a conflicting real file/dir into ~/.local/state/dot/backups/<stamp>/."""
    try:
        rel = dst.relative_to(ctx.home)
    except ValueError:
        rel = Path(str(dst).lstrip("/"))

    backup_path = ctx.state_dir / "backups" / backup_stamp / rel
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
    """Best-effort rollback if symlink creation fails after moving a backup."""
    if backup_path.exists() or backup_path.is_symlink():
        try:
            os.rename(str(backup_path), str(dst))
        except OSError as exc:
            if exc.errno == errno.EXDEV:
                shutil.move(str(backup_path), str(dst))
            else:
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

            # Verify repo source exists for non-external links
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

            if os.path.islink(str(dst)):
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
                    # Also check parent dir_mode if declared
                    if link.dir_mode is not None and dst.parent.exists():
                        cur_mode = os.stat(str(dst.parent)).st_mode & 0o777
                        if cur_mode != link.dir_mode:
                            changes.append(
                                Change(
                                    module=spec.name,
                                    item=link.dst,
                                    status=DRIFTED,
                                    detail=f"parent chmod {oct(cur_mode)} -> {oct(link.dir_mode)}",
                                    meta={"link": link, "desired": desired, "dst": dst, "chmod_only": True},
                                )
                            )
                            continue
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
                # Real file or directory conflict
                kind_str = "directory" if os.path.isdir(str(dst)) else "file"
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
        backup_stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")

        for ch in changes:
            link: LinkSpec = ch.meta["link"]  # type: ignore[assignment]
            desired: Path = ch.meta["desired"]  # type: ignore[assignment]
            dst: Path = ch.meta["dst"]  # type: ignore[assignment]

            try:
                if not dst.parent.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                if link.dir_mode is not None:
                    os.chmod(str(dst.parent), link.dir_mode)

                if ch.meta.get("chmod_only"):
                    applied += 1
                    continue

                backup_path: Optional[Path] = None
                if ch.status == CONFLICT:
                    backup_path = _backup_destination(ctx, dst, backup_stamp)
                    if ctx.logger:
                        ctx.logger.write(f"[backup] {dst} -> {backup_path}")
                elif ch.status == DRIFTED and os.path.islink(str(dst)):
                    os.unlink(str(dst))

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


def plan_unlink(ctx: Context, specs: List[ModuleSpec]) -> List[Tuple[str, Path, str]]:
    """Return list of (module_name, dst_path, reason) for symlinks safely owned by this repo."""
    removable: List[Tuple[str, Path, str]] = []
    for spec in specs:
        if spec.kind != "links":
            continue
        for link in spec.links:
            if link.os != "both" and link.os != ctx.current_os:
                continue
            dst = ctx.expand(link.dst)
            if not os.path.islink(str(dst)):
                continue
            raw_target = os.readlink(str(dst))
            desired = _resolve_target(ctx, link)
            if link.mode == "external":
                if raw_target == str(desired):
                    removable.append((spec.name, dst, f"external -> {raw_target}"))
            else:
                if _is_repo_owned_target(ctx, raw_target, dst):
                    removable.append((spec.name, dst, f"repo -> {raw_target}"))
    return removable
