"""Interactive full-window theme picker controller: input, staging, live preview & rollback."""

from __future__ import annotations

import os
import select
import signal
import stat
import sys
import termios
import time
import tty
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from theme.config import (
    APP_GROUPS,
    UNMANAGED_VALUE,
    VALID_APPS,
    ConfigError,
    EffectiveSelection,
    SelectionDoc,
    load_state,
    local_config_path,
    materialize_local,
    resolve_effective,
    resolve_surface_colors,
    save_local_config,
    with_updated_selection,
)
from theme.history import push_history
from theme.io_safety import FileLock, ThemeIOError, safe_atomic_write, safe_unlink
from theme.looks import load_looks
from theme.output import (
    BOLD,
    DIM,
    RED,
    format_palette_swatches,
    print_results,
    print_warnings,
    short_path,
    style,
    use_color,
)
from theme.palettes import Palette, PaletteCatalog
from theme.picker_view import (
    CUSTOM_LOOK_ROW,
    EDITOR_APPS,
    FOLLOW_MAIN_ROW,
    LOOKS_TAB,
    TABS,
    _clip_ansi,
    _items_for_tab,
    _vis_len,
    render_picker_frame,
)
from theme.renderers import RenderError
from theme.shell_specimen import load_live_shell_scheme
from theme.targets import (
    LIVE_PREVIEW_APPS,
    TargetContext,
    TargetResult,
    apply_effective,
    detect_inactive_apps,
    detect_installed_apps,
    live_preview_paths_for_apps,
    render_preview_artifacts,
)

if TYPE_CHECKING:
    from typing import Self

__all__ = [
    "CUSTOM_LOOK_ROW",
    "DEBOUNCE_SECONDS",
    "EDITOR_APPS",
    "ESC_SEQ_TIMEOUT",
    "FOLLOW_MAIN_ROW",
    "LOOKS_TAB",
    "TABS",
    "FileSnapshot",
    "PreviewTransaction",
    "_clip_ansi",
    "_vis_len",
    "build_osc_palette_seq",
    "build_osc_reset_seq",
    "detect_osc_mode",
    "parse_key_bytes",
    "read_key",
    "render_picker_frame",
    "run_picker",
]

DEBOUNCE_SECONDS = 0.12
ESC_SEQ_TIMEOUT = 0.05


# ─── Terminal-Identity OSC Gating ────────────────────────────────────────────


def detect_osc_mode(env: Mapping[str, str], targeted_apps: Iterable[str]) -> str:
    """Return 'ghostty', 'shell', or 'none' based on current terminal & targeted apps."""
    if env.get("TMUX") or env.get("STY") or env.get("SSH_CONNECTION"):
        return "none"
    term = env.get("TERM", "")
    if not term or term in ("dumb", "linux") or term.startswith(("screen", "tmux")):
        return "none"

    app_set = set(targeted_apps)
    if env.get("TERM_PROGRAM") == "ghostty":
        return "ghostty" if "ghostty" in app_set else "none"
    return "shell" if "shell" in app_set else "none"


def build_osc_palette_seq(
    palette: Palette,
    mode: str,
    *,
    terminal_bg_shift: int = 0,
    surface_roles: Mapping[str, str] | None = None,
) -> str:
    if mode == "none":
        return ""
    ansi = palette.terminal_ansi
    parts = [f"\x1b]4;{i};{ansi[f'c{i}']}\x07" for i in range(16)]
    if mode == "ghostty":
        sf = resolve_surface_colors(palette, bg_shift=terminal_bg_shift, surface_roles=surface_roles)
        parts.append(f"\x1b]10;{sf['fg']}\x07")
        parts.append(f"\x1b]11;{sf['bg']}\x07")
        parts.append(f"\x1b]12;{sf['cursor']}\x07")
    return "".join(parts)


def build_osc_reset_seq(mode: str, restore_shell_palette: Palette | None = None) -> str:
    if mode == "ghostty":
        return "\x1b]104\x07\x1b]110\x07\x1b]111\x07\x1b]112\x07"
    if mode == "shell":
        if restore_shell_palette is not None:
            return build_osc_palette_seq(restore_shell_palette, "shell")
        return "\x1b]104\x07"
    return ""


# ─── Transactional Live-Preview Snapshot & Rollback ──────────────────────────


@dataclass
class FileSnapshot:
    existed: bool
    data: bytes | None
    mode: int


