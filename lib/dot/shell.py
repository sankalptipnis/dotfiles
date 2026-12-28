"""Login shell management (account DB check via pwd/dscl/getent, /etc/shells registration, chsh/usermod)."""

from __future__ import annotations

import os
import pwd
from dataclasses import dataclass
from pathlib import Path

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
    sudo_cmd,
    sudo_write_bytes,
)


@dataclass(frozen=True)
class _EtcShellsAction:
    target: str


@dataclass(frozen=True)
class _ChshAction:
    user: str
    target: str


def desired_login_shell(ctx: Context) -> Path:
    if ctx.current_os == "macos":
        return default_homebrew_prefix(ctx.arch) / "bin" / "bash"
    return Path("/bin/bash")


def current_username() -> str:
    """Resolve invoking account username from UID database (never trusting $USER/$LOGNAME)."""
    return pwd.getpwuid(os.getuid()).pw_name


def current_account_shell(ctx: Context, user: str) -> str | None:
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
    def probe(self, ctx: Context, spec: ModuleSpec) -> list[Change]:
        target = desired_login_shell(ctx)
        if not _is_bash5(ctx, target):
            hint = "run './dot apply brew' first" if ctx.current_os == "macos" else "install bash 5"
            return [
                Change(
                    spec.name,
                    "login-shell",
                    DEFERRED,
                    detail=f"deferred until {target} (Bash 5) is installed; {hint}",
                    requires_sudo=True,
                )
            ]

        changes: list[Change] = []
        etc_shells = Path("/etc/shells")
        shell_lines = (
            [line.strip() for line in etc_shells.read_text(encoding="utf-8").splitlines()]
            if etc_shells.is_file()
            else []
        )
        if str(target) in shell_lines:
            changes.append(Change(spec.name, "/etc/shells", SYNCED, detail=str(target)))
        else:
            changes.append(
                Change(
                    spec.name,
                    "/etc/shells",
                    MISSING,
                    detail=f"add {target}",
                    requires_sudo=True,
                    payload=_EtcShellsAction(target=str(target)),
                )
            )

        user = current_username()
        cur = current_account_shell(ctx, user)
        if cur is None:
            raise RuntimeError(f"Failed to query configured login shell for account {user!r}")
        if cur == str(target):
            changes.append(Change(spec.name, f"user-shell:{user}", SYNCED, detail=str(target)))
        else:
            changes.append(
                Change(
                    spec.name,
                    f"user-shell:{user}",
                    DRIFTED,
                    detail=f"{cur} -> {target}",
                    requires_sudo=True,
                    payload=_ChshAction(user=user, target=str(target)),
                )
            )
        return changes

    def apply(self, ctx: Context, spec: ModuleSpec, changes: list[Change]) -> ModuleResult:
        applied = 0
        errors: list[str] = []
        etc_shells_failed = False

        for ch in changes:
            try:
                if isinstance(ch.payload, _EtcShellsAction):
                    etc_shells = Path("/etc/shells")
                    existing = etc_shells.read_text(encoding="utf-8") if etc_shells.is_file() else ""
                    existing_lines = [line.strip() for line in existing.splitlines()]
                    if ch.payload.target not in existing_lines:
                        prefix_nl = "\n" if (existing and not existing.endswith("\n")) else ""
                        new_content = existing + prefix_nl + ch.payload.target + "\n"
                        sudo_write_bytes(ctx, etc_shells, new_content.encode("utf-8"), mode="0644")
                    applied += 1
                elif isinstance(ch.payload, _ChshAction):
                    if etc_shells_failed:
                        errors.append("Skipped shell change because /etc/shells registration failed")
                        continue
                    cmd = (
                        sudo_cmd("chsh", "-s", ch.payload.target, ch.payload.user)
                        if ctx.current_os == "macos"
                        else sudo_cmd("usermod", "-s", ch.payload.target, ch.payload.user)
                    )
                    run_cmd(cmd, ctx, check=True)
                    applied += 1
                else:
                    raise TypeError(f"Unexpected payload in login-shell: {type(ch.payload).__name__}")
            except (OSError, RuntimeError, TypeError) as exc:
                if isinstance(ch.payload, _EtcShellsAction):
                    etc_shells_failed = True
                errors.append(f"{ch.item}: {exc}")
        return ModuleResult(module=spec.name, ok=not errors, applied=applied, errors=errors)
