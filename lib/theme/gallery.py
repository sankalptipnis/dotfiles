"""Self-contained multi-language & shell HTML gallery generator (`theme index`).

Uses pre-tokenized sentinel role spans (`themes/gallery-tokens.json`, generated from
real Sublime/syntect, VS Code TextMate + Pylance, Tree-sitter, and bat engines)
and re-colors them live from every palette currently in the catalog (built-in and
private) with zero external runtime dependencies.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from theme.config import EffectiveSelection, load_state
from theme.io_safety import ThemeIOError, safe_atomic_write
from theme.output import BOLD, CYAN, DIM, GREEN, YELLOW, print_warnings, short_path, style
from theme.palettes import PaletteCatalog, PaletteError, contrast_ratio, lint_palette
from theme.shell_specimen import BALANCED_SCHEME, CALM_SCHEME, ShellScheme, load_live_shell_scheme
from theme.targets import TargetContext

TOKENS_FILENAME = "gallery-tokens.json"


def default_index_path(ctx: TargetContext) -> Path:
    return ctx.xdg_state_home / "dot" / "theme-index.html"


def gallery_tokens_path(repo_root: Path) -> Path:
    return repo_root / "themes" / TOKENS_FILENAME


def load_gallery_tokens(repo_root: Path) -> Dict[str, Any]:
    """Load pre-tokenized sentinel role spans bundled with the repo."""
    path = gallery_tokens_path(repo_root)
    if not path.is_file():
        raise ThemeIOError(f"missing gallery token map: {path}")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ThemeIOError(f"failed reading gallery token map {path}: {exc}") from exc
    if not isinstance(doc, dict) or "roles" not in doc or "langs" not in doc or "tokens" not in doc:
        raise ThemeIOError(f"malformed gallery token map: {path}")
    return doc


def _build_palette_entries(
    catalog: PaletteCatalog,
    effective: EffectiveSelection,
    roles: List[str],
    *,
    public_only: bool = False,
) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for pid in catalog.ordered_ids():
        pal = catalog.palettes[pid]
        if public_only and pal.source != "repo":
            continue
        role_colors = [pal.ui["fg"] if r == "fg" else pal.syntax[r] for r in roles]
        eff_ansi = [pal.terminal_ansi[f"c{i}"] for i in range(16)]
        raw_ansi = [pal.ansi[f"c{i}"] for i in range(16)]
        eff_lint = [
            {"severity": i.severity, "code": i.code, "message": i.message}
            for i in lint_palette(pal, use_terminal=True)
        ]
        raw_lint = [
            {"severity": i.severity, "code": i.code, "message": i.message}
            for i in lint_palette(pal, use_terminal=False)
        ]
        entries.append(
            {
                "id": pal.id,
                "name": pal.name,
                "source": pal.source,
                "active": pal.id == effective.main_palette,
                "description": pal.description,
                "bg": pal.ui["bg"],
                "bg_chrome": pal.ui["bg_chrome"],
                "bg_surface": pal.ui["bg_surface"],
                "border": pal.ui["border"],
                "fg": pal.ui["fg"],
                "fg_subtle": pal.ui["fg_subtle"],
                "cursor": pal.ui["cursor"],
                "selection": pal.ui["selection"],
                "ansi": eff_ansi,
                "ansiRaw": raw_ansi,
                "hasTerminalOverrides": pal.has_terminal_overrides,
                "ansiContrast": [round(contrast_ratio(c, pal.ui["bg"]), 2) for c in eff_ansi],
                "ansiRawContrast": [round(contrast_ratio(c, pal.ui["bg"]), 2) for c in raw_ansi],
                "lint": eff_lint,
                "lintRaw": raw_lint,
                "dots": [
                    pal.ui["bg"],
                    pal.ui["accent"],
                    pal.syntax["keyword"],
                    pal.syntax["function"],
                    pal.syntax["string"],
                    pal.syntax["type"],
                ],
                "roleColors": role_colors,
            }
        )
    return entries


def render_gallery_html(
    catalog: PaletteCatalog,
    effective: EffectiveSelection,
    tokens_doc: Dict[str, Any],
    *,
    initial_theme: Optional[str] = None,
    public_only: bool = False,
    shell_schemes: Optional[Sequence[ShellScheme]] = None,
    studio_config: Optional[Dict[str, Any]] = None,
) -> str:
    """Render a self-contained HTML comparison gallery (or live Studio workbench) for all palettes."""
    roles: List[str] = list(tokens_doc["roles"])
    langs: List[Dict[str, str]] = list(tokens_doc["langs"]) + [{"id": "shell", "label": "Shell"}]
    palettes_data = _build_palette_entries(catalog, effective, roles, public_only=public_only)
    visible_ids = {p["id"] for p in palettes_data}

    selected = initial_theme or effective.main_palette
    if selected not in catalog.palettes:
        raise PaletteError(f"unknown palette '{selected}' (run 'theme list' to see available palettes)")
    if selected not in visible_ids:
        if initial_theme:
            raise PaletteError(
                f"palette '{selected}' is private and excluded under --public (pass --include-private or choose a repo palette)"
            )
        selected = palettes_data[0]["id"] if palettes_data else selected

    schemes = list(shell_schemes) if shell_schemes is not None else [CALM_SCHEME, BALANCED_SCHEME]
    payload = {
        "roles": roles,
        "langs": langs,
        "palettes": palettes_data,
        "tokens": tokens_doc["tokens"],
        "initialTheme": selected,
        "shellSchemes": [s.to_payload() for s in schemes],
        "studio": studio_config or {"live": False},
    }
    count = len(palettes_data)
    lang_count = len(tokens_doc["langs"])
    mode_prefix = "Theme Studio" if (studio_config and studio_config.get("live")) else "Theme Index"
    title = f"{mode_prefix} — {count} Themes × {lang_count} Languages + Shell"
    payload_json = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>{html.escape(title)}</title>
<style>
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; height: 100%; background: #111; color: #e5e5e5; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
  .app {{ display: grid; grid-template-columns: 268px 1fr; height: 100vh; }}
  @media (max-width: 860px) {{ .app {{ grid-template-columns: 1fr; height: auto; }} .side {{ max-height: 220px; }} }}
  .side {{ overflow-y: auto; border-right: 1px solid #262626; padding: 12px 10px; background: #161616; }}
  .side h1 {{ font-size: 13px; margin: 4px 8px 3px; color: #e5e5e5; font-weight: 600; }}
  .side .hint {{ font-size: 10.5px; margin: 0 8px 10px; color: #7c7c7c; }}
  .tbtn {{
    display: block; width: 100%; text-align: left; border: 0; background: transparent;
    color: inherit; padding: 7px 9px; border-radius: 8px; margin-bottom: 2px; cursor: pointer;
  }}
  .tbtn:hover, .tbtn.active {{ background: #262626; }}
  .tname {{ font-family: ui-monospace, Menlo, monospace; font-size: 11.5px; font-weight: 500; display: flex; justify-content: space-between; align-items: center; gap: 6px; }}
  .tcur {{ color: #7ee787; margin-right: 4px; }}
  .tsrc {{ font-size: 9.5px; color: #777; font-weight: 400; }}
  .tdots {{ display: flex; gap: 4px; margin-top: 4px; }}
  .sw {{ width: 9px; height: 9px; border-radius: 50%; border: 1px solid rgba(255,255,255,0.2); display: inline-block; }}
  .main {{ overflow-y: auto; padding: 16px 22px 28px; background: #141414; }}
  .wrap {{ max-width: 1220px; margin: 0 auto; }}
  .top-row {{ display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 10px; }}
  .title {{ font-size: 16px; font-weight: 600; color: #f5f5f5; }}
  .badge-active {{ font-size: 10.5px; font-weight: 500; color: #7ee787; background: rgba(126,231,135,0.12); border: 1px solid rgba(126,231,135,0.28); padding: 1px 6px; border-radius: 999px; margin-left: 6px; vertical-align: 1px; }}
  .desc {{ font-size: 12px; color: #9a9a9a; margin-top: 2px; }}
  .swatches {{ display: flex; gap: 6px; align-items: center; padding-top: 4px; }}
  .swatches .sw {{ width: 12px; height: 12px; }}
  .lang-bar {{ display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 14px; padding-bottom: 10px; border-bottom: 1px solid #242424; }}
  .lbtn {{
    border: 1px solid #2d2d2d; background: #1b1b1b; color: #bdbdbd;
    padding: 5px 11px; border-radius: 7px; font-size: 12px; font-weight: 500; cursor: pointer;
    font-family: ui-monospace, Menlo, monospace;
  }}
  .lbtn:hover {{ background: #252525; color: #eee; }}
  .lbtn.active {{ background: #e5e5e5; color: #141414; border-color: #e5e5e5; font-weight: 600; }}
  .grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }}
  @media (max-width: 920px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  .card {{ border-radius: 10px; overflow: hidden; border: 1px solid rgba(255,255,255,0.1); }}
  .card.span2 {{ grid-column: 1 / -1; }}
  .card-bar {{
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 8px 12px; font-size: 12px; font-weight: 600;
    border-bottom: 1px solid rgba(255,255,255,0.07);
  }}
  .tag {{ font-family: ui-monospace, Menlo, monospace; font-size: 10.5px; opacity: 0.72; font-weight: 400; }}
  pre {{
    margin: 0; padding: 12px 14px;
    font-family: "MesloLGM Nerd Font", ui-monospace, Menlo, monospace;
    font-size: 11.5px; line-height: 1.5; overflow-x: auto; font-variant-ligatures: none;
  }}
  .ln {{ display: inline-block; width: 20px; text-align: right; margin-right: 10px; opacity: 0.45; user-select: none; }}
  .shell-pre {{ font-size: 12px; line-height: 1.55; padding: 14px 16px; }}
  .cur-blk {{ display: inline-block; width: 0.6em; height: 1.15em; vertical-align: -0.2em; border-radius: 1px; }}
  .ansi-wrap {{ padding: 14px 16px; display: flex; flex-direction: column; gap: 14px; }}
  .ansi-sec-title {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; opacity: 0.65; margin-bottom: 6px; font-weight: 600; }}
  .ansi-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 7px; }}
  .ansi-chip {{
    border-radius: 7px; padding: 7px 8px; border: 1px solid rgba(255,255,255,0.09);
    font-family: ui-monospace, Menlo, monospace; font-size: 10.5px; display: flex; align-items: center; gap: 7px;
  }}
  .ansi-dot {{ width: 14px; height: 14px; border-radius: 4px; flex: 0 0 auto; border: 1px solid rgba(255,255,255,0.18); }}
  .ansi-meta {{ min-width: 0; line-height: 1.25; }}
  .ansi-lbl {{ font-weight: 600; display: block; white-space: nowrap; }}
  .ansi-hex {{ opacity: 0.68; font-size: 9.5px; }}
  .ansi-cr {{ font-size: 9px; font-weight: 600; margin-left: 4px; }}
  .cr-ok {{ color: #7ee787; }}
  .cr-warn {{ color: #e3b341; }}
  .cr-bad {{ color: #f85149; }}
  .shell-ctrl {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; justify-content: space-between; margin-bottom: 10px; grid-column: 1 / -1; }}
  .pill-group {{ display: flex; gap: 5px; flex-wrap: wrap; align-items: center; }}
  .pill-lbl {{ font-size: 11px; color: #8c8c8c; margin-right: 3px; }}
  .pbtn {{
    border: 1px solid #2d2d2d; background: #1b1b1b; color: #bdbdbd;
    padding: 4px 9px; border-radius: 999px; font-size: 11px; cursor: pointer;
    font-family: ui-monospace, Menlo, monospace;
  }}
  .pbtn:hover {{ background: #262626; color: #fff; }}
  .pbtn.active {{ background: #e5e5e5; color: #141414; border-color: #e5e5e5; font-weight: 600; }}
  .lint-box {{ font-family: ui-monospace, Menlo, monospace; font-size: 10.5px; padding: 8px 10px; border-radius: 7px; border: 1px solid rgba(255,255,255,0.09); }}
  .lint-ok {{ color: #7ee787; }}
  .lint-warn {{ color: #e3b341; }}
  .lint-err {{ color: #f85149; }}
  .legend-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 5px 12px; font-family: "MesloLGM Nerd Font", ui-monospace, Menlo, monospace; font-size: 11px; }}
  .legend-row {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 2px 0; border-bottom: 1px solid rgba(255,255,255,0.05); }}
  .workbench-bar {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between; margin-bottom: 12px; padding: 8px 10px; border-radius: 8px; background: #1a1a1a; border: 1px solid #292929; }}
  .wb-group {{ display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }}
  .wb-sel {{ background: #141414; color: #e5e5e5; border: 1px solid #333; border-radius: 6px; padding: 4px 8px; font-size: 11.5px; font-family: ui-monospace, Menlo, monospace; }}
  .act-btn {{ border: 1px solid #383838; background: #232323; color: #f0f0f0; padding: 4px 10px; border-radius: 6px; font-size: 11.5px; font-weight: 500; cursor: pointer; font-family: ui-monospace, Menlo, monospace; }}
  .act-btn:hover {{ background: #303030; }}
  .act-btn.primary {{ background: #238636; border-color: #2ea043; color: #fff; }}
  .act-btn.primary:hover {{ background: #2ea043; }}
  .act-btn.danger {{ border-color: #6e3636; color: #f85149; }}
  .toast {{ font-size: 11.5px; font-family: ui-monospace, Menlo, monospace; padding: 4px 10px; border-radius: 6px; background: rgba(126,231,135,0.12); color: #7ee787; border: 1px solid rgba(126,231,135,0.3); display: none; }}
  .toast.err {{ background: rgba(248,81,73,0.12); color: #f85149; border-color: rgba(248,81,73,0.35); }}
  .cvd-protanopia {{ filter: url(#cvd-protanopia); }}
  .cvd-deuteranopia {{ filter: url(#cvd-deuteranopia); }}
  .cvd-tritanopia {{ filter: url(#cvd-tritanopia); }}
  .tweak-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px 10px; padding: 10px 14px 12px; font-family: ui-monospace, Menlo, monospace; font-size: 11px; }}
  @media (max-width: 920px) {{ .tweak-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
  .tweak-item {{ display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 6px; border-radius: 6px; background: rgba(255,255,255,0.03); }}
  .tweak-item select {{ background: #141414; color: #e5e5e5; border: 1px solid #333; border-radius: 4px; padding: 2px 4px; font-size: 10.5px; }}
  .tweak-item label {{ display: flex; align-items: center; gap: 3px; font-size: 10px; opacity: .8; cursor: pointer; }}
  .snippet-pre {{ margin: 0 14px 12px; padding: 10px 12px; border-radius: 7px; background: #101010; border: 1px solid #2a2a2a; font-size: 11px; max-height: 180px; overflow: auto; }}
</style>
</head>
<body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <defs>
    <filter id="cvd-protanopia"><feColorMatrix type="matrix" values="0.567 0.433 0 0 0  0.558 0.442 0 0 0  0 0.242 0.758 0 0  0 0 0 1 0"/></filter>
    <filter id="cvd-deuteranopia"><feColorMatrix type="matrix" values="0.625 0.375 0 0 0  0.700 0.300 0 0 0  0 0.300 0.700 0 0  0 0 0 1 0"/></filter>
    <filter id="cvd-tritanopia"><feColorMatrix type="matrix" values="0.950 0.050 0 0 0  0 0.433 0.567 0 0  0 0.475 0.525 0 0  0 0 0 1 0"/></filter>
  </defs>
</svg>
<div class="app">
  <aside class="side">
    <h1>{count} Themes</h1>
    <div class="hint">↑/↓ themes · ←/→ views · 1-9, 0</div>
    <div id="theme-list"></div>
  </aside>
  <main class="main">
    <div class="wrap">
      <div class="top-row">
        <div>
          <div class="title" id="cur-title"></div>
          <div class="desc" id="cur-desc"></div>
        </div>
        <div class="swatches" id="cur-swatches"></div>
      </div>
      <div class="workbench-bar" id="workbench-bar">
        <div class="wb-group">
          <span class="pill-lbl">Compare:</span>
          <select id="compare-sel" class="wb-sel"></select>
          <span class="pill-lbl" style="margin-left:6px">Vision:</span>
          <select id="vision-sel" class="wb-sel">
            <option value="normal">Normal</option>
            <option value="protanopia">Protanopia (Red-blind)</option>
            <option value="deuteranopia">Deuteranopia (Green-blind)</option>
            <option value="tritanopia">Tritanopia (Blue-blind)</option>
          </select>
        </div>
        <div class="wb-group" id="studio-actions"></div>
        <div class="toast" id="studio-toast"></div>
      </div>
      <div class="lang-bar" id="lang-bar"></div>
      <div class="grid" id="cards"></div>
    </div>
  </main>
</div>
<script id="gallery-data" type="application/json">{payload_json}</script>
<script>
const DATA = JSON.parse(document.getElementById("gallery-data").textContent);
let themeIdx = Math.max(0, DATA.palettes.findIndex(p => p.id === DATA.initialTheme));
let compareIdx = -1;
let visionMode = "normal";
let langIdx = 0;
let shellSchemeIdx = 0;
let ansiMode = "terminal";
let customRoles = null;
let showTweaker = false;
let studioState = (DATA.studio && DATA.studio.state) || null;

function esc(s) {{
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}}

function renderLines(lines, pal) {{
  const colors = pal.roleColors;
  const defFg = colors[0];
  const sub = pal.fg_subtle;
  return lines.map((spans, i) => {{
    const body = spans.map(([txt, ridx, flags]) => {{
      const fg = colors[ridx] || defFg;
      const st = [];
      if (fg !== defFg) st.push("color:" + fg);
      if (flags & 1) st.push("font-style:italic");
      if (flags & 2) st.push("font-weight:600");
      const e = esc(txt);
      return st.length ? `<span style="${{st.join(";")}}">${{e}}</span>` : e;
    }}).join("");
    return `<span class="ln" style="color:${{sub}}">${{String(i + 1).padStart(2, " ")}}</span>${{body}}`;
  }}).join("\\n");
}}

function sSpan(text, fg, opts) {{
  const o = opts || {{}};
  const st = [];
  if (fg) st.push("color:" + fg);
  if (o.bg) st.push("background:" + o.bg + ";padding:0 2px;border-radius:2px");
  if (o.bold) st.push("font-weight:700");
  if (o.dim) st.push("opacity:0.58");
  if (o.underline) st.push("text-decoration:underline");
  const e = esc(text);
  return st.length ? `<span style="${{st.join(";")}}">${{e}}</span>` : e;
}}

function roleSpan(text, role, pal, a) {{
  const fg = (role.slot === null || role.slot === undefined) ? pal.fg : a[role.slot];
  const bg = (role.bg_slot === null || role.bg_slot === undefined) ? null : a[role.bg_slot];
  return sSpan(text, fg, {{ bold: role.bold, dim: role.dim, underline: role.underline, bg }});
}}

function describeRole(role) {{
  const parts = [];
  parts.push((role.slot === null || role.slot === undefined) ? "fg" : ("c" + role.slot));
  if (role.bold) parts.push("bold");
  if (role.dim) parts.push("dim");
  if (role.underline) parts.push("ul");
  if (role.bg_slot !== null && role.bg_slot !== undefined) parts.push("on c" + role.bg_slot);
  return parts.join(" ");
}}

function activeShellRoles() {{
  if (customRoles) return customRoles;
  const scheme = (DATA.shellSchemes && DATA.shellSchemes[shellSchemeIdx]) || DATA.shellSchemes[0];
  return scheme.roles;
}}

function roleToSgr(role) {{
  const parts = [role.bold ? "01" : (role.dim ? "02" : "00")];
  if (role.underline) parts.push("04");
  if (role.slot !== null && role.slot !== undefined) {{
    parts.push(String(role.slot <= 7 ? 30 + role.slot : 90 + (role.slot - 8)));
  }}
  if (role.bg_slot !== null && role.bg_slot !== undefined) {{
    parts.push(String(role.bg_slot <= 7 ? 40 + role.bg_slot : 100 + (role.bg_slot - 8)));
  }}
  return parts.join(";");
}}

function buildShellSnippet(r) {{
  const sNames = ["black","red","green","yellow","blue","purple","cyan","white","bright-black","bright-red","bright-green","bright-yellow","bright-blue","bright-purple","bright-cyan","bright-white"];
  const ss = (role) => {{
    const p = [];
    if (role.bold) p.push("bold");
    if (role.dim) p.push("dimmed");
    if (role.underline) p.push("underline");
    if (role.slot !== null && role.slot !== undefined) p.push(sNames[role.slot]);
    return p.join(" ") || "none";
  }};
  return [
    "# shell/.dircolors",
    `DIR ${{roleToSgr(r.dir)}}`,
    `LINK ${{roleToSgr(r.link)}}`,
    `ORPHAN ${{roleToSgr(r.orphan)}}`,
    `EXEC ${{roleToSgr(r.executable)}}`,
    `.py ${{roleToSgr(r.code)}}  # code`,
    `.toml ${{roleToSgr(r.data)}}  # data`,
    `.pdf ${{roleToSgr(r.doc)}}  # docs`,
    `.tar ${{roleToSgr(r.archive)}}  # archives`,
    `.log ${{roleToSgr(r.log)}}  # logs`,
    "",
    "# starship/starship.toml",
    `[directory]  style = "${{ss(r.prompt_dir)}}"`,
    `[git_branch] style = "${{ss(r.prompt_branch)}}"`,
    `[git_status] style = "${{ss(r.prompt_status)}}"`,
  ].join("\\n");
}}

function renderShellSpecimenPre(pal, r, a) {{
  const rs = (txt, key) => roleSpan(txt, r[key], pal, a);
  const sel = pal.selection;
  const lines = [
    rs("~/dotfiles", "prompt_dir") + " on " +
    rs(" main", "prompt_branch") + " " +
    rs("[!+?]", "prompt_status") + " via " +
    rs("🐍 3.15.0 (.venv)", "prompt_python"),

    rs("$", "prompt_ok") + " " + sSpan("eza -la --git", pal.fg),

    rs("drwxr-xr-x", "meta") + " " + rs("     -", "meta") + " " + rs("sankalp 25 Dec 12:04", "meta") + " " + rs("--", "meta") + " " + rs(".git/", "dir"),
    rs("drwxr-xr-x", "meta") + " " + rs("     -", "meta") + " " + rs("sankalp 25 Dec 11:42", "meta") + " " + rs("-M", "git_changed") + " " + rs("bin/", "dir"),
    rs("drwxr-xr-x", "meta") + " " + rs("     -", "meta") + " " + rs("sankalp 25 Dec 11:58", "meta") + " " + rs("MM", "git_changed") + " " + rs("lib/", "dir"),
    rs("-rwxr-xr-x", "meta") + " " + rs("  4.2k", "meta") + " " + rs("sankalp 25 Dec 10:15", "meta") + " " + rs("--", "meta") + " " + rs("dot", "executable") + rs("*", "meta"),
    rs("-rwxr-xr-x", "meta") + " " + rs("  1.8k", "meta") + " " + rs("sankalp 22 Dec 20:54", "meta") + " " + rs("-N", "git_added") + " " + rs("bootstrap.sh", "executable"),
    rs("-rw-r--r--", "meta") + " " + rs(" 19.4k", "meta") + " " + rs("sankalp 25 Dec 11:58", "meta") + " " + rs("M-", "git_changed") + " " + rs("renderers.py", "code"),
    rs("-rw-r--r--", "meta") + " " + rs("  6.1k", "meta") + " " + rs("sankalp 24 Dec 21:03", "meta") + " " + rs("--", "meta") + " " + rs("README.md", "doc"),
    rs("-rw-r--r--", "meta") + " " + rs("  2.3k", "meta") + " " + rs("sankalp 25 Dec 11:12", "meta") + " " + rs("-M", "git_changed") + " " + rs("dark-modern.toml", "data"),
    rs("-rw-r--r--", "meta") + " " + rs("  1.1k", "meta") + " " + rs("sankalp 24 Dec 15:40", "meta") + " " + rs("--", "meta") + " " + rs("settings.json", "data"),
    rs("-rw-r--r--", "meta") + " " + rs("  842k", "meta") + " " + rs("sankalp 20 Dec 09:30", "meta") + " " + rs("--", "meta") + " " + rs("architecture.pdf", "doc"),
    rs("-rw-r--r--", "meta") + " " + rs(" 12.6M", "meta") + " " + rs("sankalp 19 Dec 22:18", "meta") + " " + rs("--", "meta") + " " + rs("backup-v2.tar.gz", "archive"),
    rs("-rw-r--r--", "meta") + " " + rs("  318k", "meta") + " " + rs("sankalp 23 Dec 23:43", "meta") + " " + rs("-N", "git_added") + " " + rs("screenshot.png", "media"),
    rs("lrwxr-xr-x", "meta") + " " + rs("    10", "meta") + " " + rs("sankalp 20 Dec 12:36", "meta") + " " + rs("--", "meta") + " " + rs("CLAUDE.md", "link") + " " + rs("->", "meta") + " " + rs("AGENTS.md", "doc"),
    rs("lrwxr-xr-x", "meta") + " " + rs("    15", "meta") + " " + rs("sankalp 21 Dec 19:20", "meta") + " " + rs("--", "meta") + " " + rs("old.json", "orphan") + " " + rs("->", "meta") + " " + rs("missing.json", "orphan"),
    rs("-rw-r--r--", "meta") + " " + rs("  9.8k", "meta") + " " + rs("sankalp 25 Dec 09:11", "meta") + " " + rs("I-", "meta") + " " + rs("build-debug.log", "log"),
    rs("-rw-r--r--", "meta") + " " + rs("  1.0k", "meta") + " " + rs("sankalp 20 Dec 00:00", "meta") + " " + rs("--", "meta") + " " + sSpan("LICENSE", pal.fg),
    "",

    rs("$", "prompt_ok") + " " + sSpan("git status -sb", pal.fg),
    rs("## main...origin/main [ahead 1]", "prompt_branch"),
    rs("A ", "git_added") + " " + sSpan("lib/theme/shell_specimen.py", pal.fg),
    rs("M ", "git_changed") + " " + sSpan("shell/.dircolors", pal.fg),
    rs("D ", "git_deleted") + " " + sSpan("legacy/old-colors.sh", pal.fg),
    rs("??", "git_untracked") + " " + sSpan("scratch-notes.md", pal.fg),
    "",

    rs("stipnis", "prompt_user") + "@" + rs("atlas", "prompt_host") + " " +
    rs("~/olympus", "prompt_dir") + " on " + rs(" main", "prompt_branch") + " " +
    rs("[⇡1]", "prompt_status") + " took " + rs("3s", "prompt_duration"),
    rs("$", "prompt_err") + " " + sSpan("theme lint", pal.fg, {{bg:sel}}) + " " + `<span class="cur-blk" style="background:${{pal.cursor}}"></span>`,
  ];
  return lines.join("\\n");
}}

function renderShellView(pal, palB) {{
  const useRaw = (ansiMode === "raw" && pal.hasTerminalOverrides);
  const a = useRaw ? pal.ansiRaw : pal.ansi;
  const crs = useRaw ? pal.ansiRawContrast : pal.ansiContrast;
  const lints = useRaw ? pal.lintRaw : pal.lint;
  const scheme = (DATA.shellSchemes && DATA.shellSchemes[shellSchemeIdx]) || DATA.shellSchemes[0];
  const r = activeShellRoles();
  const rs = (txt, key) => roleSpan(txt, r[key], pal, a);
  const schemeLabel = customRoles ? "Custom Tweaks" : scheme.label;

  const schemeBtns = (DATA.shellSchemes || []).map((sc, i) =>
    `<button type="button" class="pbtn${{!customRoles && i === shellSchemeIdx ? " active" : ""}}" data-scheme="${{i}}" title="${{esc(sc.description)}}">${{esc(sc.label)}}</button>`
  ).join("") + `<button type="button" class="pbtn${{showTweaker ? " active" : ""}}" id="toggle-tweaker">⚙ Tweak Roles</button>`;

  const ansiToggle = pal.hasTerminalOverrides ? `
    <div class="pill-group">
      <span class="pill-lbl">ANSI:</span>
      <button type="button" class="pbtn${{!useRaw ? " active" : ""}}" data-ansimode="terminal">Effective [terminal]</button>
      <button type="button" class="pbtn${{useRaw ? " active" : ""}}" data-ansimode="raw">Raw [ansi]</button>
    </div>` : `<div class="pill-group"><span class="pill-lbl">ANSI: upstream [ansi] verbatim</span></div>`;

  if (palB) {{
    const useRawB = (ansiMode === "raw" && palB.hasTerminalOverrides);
    const aB = useRawB ? palB.ansiRaw : palB.ansi;
    return `
      <div class="shell-ctrl">
        <div class="pill-group"><span class="pill-lbl">Shell Mapping:</span>${{schemeBtns}}</div>
        ${{ansiToggle}}
      </div>
      <div class="card" style="background:${{pal.bg}};border-color:${{pal.border}};">
        <div class="card-bar" style="background:${{pal.bg_chrome}};color:${{pal.fg}};">
          <span>A: ${{esc(pal.id)}} — Shell</span>
          <span class="tag">${{esc(schemeLabel)}}</span>
        </div>
        <pre class="shell-pre" style="color:${{pal.fg}};">${{renderShellSpecimenPre(pal, r, a)}}</pre>
      </div>
      <div class="card" style="background:${{palB.bg}};border-color:${{palB.border}};">
        <div class="card-bar" style="background:${{palB.bg_chrome}};color:${{palB.fg}};">
          <span>B: ${{esc(palB.id)}} — Shell</span>
          <span class="tag">${{esc(schemeLabel)}}</span>
        </div>
        <pre class="shell-pre" style="color:${{palB.fg}};">${{renderShellSpecimenPre(palB, r, aB)}}</pre>
      </div>`;
  }}

  const ansiNames = [
    ["c0", "black"], ["c1", "red"], ["c2", "green"], ["c3", "yellow"],
    ["c4", "blue"], ["c5", "magenta"], ["c6", "cyan"], ["c7", "white"],
    ["c8", "br-blk"], ["c9", "br-red"], ["c10", "br-grn"], ["c11", "br-yel"],
    ["c12", "br-blu"], ["c13", "br-mag"], ["c14", "br-cyn"], ["c15", "br-wht"],
  ];

  const chips = (start, end) => ansiNames.slice(start, end).map(([k, nm], idx) => {{
    const slot = start + idx;
    const hx = a[slot];
    const cr = crs[slot];
    const threshold = (slot === 8) ? 3.0 : (slot === 0 ? 1.0 : 4.5);
    const crCls = slot === 0 ? "cr-ok" : (cr >= threshold ? "cr-ok" : (cr >= 3.0 ? "cr-warn" : "cr-bad"));
    const crTag = slot === 0 ? "" : `<span class="ansi-cr ${{crCls}}">${{cr.toFixed(1)}}:1</span>`;
    return `<div class="ansi-chip" style="background:${{pal.bg_surface}};border-color:${{pal.border}}">
      <span class="ansi-dot" style="background:${{hx}}"></span>
      <span class="ansi-meta"><span class="ansi-lbl">${{k}} ${{nm}}${{crTag}}</span><span class="ansi-hex">${{hx}}</span></span>
    </div>`;
  }}).join("");

  const termChips = [
    ["bg", pal.bg], ["fg", pal.fg], ["cursor", pal.cursor], ["selection", pal.selection],
  ].map(([nm, hx]) => `<div class="ansi-chip" style="background:${{pal.bg_surface}};border-color:${{pal.border}}">
    <span class="ansi-dot" style="background:${{hx}}"></span>
    <span class="ansi-meta"><span class="ansi-lbl">${{nm}}</span><span class="ansi-hex">${{hx}}</span></span>
  </div>`).join("");

  const legend = [
    [rs("Directories (DIR)", "dir"), describeRole(r.dir)],
    [rs("Executables (EXEC)", "executable"), describeRole(r.executable)],
    [rs("Code (.py .sh)", "code"), describeRole(r.code)],
    [rs("Data (.toml .json)", "data"), describeRole(r.data)],
    [rs("Docs (.md .pdf)", "doc"), describeRole(r.doc)],
    [rs("Symlinks (LINK)", "link"), describeRole(r.link)],
    [rs("Broken link (ORPHAN)", "orphan"), describeRole(r.orphan)],
    [rs("Archives (.tar.gz)", "archive"), describeRole(r.archive)],
    [rs("Media (.png .mp4)", "media"), describeRole(r.media)],
    [rs("Logs / Meta", "log"), describeRole(r.log)],
    [rs("Prompt dir", "prompt_dir") + " / " + rs("branch", "prompt_branch"), describeRole(r.prompt_dir) + " / " + describeRole(r.prompt_branch)],
    [rs("Prompt status", "prompt_status") + " / " + rs("SSH host", "prompt_host"), describeRole(r.prompt_status) + " / " + describeRole(r.prompt_host)],
  ].map(([rendered, slot]) =>
    `<div class="legend-row"><span>${{rendered}}</span><span style="opacity:.6;font-size:10px">${{esc(slot)}}</span></div>`
  ).join("");

  const lintHtml = lints.length === 0
    ? `<div class="lint-box lint-ok" style="background:${{pal.bg_surface}};border-color:${{pal.border}}">✓ ANSI contract clean (WCAG ≥4.5:1 on c1–c6/c9–c14, c8 ≥3:1, distinct brights, blue hue OK)</div>`
    : `<div class="lint-box" style="background:${{pal.bg_surface}};border-color:${{pal.border}}">${{lints.map(i => `<div class="${{i.severity === "error" ? "lint-err" : "lint-warn"}}">${{i.severity === "error" ? "✗" : "!"}} ${{esc(i.message)}}</div>`).join("")}}</div>`;

  const ansiBadge = useRaw ? "raw [ansi] c0..c15" : (pal.hasTerminalOverrides ? "effective [terminal] overrides" : "[ansi] c0..c15");

  const editableRoles = [
    ["dir", "Directories"], ["executable", "Executables"], ["code", "Code"],
    ["data", "Data"], ["doc", "Docs"], ["archive", "Archives"],
    ["link", "Symlinks"], ["orphan", "Broken link"], ["log", "Logs"],
    ["prompt_dir", "Prompt dir"], ["prompt_branch", "Prompt branch"], ["prompt_status", "Prompt status"],
  ];
  const slotOpts = (cur) => {{
    const opts = [`<option value="fg"${{cur === null || cur === undefined ? " selected" : ""}}>fg</option>`];
    for (let i = 0; i < 16; i++) {{
      opts.push(`<option value="${{i}}"${{cur === i ? " selected" : ""}}>c${{i}}</option>`);
    }}
    return opts.join("");
  }};
  const tweakerCard = showTweaker ? `
    <div class="card span2" style="background:${{pal.bg}};border-color:${{pal.border}};">
      <div class="card-bar" style="background:${{pal.bg_chrome}};color:${{pal.fg}};">
        <span>Interactive Shell Role Tweaker &amp; Config Export</span>
        <span>
          <button type="button" class="act-btn" id="copy-snippet">Copy Snippet</button>
          <button type="button" class="act-btn" id="reset-tweaks">Reset</button>
        </span>
      </div>
      <div class="tweak-grid">
        ${{editableRoles.map(([k, lbl]) => `
          <div class="tweak-item">
            <span>${{esc(lbl)}}</span>
            <span style="display:flex;gap:5px;align-items:center">
              <select data-tweak-slot="${{k}}">${{slotOpts(r[k].slot)}}</select>
              <label><input type="checkbox" data-tweak-bold="${{k}}"${{r[k].bold ? " checked" : ""}}>B</label>
            </span>
          </div>`).join("")}}
      </div>
      <pre class="snippet-pre" id="shell-snippet">${{esc(buildShellSnippet(r))}}</pre>
    </div>` : "";

  return `
    <div class="shell-ctrl">
      <div class="pill-group"><span class="pill-lbl">Shell Mapping:</span>${{schemeBtns}}</div>
      ${{ansiToggle}}
    </div>
    ${{tweakerCard}}
    <div class="card" style="background:${{pal.bg}};border-color:${{pal.border}};">
      <div class="card-bar" style="background:${{pal.bg_chrome}};color:${{pal.fg}};">
        <span>Ghostty — Starship + eza + git status</span>
        <span class="tag">${{esc(schemeLabel)}}</span>
      </div>
      <pre class="shell-pre" style="color:${{pal.fg}};">${{renderShellSpecimenPre(pal, r, a)}}</pre>
    </div>
    <div class="card" style="background:${{pal.bg}};border-color:${{pal.border}};">
      <div class="card-bar" style="background:${{pal.bg_chrome}};color:${{pal.fg}};">
        <span>ANSI 0–15 Paint Pots &amp; WCAG Audit</span>
        <span class="tag">${{esc(ansiBadge)}}</span>
      </div>
      <div class="ansi-wrap" style="color:${{pal.fg}};">
        ${{lintHtml}}
        <div>
          <div class="ansi-sec-title">Normal (0–7)</div>
          <div class="ansi-grid">${{chips(0, 8)}}</div>
        </div>
        <div>
          <div class="ansi-sec-title">Bright (8–15)</div>
          <div class="ansi-grid">${{chips(8, 16)}}</div>
        </div>
        <div>
          <div class="ansi-sec-title">Terminal Surfaces</div>
          <div class="ansi-grid">${{termChips}}</div>
        </div>
        <div>
          <div class="ansi-sec-title">Active Role Mapping (${{esc(schemeLabel)}})</div>
          <div class="legend-grid">${{legend}}</div>
        </div>
      </div>
    </div>`;
}}

function showToast(msg, isErr) {{
  const el = document.getElementById("studio-toast");
  if (!el) return;
  el.textContent = msg;
  el.className = "toast" + (isErr ? " err" : "");
  el.style.display = "inline-block";
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => {{ el.style.display = "none"; }}, 4200);
}}

async function studioPost(endpoint, body) {{
  try {{
    const res = await fetch(endpoint, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json", "X-Dot-Token": DATA.studio.token }},
      body: JSON.stringify(body || {{}}),
    }});
    const json = await res.json();
    if (json.state) {{
      studioState = json.state;
      DATA.palettes.forEach(p => {{ p.active = (p.id === studioState.main); }});
      buildNav();
    }}
    showToast(json.message || json.error || "Done", !json.ok);
    render();
  }} catch (err) {{
    showToast("Studio unreachable: " + err, true);
  }}
}}

function renderStudioControls(pal) {{
  const box = document.getElementById("studio-actions");
  if (!box) return;
  if (!DATA.studio || !DATA.studio.live) {{
    box.innerHTML = `<span class="pill-lbl">Static gallery · run <code>theme studio</code> for 1-click apply</span>`;
    return;
  }}
  const apps = DATA.studio.apps || [];
  const histN = studioState ? (studioState.historyCount || 0) : 0;
  box.innerHTML = `
    <button type="button" class="act-btn primary" id="st-apply-main">Apply Main</button>
    <button type="button" class="act-btn" id="st-pin-term">Pin Terminal</button>
    <select id="st-pin-app" class="wb-sel">
      <option value="">Pin to app…</option>
      ${{apps.map(a => `<option value="${{a}}">Pin ${{a}}</option>`).join("")}}
      ${{apps.map(a => `<option value="default:${{a}}">Unmanage ${{a}} (App default)</option>`).join("")}}
      ${{apps.map(a => `<option value="follow:${{a}}">${{a}} → Follow main</option>`).join("")}}
    </select>
    <button type="button" class="act-btn" id="st-undo"${{histN ? "" : " disabled"}}>Undo${{histN ? ` (${{histN}})` : ""}}</button>
    <button type="button" class="act-btn danger" id="st-stop">Stop Studio</button>
  `;
  document.getElementById("st-apply-main").addEventListener("click", () => studioPost("/api/apply", {{ palette: pal.id, scope: "main" }}));
  document.getElementById("st-pin-term").addEventListener("click", () => studioPost("/api/apply", {{ palette: pal.id, scope: "terminal" }}));
  document.getElementById("st-pin-app").addEventListener("change", (e) => {{
    const v = e.target.value;
    e.target.value = "";
    if (!v) return;
    if (v.startsWith("default:")) studioPost("/api/apply", {{ palette: "default", scope: v.slice(8) }});
    else if (v.startsWith("follow:")) studioPost("/api/apply", {{ palette: "follow", scope: v.slice(7) }});
    else studioPost("/api/apply", {{ palette: pal.id, scope: v }});
  }});
  document.getElementById("st-undo").addEventListener("click", () => studioPost("/api/undo", {{}}));
  document.getElementById("st-stop").addEventListener("click", () => studioPost("/api/shutdown", {{}}));
}}

function buildNav() {{
  const tlist = document.getElementById("theme-list");
  tlist.innerHTML = DATA.palettes.map((p, idx) => {{
    const dots = p.dots.map(c => `<span class="sw" style="background:${{c}}"></span>`).join("");
    const cur = p.active ? `<span class="tcur" title="Active main theme">●</span>` : "";
    return `<button type="button" class="tbtn${{idx === themeIdx ? " active" : ""}}" data-i="${{idx}}">
      <div class="tname"><span>${{cur}}${{esc(p.id)}}</span><span class="tsrc">${{esc(p.source)}}</span></div>
      <div class="tdots">${{dots}}</div>
    </button>`;
  }}).join("");
  tlist.querySelectorAll(".tbtn").forEach(btn => {{
    btn.addEventListener("click", () => {{ themeIdx = Number(btn.dataset.i); render(); }});
  }});

  const csel = document.getElementById("compare-sel");
  csel.innerHTML = `<option value="-1">Off (Single)</option>` + DATA.palettes.map((p, idx) =>
    `<option value="${{idx}}"${{idx === compareIdx ? " selected" : ""}}>${{esc(p.id)}}</option>`
  ).join("");
  csel.onchange = () => {{ compareIdx = Number(csel.value); render(); }};

  const vsel = document.getElementById("vision-sel");
  vsel.value = visionMode;
  vsel.onchange = () => {{ visionMode = vsel.value; render(); }};

  const lbar = document.getElementById("lang-bar");
  lbar.innerHTML = DATA.langs.map((l, idx) =>
    `<button type="button" class="lbtn${{idx === langIdx ? " active" : ""}}" data-i="${{idx}}">${{esc(l.label)}}</button>`
  ).join("");
  lbar.querySelectorAll(".lbtn").forEach(btn => {{
    btn.addEventListener("click", () => {{ langIdx = Number(btn.dataset.i); render(); }});
  }});
}}

function render() {{
  const pal = DATA.palettes[themeIdx];
  const palB = (compareIdx >= 0 && compareIdx < DATA.palettes.length) ? DATA.palettes[compareIdx] : null;
  const lang = DATA.langs[langIdx];
  document.querySelectorAll(".tbtn").forEach((b, i) => b.classList.toggle("active", i === themeIdx));
  document.querySelectorAll(".lbtn").forEach((b, i) => b.classList.toggle("active", i === langIdx));

  const activeTag = pal.active ? `<span class="badge-active">active main</span>` : "";
  const cmpTag = palB ? ` <span style="opacity:.65;font-size:13px">vs</span> <code>${{esc(palB.id)}}</code>` : "";
  document.getElementById("cur-title").innerHTML =
    `<code>${{esc(pal.id)}}</code> — ${{esc(pal.name)}} <span style="opacity:.55;font-weight:400;font-size:12px">[${{esc(pal.source)}}]</span>${{activeTag}}${{cmpTag}}`;
  document.getElementById("cur-desc").textContent = pal.description;
  document.getElementById("cur-swatches").innerHTML = pal.dots.map(c => `<span class="sw" style="background:${{c}}"></span>`).join("");
  renderStudioControls(pal);

  const cardsEl = document.getElementById("cards");
  cardsEl.className = "grid" + (visionMode !== "normal" ? (" cvd-" + visionMode) : "");

  if (lang.id === "shell") {{
    cardsEl.innerHTML = renderShellView(pal, palB);
    cardsEl.querySelectorAll("[data-scheme]").forEach(btn => {{
      btn.addEventListener("click", () => {{ shellSchemeIdx = Number(btn.dataset.scheme); customRoles = null; render(); }});
    }});
    cardsEl.querySelectorAll("[data-ansimode]").forEach(btn => {{
      btn.addEventListener("click", () => {{ ansiMode = btn.dataset.ansimode; render(); }});
    }});
    const twBtn = document.getElementById("toggle-tweaker");
    if (twBtn) twBtn.addEventListener("click", () => {{ showTweaker = !showTweaker; render(); }});
    const cloneRoles = () => JSON.parse(JSON.stringify(activeShellRoles()));
    cardsEl.querySelectorAll("[data-tweak-slot]").forEach(sel => {{
      sel.addEventListener("change", () => {{
        const next = cloneRoles();
        const v = sel.value;
        next[sel.dataset.tweakSlot].slot = (v === "fg") ? null : Number(v);
        customRoles = next;
        render();
      }});
    }});
    cardsEl.querySelectorAll("[data-tweak-bold]").forEach(chk => {{
      chk.addEventListener("change", () => {{
        const next = cloneRoles();
        next[chk.dataset.tweakBold].bold = chk.checked;
        customRoles = next;
        render();
      }});
    }});
    const rstBtn = document.getElementById("reset-tweaks");
    if (rstBtn) rstBtn.addEventListener("click", () => {{ customRoles = null; render(); }});
    const cpyBtn = document.getElementById("copy-snippet");
    if (cpyBtn) cpyBtn.addEventListener("click", () => {{
      const txt = document.getElementById("shell-snippet").textContent;
      navigator.clipboard?.writeText(txt).then(() => showToast("Copied shell snippet to clipboard", false));
    }});
    return;
  }}

  const tok = DATA.tokens[lang.id];
  const panels = [
    ["Sublime Text", "syntect + sublime rules", tok.sublime],
    ["VS Code (TextMate)", "MagicPython / built-in tmLanguage", tok.vscode],
  ];
  if (tok.vscode_pylance) {{
    panels.push(["VS Code + Pylance", "TextMate + semanticTokenColors (LSP)", tok.vscode_pylance]);
  }}
  panels.push(
    ["Zed (Tree-sitter)", "tree-sitter-" + lang.id + " + zed syntax", tok.zed],
    ["bat / delta", "syntect + tmTheme rules", tok.bat]
  );

  if (palB) {{
    cardsEl.innerHTML = panels.flatMap(([name, badge, lines]) => [
      `<div class="card" style="background:${{pal.bg}};border-color:${{pal.border}};">
        <div class="card-bar" style="background:${{pal.bg_chrome}};color:${{pal.fg}};">
          <span>A: ${{esc(pal.id)}} — ${{esc(name)}}</span><span class="tag">${{esc(badge)}}</span>
        </div>
        <pre style="color:${{pal.fg}};">${{renderLines(lines, pal)}}</pre>
      </div>`,
      `<div class="card" style="background:${{palB.bg}};border-color:${{palB.border}};">
        <div class="card-bar" style="background:${{palB.bg_chrome}};color:${{palB.fg}};">
          <span>B: ${{esc(palB.id)}} — ${{esc(name)}}</span><span class="tag">${{esc(badge)}}</span>
        </div>
        <pre style="color:${{palB.fg}};">${{renderLines(lines, palB)}}</pre>
      </div>`,
    ]).join("");
    return;
  }}

  cardsEl.innerHTML = panels.map(([name, badge, lines], idx) => {{
    const span2 = (panels.length === 5 && idx === 4) ? " span2" : "";
    return `<div class="card${{span2}}" style="background:${{pal.bg}};border-color:${{pal.border}};">
      <div class="card-bar" style="background:${{pal.bg_chrome}};color:${{pal.fg}};">
        <span>${{esc(name)}}</span><span class="tag">${{esc(badge)}}</span>
      </div>
      <pre style="color:${{pal.fg}};">${{renderLines(lines, pal)}}</pre>
    </div>`;
  }}).join("");
}}

window.addEventListener("keydown", (e) => {{
  if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
  if (e.key === "ArrowDown" || e.key === "j") {{
    e.preventDefault(); themeIdx = (themeIdx + 1) % DATA.palettes.length; render();
    document.querySelector(".tbtn.active")?.scrollIntoView({{ block: "nearest" }});
  }} else if (e.key === "ArrowUp" || e.key === "k") {{
    e.preventDefault(); themeIdx = (themeIdx - 1 + DATA.palettes.length) % DATA.palettes.length; render();
    document.querySelector(".tbtn.active")?.scrollIntoView({{ block: "nearest" }});
  }} else if (e.key === "ArrowRight" || e.key === "l") {{
    e.preventDefault(); langIdx = (langIdx + 1) % DATA.langs.length; render();
  }} else if (e.key === "ArrowLeft" || e.key === "h") {{
    e.preventDefault(); langIdx = (langIdx - 1 + DATA.langs.length) % DATA.langs.length; render();
  }} else if (e.key >= "1" && e.key <= "9") {{
    const n = Number(e.key) - 1;
    if (n < DATA.langs.length) {{ langIdx = n; render(); }}
  }} else if (e.key === "0") {{
    if (DATA.langs.length >= 10) {{ langIdx = 9; render(); }}
  }}
}});

buildNav();
render();
document.querySelector(".tbtn.active")?.scrollIntoView({{ block: "nearest" }});
</script>
</body>
</html>
"""


