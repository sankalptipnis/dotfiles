/* Theme Studio & Static Gallery client — dual Editors | Terminal workspace, zero dependencies */
(() => {
  const DATA = JSON.parse(document.getElementById("gallery-data").textContent);

  const APP_LABELS = {
    ghostty: "Ghostty",
    shell: "Shell (ANSI)",
    bat: "bat / delta",
    zed: "Zed",
    sublime: "Sublime Text",
    vscode: "VS Code",
    t3: "T3 Code",
  };

  const EDITOR_APPS = ["zed", "vscode", "sublime", "bat", "t3"];

  const SAMPLE_FILES = {
    python: "actions.py",
    bash: "bootstrap.sh",
    markdown: "README.md",
    latex: "paper.tex",
    lua: "init.lua",
    html: "index.html",
    css: "studio.css",
    json: "settings.json",
    toml: "theme.toml",
  };

  const CODE_LANGS = (DATA.langs || []).filter((l) => l.id !== "shell");
  const PRIMARY_LANG_IDS = new Set(["python", "bash", "markdown"]);
  const PALETTE_BY_ID = new Map(DATA.palettes.map((p) => [p.id, p]));
  const PROMPT_META = DATA.prompt || { segments: [], tokens: [], defaults: {}, presets: [], roles: {}, overrides: {} };
  const DIRCOLOR_META = DATA.dircolors || { segments: [], tokens: [], defaults: {}, presets: [], roles: {}, overrides: {} };

  const esc = (s) =>
    String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  function displayName(pid) {
    if (pid === "default") return "App default";
    const p = PALETTE_BY_ID.get(pid);
    return p ? p.name : pid;
  }

  function tokenLabel(tokenId) {
    const found = (PROMPT_META.tokens || []).find((t) => t.id === tokenId);
    return found ? found.label : tokenId;
  }

  function parsePromptStyle(spec) {
    const parts = String(spec || "fg").trim().toLowerCase().split(/\s+/);
    let bold = false;
    let dimmed = false;
    let token = "fg";
    for (const p of parts) {
      if (p === "bold") bold = true;
      else if (p === "dim" || p === "dimmed") dimmed = true;
      else if (p) token = p;
    }
    return { token, bold, dimmed };
  }

  function formatPromptStyle({ token, bold, dimmed }) {
    const parts = [];
    if (bold) parts.push("bold");
    if (dimmed) parts.push("dimmed");
    parts.push(token || "fg");
    return parts.join(" ");
  }

  function adjustTerminalBg(hex, shift) {
    const s = Math.max(-100, Math.min(100, Math.round(Number(shift) || 0)));
    if (s === 0) return hex;
    const h = String(hex || "#000000").replace(/^#/, "");
    const r = parseInt(h.slice(0, 2), 16) || 0;
    const g = parseInt(h.slice(2, 4), 16) || 0;
    const b = parseInt(h.slice(4, 6), 16) || 0;
    let nr, ng, nb;
    if (s < 0) {
      const t = (100 + s) / 100.0;
      nr = Math.max(0, Math.min(255, Math.floor(r * t + 0.5)));
      ng = Math.max(0, Math.min(255, Math.floor(g * t + 0.5)));
      nb = Math.max(0, Math.min(255, Math.floor(b * t + 0.5)));
    } else {
      const f = (s / 100.0) * 0.30;
      nr = Math.max(0, Math.min(255, Math.floor(r + (255 - r) * f + 0.5)));
      ng = Math.max(0, Math.min(255, Math.floor(g + (255 - g) * f + 0.5)));
      nb = Math.max(0, Math.min(255, Math.floor(b + (255 - b) * f + 0.5)));
    }
    const hex2 = (n) => n.toString(16).toUpperCase().padStart(2, "0");
    return `#${hex2(nr)}${hex2(ng)}${hex2(nb)}`;
  }

  function formatShiftLabel(s) {
    if (!s) return "Default";
    return s < 0 ? `${s}% darker` : `+${s}% lighter`;
  }

  function slugifyName(name) {
    return String(name || "")
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 48)
      .replace(/-+$/, "");
  }

  let toastTimer = null;
  const initStudio = (DATA.studio && DATA.studio.state) || null;
  const initLooks = Array.isArray((initStudio && initStudio.looks) || DATA.looks)
    ? [...((initStudio && initStudio.looks) || DATA.looks)]
    : [];
  const initPrompt = Object.assign(
    {},
    PROMPT_META.defaults || {},
    (initStudio && initStudio.prompt) || PROMPT_META.roles || {}
  );
  const initDircolors = Object.assign(
    {},
    DIRCOLOR_META.defaults || {},
    (initStudio && initStudio.dircolors) || DIRCOLOR_META.roles || {}
  );
  const initBgShift = Number((initStudio && initStudio.terminalBgShift) ?? DATA.terminalBgShift ?? 0) || 0;
  const initLookId = (initStudio && initStudio.terminalLook) || DATA.terminalLook || null;

  function findInitialTerminalPalIdx() {
    const ghId = initStudio && initStudio.perApp ? initStudio.perApp.ghostty || initStudio.perApp.shell : null;
    if (ghId && ghId !== "default") {
      const i = DATA.palettes.findIndex((p) => p.id === ghId);
      if (i >= 0) return i;
    }
    const i = DATA.palettes.findIndex((p) => p.id === DATA.initialTheme);
    return Math.max(0, i);
  }

  const state = {
    workspace: window.location.hash === "#terminal" ? "terminal" : "editors",
    // Editors workspace state
    editorThemeIdx: Math.max(0, DATA.palettes.findIndex((p) => p.id === DATA.initialTheme)),
    langIdx: 0,
    engineMode: "hero", // "hero" | "all" | engineId
    editorCompareIdx: -1,
    // Terminal workspace state
    looks: initLooks,
    activeLookId: initLookId,
    termSelectedLookId: initLookId && initLooks.some((l) => l.id === initLookId) ? initLookId : null,
    termPaletteIdx: findInitialTerminalPalIdx(),
    termCompareKey: null, // "look:<id>" | "pal:<id>" | null
    termBgSaved: initBgShift,
    termBgDraft: initBgShift,
    promptSaved: { ...initPrompt },
    promptDraft: { ...initPrompt },
    dircolorsSaved: { ...initDircolors },
    dircolorsDraft: { ...initDircolors },
    termBgOpen: false,
    promptOpen: false,
    dircolorsOpen: false,
    auditOpen: false,
    // Shared UI & server state
    searchQuery: "",
    peekingActive: false,
    popoverOpen: false,
    savePopoverOpen: false,
    openColorMenu: null,
    busy: false,
    reqSeq: 0,
    connectionState: DATA.studio && DATA.studio.live ? "live" : "static",
    reconnectFailed: false,
    studio: initStudio,
    attention: [],
    failedApps: [],
    toast: null,
  };

  if (state.studio && state.studio.localMalformed) {
    state.attention = [
      { app: "config", kind: "error", detail: "~/.config/dot/theme.toml is malformed — fix it or run 'theme reset'" },
    ];
  }

  function modKeyLabel() {
    const osName = state.studio && state.studio.osName;
    if (osName === "linux") return "Ctrl+";
    if (osName === "macos") return "⌘";
    return /Mac|iPhone|iPad/i.test(navigator.platform || "") ? "⌘" : "Ctrl+";
  }

  function activeMainIdx() {
    if (state.studio && state.studio.main) {
      return DATA.palettes.findIndex((p) => p.id === state.studio.main);
    }
    return DATA.palettes.findIndex((p) => p.active);
  }

  function activeMainId() {
    if (state.studio && state.studio.main) return state.studio.main;
    const idx = activeMainIdx();
    return idx >= 0 ? DATA.palettes[idx].id : "";
  }

  function liveTerminalPaletteId() {
    if (state.studio && state.studio.perApp) {
      const gh = state.studio.perApp.ghostty;
      const sh = state.studio.perApp.shell;
      if (gh && gh !== "default" && PALETTE_BY_ID.has(gh)) return gh;
      if (sh && sh !== "default" && PALETTE_BY_ID.has(sh)) return sh;
    }
    return activeMainId() || DATA.palettes[0].id;
  }

  function liveTerminalPalette() {
    return PALETTE_BY_ID.get(liveTerminalPaletteId()) || DATA.palettes[0];
  }

  function getLookById(lid) {
    return state.looks.find((l) => l.id === lid) || null;
  }

  function rolesEqual(a, b, segments) {
    for (const seg of segments || []) {
      if ((a[seg.id] || "") !== (b[seg.id] || "")) return false;
    }
    return true;
  }

  function terminalDraftMatchesLive() {
    const draftPal = DATA.palettes[state.termPaletteIdx];
    if (!draftPal) return true;
    const livePalId = liveTerminalPaletteId();
    if (draftPal.id !== livePalId) return false;
    if (state.termBgDraft !== state.termBgSaved) return false;
    if (!rolesEqual(state.promptDraft, state.promptSaved, PROMPT_META.segments)) return false;
    if (!rolesEqual(state.dircolorsDraft, state.dircolorsSaved, DIRCOLOR_META.segments)) return false;
    if ((state.termSelectedLookId || null) !== (state.activeLookId || null)) return false;
    return true;
  }

  function roleGroupMeta(kind) {
    return kind === "dircolors" ? DIRCOLOR_META : PROMPT_META;
  }

  function roleGroupDraft(kind) {
    return kind === "dircolors" ? state.dircolorsDraft : state.promptDraft;
  }

  function matchingRolePreset(kind) {
    const meta = roleGroupMeta(kind);
    const draft = roleGroupDraft(kind);
    for (const pr of meta.presets || []) {
      const ok = (meta.segments || []).every((seg) => (draft[seg.id] || "") === (pr.roles[seg.id] || ""));
      if (ok) return pr.id;
    }
    return null;
  }

  function isComparing() {
    return state.workspace === "editors" ? state.editorCompareIdx >= 0 : Boolean(state.termCompareKey);
  }

  function currentTerminalSnapshot() {
    if (state.peekingActive && !state.termCompareKey) {
      return {
        pal: liveTerminalPalette(),
        bgShift: state.termBgSaved,
        prompt: state.promptSaved,
        dircolors: state.dircolorsSaved,
        look: state.activeLookId ? getLookById(state.activeLookId) : null,
      };
    }
    return {
      pal: DATA.palettes[state.termPaletteIdx] || DATA.palettes[0],
      bgShift: state.termBgDraft,
      prompt: state.promptDraft,
      dircolors: state.dircolorsDraft,
      look: state.termSelectedLookId ? getLookById(state.termSelectedLookId) : null,
    };
  }

  function displayEditorPalette() {
    if (state.peekingActive && state.editorCompareIdx < 0) {
      const idx = activeMainIdx();
      if (idx >= 0) return DATA.palettes[idx];
    }
    return DATA.palettes[state.editorThemeIdx] || DATA.palettes[0];
  }

  function displayChromePalette() {
    return state.workspace === "terminal" ? currentTerminalSnapshot().pal : displayEditorPalette();
  }

  function railItems() {
    const q = state.searchQuery.trim().toLowerCase();
    const matches = (name, id, extra) =>
      !q ||
      name.toLowerCase().includes(q) ||
      id.toLowerCase().includes(q) ||
      (extra && extra.toLowerCase().includes(q));

    if (state.workspace === "editors") {
      const out = [];
      DATA.palettes.forEach((p, idx) => {
        if (matches(p.name, p.id)) {
          out.push({ key: `pal:${p.id}`, kind: "pal", idx, pal: p, group: p.source === "repo" ? "repo" : "private" });
        }
      });
      return out;
    }

    const out = [];
    state.looks.forEach((lk) => {
      const pal = PALETTE_BY_ID.get(lk.palette);
      if (pal && matches(lk.name, lk.id, pal.name)) {
        out.push({ key: `look:${lk.id}`, kind: "look", look: lk, pal, group: "looks" });
      }
    });
    DATA.palettes.forEach((p, idx) => {
      if (matches(p.name, p.id)) {
        out.push({ key: `pal:${p.id}`, kind: "pal", idx, pal: p, group: "palettes" });
      }
    });
    return out;
  }

  function selectedRailKey() {
    if (state.workspace === "editors") {
      const p = DATA.palettes[state.editorThemeIdx];
      return p ? `pal:${p.id}` : "";
    }
    if (state.termSelectedLookId && getLookById(state.termSelectedLookId)) {
      return `look:${state.termSelectedLookId}`;
    }
    const p = DATA.palettes[state.termPaletteIdx];
    return p ? `pal:${p.id}` : "";
  }

  function canMutateSelected() {
    if (state.connectionState !== "live" || state.busy || state.peekingActive) return false;
    const vis = railItems();
    const selKey = selectedRailKey();
    if (state.workspace === "terminal") {
      return vis.length > 0 || !state.searchQuery.trim();
    }
    return vis.some((it) => it.key === selKey);
  }

  function loadLiveTerminalIntoDraft() {
    const livePalId = liveTerminalPaletteId();
    const idx = DATA.palettes.findIndex((p) => p.id === livePalId);
    if (idx >= 0) state.termPaletteIdx = idx;
    state.termSelectedLookId = state.activeLookId && getLookById(state.activeLookId) ? state.activeLookId : null;
    state.termBgDraft = state.termBgSaved;
    state.promptDraft = { ...state.promptSaved };
    state.dircolorsDraft = { ...state.dircolorsSaved };
  }

  function adoptState(nextStudio, opts) {
    if (!nextStudio) return;
    const syncTerminal = Boolean(opts && opts.syncTerminal);
    const wasSynced = terminalDraftMatchesLive();
    state.studio = nextStudio;
    DATA.palettes.forEach((p) => {
      p.active = p.id === state.studio.main;
    });
    if (Array.isArray(nextStudio.looks)) {
      state.looks = [...nextStudio.looks];
    }
    state.activeLookId = nextStudio.terminalLook || null;
    if (nextStudio.prompt) state.promptSaved = { ...PROMPT_META.defaults, ...nextStudio.prompt };
    if (nextStudio.dircolors) state.dircolorsSaved = { ...DIRCOLOR_META.defaults, ...nextStudio.dircolors };
    if (typeof nextStudio.terminalBgShift === "number") state.termBgSaved = nextStudio.terminalBgShift;

    if (state.termSelectedLookId && !getLookById(state.termSelectedLookId)) {
      state.termSelectedLookId = null;
    }
    if (state.termCompareKey && state.termCompareKey.startsWith("look:")) {
      if (!getLookById(state.termCompareKey.slice(5))) state.termCompareKey = null;
    }
    if (syncTerminal || wasSynced) {
      loadLiveTerminalIntoDraft();
    }
  }

  function applyChromeTheme(pal) {
    const r = document.documentElement.style;
    if (isComparing()) {
      r.setProperty("color-scheme", "dark");
      r.setProperty("--bg", "#1c1c1e");
      r.setProperty("--chrome", "#141416");
      r.setProperty("--surface", "#232326");
      r.setProperty("--hover", "#2d2d31");
      r.setProperty("--border", "#303036");
      r.setProperty("--fg", "#ececef");
      r.setProperty("--fg-muted", "#b4b4bc");
      r.setProperty("--accent", "#8ab4f8");
      r.setProperty("--accent-fg", "#0e0e12");
      return;
    }
    r.setProperty("color-scheme", pal.isLight ? "light" : "dark");
    r.setProperty("--bg", pal.bg);
    r.setProperty("--chrome", pal.bg_chrome);
    r.setProperty("--surface", pal.bg_surface);
    r.setProperty("--hover", pal.bg_hover);
    r.setProperty("--border", pal.border);
    r.setProperty("--fg", pal.fg);
    r.setProperty("--fg-muted", pal.fg_muted);
    r.setProperty("--accent", pal.accent);
    r.setProperty("--accent-fg", pal.accent_fg);
    r.setProperty("--selection", pal.selection);
    r.setProperty("--cursor", pal.cursor);
    if (pal.ansi && pal.ansi.length >= 4) {
      r.setProperty("--err", pal.ansi[1]);
      r.setProperty("--ok", pal.ansi[2]);
      r.setProperty("--warn", pal.ansi[3]);
    }
  }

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

  function renderShellLines({ bgPal, ansiArr, promptPal, promptRoles, dircolorRoles, scheme, compact }) {
    const r = scheme.roles;
    const pRoles = promptRoles || PROMPT_META.defaults;
    const dRoles = dircolorRoles || DIRCOLOR_META.defaults;
    const rs = (txt, key) => roleSpan(txt, r[key], bgPal, ansiArr);
    const ps = (txt, seg) => styleSpecSpan(txt, pRoles[seg] || PROMPT_META.defaults[seg] || "fg", promptPal || bgPal, promptPal || bgPal);
    const ds = (txt, cat) => styleSpecSpan(txt, dRoles[cat] || DIRCOLOR_META.defaults[cat] || "fg", promptPal || bgPal, bgPal);
    const sel = bgPal.selection;
    if (compact) {
      return [
        ps("dev", "username") + "@" + ps("box", "hostname") + " " + ps("~/project", "directory") + " on " + ps(" main", "git_branch") + " " + ps("[!+]", "git_status") + " " + ps("$", "character_ok") + " " + sSpan("git status -sb", bgPal.fg),
        rs("## main...origin/main [ahead 1]", "prompt_branch"),
        rs("A ", "git_added") + " " + sSpan("lib/theme/actions.py", bgPal.fg),
        rs("M ", "git_changed") + " " + sSpan("lib/theme/web/studio.js", bgPal.fg),
        rs("D ", "git_deleted") + " " + sSpan("legacy/old-colors.sh", bgPal.fg) + "   " + rs("✓ 42 tests passed in 0.8s", "git_added"),
      ].join("\n");
    }
    return [
      ps("dev", "username") + "@" + ps("box", "hostname") + " " + ps("~/project", "directory") + " on " + ps(" main", "git_branch") + " " + ps("[!+?]", "git_status") + " via " + ps("🐍 3.13 (.venv)", "python"),
      ps("$", "character_ok") + " " + sSpan("eza -la --git", bgPal.fg),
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
      ps("$", "character_ok") + " " + sSpan("git status -sb", bgPal.fg),
      rs("## main...origin/main [ahead 1]", "prompt_branch"),
      rs("A ", "git_added") + " " + sSpan("lib/theme/actions.py", bgPal.fg),
      rs("M ", "git_changed") + " " + sSpan("shell/.dircolors", bgPal.fg),
      rs("D ", "git_deleted") + " " + sSpan("legacy/old-colors.sh", bgPal.fg),
      rs("??", "git_untracked") + " " + sSpan("notes.md", bgPal.fg),
      "",
      ps("dev", "username") + "@" + ps("box", "hostname") + " " + ps("~/workspace", "directory") + " on " + ps(" main", "git_branch") + " " + ps("[⇡1]", "git_status") + " " + ps("✦1", "jobs") + " took " + ps("3s", "cmd_duration"),
      ps("$", "character_err") + " " + sSpan("theme lint", bgPal.fg, { bg: sel }) + " " + `<span class="cur-blk" style="background:${bgPal.cursor}"></span>`,
    ].join("\n");
  }

  function renderWorkbench({ pal, title, rightHtml, bodyHtml, extraClass, bgOverride }) {
    const cls = "workbench" + (extraClass ? " " + extraClass : "");
    const bg = bgOverride || pal.bg;
    return `<article class="${cls}" style="background:${bg};border-color:${pal.border};">
      <div class="wb-bar" style="background:${pal.bg_surface};color:${pal.fg};border-color:${pal.border};">
        <span class="wb-tab">${esc(title)}</span>
        <div class="wb-right">${rightHtml || ""}</div>
      </div>
      ${bodyHtml}
    </article>`;
  }

  // ─── Top Bar & Workspace Switcher Init ────────────────────────────────────

  const railList = document.getElementById("theme-list");
  const langBar = document.getElementById("lang-bar");
  const moreLangSel = document.getElementById("more-lang-sel");
  const langButtons = new Map();

  function initStaticControls() {
    document.getElementById("ws-switch").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-ws]");
      if (!btn) return;
      switchWorkspace(btn.dataset.ws);
    });

    const primary = [];
    const secondary = [];
    CODE_LANGS.forEach((l, idx) => (PRIMARY_LANG_IDS.has(l.id) ? primary : secondary).push({ ...l, idx }));

    langBar.innerHTML = primary
      .map((l) => `<button type="button" class="lbtn" role="tab" data-l="${l.idx}">${esc(l.label)}</button>`)
      .join("");
    langBar.querySelectorAll(".lbtn").forEach((b) => langButtons.set(Number(b.dataset.l), b));
    langBar.addEventListener("click", (e) => {
      const btn = e.target.closest(".lbtn");
      if (!btn) return;
      state.langIdx = Number(btn.dataset.l);
      render();
    });

    if (secondary.length) {
      moreLangSel.innerHTML =
        `<option value="-1">More…</option>` +
        secondary.map((l) => `<option value="${l.idx}">${esc(l.label)}</option>`).join("");
      moreLangSel.addEventListener("change", (e) => {
        const idx = Number(e.target.value);
        if (idx >= 0) {
          state.langIdx = idx;
          render();
        }
      });
    } else {
      moreLangSel.hidden = true;
    }

    railList.addEventListener("click", (e) => {
      const delBtn = e.target.closest("[data-del-look]");
      if (delBtn) {
        e.stopPropagation();
        const lid = delBtn.dataset.delLook;
        sendMutation("/api/looks/delete", { id: lid });
        return;
      }
      const btn = e.target.closest(".tbtn[data-rkey]");
      if (!btn) return;
      selectRailKey(btn.dataset.rkey, { moveFocus: true });
    });
  }

  function switchWorkspace(ws) {
    if (ws !== "editors" && ws !== "terminal") return;
    if (state.workspace === ws) return;
    state.workspace = ws;
    state.peekingActive = false;
    state.popoverOpen = false;
    state.savePopoverOpen = false;
    state.openColorMenu = null;
    if (window.history && window.history.replaceState) {
      window.history.replaceState(null, "", ws === "terminal" ? "#terminal" : "#editors");
    }
    render();
    railList.querySelector(".tbtn.active")?.scrollIntoView({ block: "nearest" });
  }

  function selectRailKey(key, opts) {
    if (!key) return;
    if (state.workspace === "editors") {
      const pid = key.startsWith("pal:") ? key.slice(4) : key;
      const idx = DATA.palettes.findIndex((p) => p.id === pid);
      if (idx < 0) return;
      state.editorThemeIdx = idx;
      if (state.editorCompareIdx === idx && DATA.palettes.length > 1) {
        state.editorCompareIdx = (idx + 1) % DATA.palettes.length;
      }
    } else {
      if (key.startsWith("look:")) {
        const lk = getLookById(key.slice(5));
        if (!lk) return;
        const idx = DATA.palettes.findIndex((p) => p.id === lk.palette);
        if (idx < 0) return;
        state.termSelectedLookId = lk.id;
        state.termPaletteIdx = idx;
        state.termBgDraft = lk.bgShift || 0;
        state.promptDraft = { ...PROMPT_META.defaults, ...lk.prompt };
        state.dircolorsDraft = { ...DIRCOLOR_META.defaults, ...lk.dircolors };
      } else if (key.startsWith("pal:")) {
        const pid = key.slice(4);
        const idx = DATA.palettes.findIndex((p) => p.id === pid);
        if (idx < 0) return;
        state.termSelectedLookId = null;
        state.termPaletteIdx = idx;
        // Clicking the currently live terminal palette without an active Look restores your live settings;
        // clicking any other raw palette gives a clean default canvas so old overrides don't clash.
        if (pid === liveTerminalPaletteId() && !state.activeLookId) {
          state.termBgDraft = state.termBgSaved;
          state.promptDraft = { ...state.promptSaved };
          state.dircolorsDraft = { ...state.dircolorsSaved };
        } else {
          state.termBgDraft = 0;
          state.promptDraft = { ...PROMPT_META.defaults };
          state.dircolorsDraft = { ...DIRCOLOR_META.defaults };
        }
      }
      if (state.termCompareKey === key) {
        const all = railItems().filter((it) => it.key !== key);
        state.termCompareKey = all.length ? all[0].key : null;
      }
    }
    render();
    const rowBtn = railList.querySelector(`.tbtn[data-rkey="${CSS.escape(key)}"]`);
    if (rowBtn) {
      rowBtn.scrollIntoView({ block: "nearest" });
      if (opts && opts.moveFocus) rowBtn.focus({ preventScroll: true });
    }
  }

  // ─── Rail Renderer ────────────────────────────────────────────────────────

  function patchRail() {
    document.querySelectorAll("#ws-switch [data-ws]").forEach((b) => {
      const act = b.dataset.ws === state.workspace;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });

    const items = railItems();
    const selKey = selectedRailKey();
    const totalCount =
      state.workspace === "editors" ? DATA.palettes.length : state.looks.length + DATA.palettes.length;
    document.getElementById("rail-heading").textContent =
      state.workspace === "editors" ? "Editor Palettes" : "Looks & Palettes";
    document.getElementById("rail-count").textContent = state.searchQuery.trim()
      ? `${items.length}/${totalCount}`
      : `${totalCount}`;
    const searchEl = document.getElementById("theme-search");
    searchEl.placeholder = state.workspace === "editors" ? "Filter themes…" : "Filter looks & palettes…";

    const mainId = activeMainId();
    const liveTermId = liveTerminalPaletteId();
    const pinnedEditorByPal = {};
    if (state.studio && state.studio.exceptions) {
      for (const [app, pid] of Object.entries(state.studio.exceptions)) {
        if (pid === "default" || !EDITOR_APPS.includes(app)) continue;
        if (!pinnedEditorByPal[pid]) pinnedEditorByPal[pid] = [];
        pinnedEditorByPal[pid].push(app);
      }
    }

    const activeFocusKey =
      document.activeElement && railList.contains(document.activeElement) && document.activeElement.dataset
        ? document.activeElement.dataset.rkey
        : null;

    if (state.workspace === "editors") {
      const repoItems = items.filter((it) => it.group === "repo");
      const privItems = items.filter((it) => it.group === "private");
      const hasPriv = DATA.palettes.some((p) => p.source !== "repo");

      const renderGroup = (label, list) => {
        if (!list.length) return "";
        const hdr = hasPriv ? `<div class="rail-section">${esc(label)}</div>` : "";
        return (
          hdr +
          list
            .map((it) => {
              const p = it.pal;
              const isSel = it.key === selKey;
              const dots = p.dots.slice(2, 5).map((c) => `<i style="background:${c}"></i>`).join("");
              const pins = pinnedEditorByPal[p.id] || [];
              const pinLbl = pins.length === 1 ? pins[0] : pins.length > 1 ? `${pins.length} apps` : "";
              const isMain = p.id === mainId;
              return `<button type="button" class="tbtn${isSel ? " active" : ""}" role="option" aria-selected="${String(isSel)}" tabindex="${isSel ? 0 : -1}" data-rkey="${esc(it.key)}">
                <span class="ttile" style="background:${p.bg}">${dots}</span>
                <span class="tinfo">
                  <span class="tname">${esc(p.name)}</span>
                  <span class="tbadges">${
                    pinLbl ? `<span class="tpin-tag" title="Pinned: ${esc(pins.join(", "))}">${esc(pinLbl)}</span>` : ""
                  }${isMain ? `<span class="tdot-main" title="Active Editor Main theme"></span>` : ""}</span>
                </span>
              </button>`;
            })
            .join("")
        );
      };

      railList.innerHTML =
        renderGroup("Built-in", repoItems) +
        renderGroup("Private", privItems) +
        (items.length === 0 ? `<div class="rail-section">No matching themes</div>` : "");
    } else {
      const lookItems = items.filter((it) => it.kind === "look");
      const palItems = items.filter((it) => it.kind === "pal");
      const isLive = state.connectionState === "live";

      const looksHtml =
        `<div class="rail-section">Saved Looks (${lookItems.length})</div>` +
        (lookItems.length
          ? lookItems
              .map((it) => {
                const lk = it.look;
                const isSel = it.key === selKey;
                const isAct = state.activeLookId === lk.id;
                const dots = (lk.dots || it.pal.dots.slice(2, 5)).map((c) => `<i style="background:${c}"></i>`).join("");
                const bgTag = lk.bgShift ? `${lk.bgShift > 0 ? "+" : ""}${lk.bgShift}%` : "";
                const delBtn =
                  isLive && lk.source === "private"
                    ? `<button type="button" class="tbtn-del" data-del-look="${esc(lk.id)}" title="Delete saved look '${esc(lk.name)}'" aria-label="Delete ${esc(lk.name)}">×</button>`
                    : "";
                return `<div class="tbtn-row">
                  <button type="button" class="tbtn${isSel ? " active" : ""}" role="option" aria-selected="${String(isSel)}" tabindex="${isSel ? 0 : -1}" data-rkey="${esc(it.key)}">
                    <span class="ttile" style="background:${lk.bgHex || it.pal.bg}">${dots}</span>
                    <span class="tinfo">
                      <span class="tname">${esc(lk.name)}</span>
                      <span class="tbadges">${
                        bgTag ? `<span class="tpin-tag">${esc(bgTag)}</span>` : ""
                      }${isAct ? `<span class="tdot-main" title="Active Terminal Look"></span>` : ""}</span>
                    </span>
                  </button>${delBtn}
                </div>`;
              })
              .join("")
          : `<div class="rail-section" style="text-transform:none;letter-spacing:0;opacity:0.65;">Click Save Look… to save a recipe</div>`);

      const palsHtml = palItems.length
        ? `<div class="rail-section">Start from Palette</div>` +
          palItems
            .map((it) => {
              const p = it.pal;
              const isSel = it.key === selKey;
              const isAct = !state.activeLookId && p.id === liveTermId;
              const dots = p.dots.slice(2, 5).map((c) => `<i style="background:${c}"></i>`).join("");
              return `<button type="button" class="tbtn${isSel ? " active" : ""}" role="option" aria-selected="${String(isSel)}" tabindex="${isSel ? 0 : -1}" data-rkey="${esc(it.key)}">
                <span class="ttile" style="background:${p.bg}">${dots}</span>
                <span class="tinfo">
                  <span class="tname">${esc(p.name)}</span>
                  <span class="tbadges">${isAct ? `<span class="tdot-main" title="Active Terminal palette"></span>` : ""}</span>
                </span>
              </button>`;
            })
            .join("")
        : "";

      railList.innerHTML =
        looksHtml +
        palsHtml +
        (items.length === 0 ? `<div class="rail-section">No matching items</div>` : "");
    }

    if (activeFocusKey) {
      const target = railList.querySelector(`.tbtn[data-rkey="${CSS.escape(activeFocusKey)}"]`);
      target?.focus({ preventScroll: true });
    }
  }

  // ─── Top Bar Patcher ──────────────────────────────────────────────────────

  function patchTopBar() {
    const topCenter = document.getElementById("top-center");
    const cmpBtn = document.getElementById("compare-btn");
    const cmpSel = document.getElementById("compare-sel");

    if (state.workspace === "editors") {
      const pal = displayEditorPalette();
      document.getElementById("top-name").textContent = pal.name;
      const descEl = document.getElementById("top-desc");
      descEl.textContent = pal.description || pal.id;
      descEl.title = pal.description || pal.id;
      document.getElementById("peek-badge").hidden = !(state.peekingActive && state.editorCompareIdx < 0);

      topCenter.hidden = false;
      const curLang = CODE_LANGS[state.langIdx] || CODE_LANGS[0];
      for (const [idx, btn] of langButtons.entries()) {
        const act = idx === state.langIdx;
        btn.classList.toggle("active", act);
        btn.setAttribute("aria-selected", String(act));
      }
      if (curLang && !PRIMARY_LANG_IDS.has(curLang.id)) {
        moreLangSel.value = String(state.langIdx);
        moreLangSel.classList.add("active");
      } else {
        moreLangSel.value = "-1";
        moreLangSel.classList.remove("active");
      }

      cmpBtn.hidden = DATA.palettes.length < 2;
      const comparing = state.editorCompareIdx >= 0;
      cmpBtn.classList.toggle("active", comparing);
      cmpBtn.textContent = comparing ? "Exit Compare" : "Compare";
      cmpSel.hidden = !comparing;
      if (comparing) {
        if (state.editorCompareIdx === state.editorThemeIdx) {
          state.editorCompareIdx = (state.editorThemeIdx + 1) % DATA.palettes.length;
        }
        cmpSel.innerHTML = DATA.palettes
          .map((p, i) =>
            i === state.editorThemeIdx
              ? ""
              : `<option value="palidx:${i}"${i === state.editorCompareIdx ? " selected" : ""}>vs ${esc(p.name)}</option>`
          )
          .join("");
        cmpSel.value = `palidx:${state.editorCompareIdx}`;
      }
      return;
    }

    // Terminal workspace topbar
    const snap = currentTerminalSnapshot();
    const adjBg = adjustTerminalBg(snap.pal.bg, snap.bgShift);
    const title = snap.look ? snap.look.name : snap.pal.name;
    const subParts = [snap.pal.id, `bg ${adjBg}`];
    if (snap.bgShift) subParts.push(formatShiftLabel(snap.bgShift));
    if (!rolesEqual(snap.prompt, PROMPT_META.defaults, PROMPT_META.segments)) subParts.push("custom prompt");
    if (!rolesEqual(snap.dircolors, DIRCOLOR_META.defaults, DIRCOLOR_META.segments)) subParts.push("custom files");

    document.getElementById("top-name").textContent = title;
    const descEl = document.getElementById("top-desc");
    descEl.textContent = subParts.join(" · ");
    descEl.title = subParts.join(" · ");
    document.getElementById("peek-badge").hidden = !(state.peekingActive && !state.termCompareKey);
    topCenter.hidden = true;

    const allTargets = [
      ...state.looks.map((lk) => ({ key: `look:${lk.id}`, label: `Look: ${lk.name}` })),
      ...DATA.palettes.map((p) => ({ key: `pal:${p.id}`, label: `Palette: ${p.name}` })),
    ];
    cmpBtn.hidden = allTargets.length < 2;
    const comparing = Boolean(state.termCompareKey);
    cmpBtn.classList.toggle("active", comparing);
    cmpBtn.textContent = comparing ? "Exit Compare" : "Compare";
    cmpSel.hidden = !comparing;
    if (comparing) {
      const selK = selectedRailKey();
      const opts = allTargets.filter((t) => t.key !== selK);
      if (!opts.some((o) => o.key === state.termCompareKey)) {
        state.termCompareKey = opts.length ? opts[0].key : null;
      }
      cmpSel.innerHTML = opts
        .map((o) => `<option value="${esc(o.key)}"${o.key === state.termCompareKey ? " selected" : ""}>vs ${esc(o.label)}</option>`)
        .join("");
      if (state.termCompareKey) cmpSel.value = state.termCompareKey;
    }
  }

  function patchAttention() {
    const bar = document.getElementById("attention-bar");
    const listEl = document.getElementById("attention-list");
    const actEl = document.getElementById("attention-actions");
    if (!state.attention.length && state.connectionState !== "lost") {
      bar.hidden = true;
      listEl.innerHTML = "";
      actEl.innerHTML = "";
      return;
    }
    const hasErr = state.connectionState === "lost" || state.attention.some((a) => a.kind === "error");
    bar.hidden = false;
    bar.className = "attention-bar " + (hasErr ? "has-err" : "has-warn");

    const rows = state.attention.map(
      (a) =>
        `<div class="attention-item"><strong>${esc(APP_LABELS[a.app] || a.app)}</strong> — ${esc(a.detail)}</div>`
    );
    if (state.connectionState === "lost") {
      const msg = state.reconnectFailed
        ? "Still can't reach Theme Studio — restart 'theme studio' in your terminal."
        : "Connection lost — couldn't confirm the last action. Use Reconnect below to check live state.";
      rows.unshift(`<div class="attention-item"><strong>Disconnected</strong> — ${esc(msg)}</div>`);
    }
    listEl.innerHTML = rows.join("");

    const btns = [];
    if (state.failedApps.length && state.connectionState === "live") {
      btns.push(`<button type="button" class="btn sm primary" id="btn-retry-failed">Retry failed apps</button>`);
    }
    btns.push(`<button type="button" class="btn sm ghost" id="btn-dismiss-attn">Dismiss</button>`);
    actEl.innerHTML = btns.join("");

    document.getElementById("btn-retry-failed")?.addEventListener("click", () => sendMutation("/api/retry", { apps: state.failedApps }));
    document.getElementById("btn-dismiss-attn")?.addEventListener("click", () => {
      state.attention = [];
      state.failedApps = [];
      patchAttention();
    });
  }

  function bindSyncScroll(container) {
    const panes = Array.from(container.querySelectorAll('[data-sync-scroll="1"]'));
    if (panes.length < 2) return;
    let syncing = false;
    panes.forEach((el) => {
      el.addEventListener("scroll", () => {
        if (syncing) return;
        syncing = true;
        for (const other of panes) {
          if (other !== el) {
            other.scrollLeft = el.scrollLeft;
            other.scrollTop = el.scrollTop;
          }
        }
        syncing = false;
      });
    });
  }

  // ─── Stage Renderers (Editors vs Terminal) ────────────────────────────────

  function resolveTerminalCompareTarget(key) {
    if (!key) return null;
    if (key.startsWith("look:")) {
      const lk = getLookById(key.slice(5));
      if (!lk) return null;
      const pal = PALETTE_BY_ID.get(lk.palette);
      if (!pal) return null;
      return {
        label: lk.name,
        pal,
        bgShift: lk.bgShift || 0,
        prompt: lk.prompt,
        dircolors: lk.dircolors,
      };
    }
    if (key.startsWith("pal:")) {
      const pal = PALETTE_BY_ID.get(key.slice(4));
      if (!pal) return null;
      return {
        label: pal.name,
        pal,
        bgShift: 0,
        prompt: PROMPT_META.defaults,
        dircolors: DIRCOLOR_META.defaults,
      };
    }
    return null;
  }

  function renderTerminalStage(stage, prevStageScroll) {
    const scheme = (DATA.shellSchemes && DATA.shellSchemes[0]) || { roles: {} };
    const snap = currentTerminalSnapshot();
    const pal = snap.pal;
    const a = pal.ansi;
    const crs = pal.ansiContrast;
    const lints = pal.lint;
    const adjBg = adjustTerminalBg(pal.bg, snap.bgShift);

    if (state.termCompareKey) {
      const rhs = resolveTerminalCompareTarget(state.termCompareKey);
      if (rhs) {
        const rhsBg = adjustTerminalBg(rhs.pal.bg, rhs.bgShift);
        const lhsTitle = snap.look ? `${snap.look.name} — Ghostty` : `${pal.name} — Ghostty`;
        stage.innerHTML = `<div class="split-grid">
          ${renderWorkbench({
            pal,
            bgOverride: adjBg,
            title: lhsTitle,
            rightHtml: `<span class="wb-sub">bg ${esc(adjBg)}</span>`,
            bodyHtml: `<pre class="term-pre" style="color:${pal.fg};background:${adjBg};" data-sync-scroll="1">${renderShellLines({
              bgPal: pal,
              ansiArr: a,
              promptPal: pal,
              promptRoles: snap.prompt,
              dircolorRoles: snap.dircolors,
              scheme,
              compact: false,
            })}</pre>`,
          })}
          ${renderWorkbench({
            pal: rhs.pal,
            bgOverride: rhsBg,
            title: `${rhs.label} — Ghostty`,
            rightHtml: `<span class="wb-sub">bg ${esc(rhsBg)}</span>`,
            bodyHtml: `<pre class="term-pre" style="color:${rhs.pal.fg};background:${rhsBg};" data-sync-scroll="1">${renderShellLines({
              bgPal: rhs.pal,
              ansiArr: rhs.pal.ansi,
              promptPal: rhs.pal,
              promptRoles: rhs.prompt,
              dircolorRoles: rhs.dircolors,
              scheme,
              compact: false,
            })}</pre>`,
          })}
        </div>`;
        bindSyncScroll(stage);
        stage.scrollTop = prevStageScroll;
        return;
      }
    }

    const ansiNames = ["blk","red","grn","yel","blu","mag","cyn","wht","br-blk","br-red","br-grn","br-yel","br-blu","br-mag","br-cyn","br-wht"];
    const chips = ansiNames
      .map((nm, i) => {
        const cr = crs[i];
        const thr = i === 8 ? 3.0 : i === 0 ? 1.0 : 4.5;
        const cls = i === 0 ? "cr-ok" : cr >= thr ? "cr-ok" : cr >= 3.0 ? "cr-warn" : "cr-bad";
        return `<div class="ansi-chip" data-ansi-chip="1" style="background:${adjBg}">
          <span class="ansi-dot" style="background:${a[i]}"></span>
          <span><span class="ansi-lbl">c${i} ${nm}</span><span class="ansi-cr ${cls}">${i === 0 ? a[i] : cr.toFixed(1) + ":1"}</span></span>
        </div>`;
      })
      .join("");

    state.openColorMenu = null;

    const termBgCardHtml = `<details class="prompt-card" id="tbg-drawer"${state.termBgOpen ? " open" : ""}>
      <summary class="prompt-summary">
        <div class="prompt-title-group">
          <span class="prompt-swatch" id="tbg-sum-swatch" style="background:${adjBg}" title="${esc(adjBg)}"></span>
          <span class="prompt-title">Terminal Background</span>
          <span class="prompt-badge" id="tbg-badge">${esc(formatShiftLabel(snap.bgShift))} · ${esc(adjBg)}</span>
        </div>
        <span class="prompt-chevron">${state.termBgOpen ? "Hide ▴" : "Adjust ▾"}</span>
      </summary>
      <div class="prompt-head">
        <div class="prompt-note">
          Shifts terminal background in <strong>Ghostty, Zed, VS Code &amp; T3 Code</strong> (editor code canvases stay unchanged). Click <strong>Apply to Terminal</strong> below when ready.
        </div>
        <div class="prompt-controls">
          <button type="button" class="btn sm ghost" id="btn-tbg-reset"${snap.bgShift === 0 ? " disabled" : ""}>Reset (0%)</button>
        </div>
      </div>
      <div class="tbg-body">
        <div class="tbg-slider-row">
          <span class="tbg-end-lbl">Darker (-100%)</span>
          <input type="range" class="tbg-range" id="tbg-slider" min="-100" max="100" step="5" value="${snap.bgShift}" aria-label="Terminal background darkness or lightness shift" />
          <span class="tbg-end-lbl">Lighter (+100%)</span>
          <span class="tbg-readout">
            <span class="prompt-swatch" style="background:${pal.bg}" title="Palette default ${esc(pal.bg)}"></span>
            <span>${esc(pal.bg)}</span>
            <span>→</span>
            <span class="prompt-swatch" id="tbg-cur-swatch" style="background:${adjBg}" title="${esc(adjBg)}"></span>
            <strong id="tbg-cur-hex">${esc(adjBg)}</strong>
            <span id="tbg-cur-pct">(${esc(formatShiftLabel(snap.bgShift))})</span>
          </span>
        </div>
      </div>
    </details>`;

    const buildRoleDrawerHtml = ({ kind, title, noteHtml, isOpen }) => {
      const meta = roleGroupMeta(kind);
      if (!(meta.segments || []).length) return "";
      const rolesObj = kind === "dircolors" ? snap.dircolors : snap.prompt;
      const matched = matchingRolePreset(kind);
      const presetBtns = (meta.presets || [])
        .map(
          (pr) =>
            `<button type="button" class="pbtn${matched === pr.id ? " active" : ""}" data-role-preset="${esc(kind)}:${esc(pr.id)}" title="${esc(pr.description)}">${esc(pr.label)}</button>`
        )
        .join("");

      const segRows = (meta.segments || [])
        .map((seg) => {
          const key = `${kind}:${seg.id}`;
          const parsed = parsePromptStyle(rolesObj[seg.id] || meta.defaults[seg.id]);
          const hex = (pal.promptTokens && pal.promptTokens[parsed.token]) || pal.fg;
          const opts = (meta.tokens || [])
            .map((tk) => {
              const tkHex = (pal.promptTokens && pal.promptTokens[tk.id]) || pal.fg;
              const isSel = tk.id === parsed.token;
              return `<button type="button" class="color-opt${isSel ? " selected" : ""}" role="option" aria-selected="${String(isSel)}" data-popt-key="${esc(key)}" data-popt-tok="${esc(tk.id)}">
                <span class="color-opt-left">
                  <span class="prompt-swatch" style="background:${tkHex}" title="${esc(tkHex)}"></span>
                  <span>${esc(tk.label)}</span>
                </span>
                <span class="color-opt-chk">${isSel ? "✓" : ""}</span>
              </button>`;
            })
            .join("");
          return `<div class="prompt-row" data-prow="${esc(key)}">
            <div class="prompt-seg-info">
              <span class="prompt-seg-lbl">${esc(seg.label)}</span>
            </div>
            <div class="prompt-seg-ctrl">
              <div class="color-pick" data-cpick="${esc(key)}">
                <button type="button" class="color-pick-btn" data-ptrig="${esc(key)}" aria-haspopup="listbox" aria-expanded="false" aria-label="${esc(seg.label)} color">
                  <span class="color-pick-val">
                    <span class="prompt-swatch" data-pswatch="${esc(key)}" style="background:${hex}" title="${esc(hex)}"></span>
                    <span data-plbl="${esc(key)}">${esc(tokenLabel(parsed.token))}</span>
                  </span>
                  <span class="color-pick-caret">▾</span>
                </button>
                <div class="color-pick-menu" role="listbox" data-pmenu="${esc(key)}" hidden>${opts}</div>
              </div>
              <button type="button" class="prompt-bold-btn${parsed.bold ? " active" : ""}" data-pbold="${esc(key)}" aria-pressed="${String(parsed.bold)}" title="Toggle bold for ${esc(seg.label)}">B</button>
            </div>
          </div>`;
        })
        .join("");

      const copyOpts = [
        `<option value="">Copy from…</option>`,
        `<option value="__live__">Active Terminal</option>`,
        ...state.looks.map((lk) => `<option value="look:${esc(lk.id)}">${esc(lk.name)}</option>`),
      ].join("");
      const isDefault = matched === "default";

      const badgeTxt = matched === "default" ? "Classic" : matched ? `Preset: ${matched}` : "Custom";
      return `<details class="prompt-card" data-role-drawer="${esc(kind)}"${isOpen ? " open" : ""}>
        <summary class="prompt-summary">
          <div class="prompt-title-group">
            <span class="prompt-title">${esc(title)}</span>
            <span class="prompt-badge" data-role-badge="${esc(kind)}">${esc(badgeTxt)}</span>
          </div>
          <span class="prompt-chevron">${isOpen ? "Hide ▴" : "Customize ▾"}</span>
        </summary>
        <div class="prompt-head">
          <div class="prompt-note">${noteHtml}</div>
          <div class="prompt-controls">
            <div class="pill-group">${presetBtns}</div>
            <select class="wb-sel" data-role-copy="${esc(kind)}" aria-label="Copy ${esc(title)} from another look">${copyOpts}</select>
            <button type="button" class="btn sm ghost" data-role-reset="${esc(kind)}"${isDefault ? " disabled" : ""} title="Revert to Classic defaults">Reset</button>
          </div>
        </div>
        <div class="prompt-grid">${segRows}</div>
      </details>`;
    };

    const promptCardHtml = buildRoleDrawerHtml({
      kind: "prompt",
      title: "Starship Prompt Colors",
      noteHtml: "Updates <code>~/.config/dot/starship.toml</code>. Bundled with your palette when you Apply or Save Look.",
      isOpen: state.promptOpen,
    });

    const dircolorsCardHtml = buildRoleDrawerHtml({
      kind: "dircolors",
      title: "File & Directory Colors (LS_COLORS / eza)",
      noteHtml: "Updates <code>~/.config/dot/dircolors.sh</code> for <code>ls</code> &amp; <code>eza</code>. Bundled when you Apply or Save Look.",
      isOpen: state.dircolorsOpen,
    });

    const auditStatus = lints.length === 0 ? "No palette warnings" : `${lints.length} contrast note(s)`;
    stage.innerHTML =
      renderWorkbench({
        pal,
        bgOverride: adjBg,
        title: snap.look ? `${snap.look.name} — Ghostty` : `${pal.name} — Ghostty`,
        rightHtml: `<span class="wb-sub" id="shell-wb-sub">bg ${esc(adjBg)}</span>`,
        extraClass: "shell-wb",
        bodyHtml: `<pre class="term-pre" id="shell-term-pre" style="color:${pal.fg};background:${adjBg};">${renderShellLines({
          bgPal: pal,
          ansiArr: a,
          promptPal: pal,
          promptRoles: snap.prompt,
          dircolorRoles: snap.dircolors,
          scheme,
          compact: false,
        })}</pre>`,
      }) +
      termBgCardHtml +
      promptCardHtml +
      dircolorsCardHtml +
      `<details class="audit-drawer" id="audit-drawer"${state.auditOpen ? " open" : ""}>
        <summary><span>Palette Details &amp; Contrast Audit</span><span>${esc(auditStatus)} ▾</span></summary>
        <div class="audit-body">
          <div class="ansi-grid">${chips}</div>
          <div class="lint-note">${
            lints.length === 0
              ? "All checked ANSI slots meet readability thresholds against " + esc(pal.bg) + "."
              : lints.map((i) => esc(i.message)).join(" · ")
          }</div>
        </div>
      </details>`;

    const closeColorMenus = (restoreFocus) => {
      if (!state.openColorMenu) return;
      const prevKey = state.openColorMenu;
      state.openColorMenu = null;
      const menu = stage.querySelector(`[data-pmenu="${prevKey}"]`);
      const trig = stage.querySelector(`[data-ptrig="${prevKey}"]`);
      if (menu) menu.hidden = true;
      if (trig) {
        trig.setAttribute("aria-expanded", "false");
        if (restoreFocus) trig.focus();
      }
    };

    const detachLookIfDiverged = () => {
      if (!state.termSelectedLookId) return;
      const lk = getLookById(state.termSelectedLookId);
      if (!lk) {
        state.termSelectedLookId = null;
        return;
      }
      const same =
        lk.palette === pal.id &&
        (lk.bgShift || 0) === state.termBgDraft &&
        rolesEqual(lk.prompt, state.promptDraft, PROMPT_META.segments) &&
        rolesEqual(lk.dircolors, state.dircolorsDraft, DIRCOLOR_META.segments);
      if (!same) state.termSelectedLookId = null;
    };

    const syncTerminalInPlace = (kind) => {
      detachLookIfDiverged();
      const curSnap = currentTerminalSnapshot();
      const nextBg = adjustTerminalBg(curSnap.pal.bg, curSnap.bgShift);
      const wb = stage.querySelector(".shell-wb");
      if (wb) wb.style.background = nextBg;
      const termPre = document.getElementById("shell-term-pre");
      if (termPre) {
        termPre.style.background = nextBg;
        termPre.innerHTML = renderShellLines({
          bgPal: curSnap.pal,
          ansiArr: curSnap.pal.ansi,
          promptPal: curSnap.pal,
          promptRoles: curSnap.prompt,
          dircolorRoles: curSnap.dircolors,
          scheme,
          compact: false,
        });
      }
      const wbSub = document.getElementById("shell-wb-sub");
      if (wbSub) wbSub.textContent = `bg ${nextBg}`;
      stage.querySelectorAll('[data-ansi-chip="1"]').forEach((c) => {
        c.style.background = nextBg;
      });
      const sumSw = document.getElementById("tbg-sum-swatch");
      if (sumSw) {
        sumSw.style.background = nextBg;
        sumSw.title = nextBg;
      }
      const curSw = document.getElementById("tbg-cur-swatch");
      if (curSw) {
        curSw.style.background = nextBg;
        curSw.title = nextBg;
      }
      const curHex = document.getElementById("tbg-cur-hex");
      if (curHex) curHex.textContent = nextBg;
      const curPct = document.getElementById("tbg-cur-pct");
      if (curPct) curPct.textContent = `(${formatShiftLabel(curSnap.bgShift)})`;
      const tbgBadge = document.getElementById("tbg-badge");
      if (tbgBadge) tbgBadge.textContent = `${formatShiftLabel(curSnap.bgShift)} · ${nextBg}`;
      const slider = document.getElementById("tbg-slider");
      if (slider && Number(slider.value) !== curSnap.bgShift) slider.value = String(curSnap.bgShift);
      const rstBtn = document.getElementById("btn-tbg-reset");
      if (rstBtn) rstBtn.disabled = curSnap.bgShift === 0;

      if (kind) {
        const meta = roleGroupMeta(kind);
        const draft = roleGroupDraft(kind);
        const nowPreset = matchingRolePreset(kind);
        const badge = stage.querySelector(`[data-role-badge="${kind}"]`);
        if (badge) badge.textContent = nowPreset === "default" ? "Classic" : nowPreset ? `Preset: ${nowPreset}` : "Custom";
        stage.querySelectorAll(`[data-role-preset^="${kind}:"]`).forEach((b) => {
          b.classList.toggle("active", b.dataset.rolePreset.split(":")[1] === nowPreset);
        });
        const rstRoleBtn = stage.querySelector(`[data-role-reset="${kind}"]`);
        if (rstRoleBtn) rstRoleBtn.disabled = nowPreset === "default";
        for (const seg of meta.segments || []) {
          const key = `${kind}:${seg.id}`;
          const parsed = parsePromptStyle(draft[seg.id] || meta.defaults[seg.id]);
          const hx = (curSnap.pal.promptTokens && curSnap.pal.promptTokens[parsed.token]) || curSnap.pal.fg;
          const sw = stage.querySelector(`[data-pswatch="${key}"]`);
          if (sw) {
            sw.style.background = hx;
            sw.title = hx;
          }
          const lbl = stage.querySelector(`[data-plbl="${key}"]`);
          if (lbl) lbl.textContent = tokenLabel(parsed.token);
          const menu = stage.querySelector(`[data-pmenu="${key}"]`);
          if (menu) {
            menu.querySelectorAll("[data-popt-tok]").forEach((optBtn) => {
              const isSel = optBtn.dataset.poptTok === parsed.token;
              optBtn.classList.toggle("selected", isSel);
              optBtn.setAttribute("aria-selected", String(isSel));
              const chk = optBtn.querySelector(".color-opt-chk");
              if (chk) chk.textContent = isSel ? "✓" : "";
            });
          }
          const bBtn = stage.querySelector(`[data-pbold="${key}"]`);
          if (bBtn) {
            bBtn.classList.toggle("active", parsed.bold);
            bBtn.setAttribute("aria-pressed", String(parsed.bold));
          }
        }
      }
      patchTopBar();
      patchDock();
    };

    const tbgDrawer = document.getElementById("tbg-drawer");
    tbgDrawer?.addEventListener("toggle", () => {
      state.termBgOpen = tbgDrawer.open;
      const chev = tbgDrawer.querySelector(".prompt-chevron");
      if (chev) chev.textContent = tbgDrawer.open ? "Hide ▴" : "Adjust ▾";
    });
    document.getElementById("tbg-slider")?.addEventListener("input", (ev) => {
      state.termBgDraft = Number(ev.target.value) || 0;
      syncTerminalInPlace(null);
    });
    document.getElementById("btn-tbg-reset")?.addEventListener("click", () => {
      state.termBgDraft = 0;
      syncTerminalInPlace(null);
    });

    stage.querySelectorAll("[data-role-drawer]").forEach((drEl) => {
      drEl.addEventListener("toggle", () => {
        const kind = drEl.dataset.roleDrawer;
        if (kind === "prompt") state.promptOpen = drEl.open;
        else if (kind === "dircolors") state.dircolorsOpen = drEl.open;
        if (!drEl.open) closeColorMenus(false);
        const chev = drEl.querySelector(".prompt-chevron");
        if (chev) chev.textContent = drEl.open ? "Hide ▴" : "Customize ▾";
      });
    });
    const drawer = document.getElementById("audit-drawer");
    drawer?.addEventListener("toggle", () => {
      state.auditOpen = drawer.open;
    });
    stage.querySelectorAll("[data-ptrig]").forEach((trig) => {
      trig.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const key = trig.dataset.ptrig;
        const wasOpen = state.openColorMenu === key;
        closeColorMenus(false);
        if (wasOpen) return;
        const menu = stage.querySelector(`[data-pmenu="${key}"]`);
        if (!menu) return;
        const rect = trig.getBoundingClientRect();
        menu.classList.toggle("flip-up", window.innerHeight - rect.bottom < 275);
        menu.hidden = false;
        trig.setAttribute("aria-expanded", "true");
        state.openColorMenu = key;
        (menu.querySelector(".color-opt.selected") || menu.querySelector(".color-opt"))?.focus();
      });
    });
    stage.querySelectorAll("[data-popt-key]").forEach((optBtn) => {
      optBtn.addEventListener("click", () => {
        const [kind, segId] = optBtn.dataset.poptKey.split(":");
        const tokId = optBtn.dataset.poptTok;
        const meta = roleGroupMeta(kind);
        const draft = roleGroupDraft(kind);
        const prev = parsePromptStyle(draft[segId] || meta.defaults[segId]);
        draft[segId] = formatPromptStyle({ ...prev, token: tokId });
        syncTerminalInPlace(kind);
        closeColorMenus(true);
      });
    });
    stage.querySelectorAll("[data-pbold]").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeColorMenus(false);
        const [kind, segId] = btn.dataset.pbold.split(":");
        const meta = roleGroupMeta(kind);
        const draft = roleGroupDraft(kind);
        const prev = parsePromptStyle(draft[segId] || meta.defaults[segId]);
        draft[segId] = formatPromptStyle({ ...prev, bold: !prev.bold });
        syncTerminalInPlace(kind);
      });
    });
    stage.querySelectorAll("[data-role-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeColorMenus(false);
        const [kind, prId] = btn.dataset.rolePreset.split(":");
        const meta = roleGroupMeta(kind);
        const pr = (meta.presets || []).find((p) => p.id === prId);
        if (!pr) return;
        const next = { ...meta.defaults, ...pr.roles };
        if (kind === "dircolors") state.dircolorsDraft = next;
        else state.promptDraft = next;
        syncTerminalInPlace(kind);
      });
    });
    stage.querySelectorAll("[data-role-copy]").forEach((sel) => {
      sel.addEventListener("change", () => {
        const val = sel.value;
        sel.value = "";
        if (!val) return;
        closeColorMenus(false);
        const kind = sel.dataset.roleCopy;
        const meta = roleGroupMeta(kind);
        let srcRoles = null;
        if (val === "__live__") {
          srcRoles = kind === "dircolors" ? state.dircolorsSaved : state.promptSaved;
        } else if (val.startsWith("look:")) {
          const lk = getLookById(val.slice(5));
          if (lk) srcRoles = kind === "dircolors" ? lk.dircolors : lk.prompt;
        }
        if (!srcRoles) return;
        const next = { ...meta.defaults, ...srcRoles };
        if (kind === "dircolors") state.dircolorsDraft = next;
        else state.promptDraft = next;
        syncTerminalInPlace(kind);
      });
    });
    stage.querySelectorAll("[data-role-reset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeColorMenus(false);
        const kind = btn.dataset.roleReset;
        const meta = roleGroupMeta(kind);
        const next = { ...meta.defaults };
        if (kind === "dircolors") state.dircolorsDraft = next;
        else state.promptDraft = next;
        syncTerminalInPlace(kind);
      });
    });

    stage.scrollTop = prevStageScroll;
  }

  function renderEditorsStage(stage, prevStageScroll, prevCodeScroll) {
    const pal = displayEditorPalette();
    const lang = CODE_LANGS[state.langIdx] || CODE_LANGS[0];
    const palB =
      state.editorCompareIdx >= 0 && state.editorCompareIdx < DATA.palettes.length
        ? DATA.palettes[state.editorCompareIdx]
        : null;
    const scheme = (DATA.shellSchemes && DATA.shellSchemes[0]) || { roles: {} };
    const engines = enginesForLang(lang.id);
    const fname = SAMPLE_FILES[lang.id] || `${lang.id}.txt`;

    if (palB) {
      const eng = activeEngine(lang.id) || engines[0];
      stage.innerHTML = `<div class="split-grid">
        ${renderWorkbench({
          pal,
          title: `${pal.name} — ${fname}`,
          rightHtml: `<span class="wb-sub">${esc(eng.label)}</span>`,
          bodyHtml: `<pre class="code-pre" style="color:${pal.fg};" data-sync-scroll="1">${renderCodeLines(eng.lines, pal)}</pre>`,
        })}
        ${renderWorkbench({
          pal: palB,
          title: `${palB.name} — ${fname}`,
          rightHtml: `<span class="wb-sub">${esc(eng.label)}</span>`,
          bodyHtml: `<pre class="code-pre" style="color:${palB.fg};" data-sync-scroll="1">${renderCodeLines(eng.lines, palB)}</pre>`,
        })}
      </div>`;
      bindSyncScroll(stage);
      stage.scrollTop = prevStageScroll;
      return;
    }

    const engineOptionsHtml =
      engines
        .map((e) => {
          const sel = (state.engineMode === "hero" && e === engines[0]) || state.engineMode === e.id;
          return `<option value="${esc(e.id)}"${sel ? " selected" : ""}>${esc(e.label)}</option>`;
        })
        .join("") + `<option value="all"${state.engineMode === "all" ? " selected" : ""}>All Engines</option>`;

    if (state.engineMode === "all") {
      stage.innerHTML = `<div class="split-grid">
        ${engines
          .map((e, idx) =>
            renderWorkbench({
              pal,
              title: `${e.label} — ${fname}`,
              rightHtml:
                idx === 0
                  ? `<select class="wb-sel" id="stage-engine-sel" aria-label="Syntax engine">${engineOptionsHtml}</select>`
                  : `<span class="wb-sub">${esc(e.badge)}</span>`,
              bodyHtml: `<pre class="code-pre compact" style="color:${pal.fg};">${renderCodeLines(e.lines, pal)}</pre>`,
              extraClass: engines.length % 2 === 1 && idx === engines.length - 1 ? "span2" : "",
            })
          )
          .join("")}
      </div>`;
      document.getElementById("stage-engine-sel")?.addEventListener("change", (ev) => {
        state.engineMode = ev.target.value;
        renderStage();
      });
      stage.scrollTop = prevStageScroll;
      return;
    }

    // Unified Hero IDE Workbench: code editor + docked embedded terminal previewing your active Terminal Look
    const eng = activeEngine(lang.id) || engines[0];
    const termPal = liveTerminalPalette();
    const heroTermBg = adjustTerminalBg(pal.bg, state.termBgSaved);
    const activeLk = state.activeLookId ? getLookById(state.activeLookId) : null;
    const termCaption = activeLk
      ? `Integrated Terminal · ${activeLk.name} (${termPal.name})`
      : `Integrated Terminal · ${termPal.name}`;

    stage.innerHTML = renderWorkbench({
      pal,
      title: fname,
      rightHtml: `<select class="wb-sel" id="stage-engine-sel" aria-label="Syntax engine">${engineOptionsHtml}</select>`,
      extraClass: "hero-wb",
      bodyHtml: `<pre class="code-pre" style="color:${pal.fg};">${renderCodeLines(eng.lines, pal)}</pre>
        <div class="wb-term-head" style="background:${pal.bg_surface};color:${pal.fg_muted};border-color:${pal.border};">
          <span>${esc(termCaption)}</span>
          <button type="button" class="wb-term-toggle" id="btn-jump-terminal">Edit in Terminal →</button>
        </div>
        <pre class="term-pre" style="color:${pal.fg};background:${heroTermBg};">${renderShellLines({
          bgPal: pal,
          ansiArr: termPal.ansi,
          promptPal: termPal,
          promptRoles: state.promptSaved,
          dircolorRoles: state.dircolorsSaved,
          scheme,
          compact: true,
        })}</pre>`,
    });

    const newCodeEl = stage.querySelector(".code-pre");
    if (newCodeEl) newCodeEl.scrollTop = prevCodeScroll;

    document.getElementById("stage-engine-sel")?.addEventListener("change", (ev) => {
      state.engineMode = ev.target.value;
      renderStage();
    });
    document.getElementById("btn-jump-terminal")?.addEventListener("click", () => switchWorkspace("terminal"));
  }

  function renderStage() {
    const stage = document.getElementById("stage");
    const prevStageScroll = stage.scrollTop;
    const prevCodeEl = stage.querySelector(".code-pre");
    const prevCodeScroll = prevCodeEl ? prevCodeEl.scrollTop : 0;
    if (state.workspace === "terminal") {
      renderTerminalStage(stage, prevStageScroll);
    } else {
      renderEditorsStage(stage, prevStageScroll, prevCodeScroll);
    }
  }

  // ─── Bottom Action Dock & Popovers ────────────────────────────────────────

  function patchToast() {
    const toastEl = document.getElementById("dock-toast");
    const pillsEl = document.getElementById("dock-pills");
    if (state.toast) {
      toastEl.hidden = false;
      toastEl.textContent = state.toast.msg;
      toastEl.className = "dock-toast" + (state.toast.isErr ? " err" : "");
      pillsEl.hidden = true;
    } else {
      toastEl.hidden = true;
      pillsEl.hidden = false;
    }
  }

  function showToast(msg, isErr) {
    state.toast = { msg, isErr: !!isErr };
    patchToast();
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      state.toast = null;
      patchToast();
    }, 4500);
  }

  function patchDock() {
    const dock = document.getElementById("dock");
    dock.classList.toggle("peeking", state.peekingActive && !isComparing());
    const pillsEl = document.getElementById("dock-pills");
    const actionsEl = document.getElementById("dock-actions");
    const popEl = document.getElementById("apps-popover");
    const savePopEl = document.getElementById("save-look-popover");
    const mod = modKeyLabel();

    if (state.connectionState === "static") {
      pillsEl.innerHTML = `<span class="dock-pill">Read-only gallery</span><span>Run <code>theme studio</code> to apply &amp; save looks.</span>`;
      actionsEl.innerHTML = `<span class="wb-sub"><kbd>C</kbd> compare · <kbd>T</kbd> switch workspace</span>`;
      popEl.hidden = true;
      savePopEl.hidden = true;
      patchToast();
      return;
    }

    if (state.connectionState === "closed") {
      pillsEl.innerHTML = `<span class="dock-pill">Studio closed</span><span>Read-only preview — your applied themes are saved.</span>`;
      actionsEl.innerHTML = "";
      popEl.hidden = true;
      savePopEl.hidden = true;
      patchToast();
      return;
    }

    if (state.connectionState === "lost") {
      pillsEl.innerHTML = `<span class="dock-pill pin">Disconnected</span><span>Could not reach local Theme Studio.</span>`;
      actionsEl.innerHTML = `<button type="button" class="btn primary" id="dock-reconnect">Reconnect</button>`;
      document.getElementById("dock-reconnect")?.addEventListener("click", () => reconnectStudio());
      popEl.hidden = true;
      savePopEl.hidden = true;
      patchToast();
      return;
    }

    const st = state.studio || { main: "", exceptions: {}, perApp: {}, perAppSource: {}, installed: {}, inactive: {}, historyCount: 0 };
    const histN = st.historyCount || 0;
    const eligible = canMutateSelected();

    if (state.workspace === "editors") {
      savePopEl.hidden = true;
      state.savePopoverOpen = false;
      const pal = DATA.palettes[state.editorThemeIdx] || DATA.palettes[0];
      const isMain = st.main === pal.id;
      const editorApps = (DATA.studio.apps || []).filter(
        (a) => EDITOR_APPS.includes(a) && (!st.installed || st.installed[a] !== false)
      );
      const editorExcCount = editorApps.filter((a) => st.exceptions && st.exceptions[a]).length;
      const termPinned = Boolean(st.exceptions && (st.exceptions.ghostty || st.exceptions.shell));
      const activeLk = state.activeLookId ? getLookById(state.activeLookId) : null;
      const termBadgeTxt = activeLk ? activeLk.name : displayName(liveTerminalPaletteId());

      pillsEl.innerHTML =
        `<button type="button" class="dock-pill live" id="pill-jump-main" title="Jump to active Main theme">Editors: ${esc(displayName(st.main))}</button>` +
        `<button type="button" class="dock-pill" id="pill-jump-term" title="Open Terminal workspace">Terminal: ${esc(termBadgeTxt)} →</button>`;
      document.getElementById("pill-jump-main")?.addEventListener("click", () => {
        const mIdx = activeMainIdx();
        if (mIdx >= 0) selectRailKey(`pal:${DATA.palettes[mIdx].id}`);
      });
      document.getElementById("pill-jump-term")?.addEventListener("click", () => switchWorkspace("terminal"));

      if (actionsEl.dataset.mode !== "editors") {
        actionsEl.dataset.mode = "editors";
        actionsEl.innerHTML = `
          <button type="button" class="btn primary" id="btn-apply-main"></button>
          <button type="button" class="btn" id="btn-apps-menu" aria-haspopup="dialog"></button>
          <button type="button" class="btn ghost" id="btn-undo"></button>
          <button type="button" class="btn ghost" id="btn-done" title="Stop local Studio server (keeps applied themes)">Done</button>
        `;
        document.getElementById("btn-apply-main").addEventListener("click", () => {
          if (!canMutateSelected()) return;
          sendMutation("/api/apply", { palette: DATA.palettes[state.editorThemeIdx].id, scope: "main" });
        });
        document.getElementById("btn-apps-menu").addEventListener("click", () => {
          state.popoverOpen = !state.popoverOpen;
          patchDock();
          if (state.popoverOpen) document.getElementById("close-pop")?.focus();
        });
        document.getElementById("btn-undo").addEventListener("click", () => sendMutation("/api/undo", {}));
        document.getElementById("btn-done").addEventListener("click", () => shutdownStudio());
      }

      const applyBtn = document.getElementById("btn-apply-main");
      const appsBtn = document.getElementById("btn-apps-menu");
      const undoBtn = document.getElementById("btn-undo");
      const doneBtn = document.getElementById("btn-done");

      applyBtn.disabled = !eligible || isMain;
      applyBtn.textContent = isMain
        ? termPinned
          ? "✓ Active Editors"
          : "✓ Active Main"
        : termPinned
        ? `Apply to Editors`
        : `Apply ${pal.name}`;
      applyBtn.title = isMain
        ? "Already your active Main theme"
        : `Set ${pal.name} for editors (${mod}↵)`;

      appsBtn.disabled = !eligible;
      appsBtn.textContent = editorExcCount ? `Apps (${editorExcCount}) ▾` : "Apps ▾";
      appsBtn.setAttribute("aria-expanded", String(state.popoverOpen));

      undoBtn.disabled = state.busy || !histN;
      undoBtn.textContent = histN ? `Undo (${histN})` : "Undo";
      undoBtn.title = `Undo last change (${mod}Z or U)`;
      doneBtn.disabled = state.busy;

      if (!state.popoverOpen) {
        popEl.hidden = true;
      } else if (state.busy && !popEl.hidden && popEl.children.length > 0) {
        popEl.querySelectorAll("button").forEach((b) => {
          b.disabled = true;
        });
      } else {
        const activeEl = document.activeElement;
        const focusKey =
          activeEl && popEl.contains(activeEl) && activeEl.dataset
            ? { scope: activeEl.dataset.scope, action: activeEl.dataset.action, id: activeEl.id }
            : null;
        const inactiveMap = st.inactive || {};
        popEl.hidden = false;
        popEl.innerHTML = `
          <div class="popover-head">
            <span>Apply "${esc(pal.name)}" to specific editors</span>
            <button type="button" class="btn sm ghost" id="close-pop">Close</button>
          </div>
          ${editorApps
            .map((a) => {
              const cur = st.perApp[a] || st.main;
              const src = st.perAppSource[a] || "main";
              const inact = inactiveMap[a];
              const stateLbl =
                src === "unmanaged"
                  ? "App default (unmanaged)"
                  : src === "exception"
                  ? `Pinned: ${displayName(cur)}`
                  : `Editors Main (${displayName(cur)})`;
              const pinnedHere = src === "exception" && cur === pal.id;
              return `<div class="pop-row">
                <div>
                  <div class="pop-app">${esc(APP_LABELS[a] || a)}${inact ? ` <span class="pop-warn" title="${esc(inact)}">· Needs setup</span>` : ""}</div>
                  <div class="pop-state">${esc(stateLbl)}</div>
                </div>
                <div class="pop-btns">
                  <button type="button" class="btn sm" data-scope="${a}" data-action="pin"${!eligible || pinnedHere ? " disabled" : ""}>Pin</button>
                  <button type="button" class="btn sm ghost" data-scope="${a}" data-action="follow"${!eligible || src === "main" ? " disabled" : ""}>Follow</button>
                  <button type="button" class="btn sm ghost" data-scope="${a}" data-action="default"${!eligible || src === "unmanaged" ? " disabled" : ""} title="Stop managing this app">Default</button>
                </div>
              </div>`;
            })
            .join("")}
          <div class="pop-foot">
            <span>Ghostty &amp; Shell are bundled in the Terminal workspace</span>
            <button type="button" class="btn sm ghost" id="pop-go-terminal">Open Terminal →</button>
          </div>
        `;
        document.getElementById("pop-go-terminal")?.addEventListener("click", () => switchWorkspace("terminal"));
        if (focusKey) {
          let target = null;
          if (focusKey.scope && focusKey.action) {
            target = popEl.querySelector(`[data-scope="${focusKey.scope}"][data-action="${focusKey.action}"]`);
          } else if (focusKey.id) {
            target = document.getElementById(focusKey.id);
          }
          if (target && !target.disabled) target.focus();
          else document.getElementById("close-pop")?.focus();
        }
      }
      patchToast();
      return;
    }

    // Terminal workspace dock
    popEl.hidden = true;
    state.popoverOpen = false;
    const snap = currentTerminalSnapshot();
    const dirty = !terminalDraftMatchesLive();
    const activeLk = state.activeLookId ? getLookById(state.activeLookId) : null;
    const activeTermLbl = activeLk ? activeLk.name : displayName(liveTerminalPaletteId());

    pillsEl.innerHTML =
      `<button type="button" class="dock-pill live" id="pill-jump-active-term" title="Jump to your active live Terminal Look">Active: ${esc(activeTermLbl)}</button>` +
      (dirty ? `<span class="dock-pill pin">Unsaved changes</span>` : "");
    document.getElementById("pill-jump-active-term")?.addEventListener("click", () => {
      loadLiveTerminalIntoDraft();
      render();
    });

    if (actionsEl.dataset.mode !== "terminal") {
      actionsEl.dataset.mode = "terminal";
      actionsEl.innerHTML = `
        <button type="button" class="btn ghost" id="btn-term-discard"></button>
        <button type="button" class="btn" id="btn-save-look" aria-haspopup="dialog">Save Look…</button>
        <button type="button" class="btn primary" id="btn-apply-term"></button>
        <button type="button" class="btn ghost" id="btn-undo"></button>
        <button type="button" class="btn ghost" id="btn-done" title="Stop local Studio server (keeps applied themes)">Done</button>
      `;
      document.getElementById("btn-term-discard").addEventListener("click", () => {
        loadLiveTerminalIntoDraft();
        render();
      });
      document.getElementById("btn-save-look").addEventListener("click", () => {
        state.savePopoverOpen = !state.savePopoverOpen;
        patchDock();
        if (state.savePopoverOpen) {
          const inp = document.getElementById("save-look-name");
          inp?.focus();
          inp?.select();
        }
      });
      document.getElementById("btn-apply-term").addEventListener("click", () => {
        if (!canMutateSelected() || terminalDraftMatchesLive()) return;
        const p = DATA.palettes[state.termPaletteIdx];
        sendMutation("/api/terminal", {
          palette: p.id,
          bgShift: state.termBgDraft,
          prompt: { ...state.promptDraft },
          dircolors: { ...state.dircolorsDraft },
          lookId: state.termSelectedLookId || null,
        });
      });
      document.getElementById("btn-undo").addEventListener("click", () => sendMutation("/api/undo", {}));
      document.getElementById("btn-done").addEventListener("click", () => shutdownStudio());
    }

    const discBtn = document.getElementById("btn-term-discard");
    const saveBtn = document.getElementById("btn-save-look");
    const applyBtn = document.getElementById("btn-apply-term");
    const undoBtn = document.getElementById("btn-undo");
    const doneBtn = document.getElementById("btn-done");

    discBtn.hidden = !dirty;
    discBtn.disabled = state.busy;
    discBtn.textContent = "Discard";

    saveBtn.disabled = !eligible;
    saveBtn.setAttribute("aria-expanded", String(state.savePopoverOpen));

    applyBtn.disabled = !eligible || !dirty;
    applyBtn.textContent = dirty
      ? snap.look
        ? `Apply ${snap.look.name}`
        : "Apply to Terminal"
      : "✓ Active Terminal";
    applyBtn.title = dirty
      ? `Apply palette, background, prompt & file colors atomically (${mod}↵)`
      : "Matches your active live Terminal settings";

    undoBtn.disabled = state.busy || !histN;
    undoBtn.textContent = histN ? `Undo (${histN})` : "Undo";
    undoBtn.title = `Undo last change (${mod}Z or U)`;
    doneBtn.disabled = state.busy;

    if (!state.savePopoverOpen) {
      savePopEl.hidden = true;
    } else if (!savePopEl.hidden && document.activeElement && savePopEl.contains(document.activeElement)) {
      // Keep open save dialog input intact while user types
    } else {
      savePopEl.hidden = false;
      const defaultName = snap.look
        ? snap.look.name
        : snap.bgShift < 0
        ? `${snap.pal.name} Deep`
        : snap.pal.name;
      savePopEl.innerHTML = `
        <div class="popover-head">
          <span>Save Terminal Look</span>
          <button type="button" class="btn sm ghost" id="close-save-pop">Close</button>
        </div>
        <form class="save-form" id="save-look-form">
          <input type="text" class="save-input" id="save-look-name" value="${esc(defaultName)}" placeholder="e.g. Nosferatu Deep" maxlength="60" required />
          <div class="save-hint" id="save-look-hint">Saves palette + bg (${esc(formatShiftLabel(snap.bgShift))}) + Starship prompt + dircolors into ~/.config/dot/looks/.</div>
          <div class="save-actions">
            <button type="button" class="btn sm ghost" id="cancel-save-look">Cancel</button>
            <button type="submit" class="btn sm primary" id="confirm-save-look">Save &amp; Apply</button>
          </div>
        </form>
      `;
      const nameInp = document.getElementById("save-look-name");
      const hintEl = document.getElementById("save-look-hint");
      const updateHint = () => {
        const slug = slugifyName(nameInp.value);
        const existing = slug ? getLookById(slug) : null;
        if (!slug) {
          hintEl.textContent = "Enter a name using letters or numbers.";
        } else if (existing && existing.source === "private") {
          hintEl.textContent = `Updates existing private look '${slug}' and applies it.`;
        } else {
          hintEl.textContent = `Saves to ~/.config/dot/looks/${slug}.toml and applies it.`;
        }
      };
      updateHint();
      nameInp.addEventListener("input", updateHint);
      document.getElementById("close-save-pop")?.addEventListener("click", () => {
        state.savePopoverOpen = false;
        patchDock();
        saveBtn.focus();
      });
      document.getElementById("cancel-save-look")?.addEventListener("click", () => {
        state.savePopoverOpen = false;
        patchDock();
        saveBtn.focus();
      });
      document.getElementById("save-look-form")?.addEventListener("submit", (ev) => {
        ev.preventDefault();
        const nm = nameInp.value.trim();
        if (!nm) return;
        state.savePopoverOpen = false;
        const p = DATA.palettes[state.termPaletteIdx];
        sendMutation("/api/looks/save", {
          name: nm,
          palette: p.id,
          bgShift: state.termBgDraft,
          prompt: { ...state.promptDraft },
          dircolors: { ...state.dircolorsDraft },
          apply: true,
        });
      });
    }

    patchToast();
  }

  document.getElementById("apps-popover").addEventListener("click", (e) => {
    if (e.target.closest("#close-pop")) {
      state.popoverOpen = false;
      patchDock();
      document.getElementById("btn-apps-menu")?.focus();
      return;
    }
    const btn = e.target.closest("[data-scope][data-action]");
    if (!btn || btn.disabled) return;
    const scope = btn.dataset.scope;
    const act = btn.dataset.action;
    const curPal = DATA.palettes[state.editorThemeIdx];
    const palette = act === "pin" ? curPal.id : act;
    sendMutation("/api/apply", { palette, scope });
  });

  document.addEventListener("mousedown", (e) => {
    if (state.openColorMenu) {
      const wrap = document.querySelector(`[data-cpick="${CSS.escape(state.openColorMenu)}"]`);
      if (!wrap || !wrap.contains(e.target)) {
        const menu = document.querySelector(`[data-pmenu="${CSS.escape(state.openColorMenu)}"]`);
        const trig = document.querySelector(`[data-ptrig="${CSS.escape(state.openColorMenu)}"]`);
        if (menu) menu.hidden = true;
        if (trig) trig.setAttribute("aria-expanded", "false");
        state.openColorMenu = null;
      }
    }
    if (state.popoverOpen) {
      const pop = document.getElementById("apps-popover");
      const trigger = document.getElementById("btn-apps-menu");
      if (!pop.contains(e.target) && (!trigger || !trigger.contains(e.target))) {
        state.popoverOpen = false;
        patchDock();
      }
    }
    if (state.savePopoverOpen) {
      const spop = document.getElementById("save-look-popover");
      const trigger = document.getElementById("btn-save-look");
      if (!spop.contains(e.target) && (!trigger || !trigger.contains(e.target))) {
        state.savePopoverOpen = false;
        patchDock();
      }
    }
  });

  // ─── Live Server Mutations & Heartbeat ────────────────────────────────────

  async function sendMutation(endpoint, body) {
    if (state.connectionState !== "live" || state.busy) return;
    const mySeq = ++state.reqSeq;
    state.busy = true;
    state.reconnectFailed = false;
    patchDock();
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Dot-Token": DATA.studio.token },
        body: JSON.stringify(body || {}),
      });
      const json = await res.json();
      if (mySeq !== state.reqSeq) return;
      adoptState(json.state, {
        syncTerminal:
          endpoint === "/api/terminal" ||
          endpoint === "/api/looks/save" ||
          endpoint === "/api/undo" ||
          endpoint === "/api/prompt" ||
          endpoint === "/api/dircolors" ||
          endpoint === "/api/terminal-bg",
      });

      const attn = Array.isArray(json.attention) ? [...json.attention] : [];
      if (Array.isArray(json.warnings)) {
        for (const w of json.warnings) {
          attn.push({ app: "note", kind: "warn", detail: String(w) });
        }
      }
      if (!json.ok && json.error && !attn.length) {
        attn.push({ app: "studio", kind: "error", detail: json.error });
      }
      state.attention = attn;
      state.failedApps = Array.isArray(json.failedApps) ? json.failedApps : [];

      const hintSuffix =
        json.ok && Array.isArray(json.hints) && json.hints.length
          ? ` · Next: ${json.hints.join(", ")}`
          : "";
      showToast((json.message || json.error || "Done") + hintSuffix, !json.ok);
    } catch (_err) {
      if (mySeq !== state.reqSeq) return;
      state.connectionState = "lost";
      state.popoverOpen = false;
      state.savePopoverOpen = false;
    } finally {
      if (mySeq === state.reqSeq) {
        state.busy = false;
        render();
      }
    }
  }

  async function reconnectStudio() {
    const mySeq = ++state.reqSeq;
    try {
      const res = await fetch("/api/state", { headers: { "X-Dot-Token": DATA.studio.token } });
      if (!res.ok) throw new Error("status " + res.status);
      const json = await res.json();
      if (mySeq !== state.reqSeq) return;
      adoptState(json.state);
      state.connectionState = "live";
      state.reconnectFailed = false;
      showToast("Reconnected to Theme Studio", false);
      render();
    } catch (_err) {
      if (mySeq !== state.reqSeq) return;
      state.connectionState = "lost";
      state.reconnectFailed = true;
      render();
    }
  }

  async function refreshState() {
    if (state.connectionState !== "live" || state.busy) return;
    const mySeq = ++state.reqSeq;
    try {
      const res = await fetch("/api/state", { headers: { "X-Dot-Token": DATA.studio.token } });
      if (!res.ok) return;
      const json = await res.json();
      if (mySeq !== state.reqSeq || state.busy) return;
      adoptState(json.state);
      render();
    } catch (_err) {
      if (mySeq !== state.reqSeq) return;
      state.connectionState = "lost";
      state.popoverOpen = false;
      state.savePopoverOpen = false;
      render();
    }
  }

  async function shutdownStudio() {
    if (state.connectionState !== "live" || state.busy) return;
    state.busy = true;
    patchDock();
    try {
      const res = await fetch("/api/shutdown", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Dot-Token": DATA.studio.token },
        body: "{}",
      });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        showToast(j.error || "Could not stop Theme Studio", true);
        return;
      }
      state.connectionState = "closed";
      state.popoverOpen = false;
      state.savePopoverOpen = false;
    } catch (_err) {
      state.connectionState = "lost";
      state.popoverOpen = false;
      state.savePopoverOpen = false;
    } finally {
      state.busy = false;
      render();
    }
  }

  function render() {
    applyChromeTheme(displayChromePalette());
    patchRail();
    patchTopBar();
    patchAttention();
    renderStage();
    patchDock();
  }

  // ─── Event Listeners & Keyboard Craft ─────────────────────────────────────

  const searchInput = document.getElementById("theme-search");
  searchInput.addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    const vis = railItems();
    const sel = selectedRailKey();
    if (vis.length && !vis.some((it) => it.key === sel)) {
      selectRailKey(vis[0].key);
    } else {
      patchRail();
      patchDock();
    }
  });

  document.getElementById("compare-btn").addEventListener("click", () => {
    state.peekingActive = false;
    if (state.workspace === "editors") {
      if (state.editorCompareIdx >= 0) {
        state.editorCompareIdx = -1;
      } else if (DATA.palettes.length > 1) {
        const mIdx = activeMainIdx();
        state.editorCompareIdx =
          mIdx >= 0 && mIdx !== state.editorThemeIdx ? mIdx : (state.editorThemeIdx + 1) % DATA.palettes.length;
      }
    } else {
      if (state.termCompareKey) {
        state.termCompareKey = null;
      } else {
        const selK = selectedRailKey();
        const activeK = state.activeLookId ? `look:${state.activeLookId}` : `pal:${liveTerminalPaletteId()}`;
        if (activeK !== selK) {
          state.termCompareKey = activeK;
        } else {
          const all = [
            ...state.looks.map((lk) => `look:${lk.id}`),
            ...DATA.palettes.map((p) => `pal:${p.id}`),
          ].filter((k) => k !== selK);
          state.termCompareKey = all[0] || null;
        }
      }
    }
    render();
  });

  document.getElementById("compare-sel").addEventListener("change", (e) => {
    const val = e.target.value;
    if (state.workspace === "editors" && val.startsWith("palidx:")) {
      state.editorCompareIdx = Number(val.slice(7));
    } else {
      state.termCompareKey = val || null;
    }
    render();
  });

  window.addEventListener("keydown", (e) => {
    const target = e.target;
    const inSearch = target === searchInput;
    const inInput = target && (target.tagName === "INPUT" || target.tagName === "SELECT" || target.tagName === "TEXTAREA");
    const onInteractive = target && Boolean(target.closest("button, summary, a, select, input, textarea"));
    const onRailRow = target && Boolean(target.closest(".tbtn"));

    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey) {
      if (e.key.toLowerCase() === "z" && !inInput && state.connectionState === "live" && !e.repeat) {
        e.preventDefault();
        sendMutation("/api/undo", {});
        return;
      }
      if (e.key === "Enter" && canMutateSelected() && !e.repeat) {
        if (state.workspace === "editors") {
          const pal = DATA.palettes[state.editorThemeIdx];
          if (!state.studio || state.studio.main !== pal.id) {
            e.preventDefault();
            sendMutation("/api/apply", { palette: pal.id, scope: "main" });
          }
        } else if (!terminalDraftMatchesLive()) {
          e.preventDefault();
          const p = DATA.palettes[state.termPaletteIdx];
          sendMutation("/api/terminal", {
            palette: p.id,
            bgShift: state.termBgDraft,
            prompt: { ...state.promptDraft },
            dircolors: { ...state.dircolorsDraft },
            lookId: state.termSelectedLookId || null,
          });
        }
        return;
      }
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return;

    if (e.key === "Escape") {
      if (state.openColorMenu) {
        const key = state.openColorMenu;
        state.openColorMenu = null;
        const menu = document.querySelector(`[data-pmenu="${CSS.escape(key)}"]`);
        const trig = document.querySelector(`[data-ptrig="${CSS.escape(key)}"]`);
        if (menu) menu.hidden = true;
        if (trig) {
          trig.setAttribute("aria-expanded", "false");
          trig.focus();
        }
        return;
      }
      if (state.savePopoverOpen) {
        state.savePopoverOpen = false;
        patchDock();
        document.getElementById("btn-save-look")?.focus();
        return;
      }
      if (state.popoverOpen) {
        state.popoverOpen = false;
        patchDock();
        document.getElementById("btn-apps-menu")?.focus();
        return;
      }
      if (state.searchQuery) {
        searchInput.value = "";
        state.searchQuery = "";
        if (inSearch) searchInput.blur();
        patchRail();
        patchDock();
        return;
      }
      if (isComparing()) {
        state.editorCompareIdx = -1;
        state.termCompareKey = null;
        render();
        return;
      }
      if (inSearch) searchInput.blur();
      return;
    }

    if (state.openColorMenu) {
      const menu = document.querySelector(`[data-pmenu="${CSS.escape(state.openColorMenu)}"]`);
      if (menu && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
        e.preventDefault();
        const opts = Array.from(menu.querySelectorAll(".color-opt"));
        if (!opts.length) return;
        const idx = opts.indexOf(document.activeElement);
        const next = e.key === "ArrowDown" ? (idx + 1) % opts.length : (idx - 1 + opts.length) % opts.length;
        opts[next].focus();
      }
      return;
    }

    if (state.popoverOpen || state.savePopoverOpen) return;

    if (inSearch && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      const vis = railItems();
      if (!vis.length) return;
      const pos = vis.findIndex((it) => it.key === selectedRailKey());
      const next =
        e.key === "ArrowDown"
          ? vis[(pos + 1) % vis.length]
          : vis[(pos - 1 + vis.length) % vis.length];
      selectRailKey(next.key);
      return;
    }

    if (inInput) return;

    if (onInteractive && !onRailRow) {
      if (e.key === "Enter" || e.key === " ") return;
    }

    if (e.key === "/") {
      e.preventDefault();
      searchInput.focus();
      searchInput.select();
    } else if (e.key === "ArrowDown" || e.key === "j") {
      e.preventDefault();
      const vis = railItems();
      if (!vis.length) return;
      const pos = vis.findIndex((it) => it.key === selectedRailKey());
      const next = vis[(pos + 1) % vis.length];
      selectRailKey(next.key, { moveFocus: onRailRow });
    } else if (e.key === "ArrowUp" || e.key === "k") {
      e.preventDefault();
      const vis = railItems();
      if (!vis.length) return;
      const pos = vis.findIndex((it) => it.key === selectedRailKey());
      const next = vis[(pos - 1 + vis.length) % vis.length];
      selectRailKey(next.key, { moveFocus: onRailRow });
    } else if ((e.key === "ArrowRight" || e.key === "l") && state.workspace === "editors") {
      e.preventDefault();
      state.langIdx = (state.langIdx + 1) % CODE_LANGS.length;
      render();
    } else if ((e.key === "ArrowLeft" || e.key === "h") && state.workspace === "editors") {
      e.preventDefault();
      state.langIdx = (state.langIdx - 1 + CODE_LANGS.length) % CODE_LANGS.length;
      render();
    } else if ((e.key === "t" || e.key === "T") && !e.repeat) {
      switchWorkspace(state.workspace === "editors" ? "terminal" : "editors");
    } else if ((e.key === "c" || e.key === "C") && !e.repeat) {
      const btn = document.getElementById("compare-btn");
      if (btn && !btn.hidden) btn.click();
    } else if ((e.key === "e" || e.key === "E") && state.workspace === "editors" && !isComparing()) {
      state.engineMode = state.engineMode === "all" ? "hero" : "all";
      renderStage();
    } else if (e.key === " " && !e.repeat && !isComparing()) {
      const canPeek =
        state.workspace === "editors"
          ? activeMainIdx() >= 0 && activeMainIdx() !== state.editorThemeIdx
          : !terminalDraftMatchesLive();
      if (canPeek) {
        e.preventDefault();
        state.peekingActive = true;
        render();
      }
    } else if ((e.key === "u" || e.key === "U") && state.connectionState === "live" && !e.repeat) {
      sendMutation("/api/undo", {});
    }
  });

  window.addEventListener("keyup", (e) => {
    if (e.key === " " && state.peekingActive) {
      state.peekingActive = false;
      render();
    }
  });

  window.addEventListener("blur", () => {
    if (state.peekingActive) {
      state.peekingActive = false;
      render();
    }
  });

  window.addEventListener("focus", () => {
    if (state.connectionState === "live") refreshState();
  });

  if (state.connectionState === "live") {
    setInterval(() => {
      if (state.connectionState !== "live" || document.hidden) return;
      fetch("/api/ping", {
        method: "POST",
        headers: { "X-Dot-Token": DATA.studio.token },
      }).catch(() => {
        state.connectionState = "lost";
        state.popoverOpen = false;
        state.savePopoverOpen = false;
        render();
      });
    }, 60000);
  }

  initStaticControls();
  render();
  railList.querySelector(".tbtn.active")?.scrollIntoView({ block: "nearest" });
})();
