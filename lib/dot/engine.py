"""Core execution engine: Change model, DAG ordering, locking, scoped sudo, and apply loop."""

from __future__ import annotations

import fcntl
import graphlib
import os
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    TypeVar,
)

from dot.config import ConfigError, Context, Manifest, ModuleSpec

if TYPE_CHECKING:
    from typing import Self

# Canonical status values
SYNCED = "synced"
MISSING = "missing"
DRIFTED = "drifted"
CONFLICT = "conflict"
DEFERRED = "deferred"
UNTRACKED = "untracked"
SKIPPED = "skipped"

ACTIONABLE_STATUSES = (MISSING, DRIFTED, CONFLICT)

_T = TypeVar("_T")


@dataclass
class Change:
    module: str
    item: str
    status: str
    detail: str = ""
    patch: str = ""
    requires_sudo: bool = False
    payload: Any = None

    @property
    def actionable(self) -> bool:
        return self.status in ACTIONABLE_STATUSES

    def require_payload(self, expected_type: type[_T]) -> _T:
        if not isinstance(self.payload, expected_type):
            raise TypeError(
                f"Change {self.module}:{self.item} expected payload {expected_type.__name__}, "
                f"got {type(self.payload).__name__}"
            )
        return self.payload


@dataclass
class ModuleResult:
    module: str
    ok: bool
    applied: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    skipped: bool = False
    reprobe_downstream: bool = False


class ModuleHandler:
    """Base protocol for every module implementation."""

    best_effort: bool = False

    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        raise NotImplementedError

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
        raise NotImplementedError


def apply_each(
    spec: ModuleSpec,
    changes: Sequence[Change],
    fn: Callable[[Change], None],
    *,
    reprobe_on_apply: bool = False,
) -> ModuleResult:
    """Run `fn(ch)` across changes, collecting per-item errors."""
    applied = 0
    errors: list[str] = []
    for ch in changes:
        try:
            fn(ch)
            applied += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{ch.item}: {exc}")
    return ModuleResult(
        module=spec.name,
        ok=not errors,
        applied=applied,
        errors=errors,
        reprobe_downstream=(reprobe_on_apply and applied > 0),
    )


def _settle_result(res: ModuleResult, best_effort: bool) -> ModuleResult:
    """Centralized best-effort policy: downgrade errors to warnings and mark ok."""
    if best_effort and res.errors:
        res.warnings.extend(res.errors)
        res.errors.clear()
        res.ok = True
    return res