@dataclass
class PreviewTransaction:
    ctx: TargetContext
    live_apps: tuple[str, ...]
    snapshots: dict[Path, FileSnapshot] = field(default_factory=dict)
    last_written: dict[Path, bytes] = field(default_factory=dict)
    quarantined: set[Path] = field(default_factory=set)
    mutated: bool = False
    _committed: bool = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if not self._committed:
            self.rollback()

    def mark_committed(self) -> None:
        self._committed = True

    def quarantined_apps(self) -> set[str]:
        """Return live-preview app names that had an externally modified file quarantined."""
        if not self.quarantined:
            return set()
        out: set[str] = set()
        for app in self.live_apps:
            for path in live_preview_paths_for_apps(self.ctx, (app,)):
                if path in self.quarantined:
                    out.add(app)
                    break
        return out

    def capture_initial(self) -> None:
        for path in live_preview_paths_for_apps(self.ctx, self.live_apps):
            if path in self.snapshots or path.is_symlink():
                continue
            if path.is_file():
                st = os.lstat(str(path))
                self.snapshots[path] = FileSnapshot(
                    existed=True,
                    data=path.read_bytes(),
                    mode=stat.S_IMODE(st.st_mode),
                )
            else:
                self.snapshots[path] = FileSnapshot(existed=False, data=None, mode=0o644)

    def _rollback_paths(self, paths: Iterable[Path]) -> list[str]:
        warnings: list[str] = []
        for path in paths:
            if path in self.quarantined:
                self.last_written.pop(path, None)
                continue
            snap = self.snapshots.get(path)
            if snap is None or path not in self.last_written:
                continue
            try:
                if path.is_symlink():
                    warnings.append(f"rollback skipped symlink at {path}")
                    self.quarantined.add(path)
                    self.last_written.pop(path, None)
                    continue
                if path.is_file():
                    cur = path.read_bytes()
                    if cur != self.last_written[path]:
                        warnings.append(
                            f"rollback preserved external edit made to {path} during preview"
                        )
                        self.quarantined.add(path)
                        self.last_written.pop(path, None)
                        continue
                if snap.existed and snap.data is not None:
                    safe_atomic_write(
                        path,
                        snap.data,
                        repo_root=self.ctx.repo_root,
                        mode=snap.mode,
                    )
                else:
                    safe_unlink(path, repo_root=self.ctx.repo_root)
                self.last_written.pop(path, None)
            except (ThemeIOError, OSError) as exc:
                warnings.append(f"rollback failed for {path}: {exc}")
        return warnings

    def preview_effective(
        self,
        effective: EffectiveSelection,
        *,
        catalog: PaletteCatalog,
        target_apps: Iterable[str],
    ) -> list[str]:
        """Apply live-preview targets for `effective` limited to `target_apps`.

        Records exact intended bytes only for successful writes, permanently quarantines
        externally edited paths for the remainder of the session, and returns any preview
        error messages (never raises out of the TUI loop).
        """
        target_set = set(target_apps)
        active_live = [a for a in self.live_apps if a in target_set]
        if not active_live:
            return []
        if not self.snapshots:
            self.capture_initial()

        installed = detect_installed_apps(self.ctx)
        errors: list[str] = []
        for app in active_live:
            if not installed.get(app):
                continue
            pid = effective.per_app[app]
            if pid == UNMANAGED_VALUE:
                continue
            pal = catalog.palettes[pid]
            try:
                artifacts, _detail, _warns = render_preview_artifacts(
                    self.ctx,
                    app,
                    pal,
                    effective.t3_base,
                    terminal_bg_shift=effective.terminal_bg_shift,
                    surface_roles=effective.surface_roles,
                )
            except (RenderError, ThemeIOError, ValueError, OSError) as exc:
                errors.append(f"{app} preview unavailable: {exc}")
                continue

            for path, data in artifacts:
                try:
                    if path in self.quarantined:
                        errors.append(f"{app} preview paused: external edit on {path.name}")
                        continue
                    # Respect external modifications made since our last preview write
                    if (
                        path in self.last_written
                        and path.is_file()
                        and not path.is_symlink()
                        and path.read_bytes() != self.last_written[path]
                    ):
                        errors.append(f"{app} preview paused: external edit on {path.name}")
                        self.quarantined.add(path)
                        self.last_written.pop(path, None)
                        continue
                    safe_atomic_write(path, data, repo_root=self.ctx.repo_root)
                    if path in self.snapshots:
                        self.last_written[path] = data
                        self.mutated = True
                except (ThemeIOError, OSError) as exc:
                    errors.append(f"{app} preview unavailable: {exc}")
        return errors

    def app_changed_from_initial(self, app: str) -> bool:
        """Return True if any live-preview path for `app` differs from its pre-pick snapshot."""
        for path in live_preview_paths_for_apps(self.ctx, (app,)):
            snap = self.snapshots.get(path)
            if snap is None:
                continue
            if not path.is_file():
                if snap.existed:
                    return True
                continue
            try:
                if not snap.existed or path.read_bytes() != snap.data:
                    return True
            except OSError:
                continue
        return False

    def rollback_apps(self, apps: Iterable[str]) -> list[str]:
        """Restore live-preview files for specific `apps` only; leave other previewed apps intact."""
        target_set = set(apps)
        target_live = [a for a in self.live_apps if a in target_set]
        if not target_live:
            return []
        warnings = self._rollback_paths(live_preview_paths_for_apps(self.ctx, target_live))
        self.mutated = bool(self.last_written)
        return warnings

    def rollback(self) -> list[str]:
        """Restore all live-preview files to their pre-pick bytes/absence; skip external edits."""
        if not self.mutated:
            return []
        warnings = self._rollback_paths(list(self.snapshots.keys()))
        self.mutated = bool(self.last_written)
        return warnings


# ─── Key Parsing & Wakeup-Aware Input ────────────────────────────────────────


def parse_key_bytes(raw: bytes) -> str:
    """Decode a single keypress or CSI/SS3 escape sequence into a symbolic action."""
    if not raw:
        return "none"
    if raw in (b"\x03", b"\x1c"):
        return "cancel"
    if raw in (b"\r", b"\n"):
        return "enter"
    if raw == b" ":
        return "select"
    if raw in (b"\x7f", b"\x08"):
        return "unstage"
    if raw == b"\x1b":
        return "cancel"
    if raw in (b"\x1b[A", b"\x1bOA") or raw == b"k":
        return "up"
    if raw in (b"\x1b[B", b"\x1bOB") or raw == b"j":
        return "down"
    if raw in (b"\x1b[D", b"\x1bOD", b"\x1b[Z") or raw == b"h":
        return "tab_prev"
    if raw in (b"\x1b[C", b"\x1bOC", b"\t") or raw == b"l":
        return "tab_next"
    if raw == b"\x1b[5~":
        return "pgup"
    if raw == b"\x1b[6~":
        return "pgdn"
    if raw == b"g":
        return "home"
    if raw == b"G":
        return "end"
    if raw == b"?":
        return "help"
    if raw == b"u":
        return "unmanage"
    if len(raw) == 1 and b"0" <= raw <= b"6":
        return f"tab:{raw[0] - ord('0')}"
    if raw == b"q":
        return "cancel"
    return "noop"


