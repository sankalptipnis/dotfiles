"""Interactive Omarchy-style arrow-key theme switcher with transactional preview & rollback."""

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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from theme.config import (
    VALID_APPS,
    EffectiveSelection,
    SelectionDoc,
    detect_masked_warnings,
    load_local_config,
    load_shared_config,
    local_config_path,
    resolve_effective,
    save_local_config,
    save_shared_config,
    shared_config_path,
    with_updated_selection,
)
from theme.io_safety import FileLock, safe_atomic_write, safe_unlink
from theme.palettes import Palette, PaletteCatalog, hex_to_rgb, load_catalog
from theme.targets import (
    LIVE_PREVIEW_APPS,
    TargetContext,
    apply_effective,
    live_preview_paths_for_apps,
)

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
    scope_apps: Tuple[str, ...]
    live_apps: Tuple[str, ...]
    snapshots: Dict[Path, FileSnapshot] = field(default_factory=dict)
    last_written: Dict[Path, bytes] = field(default_factory=dict)
    mutated: bool = False

    def capture_initial(self) -> None:
        for path in live_preview_paths_for_apps(self.ctx, self.live_apps):
            if path in self.snapshots or path.is_symlink():
                # Never touch symlinked targets; apply will reject them cleanly if attempted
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

    def rollback_apps(self, apps: Iterable[str]) -> List[str]:
        """Restore live-preview files for a specific subset of apps (e.g. when unchecked)."""
        if not self.mutated:
            return []
        paths = live_preview_paths_for_apps(self.ctx, apps)
        warnings = self._rollback_paths(paths)
        if not self.last_written:
            self.mutated = False
        return warnings

    def preview_candidate(
        self,
        candidate_id: str,
        *,
        shared: SelectionDoc,
        local: SelectionDoc,
        catalog: PaletteCatalog,
        app_filter: Optional[str] = None,
        selected_apps: Optional[Iterable[str]] = None,
    ) -> EffectiveSelection:
        """Apply live-preview targets for an in-memory candidate selection."""
        if selected_apps is not None:
            sel_set = set(selected_apps)
        elif app_filter is not None:
            sel_set = {app_filter}
        else:
            sel_set = set(VALID_APPS)

        if sel_set == set(VALID_APPS):
            cand_local = with_updated_selection(local, palette_id=candidate_id, app=None)
        else:
            cand_local = local
            for a in VALID_APPS:
                if a in sel_set:
                    cand_local = with_updated_selection(cand_local, palette_id=candidate_id, app=a)

        eff = resolve_effective(shared, cand_local, catalog)
        active_live = [a for a in self.live_apps if a in sel_set]
        if not active_live:
            return eff
        if not self.snapshots:
            self.capture_initial()

        apply_effective(
            self.ctx,
            eff,
            catalog,
            apps=active_live,
            reload_apps=False,
            include_hints=False,
        )
        self.mutated = True
        for path in live_preview_paths_for_apps(self.ctx, active_live):
            if path in self.snapshots and path.is_file() and not path.is_symlink():
                self.last_written[path] = path.read_bytes()
        return eff

    def rollback(self) -> List[str]:
        """Restore all live-preview files to their pre-pick bytes/absence; skip external edits."""
        if not self.mutated:
            return []
        warnings = self._rollback_paths(list(self.snapshots.keys()))
        self.mutated = False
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
    if raw == b"\x1b":
        return "cancel"
    if raw in (b"\x1b[A", b"\x1bOA") or raw == b"k":
        return "up"
    if raw in (b"\x1b[B", b"\x1bOB") or raw == b"j":
        return "down"
    if raw == b"\x1b[5~":
        return "pgup"
    if raw == b"\x1b[6~":
        return "pgdn"
    if raw == b"g":
        return "home"
    if raw == b"G":
        return "end"
    if raw == b"s":
        return "save_shared"
    if raw == b"a":
        return "toggle_all"
    if raw == b"?":
        return "help"
    if len(raw) == 1 and b"1" <= raw <= b"7":
        return f"toggle:{raw[0] - ord('1')}"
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
        # End once we hit a CSI/SS3 terminator (letter or ~)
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
    # Re-apply background after any internal resets so there are zero dark gaps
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
    """Render a crisp bordered card filling `width` columns."""
    u = palette.ui
    inner_w = max(4, width - 2)
    bdr = _fg(u["border"])
    rows: List[str] = []

    # Top title bar inside border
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
    fg = _fg(u["fg"])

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
            f" {_fg(s['added'])}86 +     tmp = mkstemp(prefix={st}\".dot-active.\"{_fg(s['added'])}, suffix={st}\".tmp\"{_fg(s['added'])})",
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


