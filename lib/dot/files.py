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

from dot.config import ConfigError, Context, LinkSpec, ModuleSpec
from dot.engine import (
    CONFLICT,
    DRIFTED,
    MISSING,
    SYNCED,
    Change,
    ModuleHandler,
    ModuleResult,
    apply_each,
)


@dataclass(frozen=True)
class SymlinkIdentity:
    st_dev: int
    st_ino: int
    raw_target: str


@dataclass(frozen=True)
class FileIdentity:
    st_dev: int
    st_ino: int
    is_dir: bool


@dataclass(frozen=True)
class _LinkAction:
    link: LinkSpec
    desired: Path
    dst: Path
    chmod_only: bool = False
    symlink_id: Optional[SymlinkIdentity] = None
    conflict_id: Optional[FileIdentity] = None


@dataclass(frozen=True)
class UnlinkEntry:
    module: str
    dst: Path
    reason: str
    identity: SymlinkIdentity


def conflict_detail(kind: str, target_display: str) -> str:
    """Format a two-line conflict detail with aligned arrows."""
    existing = f"existing {kind}"
    return f"{existing} -> will be backed up\n{'new link':<{len(existing)}} -> {target_display}"


def _resolve_target(ctx: Context, link: LinkSpec) -> Path:
    if link.mode == "external":
        return ctx.expand(link.src)
    return (ctx.repo_root / link.src).resolve()


def _is_repo_owned_target(ctx: Context, target_raw: str, dst: Path) -> bool:
    resolved_target = Path(target_raw)
    resolved_target = (dst.parent / resolved_target).resolve() if not resolved_target.is_absolute() else resolved_target.resolve()
    try:
        resolved_target.relative_to(ctx.repo_root.resolve())
        return True
    except ValueError:
        return False


def _move_exdev_safe(src: Path, dst: Path) -> None:
    try:
        os.rename(str(src), str(dst))
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            shutil.move(str(src), str(dst))
        else:
            raise


def _verify_symlink_identity(dst: Path, expected: SymlinkIdentity, verb: str) -> None:
    """Revalidate device, inode, symlink type, and raw target immediately before mutation."""
    st = os.lstat(str(dst))
    if not stat.S_ISLNK(st.st_mode):
        raise OSError(f"Refusing {verb}: {dst} is no longer a symlink")
    if st.st_dev != expected.st_dev or st.st_ino != expected.st_ino:
        raise OSError(f"Refusing {verb}: {dst} changed since planning (inode/device mismatch)")
    cur_target = os.readlink(str(dst))
    if cur_target != expected.raw_target:
        raise OSError(f"Refusing {verb}: {dst} target changed ({cur_target!r} != {expected.raw_target!r})")


def _verify_conflict_identity(dst: Path, expected: FileIdentity) -> None:
    """Revalidate device, inode, and real file/dir type before backing up a conflict."""
    st = os.lstat(str(dst))
    if stat.S_ISLNK(st.st_mode):
        raise OSError(f"Refusing backup: {dst} changed from real file/dir to symlink")
    if st.st_dev != expected.st_dev or st.st_ino != expected.st_ino or stat.S_ISDIR(st.st_mode) != expected.is_dir:
        raise OSError(f"Refusing backup: {dst} changed since planning (inode/device mismatch)")


def _ensure_parent_dir(ctx: Context, parent: Path, dir_mode: Optional[int]) -> None:
    """Ensure parent directory exists and apply exact `dir_mode` without a brief 0755 window."""
    if dir_mode is None:
        parent.mkdir(parents=True, exist_ok=True)
        return

    if not parent.exists() and not parent.is_symlink():
        parent.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkdir(str(parent), dir_mode)
        except FileExistsError:
            pass

    pst = os.lstat(str(parent))
    if stat.S_ISLNK(pst.st_mode) or not stat.S_ISDIR(pst.st_mode):
        raise OSError(f"Refusing to chmod non-directory or symlink parent: {parent}")
    os.chmod(str(parent), dir_mode)
    if ctx.logger:
        ctx.logger.write(f"[chmod] {parent} {oct(dir_mode)}")


def _unified_diff(src: Path, dst: Path) -> str:
    if not src.is_file() or not dst.is_file():
        return ""
    try:
        dst_lines = dst.read_text(encoding="utf-8").splitlines()
        src_lines = src.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return "(binary or unreadable file — diff omitted)"
    return "\n".join(
        difflib.unified_diff(dst_lines, src_lines, fromfile=str(dst), tofile=str(src), lineterm="")
    )


