"""CLI entrypoint for `up` (list, diff, run, pick) styled to match `./dot`."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from dot.engine import SudoSession

from up.picker import pick_steps_tui
from up.probes import (
    ERROR,
    OUTDATED,
    SKIPPED,
    UNCHECKED,
    UP_TO_DATE,
    ProbeItem,
    check_mas_spotlight_health,
    probe_steps_parallel,
)
from up.registry import (
    GROUP_DESCRIPTIONS,
    StepSpec,
    UpError,
    build_topgrade_argv,
    detect_os,
    groups_for_os,
    resolve_steps,
    step_skip_reason,
    steps_for_os,
)

_GLYPHS = {
    UP_TO_DATE: ("✓", "32"),
    OUTDATED: ("~", "33"),
    ERROR: ("!", "31"),
    UNCHECKED: ("·", "90"),
    SKIPPED: ("-", "90"),
}

_SUBCOMMANDS = frozenset({"list", "diff", "run", "pick"})


def _c(text: str, code: str) -> str:
    if not (sys.stdout.isatty() and os.environ.get("NO_COLOR") is None and os.environ.get("TERM") != "dumb"):
        return text
    return f"\033[{code}m{text}\033[0m"


def _topgrade_config_path(repo_root: Path) -> Path | None:
    user_cfg = Path.home() / ".config" / "topgrade.toml"
    if user_cfg.is_file():
        return user_cfg
    repo_cfg = repo_root / "topgrade" / "topgrade.toml"
    if repo_cfg.is_file():
        return repo_cfg
    return None


def render_override_config(base_text: str, *, interactive: bool, cleanup: bool) -> str:
    """Produce a temporary topgrade.toml override with desired assume_yes/ask_retry/cleanup."""
    updates = {
        "assume_yes": "false" if interactive else "true",
        "ask_retry": "true" if interactive else "false",
        "cleanup": "true" if cleanup else "false",
    }
    lines = base_text.splitlines()
    out: list[str] = []
    in_misc = False
    seen: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_misc:
                for k, v in updates.items():
                    if k not in seen:
                        out.append(f"{k} = {v}")
                        seen.add(k)
            in_misc = stripped == "[misc]"
            out.append(line)
            continue
        if in_misc:
            replaced = False
            for k, v in updates.items():
                if re.match(rf"^{re.escape(k)}\s*=", stripped):
                    out.append(f"{k} = {v}")
                    seen.add(k)
                    replaced = True
                    break
            if replaced:
                continue
        out.append(line)
    if in_misc:
        for k, v in updates.items():
            if k not in seen:
                out.append(f"{k} = {v}")
                seen.add(k)
    elif not seen:
        out.append("")
        out.append("[misc]")
        for k, v in updates.items():
            out.append(f"{k} = {v}")
    return "\n".join(out) + "\n"


def _write_run_log(
    *,
    current_os: str,
    steps: Sequence[StepSpec],
    argv: Sequence[str],
    interactive: bool,
    dry_run: bool,
    elapsed_s: float,
    returncode: int,
    home: Path | None = None,
) -> Path | None:
    base_home = home or Path.home()
    log_dir = base_home / ".local" / "state" / "dot" / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        if log_dir.is_symlink():
            return None
        os.chmod(str(log_dir), 0o700)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        log_path = log_dir / f"up-{ts}-{os.getpid()}.log"
        fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"timestamp: {datetime.now().isoformat(timespec='seconds')}\n")
            fh.write(f"os: {current_os}\n")
            fh.write(f"mode: {'dry-run' if dry_run else ('interactive' if interactive else 'non-interactive')}\n")
            fh.write(f"steps: {', '.join(s.name for s in steps)}\n")
            fh.write(f"argv: {shlex.join(argv)}\n")
            fh.write(f"duration_s: {elapsed_s:.2f}\n")
            fh.write(f"returncode: {returncode}\n")
        st = os.lstat(str(log_path))
        if stat.S_ISLNK(st.st_mode):
            return None
        return log_path
    except OSError:
        return None


def _format_main_help(current_os: str) -> str:
    groups = groups_for_os(current_os)
    steps = steps_for_os(current_os)

    def _row(left: str, right: str, *, width: int = 30, color: str = "36") -> str:
        return f"  {_c(f'{left:<{width}}', color)} {_c(right, '90')}"

    lines = [
        _c("Usage:", "1"),
        f"  {_c('up', '1')} {_c('<targets...>', '36')} {_c('[flags]', '33')}        {_c('Run upgrades (shorthand for `up run`)', '90')}",
        f"  {_c('up', '1')} {_c('<command>', '36')} {_c('[targets...]', '33')}      {_c('Run a subcommand below', '90')}",
        "",
        _c("Cross-OS upgrade utility built on Topgrade (styled to match ./dot).", "90"),
        "",
        _c("Commands:", "1"),
        _row("list", "Show targets, sudo tags & auto-skip status"),
        _row("diff [targets...]", "Check outdated packages (read-only; default: quick)"),
        _row("run  <targets...>", "Run upgrades via Topgrade"),
        _row("pick", "Open interactive checkbox picker"),
        "",
        _c("Flags:", "1"),
        _row("-x, --exclude <target>", "Exclude targets (repeatable, e.g. -x tlmgr -x os)", color="33"),
        _row("-i, --interactive", "Prompt before steps & retries (`up -i` opens picker)", color="33"),
        _row("-n, --dry-run", "Preview resolved plan & run `topgrade --dry-run`", color="33"),
        _row("-v, --verbose", "(`diff`) Include up-to-date, unchecked & skipped steps", color="33"),
        _row("--no-cleanup", "Skip package cleanup for this run", color="33"),
        _row("-h, --help", "Show help (use `up <command> -h` for command details)", color="33"),
        "",
        _c(f"Targets ({current_os}):", "1"),
    ]
    for gname, members in groups.items():
        summary = GROUP_DESCRIPTIONS["all"] if gname == "all" else ", ".join(members)
        lines.append(f"  {_c(f'{gname:<10}', '36')} {_c(summary, '90')}")
    step_list = _c(", ", "90").join(_c(s.name, "36") for s in steps)
    lines.extend(
        [
            "",
            f"  {_c('Or any individual step:', '90')}",
            f"  {step_list}",
            "",
            _c("Examples:", "1"),
            _row("up list", "Detailed targets & auto-skip status", color="32"),
            _row("up diff", "Check outdated packages in 'quick' (-v for all)", color="32"),
            _row("up quick", "Fast daily user-space updates (non-interactive)", color="32"),
            _row("up system", "OS & privileged system updates", color="32"),
            _row("up all -x tlmgr -x os", "Everything except TeX Live & macOS updates", color="32"),
            _row("up brew mas", "Upgrade specific targets", color="32"),
            _row("up -i brew mas", "Run interactively (prompts & retries)", color="32"),
            _row("up pick   (or: up -i)", "Open interactive checkbox picker", color="32"),
            _row("up -n all", "Dry-run preview", color="32"),
        ]
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="up",
        description="Cross-OS upgrade utility built on Topgrade (styled to match ./dot).",
    )
    sub = p.add_subparsers(dest="command", title="commands", metavar="<command>")

    sub.add_parser("list", help="Detailed groups, steps, sudo tags & auto-skip status")

    p_diff = sub.add_parser("diff", help="Check outdated packages (read-only; default: quick)")
    p_diff.add_argument("targets", nargs="*", help="Groups or steps to check (space or comma separated; default: quick)")
    p_diff.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
        metavar="STEP",
        help="Group or step to exclude (repeatable or comma-separated, e.g. -x tlmgr,os)",
    )
    p_diff.add_argument("-v", "--verbose", action="store_true", help="Include up-to-date, unchecked & skipped steps")
    p_diff.add_argument("--refresh", action="store_true", help="Refresh Homebrew index (`brew update`) before checking")

    p_run = sub.add_parser("run", help="Run upgrades via Topgrade (shorthand: omit `run` -> `up <targets>`)")
    p_run.add_argument("targets", nargs="*", help="Groups or steps to upgrade (space or comma separated)")
    p_run.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
        metavar="STEP",
        help="Group or step to exclude (repeatable or comma-separated, e.g. -x tlmgr,os)",
    )
    p_run.add_argument("-i", "--interactive", action="store_true", help="Enable Topgrade prompts & retry questions")
    p_run.add_argument("-n", "--dry-run", action="store_true", help="Preview resolved plan & run `topgrade --dry-run`")
    p_run.add_argument("--no-cleanup", action="store_true", help="Skip package cleanup for this run")
    p_run.add_argument("--no-log", action="store_true", help="Do not write a run log entry")

    p_pick = sub.add_parser("pick", help="Open interactive checkbox picker to select steps")
    p_pick.add_argument("-i", "--interactive", action="store_true", help="Default picker to interactive Topgrade prompts")
    p_pick.add_argument("-n", "--dry-run", action="store_true", help="Dry-run the picked steps")
    p_pick.add_argument("--no-cleanup", action="store_true", help="Skip package cleanup for this run")
    p_pick.add_argument("--no-log", action="store_true", help="Do not write a run log entry")

    return p


def _cmd_list(current_os: str) -> int:
    groups = groups_for_os(current_os)
    steps = steps_for_os(current_os)

    print(_c(f"Groups ({current_os}):", "1"))
    for gname, members in groups.items():
        desc = GROUP_DESCRIPTIONS.get(gname, "")
        print(f"  {_c(f'{gname:<10}', '36')} {', '.join(members)}")
        if desc:
            print(f"  {'':10} {_c(desc, '90')}")

    print(_c(f"\nSteps ({current_os}):", "1"))
    for step in steps:
        reason = step_skip_reason(step, current_os=current_os)
        glyph = _c("✓", "32") if reason is None else _c("-", "90")
        sudo_tag = f" {_c('(sudo)', '33')}" if step.requires_sudo else ""
        skip_tag = "" if reason is None else f" {_c(f'[{reason}]', '90')}"
        print(f"  {glyph} {step.name:<11} {step.description}{sudo_tag}{skip_tag}")
    return 0


def _print_diff(
    plan: dict[str, list[ProbeItem]],
    skipped_steps: Sequence[tuple[StepSpec, str]],
    *,
    verbose: bool,
) -> tuple[int, int]:
    counts = {k: 0 for k in _GLYPHS}
    for step_name, items in plan.items():
        for it in items:
            counts[it.status] = counts.get(it.status, 0) + 1
        visible = [it for it in items if verbose or it.status in (OUTDATED, ERROR)]
        if not visible:
            continue
        print(_c(f"\n[{step_name}]", "1"))
        for it in visible:
            glyph, color = _GLYPHS.get(it.status, ("?", "37"))
            if it.detail:
                print(f"  {_c(glyph, color)} {it.item}  {_c(it.detail, '90')}")
            else:
                print(f"  {_c(glyph, color)} {it.item}")

    if verbose and skipped_steps:
        print(_c("\n[skipped]", "1"))
        for step, reason in skipped_steps:
            counts[SKIPPED] += 1
            print(f"  {_c('-', '90')} {step.name}  {_c(reason, '90')}")
    else:
        counts[SKIPPED] += len(skipped_steps)

    summary = (
        f"\nSummary: {counts[OUTDATED]} outdated, {counts[ERROR]} error, "
        f"{counts[UP_TO_DATE]} up to date, {counts[UNCHECKED]} unchecked, {counts[SKIPPED]} skipped"
    )
    print(_c(summary, "1"))
    return counts[OUTDATED], counts[ERROR]


def _split_csv_args(raw: Sequence[str]) -> list[str]:
    out: list[str] = []
    for item in raw:
        out.extend(part.strip() for part in item.split(",") if part.strip())
    return out


def _cmd_diff(args: argparse.Namespace, current_os: str) -> int:
    targets = _split_csv_args(args.targets) or ["quick"]
    active, skipped_steps = resolve_steps(targets, current_os=current_os, excludes=_split_csv_args(args.exclude))
    if not active:
        _print_diff({}, skipped_steps, verbose=True)
        return 0

    if args.refresh and any(s.name in ("brew", "cask") for s in active) and shutil.which("brew"):
        print(_c("Refreshing Homebrew index…", "90"))
        subprocess.run(["brew", "update"], check=False)

    explicit = {t.strip().lower() for t in targets}
    plan = probe_steps_parallel(active, explicit_targets=explicit)
    outdated, errors = _print_diff(plan, skipped_steps, verbose=args.verbose)
    if errors > 0:
        return 2
    return 1 if outdated > 0 else 0


def _execute_steps(
    steps: Sequence[StepSpec],
    *,
    skipped_steps: Sequence[tuple[StepSpec, str]],
    current_os: str,
    repo_root: Path,
    interactive: bool,
    dry_run: bool,
    cleanup: bool,
    write_log: bool,
) -> int:
    topgrade_bin = shutil.which("topgrade")
    if not topgrade_bin:
        print(_c("Error: 'topgrade' not found on PATH.", "31"), file=sys.stderr)
        return 2

    if not steps:
        print("No active steps to run — nothing to do.")
        for step, reason in skipped_steps:
            print(f"  {_c('-', '90')} {step.name}  {_c(reason, '90')}")
        return 0

    mode_label = "dry-run" if dry_run else ("interactive" if interactive else "non-interactive")
    sudo_steps = [s.name for s in steps if s.requires_sudo]

    print(_c(f"\n[up] {current_os} · {mode_label} · {len(steps)} step(s)", "1"))
    print(f"  {_c('·', '90')} steps: {', '.join(s.name for s in steps)}")
    if skipped_steps:
        skipped_desc = ", ".join(f"{s.name} ({r})" for s, r in skipped_steps)
        print(f"  {_c('-', '90')} auto-skipped: {skipped_desc}")
    if sudo_steps:
        print(f"  {_c('!', '33')} requires sudo: {', '.join(sudo_steps)}")

    # macOS pre-flight: warn if Spotlight dropped App Store apps before running `mas`
    if current_os == "macos" and any(s.name == "mas" for s in steps):
        mas_warn = check_mas_spotlight_health()
        if mas_warn:
            print(f"  {_c('!', '33')} mas warning: {mas_warn}")

    # Prime sudo once up front and keep credentials alive via background heartbeat for long runs
    sudo_session: SudoSession | None = None
    if sudo_steps and not dry_run and shutil.which("sudo"):
        print(_c("\nPriming sudo credentials (keep-alive enabled)…", "90"))
        sudo_session = SudoSession()
        if not sudo_session.prime():
            sudo_session = None
            print(_c("Warning: sudo authentication failed; privileged steps may fail.", "33"), file=sys.stderr)

    # Synthesize a temporary config override whenever mode or cleanup differs from user's topgrade.toml
    base_cfg = _topgrade_config_path(repo_root)
    tmp_cfg_path: str | None = None
    try:
        if base_cfg is not None:
            override_text = render_override_config(
                base_cfg.read_text(encoding="utf-8"),
                interactive=interactive,
                cleanup=cleanup,
            )
            fd, tmp_cfg_path = tempfile.mkstemp(prefix="up-topgrade-", suffix=".toml")
            os.chmod(tmp_cfg_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(override_text)

        argv = build_topgrade_argv(
            steps,
            current_os=current_os,
            topgrade_bin=topgrade_bin,
            config_path=tmp_cfg_path,
            interactive=interactive,
            dry_run=dry_run,
            cleanup=cleanup,
        )
        if dry_run:
            print(f"  {_c('·', '90')} command: {shlex.join(argv)}")

        print()
        t0 = time.monotonic()
        res = subprocess.run(argv, check=False)
        elapsed = time.monotonic() - t0
    finally:
        if sudo_session is not None:
            sudo_session.close()
        if tmp_cfg_path:
            try:
                os.unlink(tmp_cfg_path)
            except OSError:
                pass

    log_path = None
    if write_log and not dry_run:
        log_path = _write_run_log(
            current_os=current_os,
            steps=steps,
            argv=argv,
            interactive=interactive,
            dry_run=dry_run,
            elapsed_s=elapsed,
            returncode=res.returncode,
        )

    glyph = _c("✓", "32") if res.returncode == 0 else _c("!", "31")
    status = "completed" if res.returncode == 0 else f"exited with code {res.returncode}"
    print(_c(f"\n[up] {glyph} {status} in {elapsed:.1f}s ({len(steps)} step(s))", "1"))
    if log_path:
        print(_c(f"Log: {log_path}", "90"))
    return res.returncode


def _cmd_run(args: argparse.Namespace, current_os: str, repo_root: Path) -> int:
    targets = _split_csv_args(args.targets)
    if not targets:
        if args.interactive:
            return _cmd_pick(args, current_os, repo_root)
        raise UpError("Specify one or more targets (e.g. `up quick`, `up all`, `up brew mas`), or use `up pick`.")

    active, skipped_steps = resolve_steps(targets, current_os=current_os, excludes=_split_csv_args(args.exclude))
    return _execute_steps(
        active,
        skipped_steps=skipped_steps,
        current_os=current_os,
        repo_root=repo_root,
        interactive=args.interactive,
        dry_run=args.dry_run,
        cleanup=not args.no_cleanup,
        write_log=not args.no_log,
    )


def _cmd_pick(args: argparse.Namespace, current_os: str, repo_root: Path) -> int:
    active = [s for s in steps_for_os(current_os) if step_skip_reason(s, current_os=current_os) is None]
    if not active:
        print("No active upgrade tools found.")
        return 0
    picked = pick_steps_tui(
        active,
        current_os=current_os,
        initial_interactive=bool(getattr(args, "interactive", False)),
    )
    if not picked:
        print("Cancelled.")
        return 0
    chosen_steps, interactive_mode = picked
    return _execute_steps(
        chosen_steps,
        skipped_steps=(),
        current_os=current_os,
        repo_root=repo_root,
        interactive=interactive_mode,
        dry_run=bool(getattr(args, "dry_run", False)),
        cleanup=not bool(getattr(args, "no_cleanup", False)),
        write_log=not bool(getattr(args, "no_log", False)),
    )


def normalize_argv(argv: Sequence[str]) -> list[str]:
    """Allow concise shorthand (`up quick`, `up -i`, `up -n brew`) while keeping bare `up` as `--help`."""
    args = list(argv)
    if not args:
        return ["--help"]
    if args[0] in ("-h", "--help") or args[0] in _SUBCOMMANDS:
        return args
    # `up -i` (with only flags, no targets) opens the interactive picker; otherwise route to `run`
    if args[0] in ("-i", "--interactive") and all(a.startswith("-") for a in args):
        return ["pick", *args]
    return ["run", *args]


def main(argv: Sequence[str] | None = None, repo_root: str | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        current_os = detect_os()
    except UpError as exc:
        print(_c(f"Error: {exc}", "31"), file=sys.stderr)
        return 2

    # Bare `up` or top-level `-h`/`--help` prints the clean custom overview and exits 0
    if not raw_argv or raw_argv in (["-h"], ["--help"]):
        print(_format_main_help(current_os))
        return 0

    parser = _build_parser()
    norm = normalize_argv(raw_argv)
    args = parser.parse_args(norm)
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]

    try:
        if args.command == "list":
            return _cmd_list(current_os)
        if args.command == "diff":
            return _cmd_diff(args, current_os)
        if args.command == "run":
            return _cmd_run(args, current_os, root)
        if args.command == "pick":
            return _cmd_pick(args, current_os, root)
        print(_format_main_help(current_os))
        return 0
    except UpError as exc:
        print(_c(f"Error: {exc}", "31"), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
