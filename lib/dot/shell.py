"""Login shell management (account DB check via pwd/dscl/getent, /etc/shells registration, chsh/usermod)."""

from __future__ import annotations

import os
import pwd
from pathlib import Path
from typing import List, Optional

from dot.config import Context, ModuleSpec, default_homebrew_prefix
from dot.engine import (
    DEFERRED,
    DRIFTED,
    MISSING,
    SYNCED,
    Change,
    ModuleHandler,
    ModuleResult,
    run_cmd,
)


def desired_login_shell(ctx: Context) -> Path:
    if ctx.current_os == "macos":
        return default_homebrew_prefix(ctx.arch) / "bin" / "bash"
    return Path("/bin/bash")


def current_username() -> str:
    """Resolve invoking account username from UID database (never trusting $USER/$LOGNAME)."""
    return pwd.getpwuid(os.getuid()).pw_name


def current_account_shell(ctx: Context, user: str) -> Optional[str]:
    """Query the user's configured login shell from the OS account DB (never $SHELL)."""
    if ctx.current_os == "macos":
        res = run_cmd(["dscl", ".", "-read", f"/Users/{user}", "UserShell"], ctx)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if line.startswith("UserShell:"):
                    return line.split(":", 1)[1].strip()
    else:
        res = run_cmd(["getent", "passwd", user], ctx)
        if res.returncode == 0 and res.stdout.strip():
            parts = res.stdout.strip().splitlines()[0].split(":")
            if len(parts) >= 7:
                return parts[6]
    return None


def _is_bash5(ctx: Context, shell_path: Path) -> bool:
    if not shell_path.is_file():
        return False
    res = run_cmd([str(shell_path), "-c", 'echo "${BASH_VERSINFO[0]}"'], ctx)
    return res.returncode == 0 and res.stdout.strip().isdigit() and int(res.stdout.strip()) >= 5


class LoginShellHandler(ModuleHandler):
    def probe(self, ctx: Context, spec: ModuleSpec) -> List[Change]:
        target = desired_login_shell(ctx)
        if not target.is_file() or not _is_bash5(ctx, target):
            hint = "run './dot apply brew' first" if ctx.current_os == "macos" else "install bash 5"
            return [
                Change(
                    module=spec.name,
                    item="login-shell",
                    status=DEFERRED,
                    detail=f"deferred until {target} (Bash 5) is installed; {hint}",
                    requires_sudo=True,
                )
            ]

        changes: List[Change] = []
        etc_shells = Path("/etc/shells")
        shell_lines = (
            [l.strip() for l in etc_shells.read_text(encoding="utf-8").splitlines()]
            if etc_shells.is_file()
            else []
        )
        if str(target) in shell_lines:
            changes.append(Change(module=spec.name, item="/etc/shells", status=SYNCED, detail=str(target)))
        else:
            changes.append(
                Change(
                    module=spec.name,
                    item="/etc/shells",
                    status=MISSING,
                    detail=f"add {target}",
                    requires_sudo=True,
                    meta={"kind": "etc_shells", "target": str(target)},
                )
            )

        user = current_username()
        cur = current_account_shell(ctx, user)
        if cur is None:
            raise RuntimeError(f"Failed to query configured login shell for account {user!r}")
        if cur == str(target):
            changes.append(Change(module=spec.name, item=f"user-shell:{user}", status=SYNCED, detail=str(target)))
        else:
            changes.append(
                Change(
                    module=spec.name,
                    item=f"user-shell:{user}",
                    status=DRIFTED,
                    detail=f"{cur} -> {target}",
                    requires_sudo=True,
                    meta={"kind": "chsh", "user": user, "target": str(target)},
                )
            )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: List[Change]) -> ModuleResult:
        applied = 0
        errors: List[str] = []
        etc_shells_failed = False

        for ch in changes:
            kind = ch.meta.get("kind")
            try:
                if kind == "etc_shells":
                    target = str(ch.meta["target"])
                    etc_shells = Path("/etc/shells")
                    prefix_nl = ""
                    if etc_shells.is_file():
                        raw = etc_shells.read_bytes()
                        if raw and not raw.endswith(b"\n"):
                            prefix_nl = "\n"
                    run_cmd(
                        ["sudo", "-n", "tee", "-a", "/etc/shells"],
                        ctx,
                        input_data=(prefix_nl + target + "\n").encode("utf-8"),
                        check=True,
                    )
                    applied += 1
                elif kind == "chsh":
                    if etc_shells_failed:
                        errors.append("Skipped shell change because /etc/shells registration failed")
                        continue
                    user = str(ch.meta["user"])
                    target = str(ch.meta["target"])
                    if ctx.current_os == "macos":
                        run_cmd(["sudo", "-n", "chsh", "-s", target, user], ctx, check=True)
                    else:
                        run_cmd(["sudo", "-n", "usermod", "-s", target, user], ctx, check=True)
                    applied += 1
            except Exception as exc:
                if kind == "etc_shells":
                    etc_shells_failed = True
                errors.append(f"{ch.item}: {exc}")
        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)
