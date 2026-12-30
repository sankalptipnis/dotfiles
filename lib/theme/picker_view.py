"""Pure, stateless full-window ANSI frame renderer for the interactive theme picker."""

from __future__ import annotations

import re
import shutil
from collections.abc import Mapping, Sequence

from theme.config import (
    APP_GROUPS,
    DEFAULT_DIRCOLOR_ROLES,
    DEFAULT_PROMPT_ROLES,
    DEFAULT_SURFACE_ROLES,
    VALID_APPS,
    adjust_terminal_bg,
    resolve_surface_colors,
)
from theme.looks import LookCatalog
from theme.palettes import Palette, PaletteCatalog, hex_to_rgb
from theme.roles import blend_hex as _mix_hex
from theme.shell_specimen import (
    CALM_SCHEME,
    ShellScheme,
    _prompt_role_escape,
    render_picker_shell_lines,
)
from theme.targets import LIVE_PREVIEW_APPS

FOLLOW_MAIN_ROW = "__follow_main__"
CUSTOM_LOOK_ROW = "__custom_look__"
LOOKS_TAB = "__looks__"

EDITOR_APPS: tuple[str, ...] = tuple(a for a in VALID_APPS if a not in APP_GROUPS["terminal"])

# Tab 0 = Main theme; Tab 1 = Terminal Looks (ghostty + shell); Tabs 2..6 = editor apps
TABS: tuple[str | None, ...] = (None, LOOKS_TAB) + EDITOR_APPS

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_ITALIC = "\x1b[3m"
_DIM = "\x1b[2m"

_MIN_USABLE_COLS = 44
_MIN_USABLE_ROWS = 12


def _fg(hex_color: str) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"\x1b[38;2;{r};{g};{b}m"


def _bg(hex_color: str) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"\x1b[48;2;{r};{g};{b}m"


def _vis_len(text: str) -> int:
    return len(_ANSI_RE.sub("", text))


def _clip_ansi(text: str, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if _vis_len(text) <= max_width:
        return text
    out: list[str] = []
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
    # Reset open SGR styles before ellipsis so trailing padding never bleeds background/bold
    out.append(_RESET)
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
    bg_body: str | None = None,
) -> list[str]:
    u = palette.ui
    inner_w = max(4, width - 2)
    bdr = _fg(u["border"])
    rows: list[str] = []

    title_bg = u["bg_surface"]
    body_bg = bg_body or u["bg"]
    gap = max(1, inner_w - _vis_len(title_left) - _vis_len(title_right) - 2)
    header_inner = f" {title_left}{' ' * gap}{title_right} "
    rows.append(_fill(f"{bdr}╭{'─' * inner_w}╮", width, bg_outer))
    rows.append(
        f"{_bg(bg_outer)}{bdr}│{_fill(header_inner, inner_w, title_bg)}{_bg(bg_outer)}{bdr}│{_RESET}"
    )

    for line in body_lines:
        rows.append(
            f"{_bg(bg_outer)}{bdr}│{_fill(line, inner_w, body_bg)}{_bg(bg_outer)}{bdr}│{_RESET}"
        )

    rows.append(_fill(f"{bdr}╰{'─' * inner_w}╯", width, bg_outer))
    return rows


def _build_python_preview(pal: Palette, inner_w: int) -> list[str]:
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


def _build_diff_preview(pal: Palette, inner_w: int) -> list[str]:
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


def _build_terminal_preview(
    pal: Palette,
    shell_scheme: ShellScheme | None = None,
    prompt_roles: Mapping[str, str] | None = None,
    dircolor_roles: Mapping[str, str] | None = None,
    surface_roles: Mapping[str, str] | None = None,
    terminal_bg_shift: int = 0,
) -> list[str]:
    scheme = shell_scheme or CALM_SCHEME
    sf = resolve_surface_colors(pal, bg_shift=terminal_bg_shift, surface_roles=surface_roles)
    lines = render_picker_shell_lines(
        pal,
        scheme,
        bg_esc=_bg(sf["bg"]),
        fg_esc=_fg(sf["fg"]),
        prompt_roles=prompt_roles,
        dircolor_roles=dircolor_roles,
    )
    return [f" {ln}" for ln in lines]


