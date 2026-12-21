"""CLI entrypoint: list, diff, apply, unlink, cleanup, doctor."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from dot.config import (
    ConfigError,
    Context,
    Manifest,
    default_homebrew_prefix,
    detect_arch,
    detect_os,
    load_manifest,
)
from dot.engine import (
    CONFLICT,
    DEFERRED,
    DRIFTED,
    MISSING,
    SKIPPED,
    SYNCED,
    UNTRACKED,
    Change,
    FileLock,
    ModuleHandler,
    RunLogger,
    SudoSession,
    execute_apply,
    has_actionable_drift,
    plan_needs_sudo,
    probe_modules,
    resolve_targets,
    run_cmd,
)
from dot.files import LinksHandler, execute_unlink, plan_unlink
from dot.macos import DefaultsHandler, DockHandler, DutiHandler, SystemHandler, flush_macos_restarts
from dot.packages import (
    BrewHandler,
    LinuxAptHandler,
    LinuxBinsHandler,
    LinuxDesktopHandler,
    LinuxReposHandler,
    MasHandler,
    VscodeExtHandler,
    find_vscode_bin,
    parse_codefile,
    update_all_linux_binaries,
)
from dot.shell import LoginShellHandler


_RUN_ENTRY_RE = re.compile(r"^\d{8}-\d{6}(?:-\d+)?(?:\.log)?$")


def _use_color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _c(text: str, code: str) -> str:
    if not _use_color():
        return text
    return f"\033[{code}m{text}\033[0m"


_GLYPHS = {
    SYNCED: ("✓", "32"),
    MISSING: ("+", "36"),
    DRIFTED: ("~", "33"),
    CONFLICT: ("!", "31"),
    DEFERRED: ("·", "90"),
    UNTRACKED: ("?", "35"),
    SKIPPED: ("-", "90"),
}


def build_handlers() -> Dict[str, ModuleHandler]:
    return {
        "links": LinksHandler(),
        "brew": BrewHandler(),
        "mas": MasHandler(),
        "vscode-ext": VscodeExtHandler(),
        "linux-repos": LinuxReposHandler(),
        "linux-apt": LinuxAptHandler(),
        "linux-bins": LinuxBinsHandler(),
        "linux-desktop": LinuxDesktopHandler(),
        "login-shell": LoginShellHandler(),
        "defaults": DefaultsHandler(),
        "system": SystemHandler(),
        "dock": DockHandler(),
        "duti": DutiHandler(),
    }


def _print_plan(plan: Dict[str, List[Change]], verbose: bool = False, show_patch: bool = False) -> None:
    counts = {k: 0 for k in _GLYPHS}
    for mod_name, changes in plan.items():
        visible = [c for c in changes if verbose or c.status != SYNCED]
        for c in changes:
            counts[c.status] = counts.get(c.status, 0) + 1
        if not visible:
            continue
        print(_c(f"\n[{mod_name}]", "1"))
        for ch in visible:
            glyph, color = _GLYPHS.get(ch.status, ("?", "37"))
            detail = f"  {_c(ch.detail, '90')}" if ch.detail else ""
            print(f"  {_c(glyph, color)} {ch.item}{detail}")
            if show_patch and ch.patch:
                for line in ch.patch.splitlines():
                    print(f"      {line}")

    summary = (
        f"\nSummary: {counts[MISSING]} missing, {counts[DRIFTED]} drifted, "
        f"{counts[CONFLICT]} conflict, {counts[DEFERRED]} deferred, "
        f"{counts[SKIPPED]} skipped, {counts[UNTRACKED]} untracked, {counts[SYNCED]} synced"
    )
    print(_c(summary, "1"))


def _confirm(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        print("Refusing to mutate without an interactive TTY (pass -y for unattended runs).", file=sys.stderr)
        return False
    try:
        ans = input(f"{prompt} [y/N] ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes")


def _cmd_list(ctx: Context, manifest: Manifest) -> int:
    print(_c(f"Current OS: {ctx.current_os} ({ctx.arch})\n", "1"))
    print(_c("Modules:", "1"))
    for name in manifest.module_order:
        spec = manifest.modules[name]
        applies = "yes" if spec.applies_to(ctx.current_os) else f"no ({spec.os})"
        print(f"  {name:<16} [{spec.os:<5}]  applies={applies:<10}  {spec.description}")
    print(_c("\nGroups:", "1"))
    print(f"  {'all':<16} all modules applicable to {ctx.current_os}")
    for gname, members in manifest.groups.items():
        print(f"  {gname:<16} {', '.join(members)}")
    return 0


def _cmd_diff(ctx: Context, manifest: Manifest, targets: Sequence[str], handlers: Dict[str, ModuleHandler]) -> int:
    module_names, dom_filters = resolve_targets(manifest, targets, ctx.current_os)
    ctx.defaults_domain_filters = dom_filters
    plan = probe_modules(ctx, manifest, module_names, handlers)
    _print_plan(plan, verbose=ctx.verbose, show_patch=ctx.patch)
    return 1 if has_actionable_drift(plan) else 0


def _cmd_apply(ctx: Context, manifest: Manifest, targets: Sequence[str], handlers: Dict[str, ModuleHandler]) -> int:
    module_names, dom_filters = resolve_targets(manifest, targets, ctx.current_os)
    ctx.defaults_domain_filters = dom_filters

    with FileLock(ctx.state_dir / "lock"):
        plan = probe_modules(ctx, manifest, module_names, handlers)
        _print_plan(plan, verbose=ctx.verbose, show_patch=ctx.patch)

        actionable = has_actionable_drift(plan)
        deferred_items = [c for chs in plan.values() for c in chs if c.status == DEFERRED]
        if not actionable:
            if deferred_items:
                print(_c("\nPrerequisites missing (no actionable changes to apply):", "31"), file=sys.stderr)
                for ch in deferred_items:
                    print(f"  - [{ch.module}] {ch.detail or ch.item}", file=sys.stderr)
                return 1
            print(_c("Already converged — 0 changes.", "32"))
            return 0

        if not _confirm("Apply these changes?", ctx.assume_yes):
            print("Aborted.")
            return 2

        sudo_session: Optional[SudoSession] = None
        logger = RunLogger(ctx.state_dir, enabled=True)
        ctx.logger = logger

        try:
            if plan_needs_sudo(ctx, manifest, module_names, plan, handlers):
                sudo_session = SudoSession()
                if not sudo_session.prime():
                    print("Error: sudo authentication required and unavailable.", file=sys.stderr)
                    return 1
                ctx.sudo_session = sudo_session

            results, post_drift = execute_apply(
                ctx,
                manifest,
                module_names,
                plan,
                handlers,
                flush_restarts=flush_macos_restarts if ctx.current_os == "macos" else None,
            )

            print(_c("\nApply results:", "1"))
            had_failure = False
            for r in results:
                tag = _c("✓", "32") if r.ok else _c("✗", "31")
                note = " (skipped)" if r.skipped else f" ({r.applied} applied)"
                print(f"  {tag} {r.module}{note}")
                for w in r.warnings:
                    print(f"      {_c('warn:', '33')} {w}")
                for e in r.errors:
                    print(f"      {_c('err:', '31')} {e}")
                if not r.ok and not r.best_effort:
                    had_failure = True

            if sudo_session is not None and sudo_session.refresh_failed:
                print(_c("Warning: background sudo credential refresh failed during run.", "33"))

            if post_drift:
                print(_c("\nPost-apply verification detected remaining drift:", "31"))
                _print_plan(post_drift, verbose=False)
                had_failure = True

            if logger.path:
                print(_c(f"Log: {logger.path}", "90"))
            return 1 if had_failure else 0
        except KeyboardInterrupt:
            logger.write("=== interrupted by SIGINT ===")
            print("\nInterrupted.", file=sys.stderr)
            return 130
        finally:
            if sudo_session is not None:
                sudo_session.close()
            logger.close()


def _cmd_unlink(ctx: Context, manifest: Manifest, targets: Sequence[str]) -> int:
    module_names, _ = resolve_targets(manifest, targets or ["links"], ctx.current_os)
    specs = [manifest.modules[n] for n in module_names]

    with FileLock(ctx.state_dir / "lock"):
        removable = plan_unlink(ctx, specs)
        if not removable:
            print("No repo-owned symlinks to remove.")
            return 0
        print(_c("Symlinks to remove:", "1"))
        for entry in removable:
            print(f"  {_c('-', '31')} [{entry.module}] {entry.dst}  {_c(entry.reason, '90')}")
        if not _confirm("Remove these symlinks?", ctx.assume_yes):
            print("Aborted.")
            return 2

        errors = 0
        for entry in removable:
            try:
                execute_unlink(entry)
            except OSError as exc:
                print(f"Failed to unlink {entry.dst}: {exc}", file=sys.stderr)
                errors += 1
        return 1 if errors else 0


def _collect_cleanup_state_entries(state_dir: Path, keep: int = 5) -> List[Path]:
    """Return old generated backup/log entries safely (rejecting symlinked state subdirs)."""
    old_paths: List[Path] = []
    for sub in ("backups", "logs"):
        d = state_dir / sub
        try:
            st = os.lstat(str(d))
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise RuntimeError(f"Refusing cleanup on symlinked or non-directory state path: {d}")
        candidates: List[Path] = []
        for entry in d.iterdir():
            if not _RUN_ENTRY_RE.match(entry.name):
                continue
            try:
                est = os.lstat(str(entry))
            except OSError:
                continue
            if stat.S_ISLNK(est.st_mode):
                continue
            candidates.append(entry)
        candidates.sort(key=lambda p: os.lstat(str(p)).st_mtime, reverse=True)
        old_paths.extend(candidates[keep:])
    return old_paths


def _cmd_cleanup(ctx: Context, manifest: Manifest, targets: Sequence[str]) -> int:
    valid = ("brew", "vscode-ext", "state")
    if not targets:
        chosen = [t for t in valid if (t != "brew" or ctx.current_os == "macos")]
    else:
        chosen = []
        for t in targets:
            if t in ("apt", "linux-apt", "mas"):
                print(
                    f"Refusing cleanup for {t!r}: ./dot cleanup never removes apt or MAS packages.",
                    file=sys.stderr,
                )
                return 2
            if t not in valid:
                print(f"Unknown cleanup target {t!r}. Valid targets: {', '.join(valid)}", file=sys.stderr)
                return 2
            if t == "brew" and ctx.current_os != "macos":
                continue
            chosen.append(t)

    with FileLock(ctx.state_dir / "lock"):
        actions: List[tuple] = []
        brew_scope_flags = ["--formula", "--cask", "--tap"]

        if "brew" in chosen:
            bf = ctx.repo_file(manifest.modules["brew"])
            prefix = default_homebrew_prefix(ctx.arch)
            brew_bin = ctx.which("brew", extra_dirs=(prefix / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")))
            if brew_bin:
                r = run_cmd(
                    [brew_bin, "bundle", "cleanup", *brew_scope_flags, f"--file={bf}"],
                    ctx,
                    env={"HOMEBREW_NO_AUTO_UPDATE": "1"},
                )
                if r.returncode not in (0, 1):
                    raise RuntimeError(
                        f"brew bundle cleanup preview failed (rc={r.returncode}): {(r.stderr or '').strip()}"
                    )
                lines = [
                    l.strip()
                    for l in (r.stdout or "").splitlines()
                    if l.strip()
                    and not l.startswith("Run `")
                    and not l.startswith("Would ")
                ]
                if lines:
                    actions.append(("brew", brew_bin, bf, lines))

        if "vscode-ext" in chosen:
            code_bin = find_vscode_bin(ctx)
            if code_bin:
                decl = {x.lower() for x in parse_codefile(ctx.repo_file(manifest.modules["vscode-ext"]))}
                r = run_cmd([code_bin, "--list-extensions"], ctx)
                if r.returncode != 0:
                    raise RuntimeError(f"code --list-extensions failed (rc={r.returncode}): {(r.stderr or '').strip()}")
                extras = [x.strip() for x in r.stdout.splitlines() if x.strip() and x.strip().lower() not in decl]
                if extras:
                    actions.append(("vscode-ext", code_bin, None, extras))

        if "state" in chosen:
            old_paths = _collect_cleanup_state_entries(ctx.state_dir, keep=5)
            if old_paths:
                actions.append(("state", None, None, old_paths))

        if not actions:
            print(_c("Nothing to clean up.", "32"))
            return 0

        print(_c("Planned removals:", "1"))
        has_brew = False
        for kind, _, _, items in actions:
            if kind == "brew":
                has_brew = True
            print(_c(f"\n[{kind}]", "1"))
            for item in items:
                print(f"  {_c('-', '31')} {item}")
        if has_brew:
            print(_c("\nNote: `brew bundle cleanup --force` also resets Homebrew's bundle trust store.", "33"))

        if not _confirm("Proceed with cleanup?", ctx.assume_yes):
            print("Aborted.")
            return 2

        sudo_session: Optional[SudoSession] = None
        errors = 0
        try:
            if has_brew:
                sudo_session = SudoSession()
                if not sudo_session.prime():
                    print("Error: sudo authentication required for brew cask cleanup.", file=sys.stderr)
                    return 1

            for kind, binary, bf, items in actions:
                if kind == "brew":
                    r = run_cmd(
                        [binary, "bundle", "cleanup", *brew_scope_flags, f"--file={bf}", "--force"],
                        ctx,
                        capture=False,
                        env={"HOMEBREW_NO_AUTO_UPDATE": "1"},
                    )
                    if r.returncode != 0:
                        errors += 1
                elif kind == "vscode-ext":
                    for ext in items:
                        r = run_cmd([binary, "--uninstall-extension", ext], ctx)
                        if r.returncode != 0:
                            errors += 1
                elif kind == "state":
                    for p in items:
                        try:
                            pst = os.lstat(str(p))
                            if stat.S_ISLNK(pst.st_mode):
                                continue
                            if stat.S_ISDIR(pst.st_mode):
                                shutil.rmtree(str(p))
                            else:
                                p.unlink()
                        except OSError as exc:
                            print(f"Failed removing {p}: {exc}", file=sys.stderr)
                            errors += 1
        except KeyboardInterrupt:
            print("\nInterrupted.", file=sys.stderr)
            return 130
        finally:
            if sudo_session is not None:
                sudo_session.close()
        return 1 if errors else 0


def _cmd_doctor(ctx: Context) -> int:
    warnings = 0

    def ok(msg: str) -> None:
        print(f"  {_c('✓', '32')} {msg}")

    def warn(msg: str) -> None:
        nonlocal warnings
        warnings += 1
        print(f"  {_c('!', '33')} {msg}")

    print(_c("Running ./dot doctor (read-only):", "1"))

    if ctx.current_os == "macos":
        r_clt = run_cmd(["xcode-select", "-p"], ctx)
        if r_clt.returncode == 0:
            dev_dir = r_clt.stdout.strip()
            ok(f"Developer directory: {dev_dir}")
            if "Xcode.app" in dev_dir:
                r_lic = run_cmd(["xcodebuild", "-license", "check"], ctx)
                if r_lic.returncode == 0:
                    ok("Xcode license accepted")
                else:
                    warn("Xcode license not accepted — run `sudo xcodebuild -license accept`")
        else:
            warn("Xcode Command Line Tools missing — run `xcode-select --install`")

        r_fv = run_cmd(["fdesetup", "status"], ctx)
        if r_fv.returncode == 0 and "On" in (r_fv.stdout or ""):
            ok("FileVault is On")
        else:
            warn(f"FileVault status: {(r_fv.stdout or r_fv.stderr or 'unknown').strip()}")

    op_bin = ctx.which("op", extra_dirs=(default_homebrew_prefix(ctx.arch) / "bin", Path("/usr/bin")))
    if op_bin:
        r_op = run_cmd([op_bin, "whoami"], ctx)
        if r_op.returncode == 0:
            ok("1Password CLI (`op`) signed in")
        else:
            warn("1Password CLI (`op`) installed but not signed in")
    else:
        warn("1Password CLI (`op`) not installed")

    legacy_gitconfig = ctx.home / ".gitconfig"
    if legacy_gitconfig.exists() or legacy_gitconfig.is_symlink():
        warn(f"Stale {legacy_gitconfig} exists and shadows ~/.config/git/config")
    else:
        ok("No stale ~/.gitconfig shadowing ~/.config/git/config")

    sudoers_d = Path("/etc/sudoers.d")
    if sudoers_d.is_dir():
        found_nopasswd: List[str] = []
        try:
            for entry in sudoers_d.iterdir():
                if entry.name == "README":
                    continue
                try:
                    txt = entry.read_text(encoding="utf-8", errors="ignore")
                    if "NOPASSWD" in txt:
                        found_nopasswd.append(entry.name)
                except PermissionError:
                    continue
        except PermissionError:
            pass
        if found_nopasswd:
            warn(f"Leftover NOPASSWD sudoers drop-in(s): {', '.join(found_nopasswd)}")
        else:
            ok("No readable leftover NOPASSWD sudoers drop-ins")

    if "GoogleDrive" in str(ctx.repo_root) or "CloudStorage" in str(ctx.repo_root):
        warn(f"Repo appears to be inside cloud storage ({ctx.repo_root}); clone directly to ~/dotfiles")
    else:
        ok(f"Repo path clean: {ctx.repo_root}")

    return 1 if warnings else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="./dot",
        description="Declarative cross-OS dotfiles & machine setup engine.",
    )
    sub = p.add_subparsers(dest="command")

    sub.add_parser("list", help="Show all modules, groups, and OS applicability")

    p_diff = sub.add_parser("diff", help="Read-only drift report")
    p_diff.add_argument("targets", nargs="*", help="Module/group targets (default: all)")
    p_diff.add_argument("-p", "--patch", action="store_true", help="Show unified diff for file conflicts")
    p_diff.add_argument("-v", "--verbose", action="store_true", help="Include synced items")
    p_diff.add_argument("--test", action="store_true", help="Use *.test manifests (VM/CI smoke test)")

    p_apply = sub.add_parser("apply", help="Preview plan -> confirm -> converge -> verify")
    p_apply.add_argument("targets", nargs="*", help="Module/group targets (default: all)")
    p_apply.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt (unattended)")
    p_apply.add_argument("-v", "--verbose", action="store_true", help="Include synced items in plan")
    p_apply.add_argument("-p", "--patch", action="store_true", help="Show unified diff for file conflicts")
    p_apply.add_argument("--test", action="store_true", help="Use *.test manifests (VM/CI smoke test)")

    p_unlink = sub.add_parser("unlink", help="Safely remove repo-owned symlinks")
    p_unlink.add_argument("targets", nargs="*", help="Module/group targets (default: links)")
    p_unlink.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")

    p_clean = sub.add_parser("cleanup", help="Opt-in removal of untracked Brew/VS Code items or old state")
    p_clean.add_argument("targets", nargs="*", help="Subset of: brew, vscode-ext, state")
    p_clean.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")

    sub.add_parser("doctor", help="Fast local read-only health audit")
    sub.add_parser("update-linux-binaries", help="Update standalone Linux GitHub binaries (no-op on macOS)")
    return p


def main(argv: Optional[Sequence[str]] = None, repo_root: Optional[str] = None) -> int:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print("Error: ./dot refuses to run as root (it primes scoped sudo automatically when needed).", file=sys.stderr)
        return 2

    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2

    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
    ctx = Context(
        repo_root=root,
        current_os=detect_os(),
        arch=detect_arch(),
        test_mode=bool(getattr(args, "test", False)),
        verbose=bool(getattr(args, "verbose", False)),
        patch=bool(getattr(args, "patch", False)),
        assume_yes=bool(getattr(args, "yes", False)),
    )

    try:
        if args.command == "update-linux-binaries":
            return update_all_linux_binaries(ctx, root / "linux" / "packages.toml")
        if args.command == "doctor":
            return _cmd_doctor(ctx)

        manifest = load_manifest(root, ctx.current_os)
        handlers = build_handlers()

        if args.command == "list":
            return _cmd_list(ctx, manifest)
        if args.command == "diff":
            return _cmd_diff(ctx, manifest, args.targets, handlers)
        if args.command == "apply":
            return _cmd_apply(ctx, manifest, args.targets, handlers)
        if args.command == "unlink":
            return _cmd_unlink(ctx, manifest, args.targets)
        if args.command == "cleanup":
            return _cmd_cleanup(ctx, manifest, args.targets)
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    return 2
