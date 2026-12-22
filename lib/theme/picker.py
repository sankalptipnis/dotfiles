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
            if path.is_symlink():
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

    def preview_candidate(
        self,
        candidate_id: str,
        *,
        shared: SelectionDoc,
        local: SelectionDoc,
        catalog: PaletteCatalog,
        app_filter: Optional[str],
    ) -> EffectiveSelection:
        """Apply live-preview targets for an in-memory candidate selection."""
        cand_local = with_updated_selection(local, palette_id=candidate_id, app=app_filter)
        eff = resolve_effective(shared, cand_local, catalog)
        if not self.live_apps:
            return eff
        if not self.snapshots:
            self.capture_initial()

        apply_effective(
            self.ctx,
            eff,
            catalog,
            apps=self.live_apps,
            reload_apps=False,
            include_hints=False,
        )
        self.mutated = True
        for path in self.snapshots:
            if path.is_file() and not path.is_symlink():
                self.last_written[path] = path.read_bytes()
        return eff

    def rollback(self) -> List[str]:
        """Restore all live-preview files to their pre-pick bytes/absence; skip external edits."""
        warnings: List[str] = []
        if not self.mutated:
            return warnings
        for path, snap in self.snapshots.items():
            try:
                if path.is_symlink():
                    warnings.append(f"rollback skipped symlink at {path}")
                    continue
                if path in self.last_written and path.is_file():
                    cur = path.read_bytes()
                    if cur != self.last_written[path]:
                        warnings.append(
                            f"rollback preserved external edit made to {path} during preview"
                        )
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
            except Exception as exc:
                warnings.append(f"rollback failed for {path}: {exc}")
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
    app_filter: Optional[str],
    live_apps: Sequence[str],
    masked_apps: Mapping[str, str],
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

    # Reserve bottom rows for token swatches, ANSI grid, and target scope when tall enough
    reserved_bottom = 0
    show_tokens = height >= len(ordered_ids) + 12
    show_ansi = height >= len(ordered_ids) + 7
    show_targets = height >= len(ordered_ids) + 17
    if show_ansi:
        reserved_bottom += 4
    if show_tokens:
        reserved_bottom += 5
    if show_targets:
        reserved_bottom += 4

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

    if show_targets:
        rows.append(_fill(f" {_fg(u['border'])}{'─' * max(1, width - 2)}", width, bg))
        rows.append(_fill(f" {_fg(u['fg_muted'])}{_BOLD}TARGETS", width, bg))
        live_set = set(live_apps)
        scope_set = {app_filter} if app_filter else set(VALID_APPS)
        chips1: List[str] = []
        chips2: List[str] = []
        for idx, app_name in enumerate(VALID_APPS):
            if app_name not in scope_set:
                chip = f"{_fg(u['fg_subtle'])}·{app_name}"
            elif app_filter is None and app_name in masked_apps:
                chip = f"{_fg(s['warning'])}⊘{app_name}"
            elif app_name in live_set:
                chip = f"{_fg(s['added'])}●{app_name}"
            else:
                chip = f"{_fg(u['fg_muted'])}○{app_name}"
            (chips1 if idx < 4 else chips2).append(chip)
        rows.append(_fill(" " + "  ".join(chips1), width, bg))
        rows.append(_fill(" " + "  ".join(chips2), width, bg))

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