def _render_tab_bar(
    *,
    tab_idx: int,
    exceptions: Mapping[str, str],
    pal: Palette,
    cols: int,
    staged_tabs: Mapping[str | None, str] | None = None,
    inactive_apps: Mapping[str, str] | None = None,
    installed_apps: Mapping[str, bool] | None = None,
    active_look_id: str | None = None,
    has_custom_look: bool = False,
) -> str:
    u = pal.ui
    s = pal.syntax
    bg = u["bg_surface"]
    staged = staged_tabs or {}
    inactive = inactive_apps or {}
    installed = installed_apps

    def _build_chunks(compact: bool) -> list[str]:
        chunks: list[str] = []
        for idx, tab_app in enumerate(TABS):
            is_cur = idx == tab_idx
            is_staged = tab_app in staged
            is_inactive = tab_app not in (None, LOOKS_TAB) and tab_app in inactive
            is_uninstalled = (
                tab_app not in (None, LOOKS_TAB)
                and installed is not None
                and not installed.get(tab_app, True)
            )
            if tab_app is None:
                label = "+Main" if is_staged else "Main"
                has_exc = False
            elif tab_app == LOOKS_TAB:
                prefix = "+" if is_staged else ""
                has_exc = active_look_id is not None or has_custom_look
                if active_look_id and not compact:
                    short_lk = active_look_id if len(active_look_id) <= 10 else active_look_id[:9] + "…"
                    label = f"{prefix}Looks·{short_lk}"
                elif active_look_id:
                    label = f"{prefix}Looks*"
                elif has_custom_look and not compact:
                    label = f"{prefix}Looks·CLI"
                elif has_custom_look:
                    label = f"{prefix}Looks*"
                else:
                    label = f"{prefix}Looks"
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
                chunks.append(f"{_bg(u['accent'])}{_fg(u['accent_fg'])}{_BOLD} ‹ {label} › {_RESET}{_bg(bg)}")
            elif is_staged:
                chunks.append(f"{_fg(s['added'])}{_BOLD} {label} {_RESET}{_bg(bg)}")
            elif is_inactive:
                chunks.append(f"{_fg(s['warning'])} {label} ")
            elif is_uninstalled:
                chunks.append(f"{_fg(u['fg_subtle'])} {label} ")
            elif has_exc:
                chunks.append(f"{_fg(s['warning'])} {label} ")
            else:
                chunks.append(f"{_fg(u['fg_muted'])} {label} ")
        return chunks

    right = f"{_fg(u['fg_subtle'])}←/→ or 0-6 " if cols >= 88 else ""
    right_w = _vis_len(right)
    budget = max(12, cols - right_w - 2)

    chunks = _build_chunks(compact=cols < 112)
    if sum(_vis_len(c) for c in chunks) > budget:
        chunks = _build_chunks(compact=True)

    # Guarantee active tab is always visible even on narrow terminals or many exceptions
    if sum(_vis_len(c) for c in chunks) > budget:
        lo = tab_idx
        hi = tab_idx
        used = _vis_len(chunks[tab_idx])
        while True:
            grew = False
            if hi + 1 < len(chunks) and used + _vis_len(chunks[hi + 1]) + 4 <= budget:
                hi += 1
                used += _vis_len(chunks[hi])
                grew = True
            if lo - 1 >= 0 and used + _vis_len(chunks[lo - 1]) + 4 <= budget:
                lo -= 1
                used += _vis_len(chunks[lo])
                grew = True
            if not grew:
                break
        prefix_ell = f"{_fg(u['fg_subtle'])}… " if lo > 0 else ""
        suffix_ell = f"{_fg(u['fg_subtle'])} …" if hi < len(chunks) - 1 else ""
        left = " " + prefix_ell + "".join(chunks[lo : hi + 1]) + suffix_ell
    else:
        left = " " + "".join(chunks)

    gap = max(1, cols - _vis_len(left) - right_w)
    return _fill(f"{left}{' ' * gap}{right}", cols, bg)


def _build_left_sidebar(
    *,
    items: Sequence[str],
    catalog: PaletteCatalog,
    cursor: int,
    saved_item: str,
    staged_item: str | None,
    main_palette_id: str,
    tab_app: str | None,
    width: int,
    height: int,
    pal: Palette,
    look_catalog: LookCatalog | None = None,
) -> list[str]:
    u = pal.ui
    s = pal.syntax
    a = pal.terminal_ansi
    bg = u["bg_chrome"]
    rows: list[str] = []

    staged_tag = f" {_fg(s['added'])}{_BOLD}· staged{_RESET}" if staged_item is not None else ""
    if tab_app is None:
        title = f" {_fg(u['fg_muted'])}{_BOLD}MAIN PALETTE{_RESET} {_fg(u['fg_subtle'])}({len(items)}){staged_tag}"
    elif tab_app == LOOKS_TAB:
        look_count = sum(1 for x in items if x not in (FOLLOW_MAIN_ROW, CUSTOM_LOOK_ROW))
        title = f" {_fg(u['fg_muted'])}{_BOLD}TERMINAL LOOKS{_RESET} {_fg(u['fg_subtle'])}({look_count}){staged_tag}"
    else:
        title = f" {_fg(u['fg_muted'])}{_BOLD}{tab_app.upper()} PALETTE{_RESET} {_fg(u['fg_subtle'])}({len(items) - 1}){staged_tag}"
    rows.append(_fill(title, width, bg))

    show_ansi = height >= len(items) + 6
    show_tokens = height >= len(items) + 12
    reserved_bottom = (4 if show_ansi else 0) + (5 if show_tokens else 0)

    list_slots = min(len(items), max(1, height - 2 - reserved_bottom))
    start = 0
    if cursor >= list_slots:
        start = min(cursor - list_slots + 1, len(items) - list_slots)
    end = start + list_slots

    for idx in range(start, end):
        item = items[idx]
        is_sel = idx == cursor
        is_saved = item == saved_item
        is_staged = staged_item is not None and item == staged_item

        if is_staged and not is_saved:
            mark, mark_c = "+", f"{_BOLD}{_fg(s['added'])}"
        elif is_saved:
            mark, mark_c = "*", _fg(u["accent"])
        else:
            mark, mark_c = " ", _fg(u["fg_subtle"])

        arrow = "▸" if is_sel else " "
        row_bg = u["selection"] if is_sel else bg
        arr_c = _fg(u["accent"]) if is_sel else _fg(u["fg_subtle"])

        if item == CUSTOM_LOOK_ROW:
            lbl_c = f"{_BOLD}{_fg(s['warning'])}" if is_sel else _fg(s["warning"])
            line = f" {arr_c}{arrow} {mark_c}{mark} {lbl_c}◆ Current (CLI)"
            rows.append(_fill(line, width, row_bg))
            continue

        if item == FOLLOW_MAIN_ROW:
            lbl_c = f"{_BOLD}{_fg(u['accent'])}" if is_sel else _fg(u["accent"])
            if tab_app == LOOKS_TAB:
                line = f" {arr_c}{arrow} {mark_c}{mark} {lbl_c}Follow Main ({main_palette_id})"
            else:
                line = f" {arr_c}{arrow} {mark_c}{mark} {lbl_c}↩ Follow main ({main_palette_id})"
            rows.append(_fill(line, width, row_bg))
            continue

        if tab_app == LOOKS_TAB and look_catalog is not None and item in look_catalog.looks:
            lk = look_catalog.looks[item]
            p = catalog.palettes[lk.palette]
            adj_bg = adjust_terminal_bg(p.ui["bg"], lk.bg_shift)
            sw = "".join(
                f"{_bg(c)} "
                for c in (
                    adj_bg,
                    p.ui["accent"],
                    p.syntax["keyword"],
                    p.syntax["string"],
                    p.syntax["function"],
                )
            )
            tag = f"{lk.bg_shift:+d}%" if lk.bg_shift != 0 else ("priv" if lk.source == "private" else "repo")
            slug_w = max(8, width - 19)
            slug_txt = item if len(item) <= slug_w else item[: slug_w - 1] + "…"
            name_c = f"{_BOLD}{_fg(u['fg'])}" if is_sel else _fg(u["fg_muted"])
            prov_c = _fg(u["fg_subtle"])
            line = f" {arr_c}{arrow} {mark_c}{mark} {name_c}{slug_txt:<{slug_w}} {sw}{_bg(row_bg)} {prov_c}[{tag}]"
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
        slug_w = max(8, width - 19)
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
        ansi_hdr = "ANSI 0..15 [terminal]" if pal.has_terminal_overrides else "ANSI 0..15"
        rows.append(_fill(f" {_fg(u['fg_muted'])}{_BOLD}{ansi_hdr}", width, bg))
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


