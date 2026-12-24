"""Interactive full-window theme picker: one main theme + per-app tabs, 100% local."""

from __future__ import annotations

import os
import re
import select
import shutil
import signal
import stat
import sys
import termios
import time
import tty
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from theme.config import (
    VALID_APPS,
    EffectiveSelection,
    SelectionDoc,
    load_local_config,
    load_shared_config,
    local_config_path,
    materialize_local,
    resolve_effective,
    save_local_config,
    shared_config_path,
    with_updated_selection,
)
from theme.io_safety import FileLock, safe_atomic_write, safe_unlink
from theme.palettes import Palette, PaletteCatalog, hex_to_rgb, load_catalog
from theme.targets import (
    LIVE_PREVIEW_APPS,
    TargetContext,
    apply_effective,
    detect_inactive_apps,
    live_preview_paths_for_apps,
)

DEBOUNCE_SECONDS = 0.12
ESC_SEQ_TIMEOUT = 0.05
FOLLOW_MAIN_ROW = "__follow_main__"

# Tab 0 = Main theme; Tabs 1..7 = individual apps in canonical order
TABS: Tuple[Optional[str], ...] = (None,) + VALID_APPS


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


def build_osc_palette_seq(palette: Palette, mode: str) -> str:
    if mode == "none":
        return ""
    parts = [f"\x1b]4;{i};{palette.ansi[f'c{i}']}\x07" for i in range(16)]
    if mode == "ghostty":
        parts.append(f"\x1b]10;{palette.ui['fg']}\x07")
        parts.append(f"\x1b]11;{palette.ui['bg']}\x07")
        parts.append(f"\x1b]12;{palette.ui['cursor']}\x07")
    return "".join(parts)


def build_osc_reset_seq(mode: str, restore_shell_palette: Optional[Palette] = None) -> str:
    if mode == "ghostty":
        return "\x1b]104\x07\x1b]110\x07\x1b]111\x07\x1b]112\x07"
    if mode == "shell" and restore_shell_palette is not None:
        return build_osc_palette_seq(restore_shell_palette, "shell")
    return ""


# ─── Transactional Live-Preview Snapshot & Rollback ──────────────────────────


@dataclass
class FileSnapshot:
    existed: bool
    data: Optional[bytes]
    mode: int


@dataclass
class PreviewTransaction:
    ctx: TargetContext
    live_apps: Tuple[str, ...]
    snapshots: Dict[Path, FileSnapshot] = field(default_factory=dict)
    last_written: Dict[Path, bytes] = field(default_factory=dict)
    mutated: bool = False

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

    def _rollback_paths(self, paths: Iterable[Path]) -> List[str]:
        warnings: List[str] = []
        for path in paths:
            snap = self.snapshots.get(path)
            if snap is None or path not in self.last_written:
                continue
            try:
                if path.is_symlink():
                    warnings.append(f"rollback skipped symlink at {path}")
                    continue
                if path.is_file():
                    cur = path.read_bytes()
                    if cur != self.last_written[path]:
                        warnings.append(
                            f"rollback preserved external edit made to {path} during preview"
                        )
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
            except Exception as exc:
                warnings.append(f"rollback failed for {path}: {exc}")
        return warnings

    def preview_effective(
        self,
        effective: EffectiveSelection,
        *,
        catalog: PaletteCatalog,
        target_apps: Iterable[str],
    ) -> None:
        """Apply live-preview targets for `effective` limited to `target_apps`."""
        active_live = [a for a in self.live_apps if a in set(target_apps)]
        if not active_live:
            return
        if not self.snapshots:
            self.capture_initial()
        apply_effective(
            self.ctx,
            effective,
            catalog,
            apps=active_live,
            reload_apps=False,
            include_hints=False,
        )
        self.mutated = True
        for path in live_preview_paths_for_apps(self.ctx, active_live):
            if path in self.snapshots and path.is_file() and not path.is_symlink():
                self.last_written[path] = path.read_bytes()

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

    def rollback_apps(self, apps: Iterable[str]) -> List[str]:
        """Restore live-preview files for specific `apps` only; leave other previewed apps intact."""
        target_live = [a for a in self.live_apps if a in set(apps)]
        if not target_live:
            return []
        warnings = self._rollback_paths(live_preview_paths_for_apps(self.ctx, target_live))
        self.mutated = bool(self.last_written)
        return warnings

    def rollback(self) -> List[str]:
        """Restore all live-preview files to their pre-pick bytes/absence; skip external edits."""
        if not self.mutated:
            return []
        warnings = self._rollback_paths(list(self.snapshots.keys()))
        self.mutated = bool(self.last_written)
        return warnings


# ─── Key Parsing ─────────────────────────────────────────────────────────────


def parse_key_bytes(raw: bytes) -> str:
    """Decode a single keypress or CSI/SS3 escape sequence into a symbolic action."""
    if not raw:
        return "none"
    if raw == b"\x03":
        return "cancel"
    if raw in (b"\r", b"\n"):
        return "enter"
    if raw == b" ":
        return "select"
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
    if len(raw) == 1 and b"0" <= raw <= b"7":
        return f"tab:{raw[0] - ord('0')}"
    if raw == b"q":
        return "cancel"
    return "noop"


def read_key(fd: int, timeout: Optional[float]) -> Optional[str]:
    """Read one keypress from `fd` with optional timeout (returns None on timeout)."""
    try:
        ready, _, _ = select.select([fd], [], [], timeout)
    except InterruptedError:
        return None
    if not ready:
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


# ─── TUI Frame Renderer (Full-Window Responsive Studio) ──────────────────────

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_ITALIC = "\x1b[3m"
_DIM = "\x1b[2m"


def _fg(hex_color: str) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"\x1b[38;2;{r};{g};{b}m"


def _bg(hex_color: str) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"\x1b[48;2;{r};{g};{b}m"


def _mix_hex(hex_a: str, hex_b: str, weight_b: float) -> str:
    ra, ga, ba = hex_to_rgb(hex_a)
    rb, gb, bb = hex_to_rgb(hex_b)
    w = max(0.0, min(1.0, weight_b))
    r = int(round(ra * (1.0 - w) + rb * w))
    g = int(round(ga * (1.0 - w) + gb * w))
    b = int(round(ba * (1.0 - w) + bb * w))
    return f"#{r:02X}{g:02X}{b:02X}"