class RunLogger:
    """Context-managed run logger writing executed commands and exit codes to ~/.local/state/dot/logs/."""

    def __init__(self, state_dir: Path, run_id: str) -> None:
        log_dir = state_dir / "logs"
        state_dir.mkdir(parents=True, exist_ok=True)
        if log_dir.exists() or log_dir.is_symlink():
            lst = os.lstat(str(log_dir))
            if stat.S_ISLNK(lst.st_mode) or not stat.S_ISDIR(lst.st_mode):
                raise OSError(f"Refusing to log into symlinked or non-directory path: {log_dir}")
        else:
            log_dir.mkdir(mode=0o700)
        os.chmod(str(log_dir), 0o700)
        self.path: Path = log_dir / f"{run_id}.log"
        fd = os.open(str(self.path), os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        self._fp = os.fdopen(fd, "a", encoding="utf-8")
        self.write(f"=== dot run {run_id} ===")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is KeyboardInterrupt:
            self.write("=== interrupted by SIGINT ===")
        self.close()

    def write(self, line: str) -> None:
        if self._fp is not None:
            self._fp.write(line.rstrip("\n") + "\n")
            self._fp.flush()

    def log_cmd(self, cmd: Sequence[str], rc: int) -> None:
        self.write(f"[rc={rc}] {' '.join(cmd)}")

    def close(self) -> None:
        if self._fp is not None:
            self._fp.close()
            self._fp = None


class FileLock:
    """Advisory flock on ~/.local/state/dot/lock for mutating commands."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fd: int | None = None

    def __enter__(self) -> Self:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise RuntimeError(
                f"Another ./dot process holds {self.lock_path}; wait for it to finish."
            ) from exc
        self._fd = fd
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None


class SudoSession:
    """Scoped sudo authentication + background keep-alive thread (never prompts mid-run)."""

    def __init__(self, interval: float = 55.0) -> None:
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.refresh_failed = False

    def __enter__(self) -> Self:
        if not self.prime():
            raise RuntimeError("sudo authentication required and unavailable.")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def prime(self) -> bool:
        """Authenticate sudo upfront and start background keep-alive."""
        try:
            if not sys.stdin.isatty():
                res = subprocess.run(
                    ["sudo", "-n", "true"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                res = subprocess.run(["sudo", "-v"], check=False)
        except OSError:
            return False

        if res.returncode != 0:
            return False

        self._stop.clear()
        self._thread = threading.Thread(target=self._keepalive_loop, daemon=True)
        self._thread.start()
        return True

    def _keepalive_loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                res = subprocess.run(
                    ["sudo", "-n", "-v"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
                if res.returncode != 0:
                    self.refresh_failed = True
                    break
            except (OSError, subprocess.SubprocessError):
                self.refresh_failed = True
                break

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


def sudo_cmd(*args: str) -> list[str]:
    """Build a non-interactive post-prime sudo argv list."""
    return ["sudo", "-n", *args]


def run_cmd(
    cmd: Sequence[str],
    ctx: Context | None = None,
    *,
    capture: bool = True,
    text: bool = True,
    env: dict[str, str] | None = None,
    input_data: bytes | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess:
    """Execute a subprocess safely with DEVNULL stdin (unless input_data given) and logging."""
    merged_env = {**os.environ, **env} if env is not None else None
    res = subprocess.run(
        list(cmd),
        input=input_data,
        stdin=subprocess.DEVNULL if input_data is None else None,
        capture_output=capture,
        text=(text and input_data is None),
        env=merged_env,
        check=False,
    )

    if ctx is not None and ctx.logger is not None:
        ctx.logger.log_cmd(cmd, res.returncode)
    if check and res.returncode != 0:
        raw_err = res.stderr.decode("utf-8", errors="replace") if isinstance(res.stderr, bytes) else (res.stderr or "")
        stderr = raw_err.strip()
        suffix = f"\n{stderr}" if stderr else ""
        raise RuntimeError(f"Command failed (rc={res.returncode}): {' '.join(cmd)}{suffix}")
    return res


def sudo_write_bytes(ctx: Context, dst: Path, content: bytes, mode: str = "0644") -> None:
    """Write a root-owned file atomically via a privileged sibling temp file + rename."""
    if not dst.parent.is_dir():
        run_cmd(sudo_cmd("mkdir", "-p", str(dst.parent)), ctx, check=True)
    tmp_template = str(dst.parent / f".{dst.name}.dot-tmp.XXXXXX")
    tmp = run_cmd(sudo_cmd("mktemp", tmp_template), ctx, check=True).stdout.strip()
    if not tmp:
        raise RuntimeError(f"mktemp returned empty path for {dst}")
    done = False
    try:
        run_cmd(sudo_cmd("tee", tmp), ctx, input_data=content, check=True)
        run_cmd(sudo_cmd("chmod", mode, tmp), ctx, check=True)
        run_cmd(sudo_cmd("mv", "-f", tmp, str(dst)), ctx, check=True)
        done = True
    finally:
        if not done:
            run_cmd(sudo_cmd("rm", "-f", tmp), ctx)


def stdout_lines(res: subprocess.CompletedProcess) -> list[str]:
    """Return stripped non-empty lines from a CompletedProcess stdout."""
    raw = res.stdout.decode("utf-8", errors="replace") if isinstance(res.stdout, bytes) else (res.stdout or "")
    return [line.strip() for line in raw.splitlines() if line.strip()]


def resolve_targets(
    manifest: Manifest,
    raw_targets: Sequence[str],
    current_os: str,
) -> tuple[list[str], set[str]]:
    """Expand module/group names + `depends` into topologically ordered module names."""
    domain_filters: set[str] = set()
    selected: dict[str, None] = {}
    tokens = tuple(raw_targets) if raw_targets else ("all",)

    for tok in tokens:
        if tok == "all":
            for name in manifest.module_order:
                spec = manifest.modules[name]
                if spec.applies_to(current_os) and not spec.opt_in:
                    selected[name] = None
        elif tok.startswith("defaults."):
            if "defaults" not in manifest.modules:
                raise ConfigError("Unknown target: 'defaults'")
            if not manifest.modules["defaults"].applies_to(current_os):
                raise ConfigError(
                    f"Target {tok!r} is scoped to {manifest.modules['defaults'].os!r}, not {current_os!r}"
                )
            dom = tok[len("defaults."):]
            if not dom:
                raise ConfigError("Empty domain in 'defaults.' target")
            domain_filters.add(dom)
            selected["defaults"] = None
        elif tok in manifest.groups:
            matched = [m for m in manifest.groups[tok] if manifest.modules[m].applies_to(current_os)]
            if not matched:
                raise ConfigError(f"Group {tok!r} has no modules applicable to {current_os!r}")
            for member in matched:
                selected[member] = None
        elif tok in manifest.modules:
            if not manifest.modules[tok].applies_to(current_os):
                raise ConfigError(
                    f"Module {tok!r} is scoped to {manifest.modules[tok].os!r}, not {current_os!r}"
                )
            selected[tok] = None
        else:
            raise ConfigError(f"Unknown target {tok!r}. Run './dot list' to see valid targets.")

    queue = list(selected.keys())
    while queue:
        cur = queue.pop(0)
        for dep in manifest.modules[cur].depends:
            if manifest.modules[dep].applies_to(current_os) and dep not in selected:
                selected[dep] = None
                queue.append(dep)

    ts: graphlib.TopologicalSorter = graphlib.TopologicalSorter()
    for mod_name in (m for m in manifest.module_order if m in selected):
        spec = manifest.modules[mod_name]
        ts.add(mod_name, *(p for p in (spec.depends + spec.after) if p in selected))

    try:
        resolved = list(ts.static_order())
    except graphlib.CycleError as exc:
        raise ConfigError(f"Dependency cycle in manifest.toml: {exc}") from exc

    return resolved, domain_filters


def probe_modules(
    ctx: Context,
    manifest: Manifest,
    module_names: Sequence[str],
    handlers: dict[str, ModuleHandler],
) -> dict[str, list[Change]]:
    """Read-only probe across all selected modules."""
    return {
        name: handlers[manifest.modules[name].kind].probe(ctx, manifest.modules[name])
        for name in module_names
    }


def has_actionable_drift(plan: dict[str, list[Change]]) -> bool:
    return any(c.actionable for changes in plan.values() for c in changes)


def plan_sudo_need(
    plan: dict[str, list[Change]],
    manifest: Manifest,
    handlers: dict[str, ModuleHandler],
) -> tuple[bool, bool]:
    """Return (required_sudo, optional_only_sudo) so best-effort items never block unprivileged work."""
    req = False
    opt = False
    for mod, chs in plan.items():
        spec = manifest.modules[mod]
        is_opt = handlers[spec.kind].best_effort
        has_predecessor_in_plan = any(p in plan for p in (spec.depends + spec.after))
        for c in chs:
            if not c.requires_sudo:
                continue
            if is_opt:
                if c.actionable or (c.status == DEFERRED and has_predecessor_in_plan):
                    opt = True
            elif c.actionable or (c.status == DEFERRED and has_predecessor_in_plan):
                req = True
    return req, (opt and not req)


def _preserve_approved_identities(initial: Sequence[Change], reprobed: Sequence[Change]) -> list[Change]:
    """Keep originally approved symlink/file identities across mid-run re-probes (prevents TOCTOU drift)."""
    approved = {
        c.item: c
        for c in initial
        if hasattr(c.payload, "symlink_id") or hasattr(c.payload, "conflict_id")
    }
    return [approved.get(ch.item, ch) for ch in reprobed]


def execute_apply(
    ctx: Context,
    manifest: Manifest,
    module_names: Sequence[str],
    initial_plan: dict[str, list[Change]],
    handlers: dict[str, ModuleHandler],
    *,
    flush_restarts: Callable[[Context], None] | None = None,
) -> tuple[list[ModuleResult], dict[str, list[Change]]]:
    """Execute an approved plan with mid-run re-probing, dependency skipping, and post-apply verification."""
    results: list[ModuleResult] = []
    failed_modules: set[str] = set()
    dirty_downstream = False
    applied_modules: list[str] = []

    for name in module_names:
        spec = manifest.modules[name]
        handler = handlers[spec.kind]

        blocked_by = [d for d in spec.depends if d in failed_modules]
        if blocked_by:
            results.append(
                ModuleResult(
                    module=name,
                    ok=False,
                    skipped=True,
                    errors=[f"Skipped because dependency failed: {', '.join(blocked_by)}"],
                )
            )
            failed_modules.add(name)
            continue

        if dirty_downstream:
            try:
                changes = _preserve_approved_identities(initial_plan.get(name, []), handler.probe(ctx, spec))
            except Exception as exc:  # noqa: BLE001
                res = _settle_result(
                    ModuleResult(module=name, ok=False, errors=[f"mid-run re-probe failed: {exc}"]),
                    handler.best_effort,
                )
                results.append(res)
                if not res.ok:
                    failed_modules.add(name)
                continue
        else:
            changes = initial_plan.get(name, [])

        actionable = [c for c in changes if c.actionable]
        deferred = [c for c in changes if c.status == DEFERRED]

        if not actionable:
            if deferred:
                details = "; ".join(dict.fromkeys(c.detail for c in deferred if c.detail))
                msg = details or f"Prerequisite missing for module {name!r}"
                res = _settle_result(
                    ModuleResult(module=name, ok=False, skipped=handler.best_effort, errors=[msg]),
                    handler.best_effort,
                )
                results.append(res)
                if not res.ok:
                    failed_modules.add(name)
            else:
                results.append(ModuleResult(module=name, ok=True, applied=0))
            continue

        try:
            res = handler.apply(ctx, spec, actionable)
        except Exception as exc:  # noqa: BLE001
            res = ModuleResult(module=name, ok=False, errors=[str(exc)])

        res = _settle_result(res, handler.best_effort)
        results.append(res)
        if res.reprobe_downstream:
            dirty_downstream = True
        if not res.ok:
            failed_modules.add(name)
        elif not handler.best_effort:
            applied_modules.append(name)

    if flush_restarts is not None and ctx.pending_restarts:
        flush_restarts(ctx)

    post_drift: dict[str, list[Change]] = {}
    for name in applied_modules:
        spec = manifest.modules[name]
        handler = handlers[spec.kind]
        try:
            recheck = [c for c in handler.probe(ctx, spec) if c.actionable or c.status == DEFERRED]
        except Exception as exc:  # noqa: BLE001
            recheck = [
                Change(
                    module=name,
                    item="<verification-probe>",
                    status=DRIFTED,
                    detail=f"post-apply probe failed: {exc}",
                )
            ]
        if recheck:
            post_drift[name] = recheck

    return results, post_drift