def _build_terminal_cli_preview(
    pal: Palette,
    *,
    prompt_roles: Mapping[str, str] | None = None,
    surface_roles: Mapping[str, str] | None = None,
    terminal_bg_shift: int = 0,
) -> list[str]:
    sf = resolve_surface_colors(pal, bg_shift=terminal_bg_shift, surface_roles=surface_roles)
    a = pal.terminal_ansi
    bg_esc = _bg(sf["bg"])
    fg_esc = _fg(sf["fg"])
    rst = f"{_RESET}{bg_esc}{fg_esc}"
    roles = dict(DEFAULT_PROMPT_ROLES)
    if prompt_roles:
        for k, v in prompt_roles.items():
            if k in roles:
                roles[k] = v

    def _p(seg: str, text: str) -> str:
        return f"{_prompt_role_escape(pal, roles[seg])}{text}{rst}"

    def _a(idx: int, text: str, *, bold: bool = False) -> str:
        b = _BOLD if bold else ""
        return f"{b}{_fg(a[f'c{idx}'])}{text}{rst}"

    rg_query = '"apply"'
    return [
        (
            f" {_p('directory', '~/olympus')} on {_p('git_branch', 'main')} "
            f"{_p('jobs', '✦1')} {_p('cmd_duration', 'took 4.2s')}"
        ),
        f" {_p('character_err', '$')} rg -n {_a(2, rg_query)} lib/up/",
        f" {_a(5, 'lib/up/cli.py')}:{_a(2, '182')}:  {_a(1, 'apply', bold=True)}_upgrades(plan)",
        f" {_a(5, 'lib/up/probes.py')}:{_a(2, '94')}:  # read-only before {_a(1, 'apply', bold=True)}",
        f" {_p('character_ok', '$')} dot diff && up diff",
        (
            f" {_a(2, '✓')} links {_a(8, '(23 synced)')}  "
            f"{_a(6, '+')} brew {_a(8, '(1 new)')}  "
            f"{_a(3, '~')} defaults {_a(8, '(2 drifted)')}"
        ),
        (
            f" {_a(1, '!')} conflict {_a(8, '~/.ssh/config')}  "
            f"{_a(8, '· yazi [skipped: no package.toml]')}"
        ),
    ]


def _build_terminal_ansi_preview(
    pal: Palette,
    *,
    surface_roles: Mapping[str, str] | None = None,
    terminal_bg_shift: int = 0,
) -> list[str]:
    sf = resolve_surface_colors(pal, bg_shift=terminal_bg_shift, surface_roles=surface_roles)
    a = pal.terminal_ansi
    bg_esc = _bg(sf["bg"])
    fg_esc = _fg(sf["fg"])
    rst = f"{_RESET}{bg_esc}{fg_esc}"
    mu = _fg(pal.ui["fg_subtle"])

    norm_names = ("blk", "red", "grn", "ylw", "blu", "mag", "cyn", "wht")
    norm_line = " ".join(
        f"{_fg(a[f'c{i}'])}● {i:02d} {norm_names[i]}{rst}" for i in range(8)
    )
    bright_line = " ".join(
        f"{_fg(a[f'c{i}'])}● {i:02d} {norm_names[i - 8]}{rst}" for i in range(8, 16)
    )
    bold_line = " ".join(
        f"{_BOLD}{_fg(a[f'c{i}'])}B{i:02d} {norm_names[i]}{rst}" for i in range(1, 7)
    )
    surf_line = (
        f"{mu}bg {sf['bg']}  "
        f"{_bg(sf['fg'])}  {rst}{mu} fg {sf['fg']}  "
        f"{_bg(sf['cursor'])}  {rst}{mu} cur {sf['cursor']}  "
        f"{_bg(sf['selection'])}  {rst}{mu} sel {sf['selection']}"
    )
    return [
        f" {mu}normal:{rst} {norm_line}",
        f" {mu}bright:{rst} {bright_line}",
        f" {mu}bold:  {rst} {bold_line}",
        f" {surf_line}",
    ]


