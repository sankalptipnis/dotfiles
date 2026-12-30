  // Code syntax, shell specimen, and workbench HTML renderers.

  // ─── Renderers (Code + Shell) ─────────────────────────────────────────────

  function enginesForLang(langId) {
    const tok = DATA.tokens[langId];
    if (!tok) return [];
    const list = [];
    if (tok.zed) list.push({ id: "zed", label: "Zed", badge: "Tree-sitter", lines: tok.zed });
    if (tok.sublime) list.push({ id: "sublime", label: "Sublime Text", badge: "syntect", lines: tok.sublime });
    if (tok.vscode) list.push({ id: "vscode", label: "VS Code", badge: "TextMate", lines: tok.vscode });
    if (tok.bat) list.push({ id: "bat", label: "bat / delta", badge: "tmTheme", lines: tok.bat });
    return list;
  }

  function activeEngine(langId) {
    const engines = enginesForLang(langId);
    if (!engines.length) return null;
    if (state.engineMode === "hero") return engines[0];
    return engines.find((e) => e.id === state.engineMode) || engines[0];
  }

  function renderCodeLines(lines, pal) {
    const colors = pal.roleColors;
    const defFg = colors[0];
    const sub = pal.fg_subtle;
    return lines
      .map((spans, i) => {
        const body = spans
          .map(([txt, ridx, flags]) => {
            const fg = colors[ridx] || defFg;
            const st = [];
            if (fg !== defFg) st.push("color:" + fg);
            if (flags & 1) st.push("font-style:italic");
            if (flags & 2) st.push("font-weight:600");
            const e = esc(txt);
            return st.length ? `<span style="${st.join(";")}">${e}</span>` : e;
          })
          .join("");
        return `<span class="ln" style="color:${sub}">${String(i + 1).padStart(2, " ")}</span>${body}`;
      })
      .join("\n");
  }

  function sSpan(text, fg, opts) {
    const o = opts || {};
    const st = [];
    if (fg) st.push("color:" + fg);
    if (o.bg) st.push("background:" + o.bg + ";padding:0 2px;border-radius:2px");
    if (o.bold) st.push("font-weight:700");
    if (o.dim) st.push("opacity:0.58");
    if (o.underline) st.push("text-decoration:underline");
    const e = esc(text);
    return st.length ? `<span style="${st.join(";")}">${e}</span>` : e;
  }

  function roleSpan(text, role, pal, a) {
    const fg = role.slot === null || role.slot === undefined ? pal.fg : a[role.slot];
    const bg = role.bg_slot === null || role.bg_slot === undefined ? null : a[role.bg_slot];
    return sSpan(text, fg, { bold: role.bold, dim: role.dim, underline: role.underline, bg });
  }

  function styleSpecSpan(text, spec, promptPal, bgPal) {
    const parsed = parsePromptStyle(spec);
    const tokMap = (promptPal && promptPal.promptTokens) || {};
    const fg =
      parsed.token === "fg"
        ? (bgPal && bgPal.fg) || (promptPal && promptPal.fg) || "#ECECEF"
        : tokMap[parsed.token] || (promptPal && promptPal.fg) || "#ECECEF";
    return sSpan(text, fg, { bold: parsed.bold, dim: parsed.dimmed });
  }

  function renderShellLines({ bgPal, ansiArr, promptPal, surfaceColors, promptRoles, dircolorRoles, scheme, compact }) {
    const r = scheme.roles;
    const sf = surfaceColors || { bg: bgPal.bg, fg: bgPal.fg, cursor: bgPal.cursor, selection: bgPal.selection };
    const fgHex = sf.fg || bgPal.fg;
    const selHex = sf.selection || bgPal.selection;
    const curHex = sf.cursor || bgPal.cursor;
    const pRoles = promptRoles || PROMPT_META.defaults;
    const dRoles = dircolorRoles || DIRCOLOR_META.defaults;
    const rs = (txt, key) => roleSpan(txt, r[key], { ...bgPal, fg: fgHex }, ansiArr);
    const ps = (txt, seg) => styleSpecSpan(txt, pRoles[seg] || PROMPT_META.defaults[seg] || "fg", promptPal || bgPal, { ...(promptPal || bgPal), fg: fgHex });
    const ds = (txt, cat) => styleSpecSpan(txt, dRoles[cat] || DIRCOLOR_META.defaults[cat] || "fg", promptPal || bgPal, { ...bgPal, fg: fgHex });
    if (compact) {
      return [
        ps("dev", "username") + "@" + ps("box", "hostname") + " " + ps("~/project", "directory") + " on " + ps(" main", "git_branch") + " " + ps("[!+]", "git_status") + " " + ps("$", "character_ok") + " " + sSpan("git status -sb", fgHex),
        rs("## main...origin/main [ahead 1]", "prompt_branch"),
        rs("A ", "git_added") + " " + sSpan("lib/theme/actions.py", fgHex),
        rs("M ", "git_changed") + " " + sSpan("lib/theme/web/js/01-core.js", fgHex),
        rs("D ", "git_deleted") + " " + sSpan("legacy/old-colors.sh", fgHex) + "   " + rs("✓ 42 tests passed in 0.8s", "git_added"),
      ].join("\n");
    }
    return [
      ps("dev", "username") + "@" + ps("box", "hostname") + " " + ps("~/project", "directory") + " on " + ps(" main", "git_branch") + " " + ps("[!+?]", "git_status") + " via " + ps("🐍 3.13 (.venv)", "python"),
      ps("$", "character_ok") + " " + sSpan("eza -la --git", fgHex),
      rs("drwxr-xr-x", "meta") + " " + rs("     -", "meta") + " " + rs("27 Dec 11:42", "meta") + " " + rs("-M", "git_changed") + " " + ds("bin/", "dir"),
      rs("drwxr-xr-x", "meta") + " " + rs("     -", "meta") + " " + rs("27 Dec 11:58", "meta") + " " + rs("MM", "git_changed") + " " + ds("src/", "dir"),
      rs("-rwxr-xr-x", "meta") + " " + rs("  4.2k", "meta") + " " + rs("27 Dec 10:15", "meta") + " " + rs("--", "meta") + " " + ds("dot", "executable") + rs("*", "meta"),
      rs("-rw-r--r--", "meta") + " " + rs(" 19.4k", "meta") + " " + rs("27 Dec 11:58", "meta") + " " + rs("M-", "git_changed") + " " + ds("renderers.py", "code"),
      rs("-rw-r--r--", "meta") + " " + rs("  2.3k", "meta") + " " + rs("27 Dec 11:12", "meta") + " " + rs("-M", "git_changed") + " " + ds("palette.toml", "data"),
      rs("-rw-r--r--", "meta") + " " + rs("  842k", "meta") + " " + rs("20 Dec 09:30", "meta") + " " + rs("--", "meta") + " " + ds("architecture.pdf", "doc"),
      rs("-rw-r--r--", "meta") + " " + rs("  1.4M", "meta") + " " + rs("22 Dec 14:05", "meta") + " " + rs("--", "meta") + " " + ds("preview.png", "media"),
      rs("-rw-r--r--", "meta") + " " + rs(" 12.6M", "meta") + " " + rs("19 Dec 22:18", "meta") + " " + rs("--", "meta") + " " + ds("release-v2.tar.gz", "archive"),
      rs("lrwxr-xr-x", "meta") + " " + rs("    10", "meta") + " " + rs("20 Dec 12:36", "meta") + " " + rs("--", "meta") + " " + ds("CLAUDE.md", "link") + " " + rs("->", "meta") + " " + ds("AGENTS.md", "code"),
      rs("lrwxr-xr-x", "meta") + " " + rs("    15", "meta") + " " + rs("21 Dec 19:20", "meta") + " " + rs("--", "meta") + " " + ds("old.json", "orphan") + " " + rs("->", "meta") + " " + ds("missing.json", "orphan"),
      rs("-rw-r--r--", "meta") + " " + rs("  9.8k", "meta") + " " + rs("25 Dec 09:11", "meta") + " " + rs("I-", "meta") + " " + ds("build-debug.log", "log"),
      "",
      ps("$", "character_ok") + " " + sSpan("git status -sb", fgHex),
      rs("## main...origin/main [ahead 1]", "prompt_branch"),
      rs("A ", "git_added") + " " + sSpan("lib/theme/actions.py", fgHex),
      rs("M ", "git_changed") + " " + sSpan("shell/.dircolors", fgHex),
      rs("D ", "git_deleted") + " " + sSpan("legacy/old-colors.sh", fgHex),
      rs("??", "git_untracked") + " " + sSpan("notes.md", fgHex),
      "",
      ps("dev", "username") + "@" + ps("box", "hostname") + " " + ps("~/workspace", "directory") + " on " + ps(" main", "git_branch") + " " + ps("[⇡1]", "git_status") + " " + ps("✦1", "jobs") + " took " + ps("3s", "cmd_duration"),
      ps("$", "character_err") + " " + sSpan("theme lint", fgHex, { bg: selHex }) + " " + `<span class="cur-blk" style="background:${curHex}"></span>`,
    ].join("\n");
  }

  function renderWorkbench({ pal, title, rightHtml, bodyHtml, extraClass, bgOverride, engineId }) {
    const cls = "workbench" + (extraClass ? " " + extraClass : "");
    const bg = bgOverride || pal.bg;
    const useVsc = engineId === "vscode" && VSCODE_CHROME;
    const borderCol = useVsc ? VSCODE_CHROME.border : pal.border;
    const barBg = useVsc ? VSCODE_CHROME.bg_chrome : pal.bg_surface;
    const barFg = useVsc ? VSCODE_CHROME.fg : pal.fg;
    const tabStyle = useVsc
      ? ` style="background:${bg};color:${pal.fg};border-top:2px solid ${VSCODE_CHROME.accent};padding:3px 9px;border-radius:3px 3px 0 0;"`
      : "";
    return `<article class="${cls}" style="background:${bg};border-color:${borderCol};">
      <div class="wb-bar" style="background:${barBg};color:${barFg};border-color:${borderCol};">
        <span class="wb-tab"${tabStyle}>${esc(title)}</span>
        <div class="wb-right">${rightHtml || ""}</div>
      </div>
      ${bodyHtml}
    </article>`;
  }