def _build_left_sidebar(
    *,
    ordered_ids: Sequence[str],
    catalog: PaletteCatalog,
    cursor: int,
    active_id: Optional[str],
    selected_apps: Sequence[str],
    live_apps: Sequence[str],
    masked_apps: Mapping[str, str],
    armed_unpin: Optional[str] = None,
    width: int,
    height: int,
    pal: Palette,
) -> List[str]:
    u = pal.ui
    s = pal.syntax
    a = pal.ansi
    bg = u["bg_chrome"]
    rows: List[str] = []

    rows.append(
        _fill(
            f" {_fg(u['fg_muted'])}{_BOLD}PALETTES{_RESET} {_fg(u['fg_subtle'])}({len(ordered_ids)})",
            width,
            bg,
        )
    )

    # Prioritize interactive TARGETS (7 rows incl. legend), then ANSI (4 rows), then TOKENS (5 rows)
    show_targets = height >= 13
    show_ansi = height >= len(ordered_ids) + 13
    show_tokens = height >= len(ordered_ids) + 18
    reserved_bottom = 0
    if show_targets:
        reserved_bottom += 7
    if show_ansi:
        reserved_bottom += 4
    if show_tokens:
        reserved_bottom += 5

    list_slots = max(3, min(len(ordered_ids), height - 2 - reserved_bottom))
    start = 0
    if cursor >= list_slots:
        start = min(cursor - list_slots + 1, len(ordered_ids) - list_slots)
    end = start + list_slots

    for idx in range(start, end):
        pid = ordered_ids[idx]
        p = catalog.palettes[pid]
        is_sel = idx == cursor
        mark = "*" if pid == active_id else " "
        arrow = "▸" if is_sel else " "
        row_bg = u["selection"] if is_sel else bg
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
        # Compute available label width: " ▸ * <slug> <5 swatches> [repo] "
        slug_w = max(10, width - 19)
        slug_txt = pid if len(pid) <= slug_w else pid[: slug_w - 1] + "…"
        name_c = f"{_BOLD}{_fg(u['fg'])}" if is_sel else _fg(u["fg_muted"])
        arr_c = _fg(u["accent"]) if is_sel else _fg(u["fg_subtle"])
        mark_c = _fg(u["accent"]) if pid == active_id else _fg(u["fg_subtle"])
        prov_c = _fg(u["fg_subtle"])
        line = f" {arr_c}{arrow} {mark_c}{mark} {name_c}{slug_txt:<{slug_w}} {sw}{_bg(row_bg)} {prov_c}[{prov}]"
        rows.append(_fill(line, width, row_bg))

    if end < len(ordered_ids) or start > 0:
        rows.append(
            _fill(
                f" {_fg(u['fg_subtle'])}({start + 1}–{end} of {len(ordered_ids)})",
                width,
                bg,
            )
        )

    if show_targets:
        rows.append(_fill(f" {_fg(u['border'])}{'─' * max(1, width - 2)}", width, bg))
        rows.append(
            _fill(
                f" {_fg(u['fg_muted'])}{_BOLD}TARGETS{_RESET} "
                f"{_fg(u['fg_subtle'])}(1-7 toggle · a all)",
                width,
                bg,
            )
        )
        sel_set = set(selected_apps)
        all_selected = sel_set == set(VALID_APPS)
        live_set = set(live_apps)
        col_w = max(15, (width - 2) // 2)

        def _fmt_target(idx: int, app_name: str) -> str:
            num = idx + 1
            if app_name in sel_set:
                if app_name in masked_apps:
                    if armed_unpin == app_name:
                        box = f"{_fg(s['warning'])}{_BOLD}[?]{_RESET}"
                        name_c = f"{_BOLD}{_fg(s['warning'])}"
                    else:
                        box = f"{_fg(s['warning'])}[◆]"
                        name_c = _fg(s["warning"])
                else:
                    box = f"{_fg(u['accent'])}[x]"
                    name_c = _fg(u["fg"])
                dot = f" {_fg(s['added'])}●" if (app_name in live_set and app_name not in masked_apps) else ""
            else:
                box = f"{_fg(u['fg_subtle'])}[ ]"
                name_c = _fg(u["fg_subtle"])
                dot = ""
            raw_cell = f"{box} {_fg(u['fg_subtle'])}{num} {name_c}{app_name}{dot}"
            pad = max(0, col_w - _vis_len(raw_cell))
            return f"{raw_cell}{' ' * pad}"

        pairs = ((0, 1), (2, 3), (4, 5), (6, None))
        for i_left, i_right in pairs:
            left_cell = _fmt_target(i_left, VALID_APPS[i_left])
            right_cell = _fmt_target(i_right, VALID_APPS[i_right]) if i_right is not None else ""
            rows.append(_fill(f" {left_cell}{right_cell}", width, bg))

        rows.append(
            _fill(
                f" {_fg(u['accent'])}[x]{_fg(u['fg_subtle'])} apply  "
                f"{_fg(s['added'])}●{_fg(u['fg_subtle'])} live  "
                f"{_fg(s['warning'])}◆{_fg(u['fg_subtle'])} pinned",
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

    # Dynamically fit Python card + Diff card + Terminal card to fill full height
    # Card overhead = 3 lines each (top border, title bar, bottom border)
    include_term = height >= 26
    include_diff = height >= 16

    reserved = 0
    if include_diff:
        reserved += len(diff_lines) + 3 + 1
    if include_term:
        reserved += len(term_lines) + 3 + 1

    py_budget = max(5, height - reserved - 3)
    py_shown = py_lines[: min(len(py_lines), py_budget)]

    py_card = _box_card(
        f"{_fg(u['fg'])}{_BOLD}train.py{_RESET}  {_fg(u['fg_muted'])}Python",
        f"{_fg(u['accent'])}● {_fg(u['fg_muted'])}{pal.name}",
        py_shown,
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
    s = pal.syntax
    bg = u["bg_chrome"]
    card_w = min(cols - 4, 78)
    acc = _fg(u["accent"])
    fg = _fg(u["fg"])
    mu = _fg(u["fg_muted"])
    sub = _fg(u["fg_subtle"])

    help_lines = [
        f" {_BOLD}{fg}Navigation",
        f"   {acc}↑ / ↓{_RESET}  or  {acc}j / k{_RESET}     {mu}Move through palettes (live-previews automatically)",
        f"   {acc}g / G{_RESET}  or  {acc}PgUp/Dn{_RESET}   {mu}Jump to first, last, or page by 5",
        "",
        f" {_BOLD}{fg}Target Selection",
        f"   {acc}1 – 7{_RESET}                {mu}Toggle individual apps (1 ghostty · 2 shell · 3 bat · 4 zed · 5 subl · 6 code · 7 t3)",
        f"   {acc}a{_RESET}                    {mu}Toggle all 7 apps off/on (tip: press 'a' then '7' for T3 only)",
        "",
        f" {_BOLD}{fg}Saving & Canceling",
        f"   {acc}Enter{_RESET}                {mu}Save for THIS machine (~/.config/dot/theme.toml)",
        f"                        {sub}All 7 checked → sets default; subset checked → pins those apps",
        f"   {acc}s{_RESET}                    {mu}Save to SHARED Git config (themes/active.toml, repo palettes only)",
        f"   {acc}Esc / q / Ctrl-C{_RESET}     {mu}Cancel and restore every live-previewed file & terminal color",
        "",
        f" {_BOLD}{fg}Legend",
        f"   {acc}*{_RESET}        {mu}Currently active default palette",
        f"   {acc}[x]{_RESET}      {mu}Selected — will be updated when you press Enter or s",
        f"   {sub}[ ]{_RESET}      {mu}Unchecked — skipped (restored immediately if previously previewed)",
        f"   {_fg(s['added'])}●{_RESET}        {mu}Live preview — updates in real time as you browse (zed, sublime, t3)",
        f"   {_fg(s['warning'])}◆ pinned{_RESET} {mu}Pinned to its own theme via [apps]; changing default won't overwrite it",
        f"            {sub}Press its number twice (e.g. 2, 2) to unpin & override on save",
    ]

    card = _box_card(
        f"{_BOLD}{fg}Quick Guide & Legend",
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


def render_picker_frame(
    *,
    ordered_ids: Sequence[str],
    catalog: PaletteCatalog,
    cursor: int,
    active_id: Optional[str],
    app_filter: Optional[str] = None,
    selected_apps: Optional[Sequence[str]] = None,
    live_enabled: bool,
    live_apps: Sequence[str],
    masked_apps: Mapping[str, str],
    armed_unpin: Optional[str] = None,
    status_msg: Optional[str] = None,
    error_msg: Optional[str] = None,
    show_help: bool = False,
    size: Optional[Tuple[int, int]] = None,
) -> str:
    pal = catalog.palettes[ordered_ids[cursor]]
    u = pal.ui
    s = pal.syntax
    if size is not None:
        cols, rows_total = size
    else:
        ts = shutil.get_terminal_size((120, 36))
        cols, rows_total = ts.columns, ts.lines
    cols = max(56, cols)
    rows_total = max(16, rows_total)

    if selected_apps is not None:
        sel_ordered = tuple(a for a in VALID_APPS if a in set(selected_apps))
    elif app_filter is not None:
        sel_ordered = (app_filter,)
    else:
        sel_ordered = VALID_APPS

    all_selected = len(sel_ordered) == len(VALID_APPS)
    if all_selected:
        scope_label = "all 7 apps"
    elif not sel_ordered:
        scope_label = "no apps selected"
    elif len(sel_ordered) <= 3:
        scope_label = ", ".join(sel_ordered)
    else:
        scope_label = f"{len(sel_ordered)}/{len(VALID_APPS)} apps"

    live_label = f"live: {', '.join(live_apps)}" if (live_enabled and live_apps) else "live: off"
    prov = "private (shadows repo)" if pal.id in catalog.shadowed_ids else pal.source

    # Row 1: Full-width Header Bar
    badge = f"{_bg(u['accent'])}{_fg(u['accent_fg'])}{_BOLD} ◆ THEME {_RESET}"
    hdr_left = (
        f" {badge}  {_fg(u['fg'])}{_BOLD}{pal.name}{_RESET}"
        f" {_fg(u['fg_muted'])}· {pal.id} [{prov}]"
    )
    hdr_right = f"{_fg(u['fg_muted'])}{scope_label}  •  {live_label}  {_fg(u['accent'])}{cursor + 1}/{len(ordered_ids)} "
    hdr_gap = max(1, cols - _vis_len(hdr_left) - _vis_len(hdr_right))
    row_header = _fill(f"{hdr_left}{' ' * hdr_gap}{hdr_right}", cols, u["bg_chrome"])
    row_divider = _fill(f"{_fg(u['border'])}{'─' * cols}", cols, u["bg_chrome"])

    body_h = max(10, rows_total - 4)
    body_rows: List[str] = []

    if show_help:
        body_rows = _render_help_body(pal, cols, body_h)
    elif cols >= 92:
        left_w = min(42, max(36, cols // 3))
        right_w = cols - left_w - 1
        left_rows = _build_left_sidebar(
            ordered_ids=ordered_ids,
            catalog=catalog,
            cursor=cursor,
            active_id=active_id,
            selected_apps=sel_ordered,
            live_apps=live_apps,
            masked_apps=masked_apps,
            armed_unpin=armed_unpin,
            width=left_w,
            height=body_h,
            pal=pal,
        )
        right_rows = _build_right_preview(pal=pal, width=right_w, height=body_h)
        sep = f"{_bg(u['bg_chrome'])}{_fg(u['border'])}│{_RESET}"
        for lr, rr in zip(left_rows, right_rows):
            body_rows.append(f"{lr}{sep}{rr}")
    else:
        # Narrow terminal fallback: stacked list + full-width preview
        top_h = min(len(ordered_ids) + 2, max(6, body_h // 2))
        bot_h = max(4, body_h - top_h)
        body_rows.extend(
            _build_left_sidebar(
                ordered_ids=ordered_ids,
                catalog=catalog,
                cursor=cursor,
                active_id=active_id,
                selected_apps=sel_ordered,
                live_apps=live_apps,
                masked_apps=masked_apps,
                armed_unpin=armed_unpin,
                width=cols,
                height=top_h,
                pal=pal,
            )
        )
        body_rows.extend(_build_right_preview(pal=pal, width=cols, height=bot_h))

    # Row N-1: Description / pinned note / inline error
    if error_msg:
        info_txt = f" {_fg(s['error'])}{_BOLD}✗ {error_msg}"
    elif status_msg:
        info_txt = f" {_fg(u['accent'])}{status_msg}"
    else:
        pin_note = ""
        if masked_apps:
            ptxt = ", ".join(f"{a}={v}" for a, v in sorted(masked_apps.items()))
            pin_note = f"  {_fg(s['warning'])}│ pinned: {ptxt} (press number twice to unpin)"
        info_txt = f" {_fg(u['fg_muted'])}{pal.description}{pin_note}"
    row_info = _fill(info_txt, cols, u["bg_chrome"])

    # Row N: Full-width Keybinding Footer
    def _cap(k: str, label: str) -> str:
        return f"{_bg(u['bg_hover'])}{_fg(u['accent'])}{_BOLD} {k} {_RESET}{_bg(u['bg_surface'])}{_fg(u['fg_muted'])} {label}"

    ft_left = (
        f" {_cap('↑/↓', 'Move')} "
        f"{_cap('1-7', 'Apps')} "
        f"{_cap('a', 'All')} "
        f"{_cap('Enter', 'Local')} "
        f"{_cap('s', 'Shared')} "
        f"{_cap('?', 'Help')} "
        f"{_cap('Esc', 'Cancel')}"
    )
    ft_right = f"{_fg(u['fg_subtle'])}bg {u['bg']} · accent {u['accent']} "
    ft_gap = max(1, cols - _vis_len(ft_left) - _vis_len(ft_right))
    row_footer = _fill(f"{ft_left}{' ' * ft_gap}{ft_right}", cols, u["bg_surface"])

    all_rows = [row_header, row_divider, *body_rows[:body_h], row_info, row_footer]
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
    apps: Optional[Sequence[str]] = None,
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
        shared = load_shared_config(shared_config_path(ctx.repo_root))
        local, local_warns = load_local_config(local_config_path(ctx.xdg_config_home))
        initial_eff = resolve_effective(shared, local, catalog, extra_warnings=tuple(local_warns))

        initial_apps = tuple(apps) if apps else ((app,) if app is not None else VALID_APPS)
        ordered_ids = catalog.ordered_ids()
        active_id = (
            initial_eff.per_app[initial_apps[0]]
            if len(initial_apps) == 1
            else (local.default or shared.default)
        )
        cursor = ordered_ids.index(active_id) if active_id in ordered_ids else 0

        selected_set = set(initial_apps)
        orig_pins = local.apps_dict()
        # Pins stay protected ([◆]) unless explicitly targeted by --app or double-pressed to unpin
        explicit_app_flag = bool(apps) or (app is not None)
        protected_pins: set = set() if explicit_app_flag else set(orig_pins.keys())
        pending_unpins: set = set()
        all_live_apps: Tuple[str, ...] = () if no_live else tuple(a for a in VALID_APPS if a in LIVE_PREVIEW_APPS)

        def _effective_local() -> SelectionDoc:
            doc = local
            for a in sorted(pending_unpins):
                doc = with_updated_selection(doc, app=a, unset=True)
            return doc

        def _active_targets() -> Tuple[str, ...]:
            return tuple(a for a in VALID_APPS if a in selected_set and a not in protected_pins)

        def _displayed_pins() -> Dict[str, str]:
            return {a: orig_pins[a] for a in VALID_APPS if a in protected_pins and a in selected_set and a in orig_pins}

        def _current_live_apps() -> Tuple[str, ...]:
            if no_live:
                return ()
            return tuple(
                a for a in VALID_APPS
                if a in selected_set and a not in protected_pins and a in LIVE_PREVIEW_APPS
            )

        def _current_osc_mode() -> str:
            if no_live:
                return "none"
            active = _active_targets()
            return detect_osc_mode(env_map, active)

        pre_pick_shell_palette = catalog.palettes[initial_eff.per_app["shell"]]
        tx = PreviewTransaction(ctx=ctx, scope_apps=VALID_APPS, live_apps=all_live_apps)
        if not no_live and all_live_apps:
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
        commit_scope = "local"
        osc_touched = False
        last_osc_mode = "none"
        rollback_warnings: List[str] = []
        status_msg: Optional[str] = None
        error_msg: Optional[str] = None
        armed_unpin: Optional[str] = None
        show_help = False
        pending_preview_at: Optional[float] = None

        def _flush_live_preview(idx: int) -> None:
            nonlocal osc_touched, last_osc_mode
            cand_id = ordered_ids[idx]
            cur_live = _current_live_apps()
            if cur_live:
                tx.preview_candidate(
                    cand_id,
                    shared=shared,
                    local=_effective_local(),
                    catalog=catalog,
                    selected_apps=_active_targets(),
                )
            cur_osc = _current_osc_mode()
            if cur_osc != "none":
                _safe_write_tty(out_stream, build_osc_palette_seq(catalog.palettes[cand_id], cur_osc))
                osc_touched = True
                last_osc_mode = cur_osc

        def _reconcile_after_toggle(removed_apps: Iterable[str]) -> None:
            nonlocal osc_touched, last_osc_mode, pending_preview_at
            rem_live = [a for a in removed_apps if a in LIVE_PREVIEW_APPS]
            if rem_live:
                tx.rollback_apps(rem_live)
            cur_osc = _current_osc_mode()
            if osc_touched and cur_osc == "none" and last_osc_mode != "none":
                _safe_write_tty(
                    out_stream,
                    build_osc_reset_seq(last_osc_mode, restore_shell_palette=pre_pick_shell_palette),
                )
                osc_touched = False
                last_osc_mode = "none"
            if not no_live and selected_set:
                pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS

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
                    cursor=cursor,
                    active_id=active_id,
                    selected_apps=tuple(a for a in VALID_APPS if a in selected_set),
                    live_enabled=not no_live,
                    live_apps=_current_live_apps(),
                    masked_apps=_displayed_pins(),
                    armed_unpin=armed_unpin,
                    status_msg=status_msg,
                    error_msg=error_msg,
                    show_help=show_help,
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
                        _flush_live_preview(cursor)
                    continue

                if show_help:
                    show_help = False
                    continue

                error_msg = None
                status_msg = None
                if key == "help":
                    armed_unpin = None
                    show_help = True
                    continue
                if not key.startswith("toggle:"):
                    armed_unpin = None
                if key == "up":
                    cursor = (cursor - 1) % len(ordered_ids)
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "down":
                    cursor = (cursor + 1) % len(ordered_ids)
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "home":
                    cursor = 0
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "end":
                    cursor = len(ordered_ids) - 1
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "pgup":
                    cursor = max(0, cursor - 5)
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key == "pgdn":
                    cursor = min(len(ordered_ids) - 1, cursor + 5)
                    if not no_live:
                        pending_preview_at = time.monotonic() + DEBOUNCE_SECONDS
                elif key.startswith("toggle:"):
                    t_idx = int(key.split(":", 1)[1])
                    target_app = VALID_APPS[t_idx]

                    if target_app in selected_set and target_app in protected_pins:
                        if armed_unpin == target_app:
                            armed_unpin = None
                            protected_pins.discard(target_app)
                            pending_unpins.add(target_app)
                            status_msg = (
                                f"unpinned {target_app} — will update on save "
                                f"(press {t_idx + 1} again to skip)"
                            )
                            _reconcile_after_toggle([])
                        else:
                            armed_unpin = target_app
                            status_msg = (
                                f"{target_app} is pinned to '{orig_pins[target_app]}' — "
                                f"press {t_idx + 1} again to unpin"
                            )
                    else:
                        armed_unpin = None
                        if target_app in selected_set:
                            selected_set.remove(target_app)
                            _reconcile_after_toggle([target_app])
                        else:
                            selected_set.add(target_app)
                            # Re-selecting an originally pinned app while returning to all-7 restores its pin
                            if selected_set == set(VALID_APPS) and target_app in pending_unpins:
                                pending_unpins.discard(target_app)
                                protected_pins.add(target_app)
                                status_msg = f"restored pin {target_app}={orig_pins[target_app]}"
                            _reconcile_after_toggle([])
                elif key == "toggle_all":
                    if selected_set == set(VALID_APPS):
                        removed = list(_active_targets())
                        selected_set.clear()
                        protected_pins.clear()
                        _reconcile_after_toggle(removed)
                    else:
                        selected_set.update(VALID_APPS)
                        protected_pins.clear()
                        protected_pins.update(a for a in orig_pins if a not in pending_unpins)
                        _reconcile_after_toggle([])
                elif key == "enter":
                    if not _active_targets():
                        error_msg = "select at least one target first (press 1-7 or 'a')"
                        continue
                    pending_preview_at = None
                    action = "commit"
                    commit_scope = "local"
                    break
                elif key == "save_shared":
                    if not _active_targets():
                        error_msg = "select at least one target first (press 1-7 or 'a')"
                        continue
                    cand_id = ordered_ids[cursor]
                    if not catalog.is_repo_shared_eligible(cand_id):
                        error_msg = (
                            f"'{cand_id}' is a private palette and cannot be saved to shared active.toml "
                            "(press Enter to save locally)"
                        )
                        continue
                    pending_preview_at = None
                    action = "commit"
                    commit_scope = "shared"
                    break
                elif key == "cancel":
                    pending_preview_at = None
                    action = "cancel"
                    break
        finally:
            # Always restore terminal attributes & alternate screen first (independent of FS rollback)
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

        # Roll back any live-preview target that was unchecked or kept pinned before commit
        active_commit_targets = _active_targets()
        unchecked_live = [a for a in all_live_apps if a not in active_commit_targets]
        if unchecked_live:
            for w in tx.rollback_apps(unchecked_live):
                sys.stderr.write(f"warning: {w}\n")

        # Commit selected palette[cursor] for active targets through canonical save + apply_effective
        chosen_id = ordered_ids[cursor]
        save_all_as_default = selected_set == set(VALID_APPS)
        ordered_selected = VALID_APPS if save_all_as_default else active_commit_targets

        if commit_scope == "shared":
            if pending_unpins:
                local = _effective_local()
                save_local_config(ctx.xdg_config_home, ctx.repo_root, local)
            if save_all_as_default:
                shared = with_updated_selection(shared, palette_id=chosen_id, app=None)
            else:
                for target_app in active_commit_targets:
                    shared = with_updated_selection(shared, palette_id=chosen_id, app=target_app)
            save_shared_config(ctx.repo_root, shared)
        else:
            local = _effective_local()
            if save_all_as_default:
                local = with_updated_selection(local, palette_id=chosen_id, app=None)
            else:
                for target_app in active_commit_targets:
                    local = with_updated_selection(local, palette_id=chosen_id, app=target_app)
            save_local_config(ctx.xdg_config_home, ctx.repo_root, local)

        final_eff = resolve_effective(shared, local, catalog)
        masks: List[str] = []
        if save_all_as_default:
            masks.extend(
                detect_masked_warnings(
                    final_eff,
                    scope=commit_scope,
                    target_app=None,
                    saved_palette=chosen_id,
                )
            )
        else:
            for target_app in active_commit_targets:
                masks.extend(
                    detect_masked_warnings(
                        final_eff,
                        scope=commit_scope,
                        target_app=target_app,
                        saved_palette=chosen_id,
                    )
                )
        results = apply_effective(ctx, final_eff, catalog, apps=ordered_selected)

        # Reconcile terminal OSC to the effective committed terminal palette (accounting for pins)
        final_osc_mode = _current_osc_mode()
        if final_osc_mode == "ghostty":
            eff_ghostty = catalog.palettes[final_eff.per_app["ghostty"]]
            ghostty_res = next((r for r in results if r.app == "ghostty"), None)
            if ghostty_res is not None and not ghostty_res.hints:
                _safe_write_tty(out_stream, build_osc_reset_seq("ghostty"))
            elif osc_touched:
                _safe_write_tty(out_stream, build_osc_palette_seq(eff_ghostty, "ghostty"))
        elif final_osc_mode == "shell":
            eff_shell = catalog.palettes[final_eff.per_app["shell"]]
            _safe_write_tty(out_stream, build_osc_palette_seq(eff_shell, "shell"))

        from theme.cli import _BOLD, _format_palette_swatches, _print_results, _print_warnings, _style, _use_color

        sw = (_format_palette_swatches(catalog.palettes[chosen_id], compact=True) + " ") if _use_color() else ""
        if save_all_as_default:
            print(f"{_style(f'Saved {commit_scope} default', _BOLD)} → {sw}{_style(chosen_id, _BOLD)}")
        else:
            print(f"{_style(f'Pinned {commit_scope}', _BOLD)} ({', '.join(ordered_selected)}) → {sw}{_style(chosen_id, _BOLD)}")
        _print_warnings(list(final_eff.warnings) + masks, indent="  ")
        return _print_results(results, home=ctx.home, catalog=catalog)
