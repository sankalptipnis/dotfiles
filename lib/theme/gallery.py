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
from typing import Any, Dict, List, Optional

from theme.config import EffectiveSelection, load_state
from theme.io_safety import ThemeIOError, safe_atomic_write
from theme.output import BOLD, CYAN, DIM, GREEN, YELLOW, print_warnings, short_path, style
from theme.palettes import PaletteCatalog, PaletteError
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
                "ansi": [pal.ansi[f"c{i}"] for i in range(16)],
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
) -> str:
    """Render a self-contained HTML comparison gallery for all available palettes."""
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

    payload = {
        "roles": roles,
        "langs": langs,
        "palettes": palettes_data,
        "tokens": tokens_doc["tokens"],
        "initialTheme": selected,
    }
    count = len(palettes_data)
    lang_count = len(tokens_doc["langs"])
    title = f"Theme Index — {count} Themes × {lang_count} Languages + Shell"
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
  .legend-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 5px 12px; font-family: "MesloLGM Nerd Font", ui-monospace, Menlo, monospace; font-size: 11px; }}
  .legend-row {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 2px 0; border-bottom: 1px solid rgba(255,255,255,0.05); }}
</style>
</head>
<body>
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
      <div class="lang-bar" id="lang-bar"></div>
      <div class="grid" id="cards"></div>
    </div>
  </main>
</div>
<script id="gallery-data" type="application/json">{payload_json}</script>
<script>
const DATA = JSON.parse(document.getElementById("gallery-data").textContent);
let themeIdx = Math.max(0, DATA.palettes.findIndex(p => p.id === DATA.initialTheme));
let langIdx = 0;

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
  const e = esc(text);
  return st.length ? `<span style="${{st.join(";")}}">${{e}}</span>` : e;
}}