def planned_backup_path(ctx: Context, dst: Path) -> Path:
    """Return the exact backup path `backup_destination()` will target for `dst`."""
    try:
        rel = dst.relative_to(ctx.home)
    except ValueError:
        rel = Path(str(dst).lstrip("/"))
    return ctx.state_dir / "backups" / ctx.run_id / rel


def backup_destination(ctx: Context, dst: Path) -> Path:
    """Move a conflicting real file/dir into a unique 0700 backup directory."""
    backups_root = ctx.state_dir / "backups"
    backups_root.parent.mkdir(parents=True, exist_ok=True)
    if backups_root.exists() or backups_root.is_symlink():
        bst = os.lstat(str(backups_root))
        if stat.S_ISLNK(bst.st_mode) or not stat.S_ISDIR(bst.st_mode):
            raise OSError(f"Refusing backup into symlinked or non-directory path: {backups_root}")
    else:
        backups_root.mkdir(mode=0o700)
    os.chmod(str(backups_root), 0o700)

    run_dir = backups_root / ctx.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(str(run_dir), 0o700)

    backup_path = planned_backup_path(ctx, dst)
    if backup_path.exists() or backup_path.is_symlink():
        idx = 1
        while True:
            cand = backup_path.with_name(f"{backup_path.name}.{idx}")
            if not cand.exists() and not cand.is_symlink():
                backup_path = cand
                break
            idx += 1

    backup_path.parent.mkdir(parents=True, exist_ok=True)
    _move_exdev_safe(dst, backup_path)
    return backup_path


def _restore_backup(backup_path: Path, dst: Path) -> None:
    """Restore backup only when dst is still vacant; never clobber a newly created file."""
    try:
        os.lstat(str(dst))
        return
    except FileNotFoundError:
        pass
    if backup_path.exists() or backup_path.is_symlink():
        _move_exdev_safe(backup_path, dst)


def _atomic_replace_symlink(desired: Path, dst: Path, *, expected: SymlinkIdentity) -> None:
    """Atomically swap an existing symlink at dst using a sibling temp link + os.replace."""
    _verify_symlink_identity(dst, expected, "symlink replacement")

    tmp_link = dst.parent / f".{dst.name}.dot-link-{os.getpid()}"
    idx = 0
    while tmp_link.exists() or tmp_link.is_symlink():
        idx += 1
        tmp_link = dst.parent / f".{dst.name}.dot-link-{os.getpid()}-{idx}"

    os.symlink(str(desired), str(tmp_link))
    replaced = False
    try:
        _verify_symlink_identity(dst, expected, "symlink replacement")
        os.replace(str(tmp_link), str(dst))
        replaced = True
    finally:
        if not replaced:
            try:
                os.unlink(str(tmp_link))
            except OSError:
                pass


def install_symlink(
    ctx: Context,
    desired: Path,
    dst: Path,
    *,
    expected_status: str,
    dir_mode: Optional[int] = None,
    expected_symlink: Optional[SymlinkIdentity] = None,
    expected_conflict: Optional[FileIdentity] = None,
) -> None:
    """Install/replace a symlink strictly honoring the planned destination state."""
    _ensure_parent_dir(ctx, dst.parent, dir_mode)

    if expected_status == MISSING:
        os.symlink(str(desired), str(dst))
    elif expected_status == DRIFTED:
        if expected_symlink is None:
            raise OSError(f"Refusing symlink replacement for {dst}: missing planned symlink identity")
        _atomic_replace_symlink(desired, dst, expected=expected_symlink)
    elif expected_status == CONFLICT:
        if expected_conflict is None:
            raise OSError(f"Refusing backup for {dst}: missing planned conflict identity")
        _verify_conflict_identity(dst, expected_conflict)
        backup_path = backup_destination(ctx, dst)
        if ctx.logger:
            ctx.logger.write(f"[backup] {dst} -> {backup_path}")
        try:
            os.symlink(str(desired), str(dst))
        except OSError:
            _restore_backup(backup_path, dst)
            raise
    else:
        raise ValueError(f"Unsupported expected_status for install_symlink: {expected_status!r}")

    if ctx.logger:
        ctx.logger.write(f"[symlink] {dst} -> {desired}")


