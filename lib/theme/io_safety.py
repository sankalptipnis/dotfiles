"""Filesystem safety, atomic writes, advisory locking, and JSONC parsing."""

from __future__ import annotations

import errno
import fcntl
import os
import stat
import tempfile
from pathlib import Path
from typing import Callable, Optional


class ThemeIOError(RuntimeError):
    """Raised when a filesystem safety invariant is violated."""


class ThemeLockError(ThemeIOError):
    """Raised when another theme process holds the advisory lock."""


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _nearest_existing_realpath(path: Path) -> Path:
    cur = path
    while not cur.exists() and not cur.is_symlink():
        nxt = cur.parent
        if nxt == cur:
            break
        cur = nxt
    return Path(os.path.realpath(str(cur)))


def ensure_not_under_repo(path: Path, repo_root: Path) -> None:
    """Refuse any path (or symlinked ancestor) resolving inside `repo_root`."""
    real_repo = Path(os.path.realpath(str(repo_root)))

    # Check lexical resolved path (without following missing tail)
    cand = Path(os.path.realpath(str(path)))
    if cand == real_repo or _is_relative_to(cand, real_repo):
        raise ThemeIOError(f"refusing to write/remove inside repo root: {path}")

    # Also check nearest existing ancestor in case parent dir is a symlink into repo
    anc = _nearest_existing_realpath(path.parent)
    if anc == real_repo or _is_relative_to(anc, real_repo):
        raise ThemeIOError(f"refusing path whose parent resolves inside repo root: {path}")


def assert_not_symlink_or_nonregular(path: Path) -> Optional[os.stat_result]:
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
    allow_repo_path: Optional[Path] = None,
    mode: int = 0o644,
    validator: Optional[Callable[[Path], None]] = None,
) -> bool:
    """Atomically write `data` to `path` with symlink, repo-write, and byte-equality guards.

    Returns True if the file was written, False if already byte-identical.
    """
    if allow_repo_path is not None:
        real_allowed = Path(os.path.realpath(str(allow_repo_path)))
        # Ensure parent is the canonical parent and leaf is not a symlink
        assert_not_symlink_or_nonregular(path)
        real_target = Path(os.path.realpath(str(path.parent))) / path.name
        if real_target != real_allowed:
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
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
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
        self._fd: Optional[int] = None

    def acquire(self) -> None:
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

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def strip_jsonc(text: str) -> str:
    """Strip // comments, /* */ comments, and trailing commas from JSONC text."""
    out: list[str] = []
    n = len(text)
    i = 0
    in_str = False
    escaped = False

    # Pass 1: strip comments while preserving strings
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue

        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                i += 2
                while i < n and text[i] not in ("\n", "\r"):
                    i += 1
                continue
            if nxt == "*":
                i += 2
                while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                    i += 1
                i = min(i + 2, n)
                continue

        out.append(ch)
        i += 1

    no_comments = "".join(out)

    # Pass 2: strip trailing commas before '}' or ']' outside strings
    res: list[str] = []
    m = len(no_comments)
    i = 0
    in_str = False
    escaped = False
    while i < m:
        ch = no_comments[i]
        if in_str:
            res.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue

        if ch == '"':
            in_str = True
            res.append(ch)
            i += 1
            continue

        if ch == ",":
            j = i + 1
            while j < m and no_comments[j] in " \t\r\n":
                j += 1
            if j < m and no_comments[j] in "}]":
                i += 1
                continue

        res.append(ch)
        i += 1

    return "".join(res)