def render_picker_frame(
    *,
    ordered_ids: Sequence[str],
    catalog: PaletteCatalog,
    cursor: int,
    active_id: Optional[str],
    app_filter: Optional[str],
    live_enabled: bool,
    live_apps: Sequence[str],
    masked_apps: Mapping[str, str],
    status_msg: Optional[str] = None,
    error_msg: Optional[str] = None,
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

    scope_label = f"--app {app_filter}" if app_filter else "all apps"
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

    if cols >= 92:
        left_w = min(42, max(34, cols // 3))
        right_w = cols - left_w - 1
        left_rows = _build_left_sidebar(
            ordered_ids=ordered_ids,
            catalog=catalog,
            cursor=cursor,
            active_id=active_id,
            app_filter=app_filter,
            live_apps=live_apps,
            masked_apps=masked_apps,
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
                app_filter=app_filter,
                live_apps=live_apps,
                masked_apps=masked_apps,
                width=cols,
                height=top_h,
                pal=pal,
            )
        )
        body_rows.extend(_build_right_preview(pal=pal, width=cols, height=bot_h))

    # Row N-1: Description / mask note / inline error
    if error_msg:
        info_txt = f" {_fg(s['error'])}{_BOLD}✗ {error_msg}"
    elif status_msg:
        info_txt = f" {_fg(u['fg_muted'])}{status_msg}"
    else:
        mask_note = ""
        if masked_apps and app_filter is None:
            mtxt = ", ".join(f"{a}={v}" for a, v in sorted(masked_apps.items()))
            mask_note = f"  {_fg(s['warning'])}│ masked: {mtxt}"
        info_txt = f" {_fg(u['fg_muted'])}{pal.description}{mask_note}"
    row_info = _fill(info_txt, cols, u["bg_chrome"])

    # Row N: Full-width Keybinding Footer
    def _cap(k: str, label: str) -> str:
        return f"{_bg(u['bg_hover'])}{_fg(u['accent'])}{_BOLD} {k} {_RESET}{_bg(u['bg_surface'])}{_fg(u['fg_muted'])} {label}"

    ft_left = (
        f" {_cap('↑/↓ j/k', 'Move')}  "
        f"{_cap('Enter', 'Save local')}  "
        f"{_cap('s', 'Save shared')}  "
        f"{_cap('Esc/q', 'Cancel')}"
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

        ordered_ids = catalog.ordered_ids()
        active_id = (
            initial_eff.per_app[app]
            if app is not None
            else (local.default or shared.default)
        )
        cursor = ordered_ids.index(active_id) if active_id in ordered_ids else 0

        scope_apps: Tuple[str, ...] = (app,) if app is not None else VALID_APPS
        live_apps: Tuple[str, ...] = (
            ()
            if no_live
            else tuple(a for a in scope_apps if a in LIVE_PREVIEW_APPS)
        )
        osc_mode = "none" if no_live else detect_osc_mode(env_map, scope_apps)
        # If local.apps[osc_target] masks default while picking globally, skip OSC
        if app is None and osc_mode in ("ghostty", "shell") and osc_mode in local.apps_dict():
            osc_mode = "none"

        pre_pick_shell_palette = catalog.palettes[initial_eff.per_app["shell"]]
        tx = PreviewTransaction(ctx=ctx, scope_apps=scope_apps, live_apps=live_apps)
        if not no_live and live_apps:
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
        rollback_warnings: List[str] = []
        error_msg: Optional[str] = None
        pending_preview_at: Optional[float] = None

        def _flush_live_preview(idx: int) -> None:
            nonlocal osc_touched
            cand_id = ordered_ids[idx]
            if live_apps:
                tx.preview_candidate(
                    cand_id,
                    shared=shared,
                    local=local,
                    catalog=catalog,
                    app_filter=app,
                )
            if osc_mode != "none":
                _safe_write_tty(out_stream, build_osc_palette_seq(catalog.palettes[cand_id], osc_mode))
                osc_touched = True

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
                    app_filter=app,
                    live_enabled=not no_live,
                    live_apps=live_apps,
                    masked_apps=local.apps_dict(),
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
                        _flush_live_preview(cursor)
                    continue

                error_msg = None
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
                elif key == "enter":
                    pending_preview_at = None
                    action = "commit"
                    commit_scope = "local"
                    break
                elif key == "save_shared":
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
                if osc_touched:
                    _safe_write_tty(
                        out_stream,
                        build_osc_reset_seq(osc_mode, restore_shell_palette=pre_pick_shell_palette),
                    )
                rollback_warnings = tx.rollback()

        if action != "commit":
            for w in rollback_warnings:
                sys.stderr.write(f"warning: {w}\n")
            return 0

        # Commit selected palette[cursor] through the canonical save + apply_effective path
        chosen_id = ordered_ids[cursor]
        if commit_scope == "shared":
            shared = with_updated_selection(shared, palette_id=chosen_id, app=app)
            save_shared_config(ctx.repo_root, shared)
        else:
            local = with_updated_selection(local, palette_id=chosen_id, app=app)
            save_local_config(ctx.xdg_config_home, ctx.repo_root, local)

        final_eff = resolve_effective(shared, local, catalog)
        masks = detect_masked_warnings(
            final_eff,
            scope=commit_scope,
            target_app=app,
            saved_palette=chosen_id,
        )
        for w in list(final_eff.warnings) + masks:
            sys.stderr.write(f"warning: {w}\n")

        results = apply_effective(ctx, final_eff, catalog, apps=scope_apps)

        # Reconcile terminal OSC to the effective committed terminal palette (accounting for masks)
        if osc_mode == "ghostty":
            eff_ghostty = catalog.palettes[final_eff.per_app["ghostty"]]
            ghostty_res = next((r for r in results if r.app == "ghostty"), None)
            if ghostty_res is not None and not ghostty_res.hints:
                # Ghostty reloaded config via SIGUSR2 -> reset OSC overrides so config owns colors
                _safe_write_tty(out_stream, build_osc_reset_seq("ghostty"))
            elif osc_touched:
                # Ghostty didn't auto-reload -> leave current window showing effective committed palette
                _safe_write_tty(out_stream, build_osc_palette_seq(eff_ghostty, "ghostty"))
        elif osc_mode == "shell":
            eff_shell = catalog.palettes[final_eff.per_app["shell"]]
            _safe_write_tty(out_stream, build_osc_palette_seq(eff_shell, "shell"))

        from theme.cli import _print_results

        print(f"Saved {commit_scope} selection: {chosen_id}" + (f" (--app {app})" if app else ""))
        return _print_results(results)
