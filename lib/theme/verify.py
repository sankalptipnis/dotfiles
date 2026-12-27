"""Visual verification launcher (`theme verify`) across editors, terminal, bat/delta, and T3 Code."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from theme.config import VALID_APPS, ConfigError
from theme.io_safety import ensure_not_under_repo
from theme.output import (
    BOLD,
    CYAN,
    DIM,
    GREEN,
    RED,
    RST,
    YELLOW,
    short_path,
    style,
    use_color,
)
from theme.discovery import (
    _find_bat,
    _find_delta,
    _find_ghostty,
    _find_sublime,
    _find_t3,
    _find_vscode,
    _find_zed,
    _has_macos_app,
    _read_jsonc_dict,
)
from theme.targets import (
    TargetContext,
    _default_run_cmd,
    detect_installed_apps,
)

T3_SANDBOX_TITLE = "sandbox"
T3_VERIFY_THREAD_TITLE = "Theme verify"

SAMPLE_DIFF = """\
diff --git a/themes/showcase.py b/themes/showcase.py
index 4c1b2a0..9f8e7d1 100644
--- a/themes/showcase.py
+++ b/themes/showcase.py
@@ -36,5 +36,6 @@ def evaluate_palette(
-    if spec.slots < MAX_SLOTS:
-        return False, ["incomplete palette"]
+    if spec.slots < MAX_SLOTS or not spec.verified:
+        messages.append(f"warning: {spec.palette_id} has {spec.slots}/{MAX_SLOTS} ANSI slots")
+        return False, messages
     ratio = 0xFF / 24.0
"""

_EXT_LANG_MAP: Dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "jsx",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "zsh",
    ".json": "json",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".css": "css",
    ".html": "html",
    ".rs": "rust",
    ".go": "go",
    ".c": "c",
    ".cpp": "cpp",
    ".md": "markdown",
}


@dataclass(frozen=True)
class VerifyStep:
    app: str
    status: str  # "opened" | "started" | "reused" | "inline" | "skipped" | "error"
    detail: str
    link: str = ""
    warnings: Tuple[str, ...] = ()


def default_showcase_path(repo_root: Path) -> Path:
    return repo_root / "themes" / "showcase.py"


def t3_sandbox_dir(ctx: TargetContext) -> Path:
    return ctx.xdg_state_home / "dot" / "t3-sandbox"


def _lang_for_file(path: Path) -> str:
    return _EXT_LANG_MAP.get(path.suffix.lower(), "")


def format_ansi_strip() -> str:
    """Render ANSI 0..15 blocks using real terminal SGR slots (not truecolor)."""
    labels = ("blk", "red", "grn", "ylw", "blu", "mag", "cyn", "wht")
    bg_lo = " ".join(f"\x1b[4{i}m \x1b[3{7 if i == 0 else 0}m{i:02d} {RST}" for i in range(8))
    bg_hi = " ".join(f"\x1b[10{i}m \x1b[30m{i + 8:02d} {RST}" for i in range(8))
    fg_lo = " ".join(f"\x1b[3{i}m{labels[i]:<4}{RST}" for i in range(8))
    fg_hi = " ".join(f"\x1b[9{i}m{labels[i]:<4}{RST}" for i in range(8))
    return "\n".join(
        [
            f"  ANSI 00..07  {bg_lo}",
            f"  ANSI 08..15  {bg_hi}",
            f"  FG   00..07  {fg_lo}",
            f"  FG   08..15  {fg_hi}",
        ]
    )


def build_ghostty_verify_script(ctx: TargetContext, target_file: Path) -> str:
    """Build a shell script run inside a fresh Ghostty window; stays open at an interactive shell."""
    theme_bin = shlex.quote(str(ctx.repo_root / "bin" / "theme"))
    file_q = shlex.quote(str(target_file))
    bat_bin = _find_bat(ctx)
    delta_bin = _find_delta(ctx)

    lines = [
        f"{theme_bin} status || true",
        "printf '\\n=== bat: %s ===\\n' " + file_q,
    ]
    if bat_bin:
        lines.append(f"{shlex.quote(bat_bin)} --paging=never --style=numbers,header {file_q} || true")
    else:
        lines.append(f"cat {file_q} || true")

    if delta_bin:
        lines.extend(
            [
                "printf '\\n=== delta sample diff ===\\n'",
                f"{shlex.quote(delta_bin)} --paging=never <<'__DOT_THEME_DIFF__' || true",
                SAMPLE_DIFF.rstrip("\n"),
                "__DOT_THEME_DIFF__",
            ]
        )

    lines.extend(
        [
            "printf '\\n=== ANSI 0..15 ===\\n'",
            'printf "  ANSI 00..07  "',
            'for i in 0 1 2 3 4 5 6 7; do fg=0; [ "$i" -eq 0 ] && fg=7; printf "\\033[4%sm \\033[3%sm%02d \\033[0m " "$i" "$fg" "$i"; done; printf "\\n"',
            'printf "  ANSI 08..15  "',
            'for i in 0 1 2 3 4 5 6 7; do n=$((i + 8)); printf "\\033[10%sm \\033[30m%02d \\033[0m " "$i" "$n"; done; printf "\\n\\n"',
            'exec "${SHELL:-/bin/bash}" -i',
        ]
    )
    return "\n".join(lines)


def _launch_editor(ctx: TargetContext, app: str, target_file: Path) -> VerifyStep:
    fstr = str(target_file)
    if app == "sublime":
        subl = _find_sublime(ctx)
        if subl:
            ctx.spawn_cmd([subl, "-n", fstr])
            return VerifyStep(app="sublime", status="opened", detail=f"new window ({target_file.name})")
        if _has_macos_app(ctx, "Sublime Text.app"):
            ctx.spawn_cmd(["open", "-na", "Sublime Text.app", "--args", "-n", fstr])
            return VerifyStep(app="sublime", status="opened", detail=f"new window ({target_file.name})")
        return VerifyStep(app="sublime", status="skipped", detail="not installed")

    if app == "vscode":
        code = _find_vscode(ctx)
        if code:
            ctx.spawn_cmd([code, "-n", fstr])
            return VerifyStep(app="vscode", status="opened", detail=f"new window ({target_file.name})")
        if _has_macos_app(ctx, "Visual Studio Code.app"):
            ctx.spawn_cmd(["open", "-na", "Visual Studio Code.app", "--args", "-n", fstr])
            return VerifyStep(app="vscode", status="opened", detail=f"new window ({target_file.name})")
        return VerifyStep(app="vscode", status="skipped", detail="not installed")

    if app == "zed":
        zed = _find_zed(ctx)
        if zed:
            ctx.spawn_cmd([zed, "-n", fstr])
            return VerifyStep(app="zed", status="opened", detail=f"new window ({target_file.name})")
        if _has_macos_app(ctx, "Zed.app"):
            ctx.spawn_cmd(["open", "-na", "Zed.app", "--args", "-n", fstr])
            return VerifyStep(app="zed", status="opened", detail=f"new window ({target_file.name})")
        return VerifyStep(app="zed", status="skipped", detail="not installed")

    raise ValueError(f"unsupported editor verify target: {app!r}")


def _launch_ghostty(ctx: TargetContext, target_file: Path) -> VerifyStep:
    has_app = _has_macos_app(ctx, "Ghostty.app")
    ghostty_bin = _find_ghostty(ctx)
    if not has_app and not ghostty_bin:
        return VerifyStep(app="ghostty", status="skipped", detail="not installed")

    script = build_ghostty_verify_script(ctx, target_file)
    if has_app:
        ctx.spawn_cmd(["open", "-na", "Ghostty.app", "--args", "-e", "bash", "-lc", script])
    else:
        assert ghostty_bin is not None
        ctx.spawn_cmd([ghostty_bin, "-e", "bash", "-lc", script])
    return VerifyStep(app="ghostty", status="opened", detail="new window (status + bat + delta + ANSI)")


def _build_t3_verify_prompt(target_file: Path) -> str:
    lang = _lang_for_file(target_file)
    fence_open = f"```{lang}" if lang else "```"
    return (
        f"Read `{target_file}` and reply with ONLY two fenced code blocks and no extra commentary:\n"
        f"1. The full contents of `{target_file}` inside a `{fence_open}` code block.\n"
        f"2. The following unified diff verbatim inside a `diff` code block:\n\n"
        f"```diff\n{SAMPLE_DIFF.rstrip()}\n```"
    )


def _extract_thread_link(stdout: str) -> Tuple[str, str]:
    """Return `(thread_id, link)` from `t3 thread start --json` output (defensive)."""
    text = (stdout or "").strip()
    if not text:
        return "", ""
    try:
        parsed = json.loads(text)
    except Exception:
        return text.splitlines()[0].strip(), ""
    if isinstance(parsed, dict):
        tid = str(parsed.get("threadId") or parsed.get("id") or "")
        link = str(parsed.get("link") or parsed.get("url") or "")
        return tid, link
    return "", ""


def _resolve_t3_provider_model(ctx: TargetContext) -> Optional[Tuple[str, str]]:
    """Pick `(provider_instance_id, model)` from T3 `settings.json` favorites or project defaults."""
    parsed, _warns = _read_jsonc_dict(ctx.t3_settings_path, "T3 Code")
    if parsed is None:
        return None

    instances = parsed.get("providerInstances")
    disabled: set = set()
    if isinstance(instances, dict):
        for inst_id, cfg in instances.items():
            if isinstance(cfg, dict) and cfg.get("enabled") is False:
                disabled.add(inst_id)

    favorites = parsed.get("favorites")
    if isinstance(favorites, list):
        for fav in favorites:
            if not isinstance(fav, dict):
                continue
            prov = fav.get("instanceId") or fav.get("provider")
            model = fav.get("model")
            if isinstance(prov, str) and prov and isinstance(model, str) and model and prov not in disabled:
                return prov, model

    overrides = parsed.get("projectSettingsOverrides")
    if isinstance(overrides, dict):
        for cfg in overrides.values():
            if not isinstance(cfg, dict):
                continue
            sel = cfg.get("defaultModelSelection")
            if not isinstance(sel, dict):
                continue
            prov = sel.get("instanceId") or sel.get("provider")
            model = sel.get("model")
            if isinstance(prov, str) and prov and isinstance(model, str) and model and prov not in disabled:
                return prov, model

    return None


def _verify_t3(
    ctx: TargetContext,
    target_file: Path,
    *,
    is_default_showcase: bool,
    t3_new: bool,
) -> VerifyStep:
    if not ctx.t3_userdata_dir.is_dir():
        return VerifyStep(app="t3", status="skipped", detail="not installed")

    t3_bin = _find_t3(ctx)
    if not t3_bin:
        return VerifyStep(
            app="t3",
            status="skipped",
            detail="t3 CLI not in PATH (inspect any T3 chat code block)",
        )

    base_args = ["--base-dir", str(ctx.t3code_home)]
    warnings: List[str] = []

    show_res = ctx.run_cmd([t3_bin, "theme", "show", *base_args])
    if show_res.returncode == 0:
        show_txt = show_res.stdout or ""
        if '"global-theme"' not in show_txt and "global-theme" not in show_txt:
            warnings.append("T3 Code: global-theme not active — run 't3 theme set global-theme'")
    else:
        detail = (show_res.stderr or show_res.stdout or "server unavailable").strip()
        warnings.append(f"t3 theme show failed ({detail})")

    sdir = t3_sandbox_dir(ctx)
    ensure_not_under_repo(sdir, ctx.repo_root)
    sdir.mkdir(parents=True, exist_ok=True)
    ensure_not_under_repo(sdir, ctx.repo_root)

    list_cmd = [t3_bin, "thread", "list", *base_args, "--project", str(sdir), "--json"]
    list_res = ctx.run_cmd(list_cmd)
    if list_res.returncode != 0:
        add_res = ctx.run_cmd([t3_bin, "project", "add", *base_args, "--title", T3_SANDBOX_TITLE, str(sdir)])
        if add_res.returncode != 0:
            err = (add_res.stderr or add_res.stdout or "could not register sandbox project").strip()
            return VerifyStep(
                app="t3",
                status="error",
                detail=f"failed adding '{T3_SANDBOX_TITLE}' project: {err}",
                warnings=tuple(warnings),
            )
        list_res = ctx.run_cmd(list_cmd)

    existing_link = ""
    existing_tid = ""
    if list_res.returncode == 0:
        try:
            threads = json.loads(list_res.stdout or "[]")
        except Exception:
            threads = []
        if isinstance(threads, list):
            for th in threads:
                if not isinstance(th, dict):
                    continue
                if th.get("title") == T3_VERIFY_THREAD_TITLE and not th.get("settled"):
                    existing_tid = str(th.get("threadId") or th.get("id") or "")
                    existing_link = str(th.get("link") or "")
                    break

    if existing_tid and is_default_showcase and not t3_new:
        return VerifyStep(
            app="t3",
            status="reused",
            detail=f"reusing '{T3_VERIFY_THREAD_TITLE}' in {T3_SANDBOX_TITLE} (live reloads automatically)",
            link=existing_link,
            warnings=tuple(warnings),
        )

    prompt = _build_t3_verify_prompt(target_file)
    start_cmd = [
        t3_bin,
        "thread",
        "start",
        *base_args,
        "--title",
        T3_VERIFY_THREAD_TITLE,
        "--json",
    ]
    prov_model = _resolve_t3_provider_model(ctx)
    if prov_model is not None:
        start_cmd.extend(["--provider", prov_model[0], "--model", prov_model[1]])
    start_cmd.extend([str(sdir), prompt])

    start_res = ctx.run_cmd(start_cmd)
    if start_res.returncode != 0:
        err = (start_res.stderr or start_res.stdout or "failed starting thread").strip()
        return VerifyStep(
            app="t3",
            status="error",
            detail=f"t3 thread start failed: {err}",
            warnings=tuple(warnings),
        )

    tid, link = _extract_thread_link(start_res.stdout)
    suffix = f" ({tid[:24]}…)" if tid and not link and len(tid) > 24 else (f" ({tid})" if tid and not link else "")
    return VerifyStep(
        app="t3",
        status="started",
        detail=f"started '{T3_VERIFY_THREAD_TITLE}' in {T3_SANDBOX_TITLE} (async){suffix}",
        link=link,
        warnings=tuple(warnings),
    )


def clean_t3_sandbox(ctx: TargetContext) -> int:
    """Remove the T3 Code `sandbox` verification project and its threads."""
    sdir = t3_sandbox_dir(ctx)
    ensure_not_under_repo(sdir, ctx.repo_root)
    t3_bin = _find_t3(ctx)
    if not t3_bin:
        sys.stderr.write(f"{style('error:', RED, BOLD, stream=sys.stderr)} t3 CLI not found in PATH\n")
        return 1

    res = ctx.run_cmd(
        [t3_bin, "project", "remove", "--base-dir", str(ctx.t3code_home), "--force", str(sdir)]
    )
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or "").strip()
        if "No T3 Code project" in msg or "not found" in msg.lower():
            print(f"  {style('●', YELLOW, BOLD)} T3 '{T3_SANDBOX_TITLE}' project not registered")
        else:
            sys.stderr.write(f"{style('error:', RED, BOLD, stream=sys.stderr)} {msg or 'failed removing sandbox project'}\n")
            return 1
    else:
        print(f"  {style('✓', GREEN, BOLD)} Removed T3 '{T3_SANDBOX_TITLE}' project & threads")

    if sdir.is_dir() and not sdir.is_symlink():
        try:
            sdir.rmdir()
        except OSError:
            pass
    return 0


def _print_inline_terminal_preview(ctx: TargetContext, target_file: Path, *, show_bat: bool, show_ansi: bool) -> None:
    if show_bat:
        bat_bin = _find_bat(ctx)
        if bat_bin:
            print("")
            print(style(f"bat ({short_path(target_file, ctx.home)})", BOLD))
            color_flag = "--color=always" if use_color() else "--color=never"
            res = ctx.run_cmd([bat_bin, color_flag, "--paging=never", "--style=numbers,header", str(target_file)])
            if res.stdout:
                sys.stdout.write(res.stdout)
                if not res.stdout.endswith("\n"):
                    sys.stdout.write("\n")

        delta_bin = _find_delta(ctx)
        if delta_bin:
            print("")
            print(style("delta (sample diff)", BOLD))
            if ctx.run_cmd is _default_run_cmd:
                dres = subprocess.run(
                    [delta_bin, "--paging=never"],
                    input=SAMPLE_DIFF,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    check=False,
                )
            else:
                dres = ctx.run_cmd([delta_bin, "--paging=never"])
            if dres.stdout:
                sys.stdout.write(dres.stdout)
                if not dres.stdout.endswith("\n"):
                    sys.stdout.write("\n")

    if show_ansi and use_color():
        print("")
        print(style("ANSI 0..15 (current terminal)", BOLD))
        print(format_ansi_strip())


def run_verify(
    ctx: TargetContext,
    *,
    file_path: Optional[Path] = None,
    apps: Optional[Iterable[str]] = None,
    with_t3: bool = False,
    t3_new: bool = False,
    clean_t3: bool = False,
) -> int:
    """Open `file_path` (default: `themes/showcase.py`) across installed targets for visual QA."""
    if clean_t3:
        return clean_t3_sandbox(ctx)

    showcase = default_showcase_path(ctx.repo_root)
    target_file = (file_path.expanduser().resolve() if file_path is not None else showcase.resolve())
    if not target_file.is_file():
        raise ConfigError(f"verify file not found: {target_file}")
    is_default_showcase = target_file == showcase.resolve()

    app_set = set(apps) if apps is not None else None
    if app_set is None:
        include_t3 = with_t3 or t3_new
        selected = [a for a in VALID_APPS if a != "t3" or include_t3]
    else:
        selected = [a for a in VALID_APPS if a in app_set]
    installed = detect_installed_apps(ctx)

    print(f"{style('Verifying theme', BOLD)}  {style(short_path(target_file, ctx.home), DIM)}")

    steps: List[VerifyStep] = []
    ghostty_opened = False

    for app in selected:
        if app in ("sublime", "vscode", "zed"):
            steps.append(_launch_editor(ctx, app, target_file))
        elif app == "ghostty":
            st = _launch_ghostty(ctx, target_file)
            ghostty_opened = st.status == "opened"
            steps.append(st)
        elif app == "t3":
            steps.append(
                _verify_t3(
                    ctx,
                    target_file,
                    is_default_showcase=is_default_showcase,
                    t3_new=t3_new,
                )
            )
        elif app == "bat":
            if not installed.get("bat"):
                steps.append(VerifyStep(app="bat", status="skipped", detail="not installed"))
            elif ghostty_opened:
                steps.append(VerifyStep(app="bat", status="opened", detail="shown inside Ghostty window"))
            else:
                steps.append(VerifyStep(app="bat", status="inline", detail="printed below (+ delta diff)"))
        elif app == "shell":
            if ghostty_opened and app_set is None:
                steps.append(VerifyStep(app="shell", status="opened", detail="ANSI 0..15 shown inside Ghostty window"))
            else:
                steps.append(VerifyStep(app="shell", status="inline", detail="ANSI 0..15 printed below"))

    had_error = False
    for st in steps:
        if st.status in ("opened", "started", "reused", "inline"):
            icon = style("✓", GREEN, BOLD)
            app_col = style(f"{st.app:<8}", BOLD)
            det_col = style(st.detail, DIM)
        elif st.status == "skipped":
            icon = style("●", YELLOW, BOLD)
            app_col = style(f"{st.app:<8}", YELLOW)
            det_col = style(st.detail, DIM)
        else:
            had_error = True
            icon = style("✗", RED, BOLD)
            app_col = style(f"{st.app:<8}", RED, BOLD)
            det_col = style(st.detail, RED)
        print(f"  {icon} {app_col} {det_col}")
        if st.link:
            print(f"      {style('→', CYAN)} {st.link}")
        for w in st.warnings:
            print(f"      {style('!', YELLOW, BOLD)} {w}")

    show_bat_inline = any(st.app == "bat" and st.status == "inline" for st in steps)
    show_ansi_inline = any(st.app == "shell" and st.status == "inline" for st in steps)
    if show_bat_inline or show_ansi_inline:
        _print_inline_terminal_preview(ctx, target_file, show_bat=show_bat_inline, show_ansi=show_ansi_inline)

    if any(st.app == "t3" and st.status in ("started", "reused") for st in steps):
        print("")
        print(style(f"  tip: run 'theme verify --clean-t3' anytime to remove the T3 '{T3_SANDBOX_TITLE}' project", DIM))
    elif app_set is None and not (with_t3 or t3_new) and installed.get("t3"):
        print("")
        print(style("  tip: pass --with-t3 (or --app t3) to include agent-backed T3 Code sandbox verification", DIM))

    return 1 if had_error else 0