def read_key(
    fd: int,
    timeout: float | None,
    *,
    wakeup_fd: int | None = None,
) -> str | None:
    """Read one keypress from `fd` with optional timeout & instant signal wakeup pipe."""
    watch = [fd, wakeup_fd] if wakeup_fd is not None else [fd]
    try:
        ready, _, _ = select.select(watch, [], [], timeout)
    except InterruptedError:
        return None
    if not ready:
        return None
    if wakeup_fd is not None and wakeup_fd in ready:
        try:
            while os.read(wakeup_fd, 64):
                pass
        except BlockingIOError:
            pass
        except OSError:
            pass
        if fd not in ready:
            return None

    first = os.read(fd, 1)
    if not first:
        return "cancel"
    if first != b"\x1b":
        return parse_key_bytes(first)

    # Distinguish bare Esc from CSI/SS3 escape sequence using a short bounded wait
    buf = bytearray(first)
    while len(buf) < 8:
        try:
            r2, _, _ = select.select([fd], [], [], ESC_SEQ_TIMEOUT)
        except InterruptedError:
            break
        if not r2:
            break
        chunk = os.read(fd, 1)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) >= 3 and (64 <= buf[-1] <= 126):
            break
    return parse_key_bytes(bytes(buf))


# ─── Main Interactive Picker Runner ──────────────────────────────────────────


def _safe_write_tty(stream, text: str) -> None:
    if not text:
        return
    try:
        stream.write(text)
        stream.flush()
    except OSError:
        pass