function renderShellView(pal) {{
  const a = pal.ansi;
  const meta = "#8a8a8a";
  const sz = a[2];
  const sel = pal.selection;

  const lines = [
    sSpan("~/dotfiles", a[4], {{bold:1}}) + " on " +
    sSpan(" main", a[5], {{bold:1}}) + " " +
    sSpan("[!+?]", a[1], {{bold:1}}) + " via " +
    sSpan("🐍 3.15.0 (.venv)", a[2], {{bold:1}}),

    sSpan("$", a[2], {{bold:1}}) + " " + sSpan("eza -la --git", pal.fg),

    sSpan("drwxr-xr-x", meta) + " " + sSpan("     -", meta) + " " + sSpan("sankalp 25 Dec 12:04", meta) + " " + sSpan("--", meta) + " " + sSpan(".git/", a[9], {{bold:1}}),
    sSpan("drwxr-xr-x", meta) + " " + sSpan("     -", meta) + " " + sSpan("sankalp 25 Dec 11:42", meta) + " " + sSpan("-M", a[3]) + " " + sSpan("bin/", a[9], {{bold:1}}),
    sSpan("drwxr-xr-x", meta) + " " + sSpan("     -", meta) + " " + sSpan("sankalp 25 Dec 11:58", meta) + " " + sSpan("MM", a[3]) + " " + sSpan("lib/", a[9], {{bold:1}}),
    sSpan("drwxr-xr-t", meta) + " " + sSpan("     -", meta) + " " + sSpan("sankalp 24 Dec 18:10", meta) + " " + sSpan("--", meta) + " " + sSpan("tmp-sticky/", a[12], {{bold:1}}),
    sSpan("drwxrwxrwt", meta) + " " + sSpan("     -", meta) + " " + sSpan("sankalp 24 Dec 18:10", meta) + " " + sSpan("--", meta) + " " + sSpan("shared-tmp/", a[10], {{bold:1, bg:a[8]}}),
    sSpan("-rwxr-xr-x", meta) + " " + sSpan("  4.2k", sz)   + " " + sSpan("sankalp 25 Dec 10:15", meta) + " " + sSpan("--", meta) + " " + sSpan("dot", a[10], {{bold:1}}) + sSpan("*", meta),
    sSpan("-rwxr-xr-x", meta) + " " + sSpan("  1.8k", sz)   + " " + sSpan("sankalp 22 Dec 20:54", meta) + " " + sSpan("-N", a[2]) + " " + sSpan("bootstrap.sh", a[2], {{bold:1}}),
    sSpan("-rw-r--r--", meta) + " " + sSpan(" 19.4k", sz)   + " " + sSpan("sankalp 25 Dec 11:58", meta) + " " + sSpan("M-", a[3]) + " " + sSpan("renderers.py", a[2], {{bold:1}}),
    sSpan("-rw-r--r--", meta) + " " + sSpan("  6.1k", sz)   + " " + sSpan("sankalp 24 Dec 21:03", meta) + " " + sSpan("--", meta) + " " + sSpan("README.md", a[2], {{bold:1}}),
    sSpan("-rw-r--r--", meta) + " " + sSpan("  2.3k", sz)   + " " + sSpan("sankalp 25 Dec 11:12", meta) + " " + sSpan("-M", a[3]) + " " + sSpan("dark-modern.toml", a[13]),
    sSpan("-rw-r--r--", meta) + " " + sSpan("  1.1k", sz)   + " " + sSpan("sankalp 24 Dec 15:40", meta) + " " + sSpan("--", meta) + " " + sSpan("settings.json", a[13]),
    sSpan("-rw-r--r--", meta) + " " + sSpan("  842k", sz)   + " " + sSpan("sankalp 20 Dec 09:30", meta) + " " + sSpan("--", meta) + " " + sSpan("architecture.pdf", a[14]),
    sSpan("-rw-r--r--", meta) + " " + sSpan(" 12.6M", sz)   + " " + sSpan("sankalp 19 Dec 22:18", meta) + " " + sSpan("--", meta) + " " + sSpan("backup-v2.tar.gz", a[3], {{bold:1}}),
    sSpan("-rw-r--r--", meta) + " " + sSpan("  318k", sz)   + " " + sSpan("sankalp 23 Dec 23:43", meta) + " " + sSpan("-N", a[2]) + " " + sSpan("screenshot.png", a[4]),
    sSpan("-rw-r--r--", meta) + " " + sSpan(" 42.1M", sz)   + " " + sSpan("sankalp 18 Dec 14:05", meta) + " " + sSpan("--", meta) + " " + sSpan("demo-walkthrough.mp4", a[4]),
    sSpan("lrwxr-xr-x", meta) + " " + sSpan("    10", sz)   + " " + sSpan("sankalp 20 Dec 12:36", meta) + " " + sSpan("--", meta) + " " + sSpan("CLAUDE.md", a[14], {{bold:1}}) + " " + sSpan("->", meta) + " " + sSpan("AGENTS.md", a[2], {{bold:1}}),
    sSpan("lrwxr-xr-x", meta) + " " + sSpan("    15", sz)   + " " + sSpan("sankalp 21 Dec 19:20", meta) + " " + sSpan("--", meta) + " " + sSpan("old.json", a[15], {{bold:1, bg:a[1]}}) + " " + sSpan("->", meta) + " " + sSpan("dot-active.json", a[9], {{bold:1}}),
    sSpan("srwxr-xr-x", meta) + " " + sSpan("     0", sz)   + " " + sSpan("sankalp 25 Dec 08:00", meta) + " " + sSpan("--", meta) + " " + sSpan("agent.sock", a[2]),
    sSpan("prw-r--r--", meta) + " " + sSpan("     0", sz)   + " " + sSpan("sankalp 25 Dec 08:00", meta) + " " + sSpan("--", meta) + " " + sSpan("events.fifo", a[11], {{bold:1, bg:a[4]}}),
    sSpan("-rw-r--r--", meta) + " " + sSpan("  9.8k", sz)   + " " + sSpan("sankalp 25 Dec 09:11", meta) + " " + sSpan("I-", meta) + " " + sSpan("build-debug.log", a[15], {{dim:1}}),
    sSpan("-rw-r--r--", meta) + " " + sSpan("  1.0k", sz)   + " " + sSpan("sankalp 20 Dec 00:00", meta) + " " + sSpan("--", meta) + " " + sSpan("LICENSE", pal.fg),
    "",

    sSpan("~/dotfiles", a[4], {{bold:1}}) + " on " + sSpan(" main", a[5], {{bold:1}}) + " " + sSpan("[!+?]", a[1], {{bold:1}}),
    sSpan("$", a[2], {{bold:1}}) + " " + sSpan("ls", pal.fg),
    sSpan("bin/", a[9], {{bold:1}}) + "   " + sSpan("lib/", a[9], {{bold:1}}) + "   " + sSpan("themes/", a[9], {{bold:1}}) + "   " + sSpan("dot*", a[10], {{bold:1}}) + "   " + sSpan("renderers.py", a[2], {{bold:1}}),
    sSpan("dark-modern.toml", a[13]) + "   " + sSpan("architecture.pdf", a[14]) + "   " + sSpan("backup.tar.gz", a[3], {{bold:1}}) + "   " + sSpan("shot.png", a[4]),
    sSpan("CLAUDE.md@", a[14], {{bold:1}}) + "   " + sSpan("old.json@", a[15], {{bold:1, bg:a[1]}}) + "   " + sSpan("debug.log", a[15], {{dim:1}}) + "   " + sSpan("LICENSE", pal.fg),
    "",

    sSpan("stipnis", a[3], {{bold:1}}) + "@" + sSpan("atlas", a[6], {{bold:1}}) + " " +
    sSpan("~/olympus", a[4], {{bold:1}}) + " on " + sSpan(" main", a[5], {{bold:1}}) + " " +
    sSpan("[⇡1]", a[1], {{bold:1}}) + " took " + sSpan("3s", a[7], {{dim:1}}),
    sSpan("$", a[1], {{bold:1}}) + " " + sSpan("theme status", pal.fg, {{bg:sel}}) + " " + `<span class="cur-blk" style="background:${{pal.cursor}}"></span>`,
  ];

  const ansiNames = [
    ["c0", "black"], ["c1", "red"], ["c2", "green"], ["c3", "yellow"],
    ["c4", "blue"], ["c5", "magenta"], ["c6", "cyan"], ["c7", "white"],
    ["c8", "br-blk"], ["c9", "br-red"], ["c10", "br-grn"], ["c11", "br-yel"],
    ["c12", "br-blu"], ["c13", "br-mag"], ["c14", "br-cyn"], ["c15", "br-wht"],
  ];

  const chips = (start, end) => ansiNames.slice(start, end).map(([k, nm], idx) => {{
    const hx = a[start + idx];
    return `<div class="ansi-chip" style="background:${{pal.bg_surface}};border-color:${{pal.border}}">
      <span class="ansi-dot" style="background:${{hx}}"></span>
      <span class="ansi-meta"><span class="ansi-lbl">${{k}} ${{nm}}</span><span class="ansi-hex">${{hx}}</span></span>
    </div>`;
  }}).join("");

  const termChips = [
    ["bg", pal.bg], ["fg", pal.fg], ["cursor", pal.cursor], ["selection", pal.selection],
  ].map(([nm, hx]) => `<div class="ansi-chip" style="background:${{pal.bg_surface}};border-color:${{pal.border}}">
    <span class="ansi-dot" style="background:${{hx}}"></span>
    <span class="ansi-meta"><span class="ansi-lbl">${{nm}}</span><span class="ansi-hex">${{hx}}</span></span>
  </div>`).join("");

  const legend = [
    [sSpan("Directories (DIR)", a[9], {{bold:1}}), "c9 bold"],
    [sSpan("Executables (EXEC)", a[10], {{bold:1}}), "c10 bold"],
    [sSpan("Code / Shell (.py .sh)", a[2], {{bold:1}}), "c2 bold"],
    [sSpan("Data (.toml .json)", a[13]), "c13"],
    [sSpan("Symlinks / Docs (.pdf)", a[14], {{bold:1}}), "c14"],
    [sSpan("Archives (.tar.gz)", a[3], {{bold:1}}), "c3 bold"],
    [sSpan("Media (.png .mp4)", a[4]), "c4"],
    [sSpan("Broken link (ORPHAN)", a[15], {{bold:1, bg:a[1]}}), "c15 on c1"],
    [sSpan("Logs / Backups (.log)", a[15], {{dim:1}}), "c15 dim"],
    [sSpan("Starship dir", a[4], {{bold:1}}) + " / " + sSpan("branch", a[5], {{bold:1}}), "c4 / c5"],
    [sSpan("Starship git status", a[1], {{bold:1}}), "c1 bold"],
    [sSpan("ssh user", a[3], {{bold:1}}) + "@" + sSpan("host", a[6], {{bold:1}}), "c3 / c6"],
  ].map(([rendered, slot]) =>
    `<div class="legend-row"><span>${{rendered}}</span><span style="opacity:.6;font-size:10px">${{esc(slot)}}</span></div>`
  ).join("");

  return `
    <div class="card" style="background:${{pal.bg}};border-color:${{pal.border}};">
      <div class="card-bar" style="background:${{pal.bg_chrome}};color:${{pal.fg}};">
        <span>Ghostty — Starship + eza / ls</span>
        <span class="tag">starship.toml + .dircolors + EZA_COLORS</span>
      </div>
      <pre class="shell-pre" style="color:${{pal.fg}};">${{lines.join("\\n")}}</pre>
    </div>
    <div class="card" style="background:${{pal.bg}};border-color:${{pal.border}};">
      <div class="card-bar" style="background:${{pal.bg_chrome}};color:${{pal.fg}};">
        <span>ANSI 0–15 Paint Pots</span>
        <span class="tag">[ansi] c0..c15 + terminal surfaces</span>
      </div>
      <div class="ansi-wrap" style="color:${{pal.fg}};">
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
          <div class="ansi-sec-title">Prompt &amp; .dircolors Mapping</div>
          <div class="legend-grid">${{legend}}</div>
        </div>
      </div>
    </div>`;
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
  const lang = DATA.langs[langIdx];
  document.querySelectorAll(".tbtn").forEach((b, i) => b.classList.toggle("active", i === themeIdx));
  document.querySelectorAll(".lbtn").forEach((b, i) => b.classList.toggle("active", i === langIdx));

  const activeTag = pal.active ? `<span class="badge-active">active main</span>` : "";
  document.getElementById("cur-title").innerHTML =
    `<code>${{esc(pal.id)}}</code> — ${{esc(pal.name)}} <span style="opacity:.55;font-weight:400;font-size:12px">[${{esc(pal.source)}}]</span>${{activeTag}}`;
  document.getElementById("cur-desc").textContent = pal.description;
  document.getElementById("cur-swatches").innerHTML = pal.dots.map(c => `<span class="sw" style="background:${{c}}"></span>`).join("");

  const cardsEl = document.getElementById("cards");
  if (lang.id === "shell") {{
    cardsEl.innerHTML = renderShellView(pal);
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
  if (e.target.tagName === "INPUT") return;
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
    html_text = render_gallery_html(
        catalog,
        effective,
        tokens_doc,
        initial_theme=theme_id,
        public_only=effective_public,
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