class LinksHandler(ModuleHandler):
    """Handles all symlink modules (`file`, `dir`, `external`)."""

    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        changes: List[Change] = []
        for link in spec.links:
            desired = _resolve_target(ctx, link)
            dst = ctx.expand(link.dst)

            if link.mode != "external":
                if not desired.exists():
                    raise RuntimeError(f"Manifest source missing in repo: {desired}")
                if link.mode == "dir" and not desired.is_dir():
                    raise ConfigError(f"[{spec.name}] link mode='dir' requires directory source: {desired}")
                if link.mode == "file" and not desired.is_file():
                    raise ConfigError(f"[{spec.name}] link mode='file' requires file source: {desired}")

            try:
                st = os.lstat(str(dst))
            except FileNotFoundError:
                changes.append(
                    Change(
                        spec.name,
                        link.dst,
                        MISSING,
                        detail=f"-> {ctx.short_path(desired)}",
                        payload=_LinkAction(link=link, desired=desired, dst=dst),
                    )
                )
                continue
            except NotADirectoryError as exc:
                raise RuntimeError(f"Parent path component of {dst} is not a directory: {exc}") from exc

            if stat.S_ISLNK(st.st_mode):
                raw_current = os.readlink(str(dst))
                ident = SymlinkIdentity(st.st_dev, st.st_ino, raw_current)
                if link.mode == "external":
                    matches = raw_current == str(desired)
                else:
                    cur_path = Path(raw_current)
                    cur_path = (dst.parent / cur_path).resolve() if not cur_path.is_absolute() else cur_path.resolve()
                    matches = cur_path == desired

                if matches:
                    if link.dir_mode is not None:
                        try:
                            pst = os.lstat(str(dst.parent))
                            if stat.S_ISDIR(pst.st_mode) and (pst.st_mode & 0o777) != link.dir_mode:
                                changes.append(
                                    Change(
                                        spec.name,
                                        link.dst,
                                        DRIFTED,
                                        detail=f"parent chmod {oct(pst.st_mode & 0o777)} -> {oct(link.dir_mode)}",
                                        payload=_LinkAction(link=link, desired=desired, dst=dst, chmod_only=True),
                                    )
                                )
                                continue
                        except OSError:
                            pass
                    changes.append(
                        Change(
                            spec.name,
                            link.dst,
                            SYNCED,
                            detail=f"-> {ctx.short_path(desired)}",
                            payload=_LinkAction(link=link, desired=desired, dst=dst),
                        )
                    )
                else:
                    changes.append(
                        Change(
                            spec.name,
                            link.dst,
                            DRIFTED,
                            detail=f"symlink {raw_current} -> {ctx.short_path(desired)}",
                            payload=_LinkAction(link=link, desired=desired, dst=dst, symlink_id=ident),
                        )
                    )
            else:
                is_dir = stat.S_ISDIR(st.st_mode)
                kind_str = "directory" if is_dir else "file"
                patch_text = _unified_diff(desired, dst) if (ctx.patch and link.mode == "file" and not is_dir) else ""
                conflict_id = FileIdentity(st.st_dev, st.st_ino, is_dir)
                changes.append(
                    Change(
                        spec.name,
                        link.dst,
                        CONFLICT,
                        detail=conflict_detail(kind_str, ctx.short_path(desired)),
                        patch=patch_text,
                        payload=_LinkAction(link=link, desired=desired, dst=dst, conflict_id=conflict_id),
                    )
                )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        def _apply_one(ch: Change) -> None:
            act = ch.require_payload(_LinkAction)
            if act.chmod_only:
                _ensure_parent_dir(ctx, act.dst.parent, act.link.dir_mode)
                return
            install_symlink(
                ctx,
                act.desired,
                act.dst,
                expected_status=ch.status,
                dir_mode=act.link.dir_mode,
                expected_symlink=act.symlink_id,
                expected_conflict=act.conflict_id,
            )

        return apply_each(spec, changes, _apply_one)


def plan_unlink(ctx: Context, specs: List[ModuleSpec]) -> List[UnlinkEntry]:
    """Return ownership-verified symlink entries safe to unlink."""
    removable: List[UnlinkEntry] = []
    for spec in specs:
        if spec.kind != "links":
            continue
        for link in spec.links:
            dst = ctx.expand(link.dst)
            try:
                st = os.lstat(str(dst))
            except OSError:
                continue
            if not stat.S_ISLNK(st.st_mode):
                continue
            raw_target = os.readlink(str(dst))
            desired = _resolve_target(ctx, link)
            ident = SymlinkIdentity(st.st_dev, st.st_ino, raw_target)
            if link.mode == "external":
                if raw_target == str(desired):
                    removable.append(UnlinkEntry(spec.name, dst, f"external -> {raw_target}", ident))
            elif _is_repo_owned_target(ctx, raw_target, dst):
                removable.append(UnlinkEntry(spec.name, dst, f"repo -> {raw_target}", ident))
    return removable


def execute_unlink(entry: UnlinkEntry) -> None:
    """Revalidate device, inode, symlink type, and raw target immediately before unlinking."""
    _verify_symlink_identity(entry.dst, entry.identity, "unlink")
    os.unlink(str(entry.dst))
