"""Filesystem safety, atomic writes, advisory locking, and JSONC parsing."""

from __future__ import annotations

import errno
import fcntl
import os
import re
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Self

_JSONC_COMMENT_RE = re.compile(r'("(?:[^"\\]|\\.)*")|//[^\r\n]*|/\*[\s\S]*?\*/')
_JSONC_COMMA_RE = re.compile(r'("(?:[^"\\]|\\.)*")|,(?=\s*[}\]])')


class ThemeIOError(RuntimeError):
    """Raised when a filesystem safety invariant is violated."""


class ThemeLockError(ThemeIOError):
    """Raised when another theme process holds the advisory lock."""


def _is_same_or_under_repo(path: Path, real_repo: Path) -> bool:
    """Return True if `path` or any existing ancestor resolves to/under `real_repo`.

    Checks both lexical ancestors of `path` and resolved ancestors of `realpath(path)`
    via `Path.is_relative_to` and `os.path.samefile` so case-insensitive filesystems
    (macOS APFS), symlinked subdirs, and relative paths cannot bypass the guard.
    """
    real_repo_exists = real_repo.exists()

    def _matches_repo(candidate: Path) -> bool:
        if candidate == real_repo or candidate.is_relative_to(real_repo):
            return True
        if real_repo_exists and candidate.exists():
            try:
                if os.path.samefile(str(candidate), str(real_repo)):
                    return True
            except OSError:
                pass
        return False

    cand = Path(os.path.realpath(str(path)))
    for anc in (cand, *cand.parents):
        if _matches_repo(anc):
            return True

    cur = path if path.is_absolute() else (Path.cwd() / path)
    while True:
        if cur.exists() or cur.is_symlink():
            real_cur = Path(os.path.realpath(str(cur)))
            for anc in (real_cur, *real_cur.parents):
                if _matches_repo(anc):
                    return True
        nxt = cur.parent
        if nxt == cur:
            break
        cur = nxt
    return False


def ensure_not_under_repo(path: Path, repo_root: Path) -> None:
    """Refuse any path (or symlinked / case-aliased ancestor) resolving inside `repo_root`."""
    real_repo = Path(os.path.realpath(str(repo_root)))
    if _is_same_or_under_repo(path, real_repo):
        raise ThemeIOError(f"refusing to write/remove inside repo root: {path}")
    if _is_same_or_under_repo(path.parent, real_repo):
        raise ThemeIOError(f"refusing path whose parent resolves inside repo root: {path}")


def assert_not_symlink_or_nonregular(path: Path) -> os.stat_result | None:
    """Return lstat result if path exists as a regular file, None if absent, else raise."""
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise ThemeIOError(f"refusing symlink at target path: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise ThemeIOError(f"refusing non-regular file at target path: {path}")
    return st


def safe_atomic_write(
    path: Path,
    data: bytes,
    *,
    repo_root: Path,
    allow_repo_path: Path | None = None,
    mode: int = 0o644,
    validator: Callable[[Path], None] | None = None,
) -> bool:
    """Atomically write `data` to `path` with symlink, repo-write, and byte-equality guards.

    Returns True if the file was written, False if already byte-identical.
    """
    if allow_repo_path is not None:
        real_allowed = Path(os.path.realpath(str(allow_repo_path)))
        # Ensure parent is the canonical parent and leaf is not a symlink
        assert_not_symlink_or_nonregular(path)
        real_parent = Path(os.path.realpath(str(path.parent)))
        same_parent = real_parent == real_allowed.parent
        if not same_parent:
            try:
                same_parent = (
                    real_parent.exists()
                    and real_allowed.parent.exists()
                    and os.path.samefile(str(real_parent), str(real_allowed.parent))
                )
            except OSError:
                same_parent = False
        if not (same_parent and path.name == real_allowed.name):
            raise ThemeIOError(f"refusing repo write outside canonical path {allow_repo_path}: {path}")
    else:
        ensure_not_under_repo(path, repo_root)
        assert_not_symlink_or_nonregular(path)

    # Skip write if destination already exists with identical bytes
    if path.exists():
        try:
            existing = path.read_bytes()
        except OSError as exc:
            raise ThemeIOError(f"failed reading existing target {path}: {exc}") from exc
        if existing == data:
            return False

    # Create parent dirs only after safety checks pass
    path.parent.mkdir(parents=True, exist_ok=True)
    if allow_repo_path is None:
        ensure_not_under_repo(path, repo_root)

    fd, tmp_name = tempfile.mkstemp(prefix=".global-theme.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(str(tmp_path), mode)
        if validator is not None:
            validator(tmp_path)
        # Re-check leaf right before atomic swap
        assert_not_symlink_or_nonregular(path)
        os.replace(str(tmp_path), str(path))
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    return True


def safe_unlink(path: Path, *, repo_root: Path) -> bool:
    """Safely unlink a regular non-symlink file outside `repo_root`. Returns True if removed."""
    ensure_not_under_repo(path, repo_root)
    st = assert_not_symlink_or_nonregular(path)
    if st is None:
        return False
    path.unlink()
    return True


class FileLock:
    """Non-blocking advisory lock using O_NOFOLLOW outside repo_root."""

    def __init__(self, lock_path: Path, *, repo_root: Path) -> None:
        self.lock_path = lock_path
        self.repo_root = repo_root
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        ensure_not_under_repo(self.lock_path, self.repo_root)
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        ensure_not_under_repo(self.lock_path, self.repo_root)
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(str(self.lock_path), flags, 0o600)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ThemeIOError(f"refusing symlinked lock file: {self.lock_path}") from exc
            raise ThemeIOError(f"cannot open lock file {self.lock_path}: {exc}") from exc

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ThemeIOError(f"refusing non-regular lock file: {self.lock_path}")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise ThemeLockError(
                f"another theme process is running (lock held: {self.lock_path})"
            ) from exc
        except Exception:
            os.close(fd)
            raise
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            fd = self._fd
            self._fd = None
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def strip_jsonc(text: str) -> str:
    """Strip // comments, /* */ comments, and trailing commas from JSONC text."""
    no_comments = _JSONC_COMMENT_RE.sub(lambda m: m.group(1) or "", text)
    return _JSONC_COMMA_RE.sub(lambda m: m.group(1) or "", no_comments)
