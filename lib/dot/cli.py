"""CLI entrypoint: list, diff, apply, unlink, cleanup, doctor."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from dot.cleanup import plan_cleanup
from dot.config import (
    ConfigError,
    Context,
    Manifest,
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
    plan_sudo_need,
    probe_modules,
    resolve_targets,
    run_cmd,
)
from dot.files import LinksHandler, execute_unlink, plan_unlink
from dot.linux import LinuxAptHandler, LinuxDesktopHandler, LinuxReposHandler
from dot.macos import (
    DefaultsHandler,
    DockHandler,
    DutiHandler,
    SystemHandler,
    flush_macos_restarts,
)
from dot.packages import BrewHandler, MasHandler, VscodeExtHandler
from dot.releases import LinuxBinsHandler, update_all_linux_binaries
from dot.shell import LoginShellHandler

_GLYPHS = {
    SYNCED: ("✓", "32"),
    MISSING: ("+", "36"),
    DRIFTED: ("~", "33"),
    CONFLICT: ("!", "31"),
    DEFERRED: ("·", "90"),
    UNTRACKED: ("?", "35"),
    SKIPPED: ("-", "90"),
}


def _c(text: str, code: str) -> str:
    if not (sys.stdout.isatty() and os.environ.get("NO_COLOR") is None and os.environ.get("TERM") != "dumb"):
        return text
    return f"\033[{code}m{text}\033[0m"


def build_handlers() -> dict[str, ModuleHandler]:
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


def _print_plan(plan: dict[str, list[Change]], verbose: bool = False, show_patch: bool = False) -> None:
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
            if ch.detail:
                lines = ch.detail.splitlines()
                print(f"  {_c(glyph, color)} {ch.item}  {_c(lines[0], '90')}")
                pad = " " * (len(ch.item) + 6)
                for extra in lines[1:]:
                    print(f"{pad}{_c(extra, '90')}")
            else:
                print(f"  {_c(glyph, color)} {ch.item}")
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


def _plan_targets(
    ctx: Context,
    manifest: Manifest,
    targets: Sequence[str],
    handlers: dict[str, ModuleHandler],
) -> tuple[list[str], dict[str, list[Change]]]:
    module_names, dom_filters = resolve_targets(manifest, targets, ctx.current_os)
    ctx.defaults_domain_filters = dom_filters
    return module_names, probe_modules(ctx, manifest, module_names, handlers)


def _cmd_list(ctx: Context, manifest: Manifest) -> int:
    print(_c(f"Current OS: {ctx.current_os} ({ctx.arch})\n", "1"))
    print(_c("Modules:", "1"))
    for name in manifest.module_order:
        spec = manifest.modules[name]
        if not spec.applies_to(ctx.current_os):
            applies = f"no ({spec.os})"
        elif spec.opt_in:
            applies = "opt-in"
        else:
            applies = "yes"
        print(f"  {name:<16} [{spec.os:<5}]  applies={applies:<10}  {spec.description}")
    print(_c("\nGroups:", "1"))
    print(f"  {'all':<16} all modules applicable to {ctx.current_os}")
    for gname, members in manifest.groups.items():
        print(f"  {gname:<16} {', '.join(members)}")
    return 0


def _cmd_diff(ctx: Context, manifest: Manifest, targets: Sequence[str], handlers: dict[str, ModuleHandler]) -> int:
    _, plan = _plan_targets(ctx, manifest, targets, handlers)
    _print_plan(plan, verbose=ctx.verbose, show_patch=ctx.patch)
    return 1 if has_actionable_drift(plan) else 0


def _cmd_apply(ctx: Context, manifest: Manifest, targets: Sequence[str], handlers: dict[str, ModuleHandler]) -> int:
    with FileLock(ctx.state_dir / "lock"):
        module_names, plan = _plan_targets(ctx, manifest, targets, handlers)
        _print_plan(plan, verbose=ctx.verbose, show_patch=ctx.patch)

        if not has_actionable_drift(plan):
            req_deferred: list[Change] = []
            opt_deferred: list[Change] = []
            for mod_name, chs in plan.items():
                is_opt = handlers[manifest.modules[mod_name].kind].best_effort
                for ch in chs:
                    if ch.status == DEFERRED:
                        (opt_deferred if is_opt else req_deferred).append(ch)
            for ch in opt_deferred:
                print(_c(f"Warning: [{ch.module}] {ch.detail or ch.item}", "33"))
            if req_deferred:
                print(_c("\nPrerequisites missing (no actionable changes to apply):", "31"), file=sys.stderr)
                for ch in req_deferred:
                    print(f"  - [{ch.module}] {ch.detail or ch.item}", file=sys.stderr)
                return 1
            print(_c("Already converged — 0 changes.", "32"))
            return 0

        if not _confirm("Apply these changes?", ctx.assume_yes):
            print("Aborted.")
            return 2

        with contextlib.ExitStack() as stack:
            logger = stack.enter_context(RunLogger(ctx.state_dir, ctx.run_id))
            ctx.logger = logger
            stack.callback(setattr, ctx, "logger", None)

            sudo_session: SudoSession | None = None
            req_sudo, opt_only_sudo = plan_sudo_need(plan, manifest, handlers)
            if req_sudo:
                sudo_session = stack.enter_context(SudoSession())
            elif opt_only_sudo:
                cand = SudoSession()
                if cand.prime():
                    sudo_session = cand
                    stack.callback(cand.close)
                else:
                    print(
                        _c("Warning: sudo unavailable; best-effort privileged items may fail.", "33"),
                        file=sys.stderr,
                    )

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
                if not r.ok:
                    tag = _c("✗", "31")
                elif r.warnings:
                    tag = _c("!", "33")
                else:
                    tag = _c("✓", "32")
                note = " (skipped)" if r.skipped else f" ({r.applied} applied)"
                print(f"  {tag} {r.module}{note}")
                for w in r.warnings:
                    print(f"      {_c('warn:', '33')} {w}")
                for e in r.errors:
                    print(f"      {_c('err:', '31')} {e}")
                if not r.ok:
                    had_failure = True

            if sudo_session is not None and sudo_session.refresh_failed:
                print(_c("Warning: background sudo credential refresh failed during run.", "33"))

            if post_drift:
                print(_c("\nPost-apply verification detected remaining drift:", "31"))
                _print_plan(post_drift, verbose=False)
                had_failure = True

            print(_c(f"Log: {logger.path}", "90"))
            return 1 if had_failure else 0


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
                print(
                    f"Refusing cleanup for 'brew': Homebrew cleanup is macOS-only (current OS is {ctx.current_os!r}).",
                    file=sys.stderr,
                )
                return 2
            chosen.append(t)
        chosen = list(dict.fromkeys(chosen))

    with FileLock(ctx.state_dir / "lock"):
        actions = plan_cleanup(ctx, manifest, chosen)
        if not actions:
            print(_c("Nothing to clean up.", "32"))
            return 0

        print(_c("Planned removals:", "1"))
        for act in actions:
            print(_c(f"\n[{act.kind}]", "1"))
            for item in act.items:
                print(f"  {_c('-', '31')} {item}")
            if act.note:
                print(_c(f"\nNote: {act.note}", "33"))

        if not _confirm("Proceed with cleanup?", ctx.assume_yes):
            print("Aborted.")
            return 2

        with contextlib.ExitStack() as stack:
            if any(a.needs_sudo for a in actions):
                stack.enter_context(SudoSession())
            errors = sum(act.run() for act in actions)
        return 1 if errors else 0


def _cmd_doctor(ctx: Context) -> int:
    warnings = 0

    def ok(msg: str) -> None:
        print(f"  {_c('✓', '32')} {msg}")

    def info(msg: str) -> None:
        print(f"  {_c('!', '33')} {msg}")

    def warn(msg: str) -> None:
        nonlocal warnings
        warnings += 1
        print(f"  {_c('!', '31')} {msg}")

    def check(passed: bool, good: str, bad: str) -> None:
        if passed:
            ok(good)
        else:
            warn(bad)

    print(_c("Running ./dot doctor (read-only):", "1"))

    if ctx.current_os == "macos":
        r_clt = run_cmd(["xcode-select", "-p"], ctx)
        if r_clt.returncode == 0:
            dev_dir = r_clt.stdout.strip()
            ok(f"Developer directory: {dev_dir}")
            if "Xcode.app" in dev_dir:
                check(
                    run_cmd(["xcodebuild", "-license", "check"], ctx).returncode == 0,
                    "Xcode license accepted",
                    "Xcode license not accepted — run `sudo xcodebuild -license accept`",
                )
        else:
            warn("Xcode Command Line Tools missing — run `xcode-select --install`")

        r_fv = run_cmd(["fdesetup", "status"], ctx)
        check(
            r_fv.returncode == 0 and "On" in (r_fv.stdout or ""),
            "FileVault is On",
            f"FileVault status: {(r_fv.stdout or r_fv.stderr or 'unknown').strip()}",
        )

    legacy_gitconfig = ctx.home / ".gitconfig"
    check(
        not (legacy_gitconfig.exists() or legacy_gitconfig.is_symlink()),
        "No stale ~/.gitconfig shadowing ~/.config/git/config",
        f"Stale {legacy_gitconfig} exists and shadows ~/.config/git/config",
    )

    sudoers_d = Path("/etc/sudoers.d")
    if sudoers_d.is_dir():
        found_nopasswd: list[str] = []
        dir_unreadable = False
        unreadable_count = 0
        try:
            entries = list(sudoers_d.iterdir())
        except OSError:
            entries = []
            dir_unreadable = True
        for entry in entries:
            if entry.name == "README":
                continue
            try:
                content = entry.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                unreadable_count += 1
                continue
            active_lines = [ln for ln in content.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
            if any("NOPASSWD" in ln for ln in active_lines):
                found_nopasswd.append(entry.name)
        if found_nopasswd:
            warn(f"Leftover NOPASSWD sudoers drop-in(s): {', '.join(found_nopasswd)}")
        elif dir_unreadable:
            info(f"{sudoers_d} is not readable without sudo; skipped NOPASSWD check")
        elif unreadable_count:
            info(f"No readable NOPASSWD sudoers drop-ins ({unreadable_count} root-only file(s) not inspected)")
        else:
            ok("No leftover NOPASSWD sudoers drop-ins")

    cloud_markers = ("GoogleDrive", "CloudStorage", "Mobile Documents", "Dropbox")
    check(
        not any(marker in str(ctx.repo_root) for marker in cloud_markers),
        f"Repo path clean: {ctx.repo_root}",
        f"Repo appears to be inside cloud storage ({ctx.repo_root}); clone directly to ~/dotfiles",
    )

    op_bin = ctx.which("op", extra_dirs=(*ctx.homebrew_bin_dirs(), Path("/usr/bin")))
    if op_bin:
        if run_cmd([op_bin, "whoami"], ctx).returncode == 0:
            ok("1Password CLI (`op`) signed in")
        else:
            info("1Password CLI (`op`) installed but not signed in (optional — used for diskless secrets)")
    else:
        info("1Password CLI (`op`) not installed (optional — used for diskless secrets)")

    return 1 if warnings else 0


def _add_plan_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("targets", nargs="*", help="Module/group targets (default: all)")
    subparser.add_argument("-p", "--patch", action="store_true", help="Show unified diff for file conflicts")
    subparser.add_argument("-v", "--verbose", action="store_true", help="Include synced items")
    subparser.add_argument("--test", action="store_true", help="Use *.test manifests (VM/CI smoke test)")


def _wrap_tokens(
    tokens: Sequence[tuple[str, str]],
    *,
    indent: str,
    max_width: int = 80,
    sep_plain: str = ", ",
    sep_styled: str | None = None,
) -> list[str]:
    """Wrap `(plain, styled)` items at `max_width` visible characters with hanging indent."""
    sep = sep_plain if sep_styled is None else sep_styled
    lines: list[str] = []
    cur_parts: list[str] = []
    cur_len = len(indent)
    for plain, styled in tokens:
        add_len = len(plain) + (len(sep_plain) if cur_parts else 0)
        if cur_parts and cur_len + add_len > max_width:
            lines.append(indent + sep.join(cur_parts) + sep.rstrip())
            cur_parts = [styled]
            cur_len = len(indent) + len(plain)
        else:
            cur_parts.append(styled)
            cur_len += add_len
    if cur_parts:
        lines.append(indent + sep.join(cur_parts))
    return lines


def _format_main_help(root: Path, current_os: str) -> str:
    def _row(left: str, right: str, *, width: int = 30, color: str = "36") -> str:
        return f"  {_c(f'{left:<{width}}', color)} {_c(right, '90')}"

    lines = [
        _c("Usage:", "1"),
        f"  {_c('dot', '1')} {_c('<command>', '36')} {_c('[targets...]', '36')} {_c('[flags]', '33')}",
        "",
        _c("Declarative cross-OS (macOS & Ubuntu) dotfiles, packages & machine setup engine.", "90"),
        "",
        _c("Commands:", "1"),
        _row("doctor", "Fast local read-only health audit (CLT, FileVault, sudoers, op)"),
        _row("list", "Show all modules, groups & OS applicability"),
        _row("diff [targets...]", "Preview symlink, package & OS drift (read-only)"),
        _row("apply [targets...]", "Preview plan -> confirm -> converge -> verify"),
        _row("unlink [targets...]", "Safely remove repo-owned symlinks (default: links)"),
        _row("cleanup [targets...]", "Opt-in: remove untracked brew/vscode-ext items or old state"),
    ]
    if current_os == "linux":
        lines.append(_row("update-linux-binaries", "Update standalone Linux GitHub release binaries"))

    lines.extend(
        [
            "",
            _c("Flags:", "1"),
            _row("-p, --patch", "(`diff`, `apply`) Show unified diff for file conflicts", color="33"),
            _row("-v, --verbose", "(`diff`, `apply`) Include already-synced items", color="33"),
            _row("-y, --yes", "(`apply`, `unlink`, `cleanup`) Skip confirmation prompt", color="33"),
            _row("--test", "(`diff`, `apply`) Use *.test manifests (VM/CI smoke test)", color="33"),
            _row("-h, --help", "Show help (use `dot <command> -h` for command details)", color="33"),
        ]
    )

    try:
        manifest = load_manifest(root, current_os)
    except ConfigError:
        manifest = None

    if manifest is not None:
        lines.extend(["", _c(f"Targets ({current_os}):", "1")])
        all_label = f"{'all':<10}"
        lines.append(f"  {_c(all_label, '36')} {_c('All applicable modules for this OS (default)', '90')}")
        for gname, members in manifest.groups.items():
            applicable = [m for m in members if m in manifest.modules and manifest.modules[m].applies_to(current_os)]
            if not applicable:
                continue
            wrapped = _wrap_tokens(
                [(m, _c(m, "90")) for m in applicable],
                indent=" " * 13,
                max_width=84,
                sep_plain=", ",
                sep_styled=_c(", ", "90"),
            )
            first_rest = wrapped[0].lstrip()
            lines.append(f"  {_c(f'{gname:<10}', '36')} {first_rest}")
            lines.extend(wrapped[1:])

        mod_tokens: list[tuple[str, str]] = []
        for name in manifest.module_order:
            spec = manifest.modules[name]
            if not spec.applies_to(current_os):
                continue
            if spec.opt_in:
                mod_tokens.append((f"{name} (opt-in)", f"{_c(name, '36')} {_c('(opt-in)', '90')}"))
            else:
                mod_tokens.append((name, _c(name, "36")))
        lines.append("")
        lines.append(f"  {_c('Or any individual module:', '90')}")
        lines.extend(
            _wrap_tokens(
                mod_tokens,
                indent="  ",
                max_width=84,
                sep_plain=", ",
                sep_styled=_c(", ", "90"),
            )
        )

    lines.extend(
        [
            "",
            _c("Quick Health Check:", "1"),
            _row("dot doctor", "Host & security health (CLT, FileVault, sudoers, op)", color="32"),
            _row("dot diff", "Check all symlinks, packages & OS settings for drift", color="32"),
            _row("theme status", "Check all 7 theme targets (run `theme` to switch)", color="32"),
            _row("up diff", "Check outdated packages (run `up quick` to upgrade)", color="32"),
            "",
            _c("Examples:", "1"),
            _row("dot list", "Show all modules, groups & OS applicability", color="32"),
            _row("dot diff links", "Preview symlink drift only (read-only)", color="32"),
            _row("dot diff -p", "Show unified diffs for file conflicts", color="32"),
            _row("dot apply", "Converge all applicable modules (with confirmation)", color="32"),
            _row("dot apply links", "Apply symlink modules only", color="32"),
            _row("dot apply duti", "Opt-in (macOS): apply default file handlers", color="32"),
            _row("dot cleanup", "Opt-in: remove untracked Brew/VS Code items or old logs", color="32"),
            _row("dot unlink", "Safely remove repo-owned symlinks", color="32"),
        ]
    )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dot",
        description="Declarative cross-OS (macOS & Ubuntu) dotfiles, packages, and machine setup engine.",
    )
    sub = p.add_subparsers(dest="command", title="commands", metavar="<command>")

    sub.add_parser("list", help="Show all modules, groups, and OS applicability")

    _add_plan_args(sub.add_parser("diff", help="Read-only drift report"))

    p_apply = sub.add_parser("apply", help="Preview plan -> confirm -> converge -> verify")
    _add_plan_args(p_apply)
    p_apply.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt (unattended)")

    p_unlink = sub.add_parser("unlink", help="Safely remove repo-owned symlinks")
    p_unlink.add_argument("targets", nargs="*", help="Module/group targets (default: links)")
    p_unlink.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")

    p_clean = sub.add_parser("cleanup", help="Opt-in removal of untracked Brew/VS Code items or old state")
    p_clean.add_argument("targets", nargs="*", help="Subset of: brew, vscode-ext, state")
    p_clean.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")

    sub.add_parser("doctor", help="Fast local read-only health audit")
    sub.add_parser("update-linux-binaries", help="Update standalone Linux GitHub binaries (no-op on macOS)")
    return p


def main(argv: Sequence[str] | None = None, repo_root: str | None = None) -> int:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print("Error: dot refuses to run as root (it primes scoped sudo automatically when needed).", file=sys.stderr)
        return 2

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
    current_os = detect_os()
    if not raw_argv or raw_argv in (["-h"], ["--help"]):
        print(_format_main_help(root, current_os))
        return 0

    parser = build_parser()
    args = parser.parse_args(raw_argv)
    if not args.command:
        print(_format_main_help(root, current_os))
        return 0

    ctx = Context(
        repo_root=root,
        current_os=current_os,
        arch=detect_arch(),
        test_mode=bool(getattr(args, "test", False)),
        verbose=bool(getattr(args, "verbose", False)),
        patch=bool(getattr(args, "patch", False)),
        assume_yes=bool(getattr(args, "yes", False)),
    )

    try:
        if args.command == "update-linux-binaries":
            manifest = load_manifest(root, ctx.current_os)
            if "linux-bins" not in manifest.modules:
                raise ConfigError("manifest.toml: missing required [modules.linux-bins] entry")
            return update_all_linux_binaries(ctx, ctx.repo_file(manifest.modules["linux-bins"]))
        if args.command == "doctor":
            return _cmd_doctor(ctx)

        manifest = load_manifest(root, ctx.current_os)
        handlers = build_handlers()
        dispatch = {
            "list": lambda: _cmd_list(ctx, manifest),
            "diff": lambda: _cmd_diff(ctx, manifest, args.targets, handlers),
            "apply": lambda: _cmd_apply(ctx, manifest, args.targets, handlers),
            "unlink": lambda: _cmd_unlink(ctx, manifest, args.targets),
            "cleanup": lambda: _cmd_cleanup(ctx, manifest, args.targets),
        }
        return dispatch[args.command]()
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