def _vis_len(text: str) -> int:
    return len(_ANSI_RE.sub("", text))


def _clip_ansi(text: str, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if _vis_len(text) <= max_width:
        return text
    out: List[str] = []
    vis = 0
    limit = max_width - 1 if max_width >= 2 else max_width
    pos = 0
    for m in _ANSI_RE.finditer(text):
        chunk = text[pos : m.start()]
        for ch in chunk:
            if vis >= limit:
                break
            out.append(ch)
            vis += 1
        if vis >= limit:
            break
        out.append(m.group(0))
        pos = m.end()
    if vis < limit:
        for ch in text[pos:]:
            if vis >= limit:
                break
            out.append(ch)
            vis += 1
    if max_width >= 2:
        out.append("…")
    return "".join(out)


def _fill(text: str, width: int, bg_hex: str) -> str:
    """Clip and right-pad `text` to exact `width` visible columns on solid `bg_hex`."""
    if width <= 0:
        return ""
    clipped = _clip_ansi(text, width)
    pad = max(0, width - _vis_len(clipped))
    bg_code = _bg(bg_hex)
    painted = clipped.replace(_RESET, _RESET + bg_code)
    return f"{bg_code}{painted}{' ' * pad}{_RESET}"


def _box_card(
    title_left: str,
    title_right: str,
    body_lines: Sequence[str],
    *,
    width: int,
    palette: Palette,
    bg_outer: str,
) -> List[str]:
    u = palette.ui
    inner_w = max(4, width - 2)
    bdr = _fg(u["border"])
    rows: List[str] = []

    title_bg = u["bg_surface"]
    gap = max(1, inner_w - _vis_len(title_left) - _vis_len(title_right) - 2)
    header_inner = f" {title_left}{' ' * gap}{title_right} "
    rows.append(_fill(f"{bdr}╭{'─' * inner_w}╮", width, bg_outer))
    rows.append(
        f"{_bg(bg_outer)}{bdr}│{_fill(header_inner, inner_w, title_bg)}{_bg(bg_outer)}{bdr}│{_RESET}"
    )

    for line in body_lines:
        rows.append(
            f"{_bg(bg_outer)}{bdr}│{_fill(line, inner_w, u['bg'])}{_bg(bg_outer)}{bdr}│{_RESET}"
        )

    rows.append(_fill(f"{bdr}╰{'─' * inner_w}╯", width, bg_outer))
    return rows


def _build_python_preview(pal: Palette, inner_w: int) -> List[str]:
    u = pal.ui
    s = pal.syntax
    bg_hi = u["bg_surface"]
    ln_c = _fg(u["fg_subtle"])
    ln_hi = _fg(u["accent"])

    def _ln(num: int, code: str, *, highlight: bool = False) -> str:
        gutter = f"{ln_hi if highlight else ln_c} {num:>2} │ "
        if highlight:
            return _fill(f"{gutter}{code}", inner_w, bg_hi)
        return f"{gutter}{code}"

    kw = _fg(s["keyword"])
    fn = _fg(s["function"])
    ty = _fg(s["type"])
    st = _fg(s["string"])
    nu = _fg(s["number"])
    co = _fg(s["constant"])
    cm = _fg(s["comment"])
    va = _fg(s["variable"])
    pr = _fg(s["parameter"])
    pp = _fg(s["property"])
    op = _fg(s["operator"])
    pu = _fg(s["punctuation"])
    er = _fg(s["error"])
    wa = _fg(s["warning"])

    return [
        _ln(1, f"{cm}{_ITALIC}# Evaluate palette contrast & render atomic targets{_RESET}"),
        _ln(2, f"{kw}@dataclass{pu}({pr}frozen{op}={co}True{pu})"),
        _ln(3, f"{kw}class {ty}{_ITALIC}ThemeSpec{_RESET}{pu}:"),
        _ln(4, f"    {pp}name{pu}: {ty}str {op}= {st}\"{pal.id}\""),
        _ln(5, f"    {pp}slots{pu}: {ty}int {op}= {nu}16  {cm}{_ITALIC}# ANSI c0..c15{_RESET}"),
        _ln(6, f"    {pp}min_contrast{pu}: {ty}float {op}= {nu}1.06"),
        _ln(7, ""),
        _ln(
            8,
            f"{kw}def {fn}apply_palette{pu}({pr}spec{pu}: {ty}ThemeSpec{pu}, {pr}dry_run{pu}: {ty}bool {op}= {co}False{pu}) -> {ty}int{pu}:",
            highlight=True,
        ),
        _ln(9, f"    {va}colors {op}= {pu}{{{st}\"bg\"{pu}: {st}\"{u['bg']}\"{pu}, {st}\"accent\"{pu}: {st}\"{u['accent']}\"{pu}}}"),
        _ln(10, f"    {kw}if {kw}not {va}spec{pu}.{pp}slots {op}>= {nu}16{pu}:"),
        _ln(11, f"        {kw}raise {ty}ValueError{pu}({st}f\"invalid {{spec.name}}\"{pu})  {er}● error{_RESET}"),
        _ln(12, f"    {kw}return {nu}0 {kw}if {va}dry_run {kw}else {fn}write_all{pu}({va}colors{pu})  {wa}▲ warn{_RESET}"),
    ]


def _build_diff_preview(pal: Palette, inner_w: int) -> List[str]:
    u = pal.ui
    s = pal.syntax
    del_bg = _mix_hex(u["bg"], s["deleted"], 0.16)
    add_bg = _mix_hex(u["bg"], s["added"], 0.14)
    mod_bg = _mix_hex(u["bg"], s["modified"], 0.12)
    mu = _fg(u["fg_subtle"])
    fg = _fg(u["fg"])
    kw = _fg(s["keyword"])
    fn = _fg(s["function"])
    st = _fg(s["string"])
    pu = _fg(s["punctuation"])

    return [
        _fill(
            f" {_fg(s['modified'])}@@ -84,4 +84,5 @@ {mu}def safe_atomic_write(path, data):",
            inner_w,
            mod_bg,
        ),
        f" {mu}84   {kw}if {fg}path{pu}.{fn}exists{pu}() {kw}and {fg}path{pu}.{fn}read_bytes{pu}() == {fg}data:",
        f" {mu}85       {kw}return {fg}False",
        _fill(
            f" {_fg(s['deleted'])}86 -     os.write(fd, data)  # non-atomic overwrite",
            inner_w,
            del_bg,
        ),
        _fill(
            f" {_fg(s['added'])}86 +     tmp = mkstemp(prefix={st}\".global-theme.\"{_fg(s['added'])}, suffix={st}\".tmp\"{_fg(s['added'])})",
            inner_w,
            add_bg,
        ),
        _fill(
            f" {_fg(s['added'])}87 +     os.chmod(tmp, 0o644) && os.replace(tmp, path)",
            inner_w,
            add_bg,
        ),
    ]


def _build_terminal_preview(pal: Palette) -> List[str]:
    u = pal.ui
    a = pal.ansi
    s = pal.syntax
    mu = _fg(u["fg_muted"])
    fg = _fg(u["fg"])
    return [
        f" {_fg(a['c6'])}{_BOLD}athena{_RESET} {_fg(a['c4'])}~/dotfiles{_RESET} {_fg(a['c5'])}on  dot-v2{_RESET} {_fg(a['c2'])}❯{_RESET} {fg}theme status",
        f" {_fg(a['c2'])}✓{_RESET} {fg}ghostty  {_fg(a['c2'])}✓{_RESET} {fg}zed  {_fg(a['c2'])}✓{_RESET} {fg}sublime  {_fg(a['c2'])}✓{_RESET} {fg}vscode  {_fg(a['c2'])}✓{_RESET} {fg}t3  {_fg(a['c3'])}●{_RESET} {mu}bat/delta",
        f" {_fg(s['property'])}\"default\"{_fg(s['punctuation'])}: {_fg(s['string'])}\"{pal.id}\"{_fg(s['punctuation'])},  {_fg(s['property'])}\"t3_base\"{_fg(s['punctuation'])}: {_fg(s['string'])}\"t3-clawd-custom\"{_fg(s['punctuation'])},  {_fg(s['property'])}\"synced\"{_fg(s['punctuation'])}: {_fg(s['constant'])}true",
    ]


def _render_tab_bar(
    *,
    tab_idx: int,
    exceptions: Mapping[str, str],
    pal: Palette,
    cols: int,
    staged_tabs: Optional[Mapping[Optional[str], str]] = None,
    inactive_apps: Optional[Mapping[str, str]] = None,
) -> str:
    u = pal.ui
    s = pal.syntax
    bg = u["bg_surface"]
    staged = staged_tabs or {}
    inactive = inactive_apps or {}
    parts: List[str] = []
    compact = cols < 112

    for idx, tab_app in enumerate(TABS):
        is_cur = idx == tab_idx
        is_staged = tab_app in staged
        is_inactive = tab_app is not None and tab_app in inactive
        if tab_app is None:
            label = "+Main" if is_staged else "Main"
            has_exc = False
        else:
            exc_pal = exceptions.get(tab_app)
            has_exc = exc_pal is not None
            prefix = "+" if is_staged else ""
            suffix = "!" if is_inactive else ""
            if has_exc and not compact:
                short_exc = exc_pal if len(exc_pal) <= 10 else exc_pal[:9] + "…"
                label = f"{prefix}{tab_app}·{short_exc}{suffix}"
            elif has_exc:
                label = f"{prefix}{tab_app}*{suffix}"
            else:
                label = f"{prefix}{tab_app}{suffix}"

        if is_cur:
            parts.append(f"{_bg(u['accent'])}{_fg(u['accent_fg'])}{_BOLD} ‹ {label} › {_RESET}{_bg(bg)}")
        elif is_staged:
            parts.append(f"{_fg(s['added'])}{_BOLD} {label} {_RESET}{_bg(bg)}")
        elif is_inactive or has_exc:
            parts.append(f"{_fg(s['warning'])} {label} ")
        else:
            parts.append(f"{_fg(u['fg_muted'])} {label} ")

    left = " " + "".join(parts)
    right = f"{_fg(u['fg_subtle'])}←/→ or 0-7 "
    gap = max(1, cols - _vis_len(left) - _vis_len(right))
    return _fill(f"{left}{' ' * gap}{right}", cols, bg)


def _build_left_sidebar(
    *,
    items: Sequence[str],
    catalog: PaletteCatalog,
    cursor: int,
    saved_item: str,
    main_palette_id: str,
    tab_app: Optional[str],
    width: int,
    height: int,
    pal: Palette,
    is_tab_staged: bool = False,
) -> List[str]:
    u = pal.ui
    s = pal.syntax
    a = pal.ansi
    bg = u["bg_chrome"]
    rows: List[str] = []

    staged_tag = f" {_fg(s['added'])}{_BOLD}· staged{_RESET}" if is_tab_staged else ""
    if tab_app is None:
        title = f" {_fg(u['fg_muted'])}{_BOLD}MAIN PALETTE{_RESET} {_fg(u['fg_subtle'])}({len(items)}){staged_tag}"
    else:
        title = f" {_fg(u['fg_muted'])}{_BOLD}{tab_app.upper()} PALETTE{_RESET} {_fg(u['fg_subtle'])}({len(items) - 1}){staged_tag}"
    rows.append(_fill(title, width, bg))

    show_ansi = height >= len(items) + 6
    show_tokens = height >= len(items) + 12
    reserved_bottom = (4 if show_ansi else 0) + (5 if show_tokens else 0)

    list_slots = max(3, min(len(items), height - 2 - reserved_bottom))
    start = 0
    if cursor >= list_slots:
        start = min(cursor - list_slots + 1, len(items) - list_slots)
    end = start + list_slots

    for idx in range(start, end):
        item = items[idx]
        is_sel = idx == cursor
        is_saved = item == saved_item
        mark = "*" if is_saved else " "
        arrow = "▸" if is_sel else " "
        row_bg = u["selection"] if is_sel else bg
        arr_c = _fg(u["accent"]) if is_sel else _fg(u["fg_subtle"])
        mark_c = _fg(u["accent"]) if is_saved else _fg(u["fg_subtle"])

        if item == FOLLOW_MAIN_ROW:
            lbl_c = f"{_BOLD}{_fg(u['accent'])}" if is_sel else _fg(u["accent"])
            line = f" {arr_c}{arrow} {mark_c}{mark} {lbl_c}↩ Follow main ({main_palette_id})"
            rows.append(_fill(line, width, row_bg))
            continue

        p = catalog.palettes[item]
        prov = "priv" if p.source == "private" else "repo"
        sw = "".join(
            f"{_bg(c)} "
            for c in (
                p.ui["bg"],
                p.ui["accent"],
                p.syntax["keyword"],
                p.syntax["string"],
                p.syntax["function"],
            )
        )
        slug_w = max(10, width - 19)
        slug_txt = item if len(item) <= slug_w else item[: slug_w - 1] + "…"
        name_c = f"{_BOLD}{_fg(u['fg'])}" if is_sel else _fg(u["fg_muted"])
        prov_c = _fg(u["fg_subtle"])
        line = f" {arr_c}{arrow} {mark_c}{mark} {name_c}{slug_txt:<{slug_w}} {sw}{_bg(row_bg)} {prov_c}[{prov}]"
        rows.append(_fill(line, width, row_bg))

    if end < len(items) or start > 0:
        rows.append(
            _fill(
                f" {_fg(u['fg_subtle'])}({start + 1}–{end} of {len(items)})",
                width,
                bg,
            )
        )

    if show_tokens:
        rows.append(_fill(f" {_fg(u['border'])}{'─' * max(1, width - 2)}", width, bg))
        rows.append(_fill(f" {_fg(u['fg_muted'])}{_BOLD}TOKENS", width, bg))
        rows.append(
            _fill(
                f" {_bg(u['bg'])}  {_bg(bg)} {_fg(u['fg_subtle'])}bg {u['bg']}  "
                f"{_bg(u['accent'])}  {_bg(bg)} {_fg(u['fg_subtle'])}acc {u['accent']}",
                width,
                bg,
            )
        )
        rows.append(
            _fill(
                f" {_bg(u['bg_surface'])}  {_bg(bg)} {_fg(u['fg_subtle'])}sf {u['bg_surface']}  "
                f"{_bg(u['fg'])}  {_bg(bg)} {_fg(u['fg_subtle'])}fg  {u['fg']}",
                width,
                bg,
            )
        )
        syn_chips = " ".join(
            f"{_fg(s[k])}{lbl}"
            for k, lbl in (
                ("keyword", "kw"),
                ("function", "fn"),
                ("string", "str"),
                ("type", "typ"),
                ("number", "num"),
                ("parameter", "prm"),
                ("comment", "cmt"),
            )
        )
        rows.append(_fill(f" {syn_chips}", width, bg))

    if show_ansi:
        rows.append(_fill(f" {_fg(u['border'])}{'─' * max(1, width - 2)}", width, bg))
        rows.append(_fill(f" {_fg(u['fg_muted'])}{_BOLD}ANSI 0..15", width, bg))
        row_lo = " ".join(
            f"{_bg(a[f'c{i}'])}{_fg(u['fg'] if i == 0 else u['bg_chrome'])}{i:02d}{_bg(bg)}"
            for i in range(8)
        )
        row_hi = " ".join(
            f"{_bg(a[f'c{i}'])}{_fg(u['bg_chrome'])}{i:02d}{_bg(bg)}"
            for i in range(8, 16)
        )
        rows.append(_fill(f" {row_lo}", width, bg))
        rows.append(_fill(f" {row_hi}", width, bg))

    while len(rows) < height:
        rows.append(_fill("", width, bg))
    return rows[:height]


def _build_right_preview(
    *,
    pal: Palette,
    width: int,
    height: int,
) -> List[str]:
    u = pal.ui
    s = pal.syntax
    bg = u["bg_chrome"]
    card_w = max(24, width - 2)
    inner_w = max(20, card_w - 2)
    rows: List[str] = []

    py_lines = _build_python_preview(pal, inner_w)
    diff_lines = _build_diff_preview(pal, inner_w)
    term_lines = _build_terminal_preview(pal)

    include_term = height >= 26
    include_diff = height >= 16

    reserved = 0
    if include_diff:
        reserved += len(diff_lines) + 4
    if include_term:
        reserved += len(term_lines) + 4

    py_budget = max(5, height - reserved - 3)
    py_card = _box_card(
        f"{_fg(u['fg'])}{_BOLD}train.py{_RESET}  {_fg(u['fg_muted'])}Python",
        f"{_fg(u['accent'])}● {_fg(u['fg_muted'])}{pal.name}",
        py_lines[: min(len(py_lines), py_budget)],
        width=card_w,
        palette=pal,
        bg_outer=bg,
    )
    for ln in py_card:
        rows.append(_fill(f" {ln}", width, bg))

    if include_diff and len(rows) + 5 <= height:
        rows.append(_fill("", width, bg))
        diff_budget = max(3, height - len(rows) - (len(term_lines) + 4 if include_term else 0) - 3)
        diff_card = _box_card(
            f"{_fg(u['fg'])}{_BOLD}lib/theme/io_safety.py{_RESET}  {_fg(u['fg_muted'])}git diff (delta)",
            f"{_fg(s['added'])}+3 {_fg(s['deleted'])}-2",
            diff_lines[: min(len(diff_lines), diff_budget)],
            width=card_w,
            palette=pal,
            bg_outer=bg,
        )
        for ln in diff_card:
            rows.append(_fill(f" {ln}", width, bg))

    if include_term and len(rows) + 5 <= height:
        rows.append(_fill("", width, bg))
        term_budget = max(2, height - len(rows) - 3)
        term_card = _box_card(
            f"{_fg(u['fg'])}{_BOLD}terminal & config{_RESET}  {_fg(u['fg_muted'])}bash · theme.toml",
            f"{_fg(u['fg_subtle'])}ANSI + JSON",
            term_lines[: min(len(term_lines), term_budget)],
            width=card_w,
            palette=pal,
            bg_outer=bg,
        )
        for ln in term_card:
            rows.append(_fill(f" {ln}", width, bg))

    while len(rows) < height:
        rows.append(_fill("", width, bg))
    return rows[:height]


def _render_help_body(pal: Palette, cols: int, body_h: int) -> List[str]:
    u = pal.ui
    bg = u["bg_chrome"]
    card_w = min(cols - 4, 74)
    acc = _fg(u["accent"])
    fg = _fg(u["fg"])
    mu = _fg(u["fg_muted"])
    sub = _fg(u["fg_subtle"])

    help_lines = [
        f" {_BOLD}{fg}How it works (two rules)",
        f"   {acc}1.{_RESET} {mu}Every app follows the {fg}Main{_RESET}{mu} theme, unless you give that app its own theme.",
        f"   {acc}2.{_RESET} {mu}Everything here saves to {fg}~/.config/dot/theme.toml{_RESET}{mu} only — never dirties Git.",
        "",
        f" {_BOLD}{fg}Controls",
        f"   {acc}↑ / ↓{_RESET}  or  {acc}j / k{_RESET}     {mu}Browse palettes (live-previews zed, sublime, t3 & terminal)",
        f"   {acc}← / →{_RESET}  or  {acc}Tab{_RESET}       {mu}Switch between Main and any individual app (or press 0–7)",
        f"   {acc}Space{_RESET}                {mu}Select this tab's choice and stay open to edit more apps",
        f"   {acc}Enter{_RESET}                {mu}Apply all selected changes (plus current tab) and exit",
        f"   {acc}Esc / q / Ctrl-C{_RESET}     {mu}Cancel everything and restore all files & terminal colors",
        "",
        f"   {sub}CLI tips: theme status · theme follow --all · theme reset · theme seed <id>",
    ]

    card = _box_card(
        f"{_BOLD}{fg}Quick Guide",
        f"{acc}press any key to close",
        help_lines[: max(6, body_h - 4)],
        width=card_w,
        palette=pal,
        bg_outer=bg,
    )
    pad_left = max(0, (cols - card_w) // 2)
    pad_top = max(0, (body_h - len(card)) // 2)
    rows: List[str] = []
    for _ in range(pad_top):
        rows.append(_fill("", cols, bg))
    for ln in card:
        rows.append(_fill(f"{' ' * pad_left}{ln}", cols, bg))
    while len(rows) < body_h:
        rows.append(_fill("", cols, bg))
    return rows[:body_h]


def _items_for_tab(ordered_ids: Sequence[str], tab_app: Optional[str]) -> Tuple[str, ...]:
    if tab_app is None:
        return tuple(ordered_ids)
    return (FOLLOW_MAIN_ROW,) + tuple(ordered_ids)


def _preview_palette_for_item(item: str, main_palette_id: str, catalog: PaletteCatalog) -> Palette:
    pid = main_palette_id if item == FOLLOW_MAIN_ROW else item
    return catalog.palettes[pid]


def _format_staged_entry(tab_app: Optional[str], value: str) -> str:
    label = "Main" if tab_app is None else tab_app
    if value == FOLLOW_MAIN_ROW:
        return f"{label}→main"
    return f"{label}→{value}"


def _build_impact_line(
    *,
    tab_app: Optional[str],
    selected_item: str,
    main_palette_id: str,
    exceptions: Mapping[str, str],
    pal: Palette,
    staged_tabs: Optional[Mapping[Optional[str], str]] = None,
    inactive_apps: Optional[Mapping[str, str]] = None,
) -> str:
    u = pal.ui
    s = pal.syntax
    staged = staged_tabs or {}
    inactive = inactive_apps or {}
    other_staged = [
        _format_staged_entry(k, v)
        for k, v in staged.items()
        if k != tab_app
    ]
    staged_suffix = (
        f"  {_fg(s['added'])}{_BOLD}+{len(other_staged)} staged:{_RESET} "
        f"{_fg(u['fg_muted'])}{', '.join(other_staged)}"
        if other_staged
        else ""
    )

    if tab_app is None:
        inact_names = [a for a in VALID_APPS if a in inactive]
        inact_suffix = (
            f"  {_fg(s['warning'])}· ! inactive: {', '.join(inact_names)}"
            if inact_names
            else ""
        )
        following_n = len(VALID_APPS) - len(exceptions)
        if not exceptions:
            base = f" {_fg(u['fg'])}Changes all {len(VALID_APPS)} apps"
            tail = (staged_suffix + inact_suffix) or f"  {_fg(u['fg_subtle'])}· {pal.description}"
            return f"{base}{tail}"
        if following_n == 0:
            base = f" {_fg(s['warning'])}No apps follow main{_RESET}"
            tail = (staged_suffix + inact_suffix) or f" {_fg(u['fg_muted'])}· switch to an app tab or run 'theme follow --all'"
            return f"{base}{tail}"
        exc_txt = ", ".join(f"{a} stays on {v}" for a, v in sorted(exceptions.items()))
        return f" {_fg(u['fg'])}Changes {following_n} apps  {_fg(s['warning'])}· {exc_txt}{staged_suffix}{inact_suffix}"

    if tab_app in inactive:
        return (
            f" {_fg(s['warning'])}{_BOLD}! Not on 'Global Theme'{_RESET} "
            f"{_fg(u['fg_muted'])}— {inactive[tab_app]}{staged_suffix}"
        )

    if selected_item == FOLLOW_MAIN_ROW:
        base = f" {_fg(u['accent'])}Makes {tab_app} follow main ({main_palette_id})"
    else:
        base = f" {_fg(u['fg'])}Applies {selected_item} to {tab_app} only"

    if staged_suffix:
        return f"{base}{staged_suffix}"
    if tab_app == "shell":
        return f"{base}  {_fg(u['fg_subtle'])}· non-Ghostty terminals (set ghostty tab too for Ghostty)"
    if tab_app in LIVE_PREVIEW_APPS:
        return f"{base}  {_fg(s['added'])}· live preview"
    return f"{base}  {_fg(u['fg_subtle'])}· applies on Enter"


def render_picker_frame(
    *,
    ordered_ids: Sequence[str],
    catalog: PaletteCatalog,
    tab_idx: int,
    cursor: int,
    main_palette_id: str,
    exceptions: Mapping[str, str],
    staged_tabs: Optional[Mapping[Optional[str], str]] = None,
    inactive_apps: Optional[Mapping[str, str]] = None,
    notice_msg: Optional[str] = None,
    show_help: bool = False,
    error_msg: Optional[str] = None,
    size: Optional[Tuple[int, int]] = None,
) -> str:
    tab_app = TABS[tab_idx]
    staged = staged_tabs or {}
    items = _items_for_tab(ordered_ids, tab_app)
    selected_item = items[cursor]
    pal = _preview_palette_for_item(selected_item, main_palette_id, catalog)
    saved_item = (
        main_palette_id
        if tab_app is None
        else exceptions.get(tab_app, FOLLOW_MAIN_ROW)
    )

    u = pal.ui
    s = pal.syntax
    if size is not None:
        cols, rows_total = size
    else:
        ts = shutil.get_terminal_size((120, 36))
        cols, rows_total = ts.columns, ts.lines
    cols = max(56, cols)
    rows_total = max(16, rows_total)

    prov = "private (shadows repo)" if pal.id in catalog.shadowed_ids else pal.source
    badge = f"{_bg(u['accent'])}{_fg(u['accent_fg'])}{_BOLD} ◆ THEME {_RESET}"
    hdr_left = (
        f" {badge}  {_fg(u['fg'])}{_BOLD}{pal.name}{_RESET}"
        f" {_fg(u['fg_muted'])}· {pal.id} [{prov}]"
    )
    if staged:
        hdr_status = f"{_fg(s['added'])}{_BOLD}{len(staged)} staged{_RESET}"
    else:
        hdr_status = f"{_fg(u['fg_muted'])}this machine"
    hdr_right = f"{hdr_status}  {_fg(u['accent'])}{cursor + 1}/{len(items)} "
    hdr_gap = max(1, cols - _vis_len(hdr_left) - _vis_len(hdr_right))
    row_header = _fill(f"{hdr_left}{' ' * hdr_gap}{hdr_right}", cols, u["bg_chrome"])
    row_tabs = _render_tab_bar(
        tab_idx=tab_idx,
        exceptions=exceptions,
        pal=pal,
        cols=cols,
        staged_tabs=staged,
        inactive_apps=inactive_apps,
    )

    body_h = max(10, rows_total - 4)
    body_rows: List[str] = []

    if show_help:
        body_rows = _render_help_body(pal, cols, body_h)
    elif cols >= 92:
        left_w = min(42, max(36, cols // 3))
        right_w = cols - left_w - 1
        left_rows = _build_left_sidebar(
            items=items,
            catalog=catalog,
            cursor=cursor,
            saved_item=saved_item,
            main_palette_id=main_palette_id,
            tab_app=tab_app,
            width=left_w,
            height=body_h,
            pal=pal,
            is_tab_staged=(tab_app in staged),
        )
        right_rows = _build_right_preview(pal=pal, width=right_w, height=body_h)
        sep = f"{_bg(u['bg_chrome'])}{_fg(u['border'])}│{_RESET}"
        for lr, rr in zip(left_rows, right_rows):
            body_rows.append(f"{lr}{sep}{rr}")
    else:
        top_h = min(len(items) + 2, max(6, body_h // 2))
        bot_h = max(4, body_h - top_h)
        body_rows.extend(
            _build_left_sidebar(
                items=items,
                catalog=catalog,
                cursor=cursor,
                saved_item=saved_item,
                main_palette_id=main_palette_id,
                tab_app=tab_app,
                width=cols,
                height=top_h,
                pal=pal,
                is_tab_staged=(tab_app in staged),
            )
        )
        body_rows.extend(_build_right_preview(pal=pal, width=cols, height=bot_h))

    if error_msg:
        info_txt = f" {_fg(s['error'])}{_BOLD}✗ {error_msg}"
    elif notice_msg:
        info_txt = f" {_fg(s['added'])}{_BOLD}✓ {notice_msg}"
    else:
        info_txt = _build_impact_line(
            tab_app=tab_app,
            selected_item=selected_item,
            main_palette_id=main_palette_id,
            exceptions=exceptions,
            pal=pal,
            staged_tabs=staged,
            inactive_apps=inactive_apps,
        )
    row_info = _fill(info_txt, cols, u["bg_chrome"])

    def _cap(k: str, label: str) -> str:
        return f"{_bg(u['bg_hover'])}{_fg(u['accent'])}{_BOLD} {k} {_RESET}{_bg(u['bg_surface'])}{_fg(u['fg_muted'])} {label}"

    ft_left = (
        f" {_cap('↑/↓', 'Palette')} "
        f"{_cap('←/→', 'App')} "
        f"{_cap('Space', 'Select')} "
        f"{_cap('Enter', 'Apply')} "
        f"{_cap('Esc', 'Cancel')} "
        f"{_cap('?', 'Help')}"
    )
    ft_right = (
        f"{_fg(u['fg_subtle'])}bg {u['bg']} · accent {u['accent']} "
        if cols >= 108
        else ""
    )
    ft_gap = max(1, cols - _vis_len(ft_left) - _vis_len(ft_right))
    row_footer = _fill(f"{ft_left}{' ' * ft_gap}{ft_right}", cols, u["bg_surface"])

    all_rows = [row_header, row_tabs, *body_rows[:body_h], row_info, row_footer]
    return "\x1b[H" + "\n".join(all_rows)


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
    app: Optional[str] = None,
    no_live: bool = False,
    stdin=None,
    stdout=None,
    env: Optional[Mapping[str, str]] = None,
    read_key_fn: Optional[Callable[[int, Optional[float]], Optional[str]]] = None,
) -> int:
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    env_map = env if env is not None else os.environ

    if read_key_fn is None and not (in_stream.isatty() and out_stream.isatty()):
        sys.stderr.write(
            "error: interactive picker requires a TTY "
            "(use 'theme list' or 'theme set <id>' instead)\n"
        )
        return 1

    with FileLock(ctx.lock_path, repo_root=ctx.repo_root):
        catalog = load_catalog(ctx.repo_root, ctx.xdg_config_home)
        seed = load_shared_config(shared_config_path(ctx.repo_root))
        lpath = local_config_path(ctx.xdg_config_home)
        local, local_warns = load_local_config(lpath)
        initial_eff = resolve_effective(
            seed,
            local,
            catalog,
            local_exists=lpath.exists(),
            extra_warnings=tuple(local_warns),
        )

        ordered_ids = catalog.ordered_ids()
        inactive_apps = detect_inactive_apps(ctx)
        tab_idx = TABS.index(app) if app in TABS else 0
        draft_local = materialize_local(seed, local)
        draft_eff = resolve_effective(seed, draft_local, catalog, local_exists=True)

        def _compute_staged_tabs(cur_eff: EffectiveSelection) -> Dict[Optional[str], str]:
            staged: Dict[Optional[str], str] = {}
            if cur_eff.main_palette != initial_eff.main_palette:
                staged[None] = cur_eff.main_palette
            for a in VALID_APPS:
                init_val = initial_eff.exceptions.get(a)
                cur_val = cur_eff.exceptions.get(a)
                if cur_val != init_val:
                    staged[a] = FOLLOW_MAIN_ROW if cur_val is None else cur_val
            return staged

        def _default_cursor_for_tab(t_idx: int) -> int:
            t_app = TABS[t_idx]
            items = _items_for_tab(ordered_ids, t_app)
            saved = (
                draft_eff.main_palette
                if t_app is None
                else draft_eff.exceptions.get(t_app, FOLLOW_MAIN_ROW)
            )
            return items.index(saved) if saved in items else 0

        cursor = _default_cursor_for_tab(tab_idx)

        all_live_apps: Tuple[str, ...] = () if no_live else tuple(a for a in VALID_APPS if a in LIVE_PREVIEW_APPS)
        pre_pick_shell_palette = catalog.palettes[initial_eff.per_app["shell"]]
        tx = PreviewTransaction(ctx=ctx, live_apps=all_live_apps)
        if all_live_apps:
            tx.capture_initial()

        cancelled_by_signal = {"flag": False}
        resized_by_signal = {"flag": False}

        def _on_signal(_signum: int, _frame: object) -> None:
            cancelled_by_signal["flag"] = True

        def _on_winch(_signum: int, _frame: object) -> None:
            resized_by_signal["flag"] = True

        prev_handlers: Dict[int, object] = {}
        is_real_tty = read_key_fn is None
        fd = in_stream.fileno() if is_real_tty else -1
        old_termios = None

        action = "cancel"
        osc_touched = False
        last_osc_mode = "none"
        rollback_warnings: List[str] = []
        error_msg: Optional[str] = None
        notice_msg: Optional[str] = None
        show_help = False
        pending_preview_at: Optional[float] = None

        def _candidate_local_and_apps(
            base_doc: SelectionDoc,
            base_eff: EffectiveSelection,
            t_idx: int,
            cur_idx: int,
        ) -> Tuple[SelectionDoc, Tuple[str, ...]]:
            t_app = TABS[t_idx]
            item = _items_for_tab(ordered_ids, t_app)[cur_idx]
            if t_app is None:
                cand_local = with_updated_selection(base_doc, palette_id=item)
                target_apps = base_eff.following_apps()
            elif item == FOLLOW_MAIN_ROW:
                cand_local = with_updated_selection(base_doc, app=t_app, unset=True)
                target_apps = (t_app,)
            else:
                cand_local = with_updated_selection(base_doc, palette_id=item, app=t_app)
                target_apps = (t_app,)
            return cand_local, target_apps

        def _sync_preview_to_draft() -> None:
            """Reconcile live preview files & terminal OSC to `draft_eff`, discarding un-staged hover."""
            nonlocal osc_touched, last_osc_mode, pending_preview_at
            pending_preview_at = None
            if no_live:
                return
            to_rollback: List[str] = []
            to_preview: List[str] = []
            for a in all_live_apps:
                if draft_eff.per_app[a] == initial_eff.per_app[a]:
                    to_rollback.append(a)
                else:
                    to_preview.append(a)
            if to_rollback:
                tx.rollback_apps(to_rollback)
            if to_preview:
                tx.preview_effective(draft_eff, catalog=catalog, target_apps=to_preview)

            term_mode = detect_osc_mode(env_map, VALID_APPS)
            if term_mode != "none":
                if draft_eff.per_app[term_mode] != initial_eff.per_app[term_mode]:
                    osc_pal = catalog.palettes[draft_eff.per_app[term_mode]]
                    _safe_write_tty(out_stream, build_osc_palette_seq(osc_pal, term_mode))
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
            nonlocal osc_touched, last_osc_mode
            if no_live:
                return
            cand_local, target_apps = _candidate_local_and_apps(draft_local, draft_eff, tab_idx, cursor)
            if not target_apps:
                return
            cand_eff = resolve_effective(seed, cand_local, catalog, local_exists=True)
            tx.preview_effective(cand_eff, catalog=catalog, target_apps=target_apps)

            cur_osc = detect_osc_mode(env_map, target_apps)
            if cur_osc != "none":
                osc_pal = catalog.palettes[cand_eff.per_app[cur_osc]]
                _safe_write_tty(out_stream, build_osc_palette_seq(osc_pal, cur_osc))
                osc_touched = True
                last_osc_mode = cur_osc

        def _switch_tab(new_idx: int) -> None:
            nonlocal tab_idx, cursor, notice_msg
            if new_idx == tab_idx:
                return
            notice_msg = None
            _sync_preview_to_draft()
            tab_idx = new_idx
            cursor = _default_cursor_for_tab(tab_idx)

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
                _safe_write_tty(out_stream, "\x1b[?1049h\x1b[?25l")

            while True:
                if cancelled_by_signal["flag"]:
                    action = "cancel"
                    break

                frame = render_picker_frame(
                    ordered_ids=ordered_ids,
                    catalog=catalog,
                    tab_idx=tab_idx,
                    cursor=cursor,
                    main_palette_id=draft_eff.main_palette,
                    exceptions=draft_eff.exceptions,
                    staged_tabs=_compute_staged_tabs(draft_eff),
                    inactive_apps=inactive_apps,
                    notice_msg=notice_msg,
                    show_help=show_help,
                    error_msg=error_msg,
                )
                _safe_write_tty(out_stream, frame)

                timeout: Optional[float] = None
                if pending_preview_at is not None:
                    timeout = max(0.0, pending_preview_at - time.monotonic())

                key = (
                    read_key_fn(fd, timeout)
                    if read_key_fn is not None
                    else read_key(fd, timeout)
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
                items = _items_for_tab(ordered_ids, TABS[tab_idx])
                if key == "help":
                    show_help = True
                elif key == "up":
                    cursor = (cursor - 1) % len(items)
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "down":
                    cursor = (cursor + 1) % len(items)
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "home":
                    cursor = 0
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "end":
                    cursor = len(items) - 1
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "pgup":
                    cursor = max(0, cursor - 5)
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "pgdn":
                    cursor = min(len(items) - 1, cursor + 5)
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "select":
                    draft_local, _ = _candidate_local_and_apps(draft_local, draft_eff, tab_idx, cursor)
                    draft_eff = resolve_effective(seed, draft_local, catalog, local_exists=True)
                    _sync_preview_to_draft()
                    cur_tab = TABS[tab_idx]
                    chosen = items[cursor]
                    if cur_tab is None:
                        notice_msg = f"Selected Main → {chosen} · keep browsing or press Enter to apply"
                    elif chosen == FOLLOW_MAIN_ROW:
                        notice_msg = f"Selected {cur_tab} → follow main ({draft_eff.main_palette}) · keep browsing or press Enter to apply"
                    else:
                        notice_msg = f"Selected {cur_tab} → {chosen} · keep browsing or press Enter to apply"
                elif key == "tab_next":
                    _switch_tab((tab_idx + 1) % len(TABS))
                elif key == "tab_prev":
                    _switch_tab((tab_idx - 1) % len(TABS))
                elif key.startswith("tab:"):
                    _switch_tab(int(key.split(":", 1)[1]))
                elif key == "enter":
                    pending_preview_at = None
                    action = "commit"
                    break
                elif key == "cancel":
                    pending_preview_at = None
                    action = "cancel"
                    break
        finally:
            if is_real_tty:
                _safe_write_tty(out_stream, "\x1b[?25h\x1b[?1049l")
                if old_termios is not None:
                    try:
                        termios.tcsetattr(fd, termios.TCSADRAIN, old_termios)
                    except (termios.error, OSError):
                        pass
            for sig, handler in prev_handlers.items():
                try:
                    signal.signal(sig, handler)  # type: ignore[arg-type]
                except (ValueError, OSError):
                    pass

            if action != "commit":
                if osc_touched and last_osc_mode != "none":
                    _safe_write_tty(
                        out_stream,
                        build_osc_reset_seq(last_osc_mode, restore_shell_palette=pre_pick_shell_palette),
                    )
                rollback_warnings = tx.rollback()

        if action != "commit":
            for w in rollback_warnings:
                sys.stderr.write(f"warning: {w}\n")
            return 0

        # Commit accumulated staged changes + current tab choice to local ~/.config/dot/theme.toml
        tab_app = TABS[tab_idx]
        chosen_item = _items_for_tab(ordered_ids, tab_app)[cursor]
        final_local, cur_target_apps = _candidate_local_and_apps(draft_local, draft_eff, tab_idx, cursor)
        save_local_config(ctx.xdg_config_home, ctx.repo_root, final_local)
        final_eff = resolve_effective(seed, final_local, catalog, local_exists=True)
        final_changes = _compute_staged_tabs(final_eff)

        if None in final_changes or tab_app is None:
            apply_apps: Tuple[str, ...] = VALID_APPS
        else:
            touched = set(cur_target_apps)
            for k in final_changes:
                if k is not None:
                    touched.add(k)
            for a in VALID_APPS:
                if final_eff.per_app[a] != initial_eff.per_app[a]:
                    touched.add(a)
            apply_apps = tuple(a for a in VALID_APPS if a in touched)

        results = apply_effective(ctx, final_eff, catalog, apps=apply_apps)
        # Promote live-previewed apps that were already written during browsing to 'applied'
        results = [
            replace(r, status="applied")
            if r.status == "unchanged" and r.app in LIVE_PREVIEW_APPS and tx.app_changed_from_initial(r.app)
            else r
            for r in results
        ]

        # Reconcile terminal OSC to the effective committed terminal palette
        final_osc = detect_osc_mode(env_map, apply_apps)
        if final_osc == "ghostty":
            eff_ghostty = catalog.palettes[final_eff.per_app["ghostty"]]
            ghostty_res = next((r for r in results if r.app == "ghostty"), None)
            if ghostty_res is not None and not ghostty_res.hints:
                _safe_write_tty(out_stream, build_osc_reset_seq("ghostty"))
            elif osc_touched:
                _safe_write_tty(out_stream, build_osc_palette_seq(eff_ghostty, "ghostty"))
        elif final_osc == "shell":
            eff_shell = catalog.palettes[final_eff.per_app["shell"]]
            _safe_write_tty(out_stream, build_osc_palette_seq(eff_shell, "shell"))
        elif osc_touched and last_osc_mode != "none":
            _safe_write_tty(
                out_stream,
                build_osc_reset_seq(last_osc_mode, restore_shell_palette=pre_pick_shell_palette),
            )

        from theme.cli import _BOLD, _DIM, _format_palette_swatches, _print_results, _print_warnings, _style, _use_color

        def _fmt_pal(pid: str) -> str:
            pal = catalog.palettes[pid]
            sw = (_format_palette_swatches(pal, compact=True) + " ") if _use_color() else ""
            return f"{sw}{_style(pid, _BOLD)}"

        if len(final_changes) > 1:
            if None in final_changes:
                print(f"{_style('Main theme', _BOLD)} → {_fmt_pal(final_eff.main_palette)}")
            for a in VALID_APPS:
                if a not in final_changes:
                    continue
                if final_changes[a] == FOLLOW_MAIN_ROW:
                    print(f"{_style(a, _BOLD)} → follows main ({_fmt_pal(final_eff.main_palette)})")
                else:
                    print(f"{_style(a, _BOLD)} → {_fmt_pal(final_changes[a])}")
        elif None in final_changes or tab_app is None:
            print(f"{_style('Main theme', _BOLD)} → {_fmt_pal(final_eff.main_palette)}")
        elif chosen_item == FOLLOW_MAIN_ROW:
            print(f"{_style(tab_app, _BOLD)} → follows main ({_fmt_pal(final_eff.main_palette)})")
        else:
            print(f"{_style(tab_app, _BOLD)} → {_fmt_pal(chosen_item)}")

        _print_warnings(final_eff.warnings, indent="  ", home=ctx.home)
        return _print_results(results, home=ctx.home, catalog=catalog, effective=final_eff)