def _build_right_preview(
    *,
    pal: Palette,
    width: int,
    height: int,
    shell_scheme: ShellScheme | None = None,
    prompt_roles: Mapping[str, str] | None = None,
    dircolor_roles: Mapping[str, str] | None = None,
    surface_roles: Mapping[str, str] | None = None,
    terminal_bg_shift: int = 0,
    preview_mode: str = "full",
) -> list[str]:
    u = pal.ui
    s = pal.syntax
    bg = u["bg_chrome"]
    card_w = max(20, width - 2)
    inner_w = max(16, card_w - 2)
    rows: list[str] = []

    if preview_mode == "terminal":
        term_lines = _build_terminal_preview(
            pal,
            shell_scheme,
            prompt_roles,
            dircolor_roles=dircolor_roles,
            surface_roles=surface_roles,
            terminal_bg_shift=terminal_bg_shift,
        )
        cli_lines = _build_terminal_cli_preview(
            pal,
            prompt_roles=prompt_roles,
            surface_roles=surface_roles,
            terminal_bg_shift=terminal_bg_shift,
        )
        ansi_lines = _build_terminal_ansi_preview(
            pal,
            surface_roles=surface_roles,
            terminal_bg_shift=terminal_bg_shift,
        )
        term_sf = resolve_surface_colors(pal, bg_shift=terminal_bg_shift, surface_roles=surface_roles)
        shift_lbl = f"bg {terminal_bg_shift:+d}% · {term_sf['bg']}" if terminal_bg_shift else term_sf["bg"]

        term_budget = max(3, min(len(term_lines), height - 3))
        term_card = _box_card(
            f"{_fg(u['fg'])}{_BOLD}terminal & shell{_RESET}  {_fg(u['fg_muted'])}starship · eza · git",
            f"{_fg(u['accent'])}● {_fg(u['fg_muted'])}{shift_lbl}",
            term_lines[:term_budget],
            width=card_w,
            palette=pal,
            bg_outer=bg,
            bg_body=term_sf["bg"],
        )
        for ln in term_card:
            rows.append(_fill(f" {ln}", width, bg))

        if len(rows) + 7 <= height:
            rows.append(_fill("", width, bg))
            cli_budget = max(3, min(len(cli_lines), height - len(rows) - 3))
            cli_card = _box_card(
                f"{_fg(u['fg'])}{_BOLD}cli & commands{_RESET}  {_fg(u['fg_muted'])}prompt · rg · dot · up",
                f"{_fg(u['fg_subtle'])}{pal.name}",
                cli_lines[:cli_budget],
                width=card_w,
                palette=pal,
                bg_outer=bg,
                bg_body=term_sf["bg"],
            )
            for ln in cli_card:
                rows.append(_fill(f" {ln}", width, bg))

        if len(rows) + 6 <= height:
            rows.append(_fill("", width, bg))
            ansi_budget = max(2, min(len(ansi_lines), height - len(rows) - 3))
            ansi_hdr = "ansi 0–15 [terminal]" if pal.has_terminal_overrides else "ansi 0–15"
            ansi_card = _box_card(
                f"{_fg(u['fg'])}{_BOLD}{ansi_hdr}{_RESET}  {_fg(u['fg_muted'])}paint pots on terminal bg",
                f"{_fg(u['fg_subtle'])}{term_sf['bg']}",
                ansi_lines[:ansi_budget],
                width=card_w,
                palette=pal,
                bg_outer=bg,
                bg_body=term_sf["bg"],
            )
            for ln in ansi_card:
                rows.append(_fill(f" {ln}", width, bg))

        while len(rows) < height:
            rows.append(_fill("", width, bg))
        return rows[:height]

    py_lines = _build_python_preview(pal, inner_w)
    diff_lines = _build_diff_preview(pal, inner_w)

    if preview_mode == "bat":
        diff_budget = max(3, min(len(diff_lines), height - 3))
        diff_card = _box_card(
            f"{_fg(u['fg'])}{_BOLD}lib/theme/io_safety.py{_RESET}  {_fg(u['fg_muted'])}git diff (delta)",
            f"{_fg(s['added'])}+3 {_fg(s['deleted'])}-2",
            diff_lines[:diff_budget],
            width=card_w,
            palette=pal,
            bg_outer=bg,
        )
        for ln in diff_card:
            rows.append(_fill(f" {ln}", width, bg))

        if len(rows) + 7 <= height:
            rows.append(_fill("", width, bg))
            py_budget = max(3, min(len(py_lines), height - len(rows) - 3))
            py_card = _box_card(
                f"{_fg(u['fg'])}{_BOLD}train.py{_RESET}  {_fg(u['fg_muted'])}bat · Python",
                f"{_fg(u['accent'])}● {_fg(u['fg_muted'])}{pal.name}",
                py_lines[:py_budget],
                width=card_w,
                palette=pal,
                bg_outer=bg,
            )
            for ln in py_card:
                rows.append(_fill(f" {ln}", width, bg))

        while len(rows) < height:
            rows.append(_fill("", width, bg))
        return rows[:height]

    term_lines = _build_terminal_preview(
        pal,
        shell_scheme,
        prompt_roles,
        dircolor_roles=dircolor_roles,
        surface_roles=surface_roles,
        terminal_bg_shift=terminal_bg_shift,
    )

    include_term = height >= 26
    include_diff = height >= 16

    reserved = 0
    if include_diff:
        reserved += len(diff_lines) + 4
    if include_term:
        reserved += len(term_lines) + 4

    py_budget = max(3, height - reserved - 3)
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
        term_sf = resolve_surface_colors(pal, bg_shift=terminal_bg_shift, surface_roles=surface_roles)
        term_card = _box_card(
            f"{_fg(u['fg'])}{_BOLD}terminal & shell{_RESET}  {_fg(u['fg_muted'])}starship · eza · git",
            f"{_fg(u['fg_subtle'])}{(shell_scheme.label if shell_scheme else CALM_SCHEME.label)}",
            term_lines[: min(len(term_lines), term_budget)],
            width=card_w,
            palette=pal,
            bg_outer=bg,
            bg_body=term_sf["bg"],
        )
        for ln in term_card:
            rows.append(_fill(f" {ln}", width, bg))

    while len(rows) < height:
        rows.append(_fill("", width, bg))
    return rows[:height]