def _open_in_browser(ctx: TargetContext, path: Path) -> Optional[str]:
    """Open `path` in the default OS browser; return a warning string if unavailable."""
    if ctx.os_name == "macos":
        try:
            ctx.spawn_cmd(["open", str(path)])
            return None
        except OSError as exc:
            return f"could not launch browser via 'open': {exc}"
    opener = ctx.which("xdg-open")
    if not opener:
        return "xdg-open not found; open the file manually in a browser"
    try:
        ctx.spawn_cmd([opener, str(path)])
        return None
    except OSError as exc:
        return f"could not launch browser via 'xdg-open': {exc}"


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def run_index(
    ctx: TargetContext,
    *,
    out_path: Optional[Path] = None,
    theme_id: Optional[str] = None,
    open_browser: bool = True,
    public_only: bool = False,
    include_private: bool = False,
) -> int:
    """Generate the self-contained HTML theme gallery and optionally open it."""
    catalog, _seed, _local, effective = load_state(ctx.repo_root, ctx.xdg_config_home)
    print_warnings(effective.warnings, home=ctx.home)

    target = out_path.expanduser() if out_path else default_index_path(ctx)
    if not target.is_absolute():
        target = Path.cwd() / target

    state_dot_dir = ctx.xdg_state_home / "dot"
    external_out = out_path is not None and not _is_within(target, state_dot_dir)
    effective_public = public_only or (external_out and not include_private)

    tokens_doc = load_gallery_tokens(ctx.repo_root)
    live_scheme = load_live_shell_scheme(ctx.repo_root)
    html_text = render_gallery_html(
        catalog,
        effective,
        tokens_doc,
        initial_theme=theme_id,
        public_only=effective_public,
        shell_schemes=[live_scheme, CALM_SCHEME, BALANCED_SCHEME],
    )
    safe_atomic_write(target, html_text.encode("utf-8"), repo_root=ctx.repo_root)

    disp = short_path(target, ctx.home)
    n_priv = sum(1 for p in catalog.palettes.values() if p.source != "repo")
    n_pal = len(catalog.palettes) - (n_priv if effective_public else 0)
    n_langs = len(tokens_doc["langs"])
    print(
        f"{style('✓', GREEN, BOLD)} Wrote {style(disp, BOLD)} "
        f"{style(f'({n_pal} themes × {n_langs} languages + Shell)', DIM)}"
    )
    if effective_public and n_priv > 0 and not public_only:
        print(
            f"  {style('note:', YELLOW)} excluded {n_priv} private palette(s) for external --out "
            f"(pass --include-private to embed them)"
        )

    if open_browser:
        warn = _open_in_browser(ctx, target)
        if warn:
            print(f"{style('!', YELLOW, BOLD)} {warn}")
        else:
            print(f"{style('→', CYAN, BOLD)} Opened in browser")
    return 0
