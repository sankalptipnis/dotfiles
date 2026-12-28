"""Opt-in cleanup planners and executors (`./dot cleanup [brew | vscode-ext | state]`)."""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from dot.config import Context, Manifest
from dot.engine import UNTRACKED, run_cmd
from dot.packages import (
    BREW_ENV,
    VscodeExtHandler,
    find_vscode_bin,
    parse_brew_cleanup_preview,
)

_RUN_ENTRY_RE = re.compile(r"^\d{8}-\d{6}(?:-\d+)?(?:\.log)?$")
_BREW_CLEANUP_SCOPE = ("--formula", "--cask", "--tap")


@dataclass(frozen=True)
class CleanupAction:
    kind: str
    items: tuple[str, ...]
    run: Callable[[], int]
    needs_sudo: bool = False
    note: str = ""


@dataclass(frozen=True)
class _StateEntry:
    parent: Path
    path: Path
    st_dev: int
    st_ino: int
    is_dir: bool


def _verify_real_dir(path: Path) -> None:
    st = os.lstat(str(path))
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f"Refusing cleanup on symlinked or non-directory state path: {path}")


def collect_cleanup_state_entries(state_dir: Path, keep: int = 5) -> list[_StateEntry]:
    """Return old generated backup/log entries with identity snapshots (rejecting symlinked state dirs)."""
    old_entries: list[_StateEntry] = []
    for sub in ("backups", "logs"):
        d = state_dir / sub
        if not d.exists() and not d.is_symlink():
            continue
        _verify_real_dir(d)
        found: list[tuple[float, _StateEntry]] = []
        for entry in d.iterdir():
            if not _RUN_ENTRY_RE.match(entry.name):
                continue
            try:
                est = os.lstat(str(entry))
            except OSError:
                continue
            if stat.S_ISLNK(est.st_mode):
                continue
            found.append(
                (
                    est.st_mtime,
                    _StateEntry(
                        parent=d,
                        path=entry,
                        st_dev=est.st_dev,
                        st_ino=est.st_ino,
                        is_dir=stat.S_ISDIR(est.st_mode),
                    ),
                )
            )
        found.sort(key=lambda pair: pair[0], reverse=True)
        old_entries.extend(item for _, item in found[keep:])
    return old_entries


def plan_brew_cleanup(ctx: Context, manifest: Manifest) -> CleanupAction | None:
    bf = ctx.repo_file(manifest.modules["brew"])
    brew_bin = ctx.which_brew_tool("brew")
    if not brew_bin:
        return None
    res = run_cmd([brew_bin, "bundle", "cleanup", *_BREW_CLEANUP_SCOPE, f"--file={bf}"], ctx, env=BREW_ENV)
    stdout = res.stdout or ""
    if res.returncode not in (0, 1) or (res.returncode == 1 and not stdout.strip()):
        raise RuntimeError(
            f"brew bundle cleanup preview failed (rc={res.returncode}): {(res.stderr or '').strip()}"
        )
    items = parse_brew_cleanup_preview(stdout)
    if not items:
        return None

    def _run() -> int:
        r = run_cmd(
            [brew_bin, "bundle", "cleanup", *_BREW_CLEANUP_SCOPE, f"--file={bf}", "--force"],
            ctx,
            capture=False,
            env=BREW_ENV,
        )
        return 0 if r.returncode == 0 else 1

    return CleanupAction(
        kind="brew",
        items=tuple(items),
        run=_run,
        needs_sudo=True,
        note="`brew bundle cleanup --force` also resets Homebrew's bundle trust store.",
    )


def plan_vscode_cleanup(ctx: Context, manifest: Manifest) -> CleanupAction | None:
    code_bin = find_vscode_bin(ctx)
    if not code_bin:
        return None
    changes = VscodeExtHandler().probe(ctx, manifest.modules["vscode-ext"])
    extras = [c.item for c in changes if c.status == UNTRACKED]
    if not extras:
        return None

    def _run() -> int:
        pending = list(extras)
        last_errors: dict[str, str] = {}
        while pending:
            next_pending: list[str] = []
            progressed = False
            for ext in pending:
                r = run_cmd([code_bin, "--uninstall-extension", ext], ctx)
                if r.returncode == 0:
                    progressed = True
                    last_errors.pop(ext, None)
                    continue
                detail = (r.stderr or r.stdout or f"rc={r.returncode}").strip()
                if "is not installed" in detail.lower():
                    progressed = True
                    last_errors.pop(ext, None)
                    continue
                next_pending.append(ext)
                last_errors[ext] = detail
            if not progressed:
                for ext in next_pending:
                    print(f"Failed uninstalling {ext}: {last_errors[ext]}", file=sys.stderr)
                return len(next_pending)
            pending = next_pending
        return 0

    return CleanupAction(kind="vscode-ext", items=tuple(extras), run=_run)


def _rmtree_safe(path: Path) -> None:
    def _onexc(func: Callable, target: str, _exc: BaseException) -> None:
        if not os.path.islink(target):
            os.chmod(target, 0o700)
        parent = os.path.dirname(target)
        if parent and not os.path.islink(parent):
            os.chmod(parent, 0o700)
        func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(str(path), onexc=_onexc)
    else:
        shutil.rmtree(str(path), onerror=lambda f, p, _ei: _onexc(f, p, OSError()))


def plan_state_cleanup(ctx: Context, keep: int = 5) -> CleanupAction | None:
    entries = collect_cleanup_state_entries(ctx.state_dir, keep=keep)
    if not entries:
        return None

    def _run() -> int:
        errors = 0
        for entry in entries:
            try:
                _verify_real_dir(entry.parent)
                pst = os.lstat(str(entry.path))
                if stat.S_ISLNK(pst.st_mode):
                    continue
                if pst.st_dev != entry.st_dev or pst.st_ino != entry.st_ino:
                    raise OSError(f"Refusing delete: {entry.path} changed since planning")
                if entry.is_dir and stat.S_ISDIR(pst.st_mode):
                    _rmtree_safe(entry.path)
                elif not entry.is_dir and not stat.S_ISDIR(pst.st_mode):
                    entry.path.unlink()
            except (OSError, RuntimeError) as exc:
                print(f"Failed removing {entry.path}: {exc}", file=sys.stderr)
                errors += 1
        return errors

    return CleanupAction(kind="state", items=tuple(str(e.path) for e in entries), run=_run)


def plan_cleanup(ctx: Context, manifest: Manifest, chosen: Sequence[str]) -> list[CleanupAction]:
    planners: dict[str, Callable[[Context, Manifest], CleanupAction | None]] = {
        "brew": plan_brew_cleanup,
        "vscode-ext": plan_vscode_cleanup,
        "state": lambda c, _m: plan_state_cleanup(c),
    }
    return [act for name in chosen if (act := planners[name](ctx, manifest)) is not None]
