"""Core execution engine: Change model, DAG ordering, locking, scoped sudo, and apply loop."""

from __future__ import annotations

import datetime
import fcntl
import graphlib
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from dot.config import ConfigError, Context, Manifest, ModuleSpec


# Canonical status values
SYNCED = "synced"
MISSING = "missing"
DRIFTED = "drifted"
CONFLICT = "conflict"
DEFERRED = "deferred"
UNTRACKED = "untracked"
SKIPPED = "skipped"

ACTIONABLE_STATUSES = (MISSING, DRIFTED, CONFLICT)


@dataclass
class Change:
    module: str
    item: str
    status: str
    detail: str = ""
    patch: str = ""
    requires_sudo: bool = False
    meta: Dict[str, object] = field(default_factory=dict)

    @property
    def actionable(self) -> bool:
        return self.status in ACTIONABLE_STATUSES


@dataclass
class ModuleResult:
    module: str
    ok: bool
    applied: int = 0
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    skipped: bool = False
    best_effort: bool = False
    reprobe_downstream: bool = False


class ModuleHandler:
    """Base protocol for every module implementation."""

    best_effort: bool = False

    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        raise NotImplementedError

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        raise NotImplementedError

    def may_need_sudo(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> bool:
        return any(c.requires_sudo for c in changes if c.actionable or c.status == DEFERRED)


class RunLogger:
    """Records executed commands and exit codes to ~/.local/state/dot/logs/."""

    def __init__(self, state_dir: Path, enabled: bool = True) -> None:
        self.enabled = enabled
        self.path: Optional[Path] = None
        self._fp = None
        if enabled:
            log_dir = state_dir / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            self.path = log_dir / f"{stamp}-{os.getpid()}.log"
            self._fp = open(self.path, "a", encoding="utf-8")
            self.write(f"=== dot run started at {stamp} ===")

    def write(self, line: str) -> None:
        if self._fp is not None:
            self._fp.write(line.rstrip("\n") + "\n")
            self._fp.flush()

    def log_cmd(self, cmd: Sequence[str], rc: int, note: str = "") -> None:
        suffix = f" ({note})" if note else ""
        self.write(f"[rc={rc}] {' '.join(cmd)}{suffix}")

    def close(self) -> None:
        if self._fp is not None:
            self._fp.close()
            self._fp = None


class FileLock:
    """Advisory flock on ~/.local/state/dot/lock for mutating commands."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fd: Optional[int] = None

    def __enter__(self) -> "FileLock":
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
        self._thread: Optional[threading.Thread] = None
        self.refresh_failed = False
        self.active = False

    def prime(self) -> bool:
        """Authenticate sudo upfront and start background keep-alive."""
        try:
            if not sys.stdin.isatty():
                res = subprocess.run(
                    ["sudo", "-n", "true"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                res = subprocess.run(["sudo", "-v"])
        except OSError:
            return False

        if res.returncode != 0:
            return False

        self.active = True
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
        self.active = False


def run_cmd(
    cmd: Sequence[str],
    ctx: Optional[Context] = None,
    *,
    capture: bool = True,
    env: Optional[Dict[str, str]] = None,
    input_data: Optional[bytes] = None,
    check: bool = False,
) -> subprocess.CompletedProcess:
    """Execute a subprocess safely with DEVNULL stdin (unless input_data given) and logging."""
    merged_env = None
    if env is not None:
        merged_env = os.environ.copy()
        merged_env.update(env)

    kwargs: Dict[str, object] = {
        "env": merged_env,
        "check": False,
    }
    if input_data is not None:
        kwargs["input"] = input_data
    else:
        kwargs["stdin"] = subprocess.DEVNULL

    if capture:
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
        if input_data is None:
            kwargs["text"] = True
    res = subprocess.run(list(cmd), **kwargs)  # type: ignore[arg-type]
    if ctx is not None and ctx.logger is not None:
        ctx.logger.log_cmd(cmd, res.returncode)
    if check and res.returncode != 0:
        stderr = res.stderr.decode("utf-8", errors="replace") if isinstance(res.stderr, bytes) else (res.stderr or "")
        raise RuntimeError(f"Command failed (rc={res.returncode}): {' '.join(cmd)}\n{stderr.strip()}")
    return res


def resolve_targets(
    manifest: Manifest,
    raw_targets: Sequence[str],
    current_os: str,
) -> Tuple[List[str], Set[str]]:
    """Expand module/group names + `depends` into topologically ordered module names.

    Also handles optional `defaults.<domain>` sub-targeting.
    """
    domain_filters: Set[str] = set()
    selected: List[str] = []

    if not raw_targets or (len(raw_targets) == 1 and raw_targets[0] == "all"):
        for name in manifest.module_order:
            if manifest.modules[name].applies_to(current_os):
                selected.append(name)
    else:
        for tok in raw_targets:
            if tok == "all":
                for name in manifest.module_order:
                    if manifest.modules[name].applies_to(current_os) and name not in selected:
                        selected.append(name)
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
                if "defaults" not in selected:
                    selected.append("defaults")
            elif tok in manifest.groups:
                for member in manifest.groups[tok]:
                    if manifest.modules[member].applies_to(current_os) and member not in selected:
                        selected.append(member)
            elif tok in manifest.modules:
                if not manifest.modules[tok].applies_to(current_os):
                    raise ConfigError(
                        f"Module {tok!r} is scoped to {manifest.modules[tok].os!r}, not {current_os!r}"
                    )
                if tok not in selected:
                    selected.append(tok)
            else:
                raise ConfigError(f"Unknown target {tok!r}. Run './dot list' to see valid targets.")

    # Pull in transitive `depends`
    selected_set = set(selected)
    queue = list(selected)
    while queue:
        cur = queue.pop(0)
        for dep in manifest.modules[cur].depends:
            if manifest.modules[dep].applies_to(current_os) and dep not in selected_set:
                selected_set.add(dep)
                queue.append(dep)

    # Topological sort using both `depends` and ordering-only `after` (for selected modules)
    ts: graphlib.TopologicalSorter = graphlib.TopologicalSorter()
    ordered_candidates = [m for m in manifest.module_order if m in selected_set]
    for mod_name in ordered_candidates:
        spec = manifest.modules[mod_name]
        preds = [p for p in (spec.depends + spec.after) if p in selected_set]
        ts.add(mod_name, *preds)

    try:
        resolved = list(ts.static_order())
    except graphlib.CycleError as exc:
        raise ConfigError(f"Dependency cycle in manifest.toml: {exc}") from exc

    return resolved, domain_filters


def probe_modules(
    ctx: Context,
    manifest: Manifest,
    module_names: Sequence[str],
    handlers: Dict[str, ModuleHandler],
) -> Dict[str, List[Change]]:
    """Read-only probe across all selected modules."""
    results: Dict[str, List[Change]] = {}
    for name in module_names:
        spec = manifest.modules[name]
        handler = handlers[spec.kind]
        results[name] = handler.probe(ctx, spec)
    return results


def has_actionable_drift(plan: Dict[str, List[Change]]) -> bool:
    return any(c.actionable for changes in plan.values() for c in changes)


def plan_needs_sudo(
    ctx: Context,
    manifest: Manifest,
    module_names: Sequence[str],
    plan: Dict[str, List[Change]],
    handlers: Dict[str, ModuleHandler],
) -> bool:
    for name in module_names:
        spec = manifest.modules[name]
        handler = handlers[spec.kind]
        if handler.may_need_sudo(ctx, spec, plan.get(name, [])):
            return True
    return False


def execute_apply(
    ctx: Context,
    manifest: Manifest,
    module_names: Sequence[str],
    initial_plan: Dict[str, List[Change]],
    handlers: Dict[str, ModuleHandler],
    *,
    flush_restarts: Optional[Callable[[Context], None]] = None,
) -> Tuple[List[ModuleResult], Dict[str, List[Change]]]:
    """Execute an approved plan with mid-run re-probing, dependency skipping, and post-apply verification."""
    results: List[ModuleResult] = []
    failed_modules: set = set()
    dirty_downstream = False
    applied_modules: List[str] = []

    for name in module_names:
        spec = manifest.modules[name]
        handler = handlers[spec.kind]

        # Skip if a required `depends` predecessor failed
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

        # Re-probe if an earlier module installed tools/apps (e.g. brew, mas, linux-apt)
        if dirty_downstream:
            try:
                changes = handler.probe(ctx, spec)
            except Exception as exc:
                results.append(
                    ModuleResult(
                        module=name,
                        ok=False,
                        errors=[f"mid-run re-probe failed: {exc}"],
                        best_effort=handler.best_effort,
                    )
                )
                if not handler.best_effort:
                    failed_modules.add(name)
                continue
        else:
            changes = initial_plan.get(name, [])

        actionable = [c for c in changes if c.actionable]
        deferred = [c for c in changes if c.status == DEFERRED]

        if not actionable:
            if deferred:
                results.append(
                    ModuleResult(
                        module=name,
                        ok=False,
                        errors=[deferred[0].detail or f"Prerequisite missing for module {name!r}"],
                    )
                )
                failed_modules.add(name)
            else:
                results.append(ModuleResult(module=name, ok=True, applied=0))
            continue

        try:
            res = handler.apply(ctx, spec, actionable)
        except Exception as exc:
            res = ModuleResult(module=name, ok=False, errors=[str(exc)], best_effort=handler.best_effort)

        results.append(res)
        if res.reprobe_downstream:
            dirty_downstream = True
        if res.ok or res.best_effort:
            if not res.best_effort:
                applied_modules.append(name)
        else:
            failed_modules.add(name)

    if flush_restarts is not None and ctx.pending_restarts:
        flush_restarts(ctx)

    # Post-apply verification: re-probe non-best-effort modules that were applied
    post_drift: Dict[str, List[Change]] = {}
    for name in applied_modules:
        spec = manifest.modules[name]
        handler = handlers[spec.kind]
        try:
            recheck = [c for c in handler.probe(ctx, spec) if c.actionable]
        except Exception as exc:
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