def _render_help_body(pal: Palette, cols: int, body_h: int) -> list[str]:
    u = pal.ui
    bg = u["bg_chrome"]
    card_w = min(cols - 2, 76)
    acc = _fg(u["accent"])
    fg = _fg(u["fg"])
    mu = _fg(u["fg_muted"])
    sub = _fg(u["fg_subtle"])

    help_lines = [
        f" {_BOLD}{fg}How it works (two rules)",
        f"   {acc}1.{_RESET} {mu}Every app follows {fg}Main{_RESET}{mu}, unless you give that app its own theme.",
        f"   {acc}2.{_RESET} {mu}Saves only to {fg}~/.config/dot/theme.toml{_RESET}{mu} — never dirties Git.",
        "",
        f" {_BOLD}{fg}Controls",
        f"   {acc}↑ / ↓{_RESET}  or  {acc}j / k{_RESET}     {mu}Browse palettes or Terminal Looks (live-previews zed, sublime, t3 & terminal)",
        f"   {acc}← / →{_RESET}  or  {acc}Tab{_RESET}       {mu}Switch between Main (0), Looks (1) & editors (2–6)",
        f"   {acc}Space{_RESET}                {mu}Stage this tab's choice (+) and stay open to edit more tabs",
        f"   {acc}u{_RESET}                    {mu}Toggle App default (unmanaged) on an editor tab (2–6)",
        f"   {acc}Backspace{_RESET}            {mu}Unstage the current tab back to its saved (*) choice",
        f"   {acc}Enter{_RESET}                {mu}Apply all staged choices (plus current tab) and exit",
        f"   {acc}Esc / q / Ctrl-C{_RESET}     {mu}Cancel everything and restore all files & terminal colors",
        "",
        f"   {sub}Markers: * saved on disk · + staged for Enter · ! app not on 'Global Theme'",
    ]

    card = _box_card(
        f"{_BOLD}{fg}Quick Guide",
        f"{acc}press any key to close",
        help_lines[: max(5, body_h - 4)],
        width=card_w,
        palette=pal,
        bg_outer=bg,
    )
    pad_left = max(0, (cols - card_w) // 2)
    pad_top = max(0, (body_h - len(card)) // 2)
    rows: list[str] = []
    for _ in range(pad_top):
        rows.append(_fill("", cols, bg))
    for ln in card:
        rows.append(_fill(f"{' ' * pad_left}{ln}", cols, bg))
    while len(rows) < body_h:
        rows.append(_fill("", cols, bg))
    return rows[:body_h]


def _items_for_tab(
    ordered_ids: Sequence[str],
    tab_app: str | None,
    look_ids: Sequence[str] = (),
    *,
    include_custom_look: bool = False,
) -> tuple[str, ...]:
    if tab_app is None:
        return tuple(ordered_ids)
    if tab_app == LOOKS_TAB:
        prefix: tuple[str, ...] = (CUSTOM_LOOK_ROW, FOLLOW_MAIN_ROW) if include_custom_look else (FOLLOW_MAIN_ROW,)
        return prefix + tuple(look_ids)
    return (FOLLOW_MAIN_ROW,) + tuple(ordered_ids)


def _preview_palette_for_item(
    item: str,
    main_palette_id: str,
    catalog: PaletteCatalog,
    *,
    tab_app: str | None = None,
    look_catalog: LookCatalog | None = None,
    custom_look_palette_id: str | None = None,
) -> Palette:
    if item == CUSTOM_LOOK_ROW:
        pid = custom_look_palette_id if custom_look_palette_id in catalog.palettes else main_palette_id
        return catalog.palettes[pid]
    if item == FOLLOW_MAIN_ROW:
        return catalog.palettes[main_palette_id]
    if tab_app == LOOKS_TAB and look_catalog is not None and item in look_catalog.looks:
        return catalog.palettes[look_catalog.looks[item].palette]
    return catalog.palettes[item]


def _format_staged_entry(tab_app: str | None, value: str) -> str:
    if tab_app is None:
        label = "Main"
    elif tab_app == LOOKS_TAB:
        label = "Looks"
    else:
        label = tab_app
    if value == FOLLOW_MAIN_ROW:
        return f"{label}→main"
    if value == CUSTOM_LOOK_ROW:
        return f"{label}→custom"
    return f"{label}→{value}"


def _build_impact_line(
    *,
    tab_app: str | None,
    selected_item: str,
    main_palette_id: str,
    exceptions: Mapping[str, str],
    pal: Palette,
    staged_tabs: Mapping[str | None, str] | None = None,
    inactive_apps: Mapping[str, str] | None = None,
    installed_apps: Mapping[str, bool] | None = None,
    no_live: bool = False,
    look_catalog: LookCatalog | None = None,
    cur_tab_unmanaged: bool = False,
) -> str:
    u = pal.ui
    s = pal.syntax
    staged = staged_tabs or {}
    inactive = inactive_apps or {}
    installed = installed_apps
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
        if installed is not None:
            installed_list = [a for a in VALID_APPS if installed.get(a, True)]
            following_n = sum(1 for a in installed_list if a not in exceptions)
            installed_exc = {a: v for a, v in exceptions.items() if installed.get(a, True)}
            noun = "installed app" if following_n == 1 else "installed apps"
            if not installed_exc:
                base = f" {_fg(u['fg'])}Applies to {following_n} {noun}"
                tail = (staged_suffix + inact_suffix) or f"  {_fg(u['fg_subtle'])}· {pal.description}"
                return f"{base}{tail}"
            if following_n == 0:
                base = f" {_fg(s['warning'])}No installed apps follow main{_RESET}"
                tail = (staged_suffix + inact_suffix) or f" {_fg(u['fg_muted'])}· switch to an app tab or run 'theme follow --all'"
                return f"{base}{tail}"
            exc_txt = ", ".join(f"{a} keeps {v}" for a, v in sorted(installed_exc.items()))
            return f" {_fg(u['fg'])}Applies to {following_n} {noun}  {_fg(s['warning'])}· {exc_txt}{staged_suffix}{inact_suffix}"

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

    if tab_app == LOOKS_TAB:
        if selected_item == CUSTOM_LOOK_ROW:
            base = f" {_fg(s['warning'])}Current custom terminal via CLI ({pal.id})"
            tail = staged_suffix or f"  {_fg(u['fg_subtle'])}· run 'theme look save <name>' to save as a Look"
            return f"{base}{tail}"
        if selected_item == FOLLOW_MAIN_ROW:
            base = f" {_fg(u['accent'])}Built-in Look: terminal (ghostty + shell) follows Main ({main_palette_id})"
            tail = staged_suffix or (
                f"  {_fg(s['added'])}· live preview" if not no_live else f"  {_fg(u['fg_subtle'])}· applies on Enter"
            )
            return f"{base}{tail}"
        if look_catalog is not None and selected_item in look_catalog.looks:
            lk = look_catalog.looks[selected_item]
            shift_txt = f", bg {lk.bg_shift:+d}%" if lk.bg_shift else ""
            base = f" {_fg(u['fg'])}Applies Look '{lk.name}' ({lk.palette}{shift_txt}) to terminal"
            tail = staged_suffix or (
                f"  {_fg(u['fg_subtle'])}· {lk.description}" if lk.description else ""
            )
            return f"{base}{tail}"

    if installed is not None and not installed.get(tab_app, True):
        return (
            f" {_fg(u['fg_subtle'])}{tab_app} · not installed on this machine "
            f"(choice saved for later){staged_suffix}"
        )

    if tab_app in inactive:
        return (
            f" {_fg(s['warning'])}{_BOLD}! Not on 'Global Theme'{_RESET} "
            f"{_fg(u['fg_muted'])}— {inactive[tab_app]}{staged_suffix}"
        )

    if cur_tab_unmanaged:
        return (
            f" {_fg(u['fg_muted'])}{tab_app} is set to App default (unmanaged)"
            f"  {_fg(u['fg_subtle'])}· press 'u' to Follow Main, or pick a palette{staged_suffix}"
        )

    if selected_item == FOLLOW_MAIN_ROW:
        base = f" {_fg(u['accent'])}Makes {tab_app} Follow Main ({main_palette_id})"
    else:
        base = f" {_fg(u['fg'])}Applies {selected_item} to {tab_app} only"

    if staged_suffix:
        return f"{base}{staged_suffix}"
    if tab_app in LIVE_PREVIEW_APPS and not no_live:
        return f"{base}  {_fg(s['added'])}· live preview"
    return f"{base}  {_fg(u['fg_subtle'])}· applies on Enter"


def _render_tiny_frame(pal: Palette, cols: int, rows_total: int) -> str:
    u = pal.ui
    bg = u["bg_chrome"]
    msg1 = f" {_fg(u['accent'])}{_BOLD}◆ THEME{_RESET} {_fg(u['fg_muted'])}({cols}×{rows_total})"
    msg2 = f" {_fg(u['fg'])}Terminal too small — resize to ≥{_MIN_USABLE_COLS}×{_MIN_USABLE_ROWS}"
    msg3 = f" {_fg(u['fg_subtle'])}Press Esc or q to cancel"
    lines = [_fill("", cols, bg) for _ in range(rows_total)]
    mid = max(0, rows_total // 2 - 1)
    for offset, msg in enumerate((msg1, msg2, msg3)):
        idx = mid + offset
        if 0 <= idx < rows_total:
            lines[idx] = _fill(msg, cols, bg)
    return "\x1b[H" + "\n".join(lines)


def render_picker_frame(
    *,
    ordered_ids: Sequence[str],
    catalog: PaletteCatalog,
    tab_idx: int,
    cursor: int,
    main_palette_id: str,
    exceptions: Mapping[str, str],
    saved_main_id: str | None = None,
    saved_exceptions: Mapping[str, str] | None = None,
    staged_tabs: Mapping[str | None, str] | None = None,
    inactive_apps: Mapping[str, str] | None = None,
    installed_apps: Mapping[str, bool] | None = None,
    no_live: bool = False,
    notice_msg: str | None = None,
    show_help: bool = False,
    error_msg: str | None = None,
    size: tuple[int, int] | None = None,
    shell_scheme: ShellScheme | None = None,
    prompt_roles: Mapping[str, str] | None = None,
    dircolor_roles: Mapping[str, str] | None = None,
    surface_roles: Mapping[str, str] | None = None,
    terminal_bg_shift: int = 0,
    look_catalog: LookCatalog | None = None,
    active_look_id: str | None = None,
    saved_look_id: str | None = None,
    has_custom_look: bool = False,
    tab_is_custom_look: bool | None = None,
    saved_is_custom_look: bool = False,
    custom_look_palette_id: str | None = None,
    custom_prompt_roles: Mapping[str, str] | None = None,
    custom_dircolor_roles: Mapping[str, str] | None = None,
    custom_surface_roles: Mapping[str, str] | None = None,
    custom_terminal_bg_shift: int | None = None,
    cur_tab_unmanaged: bool = False,
) -> str:
    tab_app = TABS[tab_idx]
    staged = staged_tabs or {}
    look_ids = look_catalog.ordered_ids() if look_catalog is not None else ()
    items = _items_for_tab(ordered_ids, tab_app, look_ids, include_custom_look=has_custom_look)
    cursor = max(0, min(cursor, len(items) - 1))
    selected_item = items[cursor]
    pal = _preview_palette_for_item(
        selected_item,
        main_palette_id,
        catalog,
        tab_app=tab_app,
        look_catalog=look_catalog,
        custom_look_palette_id=custom_look_palette_id,
    )

    eff_prompt_roles = prompt_roles
    eff_dircolor_roles = dircolor_roles
    eff_surface_roles = surface_roles
    eff_bg_shift = terminal_bg_shift
    hovered_look = None
    if tab_app == LOOKS_TAB:
        if selected_item == CUSTOM_LOOK_ROW:
            if custom_prompt_roles is not None:
                eff_prompt_roles = custom_prompt_roles
            if custom_dircolor_roles is not None:
                eff_dircolor_roles = custom_dircolor_roles
            if custom_surface_roles is not None:
                eff_surface_roles = custom_surface_roles
            if custom_terminal_bg_shift is not None:
                eff_bg_shift = custom_terminal_bg_shift
        elif selected_item == FOLLOW_MAIN_ROW:
            eff_prompt_roles = DEFAULT_PROMPT_ROLES
            eff_dircolor_roles = DEFAULT_DIRCOLOR_ROLES
            eff_surface_roles = DEFAULT_SURFACE_ROLES
            eff_bg_shift = 0
        elif look_catalog is not None and selected_item in look_catalog.looks:
            hovered_look = look_catalog.looks[selected_item]
            eff_prompt_roles = hovered_look.resolved_prompt()
            eff_dircolor_roles = hovered_look.resolved_dircolors()
            eff_surface_roles = hovered_look.resolved_surface()
            eff_bg_shift = hovered_look.bg_shift

    disk_main = saved_main_id if saved_main_id is not None else main_palette_id
    disk_exc = saved_exceptions if saved_exceptions is not None else exceptions
    if tab_app is None:
        saved_item = disk_main
    elif tab_app == LOOKS_TAB:
        disk_look = saved_look_id if saved_look_id is not None else active_look_id
        if disk_look:
            saved_item = disk_look
        elif saved_is_custom_look:
            saved_item = CUSTOM_LOOK_ROW
        else:
            saved_item = FOLLOW_MAIN_ROW
    else:
        saved_item = disk_exc.get(tab_app, FOLLOW_MAIN_ROW)
    staged_item = staged.get(tab_app)

    u = pal.ui
    s = pal.syntax
    if size is not None:
        cols, rows_total = size
    else:
        ts = shutil.get_terminal_size((120, 36))
        cols, rows_total = ts.columns, ts.lines
    cols = max(1, cols)
    rows_total = max(1, rows_total)

    if cols < _MIN_USABLE_COLS or rows_total < _MIN_USABLE_ROWS:
        return _render_tiny_frame(pal, cols, rows_total)

    prov = "private (shadows repo)" if pal.id in catalog.shadowed_ids else pal.source
    badge = f"{_bg(u['accent'])}{_fg(u['accent_fg'])}{_BOLD} ◆ THEME {_RESET}"
    if hovered_look is not None:
        lk_shift = f" · bg {hovered_look.bg_shift:+d}%" if hovered_look.bg_shift else ""
        hdr_left = (
            f" {badge}  {_fg(u['fg'])}{_BOLD}{hovered_look.name}{_RESET}"
            f" {_fg(u['fg_muted'])}· {hovered_look.palette}{lk_shift} [{hovered_look.source}]"
        )
    elif tab_app == LOOKS_TAB and selected_item == CUSTOM_LOOK_ROW:
        cust_shift = f" · bg {eff_bg_shift:+d}%" if eff_bg_shift else ""
        hdr_left = (
            f" {badge}  {_fg(s['warning'])}{_BOLD}Current (CLI){_RESET}"
            f" {_fg(u['fg_muted'])}· {pal.id}{cust_shift} [CLI]"
        )
    elif tab_app == LOOKS_TAB and selected_item == FOLLOW_MAIN_ROW:
        hdr_left = (
            f" {badge}  {_fg(u['fg'])}{_BOLD}Follow Main{_RESET}"
            f" {_fg(u['fg_muted'])}· {pal.id} [built-in]"
        )
    else:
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
        installed_apps=installed_apps,
        active_look_id=active_look_id,
        has_custom_look=(has_custom_look if tab_is_custom_look is None else tab_is_custom_look)
        and active_look_id is None,
    )

    body_h = max(4, rows_total - 4)
    body_rows: list[str] = []

    preview_mode = (
        "terminal"
        if tab_app == LOOKS_TAB
        else ("bat" if tab_app == "bat" else "full")
    )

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
            staged_item=staged_item,
            main_palette_id=main_palette_id,
            tab_app=tab_app,
            width=left_w,
            height=body_h,
            pal=pal,
            look_catalog=look_catalog,
        )
        right_rows = _build_right_preview(
            pal=pal,
            width=right_w,
            height=body_h,
            shell_scheme=shell_scheme,
            prompt_roles=eff_prompt_roles,
            dircolor_roles=eff_dircolor_roles,
            surface_roles=eff_surface_roles,
            terminal_bg_shift=eff_bg_shift,
            preview_mode=preview_mode,
        )
        sep = f"{_bg(u['bg_chrome'])}{_fg(u['border'])}│{_RESET}"
        for lr, rr in zip(left_rows, right_rows):
            body_rows.append(f"{lr}{sep}{rr}")
    elif body_h >= 12 and cols >= 56:
        top_h = min(len(items) + 2, max(5, body_h // 2))
        bot_h = max(4, body_h - top_h)
        body_rows.extend(
            _build_left_sidebar(
                items=items,
                catalog=catalog,
                cursor=cursor,
                saved_item=saved_item,
                staged_item=staged_item,
                main_palette_id=main_palette_id,
                tab_app=tab_app,
                width=cols,
                height=top_h,
                pal=pal,
                look_catalog=look_catalog,
            )
        )
        body_rows.extend(
            _build_right_preview(
                pal=pal,
                width=cols,
                height=bot_h,
                shell_scheme=shell_scheme,
                prompt_roles=eff_prompt_roles,
                dircolor_roles=eff_dircolor_roles,
                surface_roles=eff_surface_roles,
                terminal_bg_shift=eff_bg_shift,
                preview_mode=preview_mode,
            )
        )
    else:
        body_rows.extend(
            _build_left_sidebar(
                items=items,
                catalog=catalog,
                cursor=cursor,
                saved_item=saved_item,
                staged_item=staged_item,
                main_palette_id=main_palette_id,
                tab_app=tab_app,
                width=cols,
                height=body_h,
                pal=pal,
                look_catalog=look_catalog,
            )
        )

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
            installed_apps=installed_apps,
            no_live=no_live,
            look_catalog=look_catalog,
            cur_tab_unmanaged=cur_tab_unmanaged,
        )
    row_info = _fill(info_txt, cols, u["bg_chrome"])

    def _cap(k: str, label: str) -> str:
        return f"{_bg(u['bg_hover'])}{_fg(u['accent'])}{_BOLD} {k} {_RESET}{_bg(u['bg_surface'])}{_fg(u['fg_muted'])} {label}"

    if cols >= 78:
        unstage_cap = f"{_cap('Bksp', 'Unstage')} " if staged_item is not None else ""
        item_lbl = "Look" if tab_app == LOOKS_TAB else "Palette"
        ft_left = (
            f" {_cap('↑/↓', item_lbl)} "
            f"{_cap('←/→', 'Tab')} "
            f"{_cap('Space', 'Stage')} "
            f"{unstage_cap}"
            f"{_cap('Enter', 'Apply')} "
            f"{_cap('Esc', 'Cancel')} "
            f"{_cap('?', 'Help')}"
        )
    else:
        ft_left = (
            f" {_cap('↑↓', 'Pick')} "
            f"{_cap('←→', 'Tab')} "
            f"{_cap('Spc', 'Stage')} "
            f"{_cap('↵', 'Apply')} "
            f"{_cap('Esc', 'Cancel')}"
        )
    ft_right = (
        f"{_fg(u['fg_subtle'])}bg {u['bg']} · accent {u['accent']} "
        if cols >= 116
        else ""
    )
    ft_gap = max(1, cols - _vis_len(ft_left) - _vis_len(ft_right))
    row_footer = _fill(f"{ft_left}{' ' * ft_gap}{ft_right}", cols, u["bg_surface"])

    all_rows = [row_header, row_tabs, *body_rows[:body_h], row_info, row_footer]
    return "\x1b[H" + "\n".join(all_rows)