def run_picker(
    ctx: TargetContext,
    *,
    app: str | None = None,
    no_live: bool = False,
    stdin=None,
    stdout=None,
    env: Mapping[str, str] | None = None,
    read_key_fn: Callable[[int, float | None], str | None] | None = None,
) -> int:
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    env_map = env if env is not None else os.environ

    if read_key_fn is None and not (in_stream.isatty() and out_stream.isatty()):
        sys.stderr.write(
            "error: interactive TUI requires a TTY "
            "(use 'theme list' or 'theme set <id>' instead)\n"
        )
        return 1

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog, seed, local, initial_eff = load_state(ctx.repo_root, ctx.xdg_config_home)
        look_catalog = load_looks(ctx.repo_root, ctx.xdg_config_home, catalog)
        look_ids = look_catalog.ordered_ids()
        ordered_ids = catalog.ordered_ids()
        installed_apps = detect_installed_apps(ctx)
        inactive_apps = detect_inactive_apps(
            ctx,
            installed=installed_apps,
            unmanaged=initial_eff.unmanaged_apps(),
        )
        req_tab = LOOKS_TAB if app in ("looks", "terminal", "ghostty", "shell") else app
        tab_idx = TABS.index(req_tab) if req_tab in TABS else 0
        init_local_mat = materialize_local(seed, local, effective=initial_eff)
        draft_local = init_local_mat
        draft_eff = resolve_effective(seed, draft_local, catalog, local_exists=True)

        _terminal_host_apps: tuple[str, ...] = ("ghostty", "shell", "zed", "vscode", "t3")

        def _is_custom_terminal(cur_eff: EffectiveSelection) -> bool:
            if cur_eff.terminal_look is not None:
                return False
            return bool(
                "ghostty" in cur_eff.exceptions
                or "shell" in cur_eff.exceptions
                or cur_eff.terminal_bg_shift != 0
                or cur_eff.prompt_overrides
                or cur_eff.dircolor_overrides
                or cur_eff.surface_overrides
            )

        init_is_custom = _is_custom_terminal(initial_eff)

        def _has_custom_look_row(cur_eff: EffectiveSelection) -> bool:
            return init_is_custom or _is_custom_terminal(cur_eff)

        def _custom_reference_eff() -> EffectiveSelection:
            return draft_eff if _is_custom_terminal(draft_eff) else initial_eff

        def _terminal_knobs_changed(cur_eff: EffectiveSelection) -> bool:
            return (
                cur_eff.terminal_look != initial_eff.terminal_look
                or cur_eff.terminal_bg_shift != initial_eff.terminal_bg_shift
                or cur_eff.prompt_roles != initial_eff.prompt_roles
                or cur_eff.dircolor_roles != initial_eff.dircolor_roles
                or cur_eff.surface_roles != initial_eff.surface_roles
            )

        def _compute_staged_tabs(cur_eff: EffectiveSelection) -> dict[str | None, str]:
            staged: dict[str | None, str] = {}
            if cur_eff.main_palette != initial_eff.main_palette:
                staged[None] = cur_eff.main_palette
            if _terminal_knobs_changed(cur_eff) or any(
                cur_eff.exceptions.get(t) != initial_eff.exceptions.get(t) for t in ("ghostty", "shell")
            ):
                staged[LOOKS_TAB] = (
                    cur_eff.terminal_look
                    or (CUSTOM_LOOK_ROW if _is_custom_terminal(cur_eff) else FOLLOW_MAIN_ROW)
                )
            for a in EDITOR_APPS:
                init_val = initial_eff.exceptions.get(a)
                cur_val = cur_eff.exceptions.get(a)
                if cur_val != init_val:
                    staged[a] = FOLLOW_MAIN_ROW if cur_val is None else cur_val
            return staged

        def _default_cursor_for_tab(t_idx: int) -> int:
            t_app = TABS[t_idx]
            items = _items_for_tab(
                ordered_ids,
                t_app,
                look_ids,
                include_custom_look=_has_custom_look_row(draft_eff),
            )
            if t_app is None:
                saved = draft_eff.main_palette
            elif t_app == LOOKS_TAB:
                if draft_eff.terminal_look:
                    saved = draft_eff.terminal_look
                elif _is_custom_terminal(draft_eff):
                    saved = CUSTOM_LOOK_ROW
                else:
                    saved = FOLLOW_MAIN_ROW
            else:
                saved = draft_eff.exceptions.get(t_app, FOLLOW_MAIN_ROW)
            return items.index(saved) if saved in items else 0

        cursor = _default_cursor_for_tab(tab_idx)

        all_live_apps: tuple[str, ...] = () if no_live else tuple(a for a in VALID_APPS if a in LIVE_PREVIEW_APPS)
        sh_init = initial_eff.per_app["shell"]
        pre_pick_shell_palette = catalog.palettes.get(sh_init)
        tx = PreviewTransaction(ctx=ctx, live_apps=all_live_apps)
        if all_live_apps:
            tx.capture_initial()

        cancelled_by_signal = {"flag": False}
        resized_by_signal = {"flag": False}

        def _on_signal(_signum, _frame) -> None:
            cancelled_by_signal["flag"] = True

        def _on_winch(_signum, _frame) -> None:
            resized_by_signal["flag"] = True

        prev_handlers: dict[int, object] = {}
        is_real_tty = read_key_fn is None and in_stream.isatty()
        fd = in_stream.fileno() if is_real_tty else -1
        old_termios = None
        wakeup_r: int | None = None
        wakeup_w: int | None = None
        prev_wakeup_fd: int | None = None

        show_help = False
        malformed_msg: str | None = (
            f"Malformed {short_path(local_config_path(ctx.xdg_config_home), ctx.home)} — fix it or run 'theme reset' before saving"
            if local.malformed
            else None
        )
        error_msg: str | None = None
        notice_msg: str | None = None
        live_shell_scheme = load_live_shell_scheme(ctx.repo_root)
        init_tab_app = TABS[tab_idx]
        cur_tab_unmanaged = bool(
            init_tab_app not in (None, LOOKS_TAB) and initial_eff.exceptions.get(init_tab_app) == UNMANAGED_VALUE
        )
        pending_preview_at: float | None = None
        osc_touched = False
        last_osc_mode = "none"
        action = "cancel"

        def _restore_initial_terminal_local(base_local: SelectionDoc) -> SelectionDoc:
            restored = with_updated_selection(
                base_local,
                terminal_look=initial_eff.terminal_look,
                terminal_bg_shift=initial_eff.terminal_bg_shift,
                reset_surface=True,
                surface_updates=init_local_mat.surface_dict() or None,
                reset_prompt=True,
                prompt_updates=init_local_mat.prompt_dict() or None,
                reset_dircolors=True,
                dircolor_updates=init_local_mat.dircolors_dict() or None,
            )
            for term_app in ("ghostty", "shell"):
                init_exc = initial_eff.exceptions.get(term_app)
                if init_exc is None:
                    restored = with_updated_selection(restored, app=term_app, unset=True)
                else:
                    restored = with_updated_selection(restored, palette_id=init_exc, app=term_app)
            return restored

        def _candidate_local_and_apps(
            base_local: SelectionDoc,
            base_eff: EffectiveSelection,
            t_idx: int,
            cur_pos: int,
        ) -> tuple[SelectionDoc, tuple[str, ...]]:
            t_app = TABS[t_idx]
            chosen = _items_for_tab(
                ordered_ids,
                t_app,
                look_ids,
                include_custom_look=_has_custom_look_row(base_eff),
            )[cur_pos]
            if t_app is None:
                following = base_eff.following_apps()
                clear_look = any(a in APP_GROUPS["terminal"] for a in following) and chosen != base_eff.main_palette
                cand_local = with_updated_selection(
                    base_local,
                    palette_id=chosen,
                    terminal_look=None if clear_look else base_local.terminal_look,
                )
                target_apps = following
            elif t_app == LOOKS_TAB:
                if chosen == CUSTOM_LOOK_ROW:
                    if _is_custom_terminal(base_eff):
                        cand_local = base_local
                    else:
                        cand_local = _restore_initial_terminal_local(base_local)
                elif chosen == FOLLOW_MAIN_ROW:
                    cand_local = with_updated_selection(
                        base_local,
                        apps=("ghostty", "shell"),
                        unset=True,
                        terminal_look=None,
                        terminal_bg_shift=0,
                        reset_surface=True,
                        reset_prompt=True,
                        reset_dircolors=True,
                    )
                else:
                    lk = look_catalog.looks[chosen]
                    cand_local = with_updated_selection(
                        base_local,
                        palette_id=lk.palette,
                        apps=("ghostty", "shell"),
                        terminal_look=lk.id,
                        terminal_bg_shift=lk.bg_shift,
                        reset_surface=True,
                        surface_updates=lk.resolved_surface(),
                        reset_prompt=True,
                        prompt_updates=lk.resolved_prompt(),
                        reset_dircolors=True,
                        dircolor_updates=lk.resolved_dircolors(),
                    )
                target_apps = _terminal_host_apps
            elif chosen == FOLLOW_MAIN_ROW:
                cand_local = with_updated_selection(
                    base_local,
                    app=t_app,
                    unset=True,
                )
                target_apps = (t_app,)
            else:
                cand_local = with_updated_selection(
                    base_local,
                    palette_id=chosen,
                    app=t_app,
                )
                target_apps = (t_app,)
            return cand_local, target_apps

        def _sync_preview_to_draft() -> None:
            """Reconcile live preview files & terminal OSC to `draft_eff`, discarding un-staged hover."""
            nonlocal osc_touched, last_osc_mode, pending_preview_at, error_msg
            pending_preview_at = None
            if no_live:
                return
            term_changed = _terminal_knobs_changed(draft_eff)
            to_rollback: list[str] = []
            to_preview: list[str] = []
            for a in all_live_apps:
                if draft_eff.per_app[a] == UNMANAGED_VALUE:
                    to_rollback.append(a)
                    continue
                app_changed = draft_eff.per_app[a] != initial_eff.per_app[a] or (
                    term_changed and a in _terminal_host_apps
                )
                if not app_changed:
                    to_rollback.append(a)
                else:
                    to_preview.append(a)
            if to_rollback:
                tx.rollback_apps(to_rollback)
            if to_preview:
                errs = tx.preview_effective(draft_eff, catalog=catalog, target_apps=to_preview)
                if errs:
                    error_msg = errs[0]

            term_mode = detect_osc_mode(env_map, VALID_APPS)
            if term_mode != "none":
                draft_pid = draft_eff.per_app[term_mode]
                osc_diff = draft_pid != initial_eff.per_app[term_mode] or term_changed
                if osc_diff and draft_pid in catalog.palettes:
                    osc_pal = catalog.palettes[draft_pid]
                    _safe_write_tty(
                        out_stream,
                        build_osc_palette_seq(
                            osc_pal,
                            term_mode,
                            terminal_bg_shift=draft_eff.terminal_bg_shift,
                            surface_roles=draft_eff.surface_roles,
                        ),
                    )
                    osc_touched = True
                    last_osc_mode = term_mode
                elif osc_touched and last_osc_mode != "none":
                    _safe_write_tty(
                        out_stream,
                        build_osc_reset_seq(last_osc_mode, restore_shell_palette=pre_pick_shell_palette),
                    )
                    osc_touched = False
                    last_osc_mode = "none"

        def _flush_live_preview() -> None:
            nonlocal osc_touched, last_osc_mode, error_msg
            if no_live:
                return
            cand_local, target_apps = _candidate_local_and_apps(draft_local, draft_eff, tab_idx, cursor)
            if not target_apps:
                return
            cand_eff = resolve_effective(seed, cand_local, catalog, local_exists=True)
            errs = tx.preview_effective(cand_eff, catalog=catalog, target_apps=target_apps)
            if errs:
                error_msg = errs[0]

            cur_osc = detect_osc_mode(env_map, target_apps)
            if cur_osc != "none" and cand_eff.per_app[cur_osc] in catalog.palettes:
                osc_pal = catalog.palettes[cand_eff.per_app[cur_osc]]
                _safe_write_tty(
                    out_stream,
                    build_osc_palette_seq(
                        osc_pal,
                        cur_osc,
                        terminal_bg_shift=cand_eff.terminal_bg_shift,
                        surface_roles=cand_eff.surface_roles,
                    ),
                )
                osc_touched = True
                last_osc_mode = cur_osc

        def _switch_tab(new_idx: int) -> None:
            nonlocal tab_idx, cursor, notice_msg, cur_tab_unmanaged
            if new_idx == tab_idx:
                return
            notice_msg = None
            _sync_preview_to_draft()
            tab_idx = new_idx
            cursor = _default_cursor_for_tab(tab_idx)
            cur_tab = TABS[tab_idx]
            cur_tab_unmanaged = bool(
                cur_tab not in (None, LOOKS_TAB) and draft_eff.exceptions.get(cur_tab) == UNMANAGED_VALUE
            )

        def _rollback_all() -> list[str]:
            nonlocal osc_touched, last_osc_mode
            if osc_touched and last_osc_mode != "none":
                _safe_write_tty(
                    out_stream,
                    build_osc_reset_seq(last_osc_mode, restore_shell_palette=pre_pick_shell_palette),
                )
                osc_touched = False
                last_osc_mode = "none"
            return tx.rollback()

        try:
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                try:
                    prev_handlers[sig] = signal.getsignal(sig)
                    signal.signal(sig, _on_signal)
                except (ValueError, OSError):
                    pass
            if hasattr(signal, "SIGWINCH"):
                try:
                    prev_handlers[signal.SIGWINCH] = signal.getsignal(signal.SIGWINCH)
                    signal.signal(signal.SIGWINCH, _on_winch)
                except (ValueError, OSError):
                    pass

            if is_real_tty:
                old_termios = termios.tcgetattr(fd)
                tty.setcbreak(fd)
                # Disable ISIG so Ctrl-C arrives directly as \x03 and Ctrl-Z cannot suspend while holding lock
                cur_attrs = termios.tcgetattr(fd)
                cur_attrs[3] &= ~termios.ISIG
                termios.tcsetattr(fd, termios.TCSADRAIN, cur_attrs)
                # Wakeup pipe guarantees instant select() return on SIGWINCH / SIGTERM / SIGHUP (PEP 475)
                try:
                    wakeup_r, wakeup_w = os.pipe()
                    os.set_blocking(wakeup_r, False)
                    os.set_blocking(wakeup_w, False)
                    prev_wakeup_fd = signal.set_wakeup_fd(wakeup_w, warn_on_full_buffer=False)
                except (ValueError, OSError):
                    if wakeup_r is not None:
                        os.close(wakeup_r)
                        wakeup_r = None
                    if wakeup_w is not None:
                        os.close(wakeup_w)
                        wakeup_w = None
                _safe_write_tty(out_stream, "\x1b[?1049h\x1b[?25l")

            while True:
                if cancelled_by_signal["flag"]:
                    action = "cancel"
                    break

                custom_ref = _custom_reference_eff()
                frame = render_picker_frame(
                    ordered_ids=ordered_ids,
                    catalog=catalog,
                    tab_idx=tab_idx,
                    cursor=cursor,
                    main_palette_id=draft_eff.main_palette,
                    exceptions=draft_eff.exceptions,
                    saved_main_id=initial_eff.main_palette,
                    saved_exceptions=initial_eff.exceptions,
                    staged_tabs=_compute_staged_tabs(draft_eff),
                    inactive_apps=inactive_apps,
                    installed_apps=installed_apps,
                    no_live=no_live,
                    notice_msg=notice_msg,
                    show_help=show_help,
                    error_msg=error_msg or malformed_msg,
                    shell_scheme=live_shell_scheme,
                    prompt_roles=draft_eff.prompt_roles,
                    dircolor_roles=draft_eff.dircolor_roles,
                    surface_roles=draft_eff.surface_roles,
                    terminal_bg_shift=draft_eff.terminal_bg_shift,
                    look_catalog=look_catalog,
                    active_look_id=draft_eff.terminal_look,
                    saved_look_id=initial_eff.terminal_look,
                    has_custom_look=_has_custom_look_row(draft_eff),
                    tab_is_custom_look=_is_custom_terminal(draft_eff),
                    saved_is_custom_look=init_is_custom,
                    custom_look_palette_id=custom_ref.per_app["ghostty"],
                    custom_prompt_roles=custom_ref.prompt_roles,
                    custom_dircolor_roles=custom_ref.dircolor_roles,
                    custom_surface_roles=custom_ref.surface_roles,
                    custom_terminal_bg_shift=custom_ref.terminal_bg_shift,
                    cur_tab_unmanaged=cur_tab_unmanaged,
                )
                _safe_write_tty(out_stream, frame)

                timeout: float | None = None
                if pending_preview_at is not None:
                    timeout = max(0.0, pending_preview_at - time.monotonic())

                key = (
                    read_key_fn(fd, timeout)
                    if read_key_fn is not None
                    else read_key(fd, timeout, wakeup_fd=wakeup_r)
                )

                if cancelled_by_signal["flag"]:
                    action = "cancel"
                    break

                if key is None:
                    if resized_by_signal["flag"]:
                        resized_by_signal["flag"] = False
                    if pending_preview_at is not None and time.monotonic() >= pending_preview_at:
                        pending_preview_at = None
                        _flush_live_preview()
                    continue

                if show_help:
                    show_help = False
                    continue

                error_msg = None
                notice_msg = None
                items = _items_for_tab(
                    ordered_ids,
                    TABS[tab_idx],
                    look_ids,
                    include_custom_look=_has_custom_look_row(draft_eff),
                )
                prev_cursor = cursor

                if key == "help":
                    show_help = True
                elif key == "up":
                    cursor = (cursor - 1) % len(items)
                elif key == "down":
                    cursor = (cursor + 1) % len(items)
                elif key == "home":
                    cursor = 0
                elif key == "end":
                    cursor = len(items) - 1
                elif key == "pgup":
                    cursor = max(0, cursor - 5)
                elif key == "pgdn":
                    cursor = min(len(items) - 1, cursor + 5)
                elif key == "select":
                    cur_tab = TABS[tab_idx]
                    chosen = items[cursor]
                    draft_local, _ = _candidate_local_and_apps(draft_local, draft_eff, tab_idx, cursor)
                    draft_eff = resolve_effective(seed, draft_local, catalog, local_exists=True)
                    cur_tab_unmanaged = False
                    new_items = _items_for_tab(
                        ordered_ids,
                        cur_tab,
                        look_ids,
                        include_custom_look=_has_custom_look_row(draft_eff),
                    )
                    if chosen in new_items:
                        cursor = new_items.index(chosen)
                    else:
                        cursor = min(cursor, len(new_items) - 1)
                    _sync_preview_to_draft()
                    if cur_tab is None:
                        notice_msg = f"Staged Main → {chosen} · keep browsing or press Enter to apply"
                    elif cur_tab == LOOKS_TAB:
                        if chosen == CUSTOM_LOOK_ROW:
                            notice_msg = "Kept current CLI terminal · press Enter to apply"
                        elif chosen == FOLLOW_MAIN_ROW:
                            notice_msg = f"Staged Look → Follow Main ({draft_eff.main_palette}) · press Enter to apply"
                        else:
                            lk_name = look_catalog.looks[chosen].name
                            notice_msg = f"Staged Look → {lk_name} · keep browsing or press Enter to apply"
                    elif chosen == FOLLOW_MAIN_ROW:
                        notice_msg = f"Staged {cur_tab} → Follow Main ({draft_eff.main_palette}) · press Enter to apply"
                    else:
                        notice_msg = f"Staged {cur_tab} → {chosen} · keep browsing or press Enter to apply"
                elif key == "unmanage":
                    cur_tab = TABS[tab_idx]
                    if cur_tab in (None, LOOKS_TAB):
                        notice_msg = "Switch to an editor tab (←/→ or 2–6) to set App default (unmanaged)"
                    else:
                        if draft_eff.exceptions.get(cur_tab) == UNMANAGED_VALUE:
                            draft_local = with_updated_selection(
                                draft_local,
                                app=cur_tab,
                                unset=True,
                            )
                            draft_eff = resolve_effective(seed, draft_local, catalog, local_exists=True)
                            cur_tab_unmanaged = False
                            _sync_preview_to_draft()
                            notice_msg = f"Staged {cur_tab} → Follow Main ({draft_eff.main_palette})"
                        else:
                            draft_local = with_updated_selection(
                                draft_local,
                                palette_id=UNMANAGED_VALUE,
                                app=cur_tab,
                            )
                            draft_eff = resolve_effective(seed, draft_local, catalog, local_exists=True)
                            cur_tab_unmanaged = True
                            _sync_preview_to_draft()
                            notice_msg = f"Staged {cur_tab} → App default (unmanaged) · press Enter to apply"
                elif key == "unstage":
                    cur_tab = TABS[tab_idx]
                    staged_now = _compute_staged_tabs(draft_eff)
                    if cur_tab in staged_now:
                        if cur_tab is None:
                            draft_local = with_updated_selection(draft_local, palette_id=initial_eff.main_palette)
                            label = "Main"
                        elif cur_tab == LOOKS_TAB:
                            draft_local = _restore_initial_terminal_local(draft_local)
                            label = "Looks"
                        else:
                            init_exc = initial_eff.exceptions.get(cur_tab)
                            if init_exc is None:
                                draft_local = with_updated_selection(draft_local, app=cur_tab, unset=True)
                            else:
                                draft_local = with_updated_selection(draft_local, palette_id=init_exc, app=cur_tab)
                            label = cur_tab
                        draft_eff = resolve_effective(seed, draft_local, catalog, local_exists=True)
                        if (
                            initial_eff.terminal_look is not None
                            and draft_local.terminal_look is None
                            and draft_eff.per_app["ghostty"] == initial_eff.per_app["ghostty"]
                            and draft_eff.per_app["shell"] == initial_eff.per_app["shell"]
                            and draft_eff.terminal_bg_shift == initial_eff.terminal_bg_shift
                            and draft_eff.prompt_roles == initial_eff.prompt_roles
                            and draft_eff.dircolor_roles == initial_eff.dircolor_roles
                            and draft_eff.surface_roles == initial_eff.surface_roles
                        ):
                            draft_local = with_updated_selection(
                                draft_local, terminal_look=initial_eff.terminal_look
                            )
                            draft_eff = resolve_effective(seed, draft_local, catalog, local_exists=True)
                        cursor = _default_cursor_for_tab(tab_idx)
                        cur_tab_unmanaged = bool(
                            cur_tab not in (None, LOOKS_TAB) and draft_eff.exceptions.get(cur_tab) == UNMANAGED_VALUE
                        )
                        _sync_preview_to_draft()
                        notice_msg = f"Unstaged {label} (reverted to saved choice)"
                elif key == "tab_next":
                    _switch_tab((tab_idx + 1) % len(TABS))
                elif key == "tab_prev":
                    _switch_tab((tab_idx - 1) % len(TABS))
                elif key.startswith("tab:"):
                    _switch_tab(int(key.split(":", 1)[1]))
                elif key == "enter":
                    if local.malformed:
                        error_msg = f"Refusing to overwrite malformed {short_path(local_config_path(ctx.xdg_config_home), ctx.home)}; run 'theme reset'"
                        continue
                    pending_preview_at = None
                    action = "commit"
                    break
                elif key == "cancel":
                    pending_preview_at = None
                    action = "cancel"
                    break

                if cursor != prev_cursor:
                    cur_tab_unmanaged = False
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
        finally:
            if is_real_tty:
                _safe_write_tty(out_stream, "\x1b[?25h\x1b[?1049l")
                if old_termios is not None:
                    try:
                        termios.tcsetattr(fd, termios.TCSADRAIN, old_termios)
                    except (termios.error, OSError):
                        pass
            if prev_wakeup_fd is not None:
                try:
                    signal.set_wakeup_fd(prev_wakeup_fd)
                except (ValueError, OSError):
                    pass
            for wfd in (wakeup_r, wakeup_w):
                if wfd is not None:
                    try:
                        os.close(wfd)
                    except OSError:
                        pass
            for sig, handler in prev_handlers.items():
                try:
                    signal.signal(sig, handler)  # type: ignore[arg-type]
                except (ValueError, OSError):
                    pass

        if action != "commit":
            for w in _rollback_all():
                sys.stderr.write(f"warning: {w}\n")
            return 0

        # Commit accumulated staged changes + current tab choice (rollback if local save fails!)
        tab_app = TABS[tab_idx]
        chosen_item = _items_for_tab(
            ordered_ids,
            tab_app,
            look_ids,
            include_custom_look=_has_custom_look_row(draft_eff),
        )[cursor]
        if cur_tab_unmanaged and tab_app not in (None, LOOKS_TAB):
            final_local = draft_local
            cur_target_apps: tuple[str, ...] = (tab_app,)
        else:
            final_local, cur_target_apps = _candidate_local_and_apps(draft_local, draft_eff, tab_idx, cursor)
        preview_eff = resolve_effective(seed, final_local, catalog, local_exists=True)
        final_changes = _compute_staged_tabs(preview_eff)

        try:
            if final_changes or initial_eff.local_exists:
                if final_changes:
                    push_history(
                        ctx.xdg_state_home,
                        ctx.repo_root,
                        local,
                        local_existed=initial_eff.local_exists,
                        label="tui",
                    )
                save_local_config(ctx.xdg_config_home, ctx.repo_root, final_local)
                final_eff = resolve_effective(
                    seed,
                    final_local,
                    catalog,
                    local_exists=True,
                    extra_warnings=initial_eff.warnings,
                )
            else:
                final_eff = initial_eff
        except (ConfigError, ThemeIOError, OSError, ValueError) as exc:
            rb_warns = _rollback_all()
            for w in rb_warns:
                sys.stderr.write(f"warning: {w}\n")
            sys.stderr.write(f"{style('error:', RED, BOLD, stream=sys.stderr)} failed saving local config: {exc}\n")
            return 1

        if None in final_changes or tab_app is None:
            apply_apps: tuple[str, ...] = VALID_APPS
        else:
            touched = set(cur_target_apps)
            if LOOKS_TAB in final_changes or tab_app == LOOKS_TAB:
                touched.update(_terminal_host_apps)
            for k in final_changes:
                if k not in (None, LOOKS_TAB):
                    touched.add(k)
            for a in VALID_APPS:
                if final_eff.per_app[a] != initial_eff.per_app[a]:
                    touched.add(a)
            apply_apps = tuple(a for a in VALID_APPS if a in touched)

        quarantined_apps = tx.quarantined_apps()
        apply_apps = tuple(a for a in apply_apps if a not in quarantined_apps)
        tx.mark_committed()

        if is_real_tty:
            _safe_write_tty(out_stream, style("Applying…", DIM))

        results = apply_effective(ctx, final_eff, catalog, apps=apply_apps) if apply_apps else []
        for qapp in sorted(quarantined_apps):
            results.append(
                TargetResult(
                    app=qapp,
                    palette_id=final_eff.per_app[qapp],
                    status="skipped",
                    detail="preserved external edit made during preview (run 'theme apply' to overwrite)",
                )
            )
        if is_real_tty:
            _safe_write_tty(out_stream, "\r\x1b[2K")
        # Promote live-previewed apps that were already written during browsing to 'applied'
        results = [
            replace(r, status="applied")
            if r.status == "unchanged" and r.app in LIVE_PREVIEW_APPS and tx.app_changed_from_initial(r.app)
            else r
            for r in results
        ]
        # Ensure T3+shell reload hint fires even when T3 was already written during live preview
        by_app = {r.app: r for r in results}
        sh_res = by_app.get("shell")
        t3_res = by_app.get("t3")
        if (
            sh_res is not None
            and sh_res.status == "applied"
            and t3_res is not None
            and t3_res.status == "applied"
            and "Shell (auto-syncs on next prompt or apply_palette)" not in sh_res.hints
        ):
            idx = results.index(sh_res)
            results[idx] = replace(
                sh_res,
                hints=sh_res.hints + ("Shell (auto-syncs on next prompt or apply_palette)",),
            )

        # Reconcile terminal OSC to the effective committed terminal palette
        final_osc = detect_osc_mode(env_map, apply_apps)
        if final_osc == "ghostty" and final_eff.per_app["ghostty"] in catalog.palettes:
            eff_ghostty = catalog.palettes[final_eff.per_app["ghostty"]]
            ghostty_res = next((r for r in results if r.app == "ghostty"), None)
            if ghostty_res is not None and not ghostty_res.hints:
                _safe_write_tty(out_stream, build_osc_reset_seq("ghostty"))
            elif osc_touched or (ghostty_res is not None and ghostty_res.status == "applied"):
                _safe_write_tty(
                    out_stream,
                    build_osc_palette_seq(
                        eff_ghostty,
                        "ghostty",
                        terminal_bg_shift=final_eff.terminal_bg_shift,
                        surface_roles=final_eff.surface_roles,
                    ),
                )
        elif final_osc == "shell" and final_eff.per_app["shell"] in catalog.palettes:
            eff_shell = catalog.palettes[final_eff.per_app["shell"]]
            _safe_write_tty(out_stream, build_osc_palette_seq(eff_shell, "shell"))
        elif osc_touched and last_osc_mode != "none":
            _safe_write_tty(
                out_stream,
                build_osc_reset_seq(last_osc_mode, restore_shell_palette=pre_pick_shell_palette),
            )

        def _fmt_pal(pid: str) -> str:
            if pid == UNMANAGED_VALUE:
                return style("App default (unmanaged)", DIM)
            pal = catalog.palettes[pid]
            sw = (format_palette_swatches(pal, compact=True) + " ") if use_color() else ""
            return f"{sw}{style(pid, BOLD)}"

        if final_changes:
            if None in final_changes:
                print(f"{style('Main theme', BOLD)} → {_fmt_pal(final_eff.main_palette)}")
            if LOOKS_TAB in final_changes:
                if final_eff.terminal_look and final_eff.terminal_look in look_catalog.looks:
                    lk = look_catalog.looks[final_eff.terminal_look]
                    print(f"{style('Terminal Look', BOLD)} → {style(lk.name, BOLD)} ({_fmt_pal(lk.palette)})")
                elif final_changes[LOOKS_TAB] == FOLLOW_MAIN_ROW:
                    print(f"{style('Terminal', BOLD)} → Follow Main ({_fmt_pal(final_eff.main_palette)})")
                elif final_changes[LOOKS_TAB] == CUSTOM_LOOK_ROW:
                    print(f"{style('Terminal', BOLD)} → Current (CLI) ({_fmt_pal(final_eff.per_app['ghostty'])})")
            for a in EDITOR_APPS:
                if a not in final_changes:
                    continue
                if final_changes[a] == FOLLOW_MAIN_ROW:
                    print(f"{style(a, BOLD)} → Follow Main ({_fmt_pal(final_eff.main_palette)})")
                else:
                    print(f"{style(a, BOLD)} → {_fmt_pal(final_changes[a])}")
        elif tab_app is None:
            print(f"{style('Main theme', BOLD)} → {_fmt_pal(final_eff.main_palette)}")
        elif tab_app == LOOKS_TAB:
            if chosen_item == CUSTOM_LOOK_ROW:
                print(f"{style('Terminal', BOLD)} → Current (CLI) ({_fmt_pal(final_eff.per_app['ghostty'])})")
            elif chosen_item == FOLLOW_MAIN_ROW:
                print(f"{style('Terminal', BOLD)} → Follow Main ({_fmt_pal(final_eff.main_palette)})")
            else:
                lk = look_catalog.looks[chosen_item]
                print(f"{style('Terminal Look', BOLD)} → {style(lk.name, BOLD)} ({_fmt_pal(lk.palette)})")
        elif cur_tab_unmanaged:
            print(f"{style(tab_app, BOLD)} → {_fmt_pal(UNMANAGED_VALUE)}")
        elif chosen_item == FOLLOW_MAIN_ROW:
            print(f"{style(tab_app, BOLD)} → Follow Main ({_fmt_pal(final_eff.main_palette)})")
        else:
            print(f"{style(tab_app, BOLD)} → {_fmt_pal(chosen_item)}")

        print_warnings(final_eff.warnings, indent="  ", home=ctx.home)
        return print_results(results, home=ctx.home, catalog=catalog, effective=final_eff)
