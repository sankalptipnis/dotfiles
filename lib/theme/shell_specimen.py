"""Unified shell color scheme parser, presets (`calm`, `balanced`), and specimen renderer.

Parses the real tracked `shell/.dircolors`, `starship/starship.toml`, and `git/config`
into one canonical `ShellScheme` so `picker_view.py`, `gallery.py`, and real terminal
output never disagree. Also provides curated A/B presets (`calm` and `balanced`) and
writers to apply a chosen preset cleanly back into tracked dotfiles.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from theme.config import (
    DEFAULT_DIRCOLOR_ROLES,
    DEFAULT_PROMPT_ROLES,
    parse_prompt_style,
    resolve_prompt_token_hex,
)
from theme.palettes import Palette, hex_to_rgb, load_toml_file


@dataclass(frozen=True)
class SlotStyle:
    """One terminal styling rule referencing an ANSI 0..15 slot (or default fg when None)."""

    slot: int | None  # 0..15 or None (terminal default foreground)
    bold: bool = False
    dim: bool = False
    underline: bool = False
    bg_slot: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "bold": self.bold,
            "dim": self.dim,
            "underline": self.underline,
            "bg_slot": self.bg_slot,
        }

    def to_sgr(self) -> str:
        """Render as a GNU dircolors / LS_COLORS SGR string (e.g. '00;36', '01;31;4')."""
        parts: list[str] = []
        if self.bold:
            parts.append("01")
        elif self.dim:
            parts.append("02")
        else:
            parts.append("00")
        if self.underline:
            parts.append("04")
        if self.slot is not None:
            if 0 <= self.slot <= 7:
                parts.append(str(30 + self.slot))
            elif 8 <= self.slot <= 15:
                parts.append(str(90 + (self.slot - 8)))
        if self.bg_slot is not None:
            if 0 <= self.bg_slot <= 7:
                parts.append(str(40 + self.bg_slot))
            elif 8 <= self.bg_slot <= 15:
                parts.append(str(100 + (self.bg_slot - 8)))
        return ";".join(parts) if parts else "00"

    def to_starship(self) -> str:
        """Render as a Starship style string (e.g. 'bold cyan', 'purple')."""
        names = (
            "black",
            "red",
            "green",
            "yellow",
            "blue",
            "purple",
            "cyan",
            "white",
            "bright-black",
            "bright-red",
            "bright-green",
            "bright-yellow",
            "bright-blue",
            "bright-purple",
            "bright-cyan",
            "bright-white",
        )
        tokens: list[str] = []
        if self.bold:
            tokens.append("bold")
        if self.dim:
            tokens.append("dimmed")
        if self.underline:
            tokens.append("underline")
        if self.slot is not None and 0 <= self.slot < 16:
            tokens.append(names[self.slot])
        return " ".join(tokens) or "none"

    def to_git(self) -> str:
        """Render as a Git color value (e.g. 'green', 'red bold')."""
        names = (
            "black",
            "red",
            "green",
            "yellow",
            "blue",
            "magenta",
            "cyan",
            "white",
            "brightblack",
            "brightred",
            "brightgreen",
            "brightyellow",
            "brightblue",
            "brightmagenta",
            "brightcyan",
            "brightwhite",
        )
        tokens: list[str] = []
        if self.slot is not None and 0 <= self.slot < 16:
            tokens.append(names[self.slot])
        else:
            tokens.append("normal")
        if self.bold:
            tokens.append("bold")
        if self.dim:
            tokens.append("dim")
        if self.underline:
            tokens.append("ul")
        return " ".join(tokens)

    def to_ansi_escape(self, palette: Palette) -> str:
        """Render truecolor ANSI escape using palette.terminal_ansi for crisp picker previews."""
        ansi = palette.terminal_ansi
        fg_hex = palette.ui["fg"] if self.slot is None else ansi[f"c{self.slot}"]
        r, g, b = hex_to_rgb(fg_hex)
        mods: list[str] = []
        if self.bold:
            mods.append("1")
        if self.dim:
            mods.append("2")
        if self.underline:
            mods.append("4")
        mods.append(f"38;2;{r};{g};{b}")
        if self.bg_slot is not None:
            br, bg_c, bb = hex_to_rgb(ansi[f"c{self.bg_slot}"])
            mods.append(f"48;2;{br};{bg_c};{bb}")
        return f"\x1b[{';'.join(mods)}m"


@dataclass(frozen=True)
class ShellScheme:
    id: str
    label: str
    description: str
    # Starship prompt roles
    prompt_dir: SlotStyle
    prompt_branch: SlotStyle
    prompt_status: SlotStyle
    prompt_python: SlotStyle
    prompt_user: SlotStyle
    prompt_host: SlotStyle
    prompt_ok: SlotStyle
    prompt_err: SlotStyle
    prompt_duration: SlotStyle
    # eza / dircolors roles
    dir: SlotStyle
    link: SlotStyle
    orphan: SlotStyle
    executable: SlotStyle
    code: SlotStyle
    data: SlotStyle
    doc: SlotStyle
    archive: SlotStyle
    media: SlotStyle
    log: SlotStyle
    meta: SlotStyle
    # git status roles
    git_added: SlotStyle
    git_changed: SlotStyle
    git_untracked: SlotStyle
    git_deleted: SlotStyle

    def roles_dict(self) -> dict[str, dict[str, Any]]:
        return {
            "prompt_dir": self.prompt_dir.to_dict(),
            "prompt_branch": self.prompt_branch.to_dict(),
            "prompt_status": self.prompt_status.to_dict(),
            "prompt_python": self.prompt_python.to_dict(),
            "prompt_user": self.prompt_user.to_dict(),
            "prompt_host": self.prompt_host.to_dict(),
            "prompt_ok": self.prompt_ok.to_dict(),
            "prompt_err": self.prompt_err.to_dict(),
            "prompt_duration": self.prompt_duration.to_dict(),
            "dir": self.dir.to_dict(),
            "link": self.link.to_dict(),
            "orphan": self.orphan.to_dict(),
            "executable": self.executable.to_dict(),
            "code": self.code.to_dict(),
            "data": self.data.to_dict(),
            "doc": self.doc.to_dict(),
            "archive": self.archive.to_dict(),
            "media": self.media.to_dict(),
            "log": self.log.to_dict(),
            "meta": self.meta.to_dict(),
            "git_added": self.git_added.to_dict(),
            "git_changed": self.git_changed.to_dict(),
            "git_untracked": self.git_untracked.to_dict(),
            "git_deleted": self.git_deleted.to_dict(),
        }

    def to_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "roles": self.roles_dict(),
        }


# ─── Curated Presets (`calm` + `balanced`) ───────────────────────────────────

CALM_SCHEME = ShellScheme(
    id="calm",
    label="Calm Hierarchy",
    description="Default fg for regular files; cyan dirs, green execs, yellow dirty git, red errors only",
    prompt_dir=SlotStyle(6, bold=True),
    prompt_branch=SlotStyle(5),
    prompt_status=SlotStyle(3),
    prompt_python=SlotStyle(2),
    prompt_user=SlotStyle(3),
    prompt_host=SlotStyle(3, bold=True),
    prompt_ok=SlotStyle(2, bold=True),
    prompt_err=SlotStyle(1, bold=True),
    prompt_duration=SlotStyle(8),
    dir=SlotStyle(6),
    link=SlotStyle(6),
    orphan=SlotStyle(1, bold=True, underline=True),
    executable=SlotStyle(2),
    code=SlotStyle(None),
    data=SlotStyle(None),
    doc=SlotStyle(None),
    archive=SlotStyle(3),
    media=SlotStyle(None),
    log=SlotStyle(8),
    meta=SlotStyle(8),
    git_added=SlotStyle(2),
    git_changed=SlotStyle(3),
    git_untracked=SlotStyle(5),
    git_deleted=SlotStyle(1, bold=True),
)

BALANCED_SCHEME = ShellScheme(
    id="balanced",
    label="Balanced Color",
    description="Subtle non-bold hues for code (blue), data (magenta), docs (cyan), archives (yellow); no red dirs",
    prompt_dir=SlotStyle(4, bold=True),
    prompt_branch=SlotStyle(5),
    prompt_status=SlotStyle(3),
    prompt_python=SlotStyle(2),
    prompt_user=SlotStyle(3),
    prompt_host=SlotStyle(3, bold=True),
    prompt_ok=SlotStyle(2, bold=True),
    prompt_err=SlotStyle(1, bold=True),
    prompt_duration=SlotStyle(8),
    dir=SlotStyle(4, bold=True),
    link=SlotStyle(6),
    orphan=SlotStyle(1, bold=True, underline=True),
    executable=SlotStyle(2),
    code=SlotStyle(6),
    data=SlotStyle(5),
    doc=SlotStyle(14),
    archive=SlotStyle(3),
    media=SlotStyle(12),
    log=SlotStyle(8),
    meta=SlotStyle(8),
    git_added=SlotStyle(2),
    git_changed=SlotStyle(3),
    git_untracked=SlotStyle(5),
    git_deleted=SlotStyle(1, bold=True),
)

PRESET_SCHEMES: Mapping[str, ShellScheme] = {
    "calm": CALM_SCHEME,
    "balanced": BALANCED_SCHEME,
}


# ─── Parsers for Real Tracked Shell / Starship / Git Configs ─────────────────

_COLOR_NAME_TO_SLOT: dict[str, int] = {
    "black": 0,
    "red": 1,
    "green": 2,
    "yellow": 3,
    "blue": 4,
    "magenta": 5,
    "purple": 5,
    "cyan": 6,
    "white": 7,
    "bright-black": 8,
    "brightblack": 8,
    "bright-red": 9,
    "brightred": 9,
    "bright-green": 10,
    "brightgreen": 10,
    "bright-yellow": 11,
    "brightyellow": 11,
    "bright-blue": 12,
    "brightblue": 12,
    "bright-magenta": 13,
    "brightmagenta": 13,
    "bright-purple": 13,
    "bright-cyan": 14,
    "brightcyan": 14,
    "bright-white": 15,
    "brightwhite": 15,
}


def parse_sgr_style(sgr: str) -> SlotStyle:
    """Parse a GNU dircolors SGR string like '01;91', '00;36', '01;31;4', '2;97'."""
    bold = False
    dim = False
    underline = False
    slot: int | None = None
    bg_slot: int | None = None
    tokens = [t.strip() for t in sgr.split(";") if t.strip()]
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        try:
            code = int(tok)
        except ValueError:
            i += 1
            continue
        if code == 1:
            bold = True
        elif code == 2:
            dim = True
        elif code == 4:
            underline = True
        elif 30 <= code <= 37:
            slot = code - 30
        elif 90 <= code <= 97:
            slot = 8 + (code - 90)
        elif 40 <= code <= 47:
            bg_slot = code - 40
        elif 100 <= code <= 107:
            bg_slot = 8 + (code - 100)
        elif code == 38 and i + 2 < len(tokens) and tokens[i + 1] == "5":
            try:
                c256 = int(tokens[i + 2])
                if 0 <= c256 <= 15:
                    slot = c256
                elif c256 in (240, 241, 242, 243, 244, 245, 246, 247, 248):
                    slot = 8
            except ValueError:
                pass
            i += 2
        i += 1
    return SlotStyle(slot=slot, bold=bold, dim=dim, underline=underline, bg_slot=bg_slot)


def parse_named_style(spec: str) -> SlotStyle:
    """Parse Starship or Git style strings like 'bold cyan', 'dimmed white', 'red bold'."""
    bold = False
    dim = False
    underline = False
    slot: int | None = None
    for raw in spec.replace("_", "-").lower().split():
        if raw == "bold":
            bold = True
        elif raw in ("dim", "dimmed"):
            dim = True
        elif raw in ("underline", "ul"):
            underline = True
        elif raw in _COLOR_NAME_TO_SLOT:
            slot = _COLOR_NAME_TO_SLOT[raw]
    return SlotStyle(slot=slot, bold=bold, dim=dim, underline=underline)


def _parse_dircolors_file(path: Path) -> dict[str, SlotStyle]:
    out: dict[str, SlotStyle] = {}
    if not path.is_file():
        return out
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        key, sgr = parts
        if key == "TERM":
            continue
        out[key] = parse_sgr_style(sgr)
    return out


def _parse_git_status_colors(path: Path) -> dict[str, SlotStyle]:
    out: dict[str, SlotStyle] = {}
    if not path.is_file():
        return out
    in_status = False
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            in_status = line.lower() == '[color "status"]'
            continue
        if in_status and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip().lower()] = parse_named_style(v.strip())
    return out


_CHAR_STYLE_RE = re.compile(r"\(([^)]+)\)")


def load_live_shell_scheme(repo_root: Path) -> ShellScheme:
    """Parse real tracked `.dircolors`, `starship.toml`, and `git/config` into one ShellScheme."""
    dc = _parse_dircolors_file(repo_root / "shell" / ".dircolors")
    git_st = _parse_git_status_colors(repo_root / "git" / "config")

    starship: dict[str, Any] = {}
    sp = repo_root / "starship" / "starship.toml"
    if sp.is_file():
        try:
            starship = load_toml_file(sp)
        except (OSError, ValueError):
            starship = {}

    def _ss_style(section: str, key: str, default: SlotStyle) -> SlotStyle:
        tbl = starship.get(section)
        if isinstance(tbl, dict) and isinstance(tbl.get(key), str):
            return parse_named_style(str(tbl[key]))
        return default

    def _ss_char_style(key: str, default: SlotStyle) -> SlotStyle:
        tbl = starship.get("character")
        if isinstance(tbl, dict) and isinstance(tbl.get(key), str):
            m = _CHAR_STYLE_RE.search(str(tbl[key]))
            if m:
                return parse_named_style(m.group(1))
        return default

    return ShellScheme(
        id="live",
        label="Current (Tracked Dotfiles)",
        description="Parsed live from shell/.dircolors, starship/starship.toml, and git/config",
        prompt_dir=_ss_style("directory", "style", CALM_SCHEME.prompt_dir),
        prompt_branch=_ss_style("git_branch", "style", CALM_SCHEME.prompt_branch),
        prompt_status=_ss_style("git_status", "style", CALM_SCHEME.prompt_status),
        prompt_python=_ss_style("python", "style", CALM_SCHEME.prompt_python),
        prompt_user=_ss_style("username", "style_user", CALM_SCHEME.prompt_user),
        prompt_host=_ss_style("hostname", "style", CALM_SCHEME.prompt_host),
        prompt_ok=_ss_char_style("success_symbol", CALM_SCHEME.prompt_ok),
        prompt_err=_ss_char_style("error_symbol", CALM_SCHEME.prompt_err),
        prompt_duration=_ss_style("cmd_duration", "style", CALM_SCHEME.prompt_duration),
        dir=dc.get("DIR", CALM_SCHEME.dir),
        link=dc.get("LINK", CALM_SCHEME.link),
        orphan=dc.get("ORPHAN", CALM_SCHEME.orphan),
        executable=dc.get("EXEC", CALM_SCHEME.executable),
        code=dc.get(".py", CALM_SCHEME.code),
        data=dc.get(".toml", CALM_SCHEME.data),
        doc=dc.get(".pdf", CALM_SCHEME.doc),
        archive=dc.get(".tar", CALM_SCHEME.archive),
        media=dc.get(".png", CALM_SCHEME.media),
        log=dc.get(".log", CALM_SCHEME.log),
        meta=CALM_SCHEME.meta,
        git_added=git_st.get("added", CALM_SCHEME.git_added),
        git_changed=git_st.get("changed", CALM_SCHEME.git_changed),
        git_untracked=git_st.get("untracked", CALM_SCHEME.git_untracked),
        git_deleted=git_st.get("deleted", CALM_SCHEME.git_deleted),
    )


def _prompt_role_escape(palette: Palette, style_spec: str) -> str:
    token, bold, dimmed = parse_prompt_style(style_spec)
    r, g, b = hex_to_rgb(resolve_prompt_token_hex(palette, token))
    mods: list[str] = []
    if bold:
        mods.append("1")
    if dimmed:
        mods.append("2")
    mods.append(f"38;2;{r};{g};{b}")
    return f"\x1b[{';'.join(mods)}m"


def render_picker_shell_lines(
    palette: Palette,
    scheme: ShellScheme,
    bg_esc: str,
    fg_esc: str,
    prompt_roles: Mapping[str, str] | None = None,
    dircolor_roles: Mapping[str, str] | None = None,
) -> list[str]:
    """Render compact, accurate shell preview lines for `picker_view.py` using one shared ShellScheme."""
    rst = f"\x1b[0m{bg_esc}{fg_esc}"
    roles = dict(DEFAULT_PROMPT_ROLES)
    if prompt_roles:
        for k, v in prompt_roles.items():
            if k in roles:
                roles[k] = v
    dc_roles = dict(DEFAULT_DIRCOLOR_ROLES)
    if dircolor_roles:
        for k, v in dircolor_roles.items():
            if k in dc_roles:
                dc_roles[k] = v

    def _s(st: SlotStyle, text: str) -> str:
        return f"{st.to_ansi_escape(palette)}{text}{rst}"

    def _p(seg: str, text: str) -> str:
        return f"{_prompt_role_escape(palette, roles[seg])}{text}{rst}"

    def _d(cat: str, text: str) -> str:
        return f"{_prompt_role_escape(palette, dc_roles[cat])}{text}{rst}"

    return [
        (
            f"{_p('username', 'dev')}@{_p('hostname', 'box')} "
            f"{_p('directory', '~/project')} "
            f"on {_p('git_branch', 'main')} {_p('git_status', '[!+]')} "
            f"via {_p('python', 'py 3.13')}"
        ),
        f"{_p('character_ok', '$')} eza -la",
        f"{_s(scheme.meta, 'drwxr-xr-x  -  27 Dec')} {_d('dir', 'src/')}",
        f"{_s(scheme.meta, '-rwxr-xr-x 2k  27 Dec')} {_d('executable', 'dot')}",
        (
            f"{_s(scheme.meta, '-rw-r--r-- 4k  27 Dec')} {_d('code', 'main.py')}  "
            f"{_d('data', 'manifest.toml')}  {_d('doc', 'paper.pdf')}"
        ),
        (
            f"{_s(scheme.meta, 'lrwxr-xr-x 18  27 Dec')} {_d('link', '.bashrc')}  "
            f"{_d('orphan', 'stale.link')}  {_d('archive', 'backup.tar.gz')}"
        ),
        (
            f"{_s(scheme.git_added, 'A  theme.py')}  {_s(scheme.git_changed, 'M  config')}  "
            f"{_s(scheme.git_deleted, 'D  old.sh')}  {_s(scheme.git_untracked, '?? notes.log')}"
        ),
    ]
