/* Theme Studio & Static Gallery client — dual Editors | Terminal Look Tree workspace, zero dependencies */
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
  const TERM_SUBVIEWS = ["overview", "theme", "surface", "prompt", "dircolors"];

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
  const SURFACE_META = DATA.surface || { segments: [], tokens: [], defaults: { fg: "default", cursor: "default", selection: "default" }, presets: [], roles: {}, overrides: {} };
  const PROMPT_META = DATA.prompt || { segments: [], tokens: [], defaults: {}, presets: [], roles: {}, overrides: {} };
  const DIRCOLOR_META = DATA.dircolors || { segments: [], tokens: [], defaults: {}, presets: [], roles: {}, overrides: {} };

  const VSCODE_CHROME = DATA.vscodeChrome || null;
  const IS_PUBLIC_ONLY = Boolean(DATA.studio && DATA.studio.publicOnly);

  const esc = (s) =>
    String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  function relLum(hex) {
    const h = String(hex || "#000000").replace(/^#/, "");
    if (h.length !== 6) return 0;
    const ch = [0, 2, 4].map((o) => {
      const v = parseInt(h.slice(o, o + 2), 16) / 255;
      return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
  }

  function wcagContrast(hexA, hexB) {
    const l1 = relLum(hexA);
    const l2 = relLum(hexB);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  }

  function computeAnsiAudit(ansiArr, bgHex) {
    const names = ["blk","red","grn","yel","blu","mag","cyn","wht","br-blk","br-red","br-grn","br-yel","br-blu","br-mag","br-cyn","br-wht"];
    const crs = [];
    const notes = [];
    for (let i = 0; i < 16; i++) {
      const hex = ansiArr[i] || "#000000";
      const cr = i === 0 ? 1.0 : wcagContrast(hex, bgHex);
      crs.push(cr);
      if (i === 8 && cr < 3.0) {
        notes.push(`c8 ${names[i]} (${hex}) ${cr.toFixed(1)}:1 < 3.0:1`);
      } else if (i > 0 && i !== 8 && cr < 4.5) {
        notes.push(`c${i} ${names[i]} (${hex}) ${cr.toFixed(1)}:1 < 4.5:1`);
      }
    }
    return { names, crs, notes };
  }

  function displayName(pid) {
    if (pid === "default") return "App default";
    const p = PALETTE_BY_ID.get(pid);
    return p ? p.name : pid;
  }

  function tokenLabel(tokenId) {
    if (tokenId === "default") return "Theme default";
    const found = (PROMPT_META.tokens || []).find((t) => t.id === tokenId);
    return found ? found.label : tokenId;
  }

  function resolveSurfaceColors(pal, bgShift, surfaceRoles) {
    const sf = surfaceRoles || SURFACE_META.defaults || { fg: "default", cursor: "default", selection: "default" };
    const pick = (slot) => {
      const tok = sf[slot] || "default";
      if (tok === "default") return pal[slot];
      return (pal.promptTokens && pal.promptTokens[tok]) || pal[slot];
    };
    return {
      bg: adjustTerminalBg(pal.bg, bgShift),
      fg: pick("fg"),
      cursor: pick("cursor"),
      selection: pick("selection"),
    };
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
  const initSurface = Object.assign(
    {},
    SURFACE_META.defaults || { fg: "default", cursor: "default", selection: "default" },
    (initStudio && initStudio.surface) || SURFACE_META.roles || {}
  );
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

  const initValidLookId = initLookId && initLooks.some((l) => l.id === initLookId) ? initLookId : null;

  const state = {
    workspace: window.location.hash === "#terminal" ? "terminal" : "editors",
    // Editors workspace
    editorThemeIdx: Math.max(0, DATA.palettes.findIndex((p) => p.id === DATA.initialTheme)),
    langIdx: 0,
    engineMode: "hero",
    editorCompareIdx: -1,
    // Terminal workspace (Look Tree)
    looks: initLooks,
    activeLookId: initValidLookId,
    // Which Look node is expanded/selected in the rail ("__draft__" for unsaved current/new look, or a look.id)
    termNodeId: initValidLookId || "__draft__",
    termIsNewDraft: false,
    termSubView: "overview", // "overview" | "palette" | "prompt" | "dircolors"
    termPaletteIdx: findInitialTerminalPalIdx(),
    termCompareLookId: null, // look.id | "__live__" | null
    termBgSaved: initBgShift,
    termBgDraft: initBgShift,
    surfaceSaved: { ...initSurface },
    surfaceDraft: { ...initSurface },
    promptSaved: { ...initPrompt },
    promptDraft: { ...initPrompt },
    dircolorsSaved: { ...initDircolors },
    dircolorsDraft: { ...initDircolors },
    surfaceImportedFrom: null,
    promptImportedFrom: null,
    dircolorsImportedFrom: null,
    auditOpen: false,
    // Shared UI & server state
    searchQuery: "",
    peekingActive: false,
    popoverOpen: false,
    savePopoverOpen: false,
    openColorMenu: null,
    openImportMenu: null, // "prompt" | "dircolors" | null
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

  function roleGroupMeta(kind) {
    return kind === "dircolors" ? DIRCOLOR_META : PROMPT_META;
  }

  function roleGroupDraft(kind) {
    return kind === "dircolors" ? state.dircolorsDraft : state.promptDraft;
  }

  function matchingPresetFor(kind, rolesObj) {
    const meta = roleGroupMeta(kind);
    for (const pr of meta.presets || []) {
      if (rolesEqual(rolesObj, pr.roles, meta.segments)) return pr;
    }
    return null;
  }

  function surfaceEqual(bgA, sfA, bgB, sfB) {
    if ((bgA || 0) !== (bgB || 0)) return false;
    return rolesEqual(sfA || SURFACE_META.defaults, sfB || SURFACE_META.defaults, SURFACE_META.segments);
  }

  function matchingSurfacePreset(bgShift, sfRoles) {
    for (const pr of SURFACE_META.presets || []) {
      if (surfaceEqual(bgShift, sfRoles, pr.bgShift || 0, pr.roles || SURFACE_META.defaults)) return pr;
    }
    return null;
  }

  function surfaceRecipeLabel(bgShift, sfRoles, ownerLookName, importedFrom) {
    const pr = matchingSurfacePreset(bgShift, sfRoles);
    if (pr) return pr.label;
    if (importedFrom) return importedFrom;
    if (ownerLookName) {
      const owner = state.looks.find((lk) => lk.name === ownerLookName);
      if (owner && surfaceEqual(bgShift, sfRoles, owner.bgShift || 0, owner.surface || SURFACE_META.defaults)) {
        return owner.name;
      }
    }
    for (const lk of state.looks) {
      if (surfaceEqual(bgShift, sfRoles, lk.bgShift || 0, lk.surface || SURFACE_META.defaults)) {
        return lk.name;
      }
    }
    const parts = [];
    if (bgShift) parts.push(`${bgShift > 0 ? "+" : ""}${bgShift}% bg`);
    const customSlots = (SURFACE_META.segments || []).filter((s) => (sfRoles[s.id] || "default") !== "default");
    if (customSlots.length) parts.push(customSlots.map((s) => s.id).join("/"));
    return parts.length ? parts.join(" · ") : "Custom";
  }

  function lookMatchesDraft(lk) {
    if (!lk) return false;
    const pal = DATA.palettes[state.termPaletteIdx];
    return (
      pal &&
      lk.palette === pal.id &&
      surfaceEqual(lk.bgShift || 0, lk.surface, state.termBgDraft, state.surfaceDraft) &&
      rolesEqual(lk.prompt, state.promptDraft, PROMPT_META.segments) &&
      rolesEqual(lk.dircolors, state.dircolorsDraft, DIRCOLOR_META.segments)
    );
  }

  function recipeLabel(kind, rolesObj, ownerLookName, importedFrom) {
    const pr = matchingPresetFor(kind, rolesObj);
    if (pr) return pr.label;
    if (importedFrom) return importedFrom;
    if (ownerLookName) {
      const owner = state.looks.find((lk) => lk.name === ownerLookName);
      if (owner) {
        const ownerRoles = kind === "dircolors" ? owner.dircolors : owner.prompt;
        if (rolesEqual(rolesObj, ownerRoles, roleGroupMeta(kind).segments)) {
          return owner.name;
        }
      }
    }
    for (const lk of state.looks) {
      const lkRoles = kind === "dircolors" ? lk.dircolors : lk.prompt;
      if (rolesEqual(rolesObj, lkRoles, roleGroupMeta(kind).segments)) {
        return lk.name;
      }
    }
    return "Custom";
  }

  function effectiveDraftLookId() {
    if (state.termNodeId === "__draft__") return null;
    const lk = getLookById(state.termNodeId);
    return lk && lookMatchesDraft(lk) ? lk.id : null;
  }

  function terminalDraftMatchesLive() {
    const draftPal = DATA.palettes[state.termPaletteIdx];
    if (!draftPal) return true;
    if (draftPal.id !== liveTerminalPaletteId()) return false;
    if (!surfaceEqual(state.termBgDraft, state.surfaceDraft, state.termBgSaved, state.surfaceSaved)) return false;
    if (!rolesEqual(state.promptDraft, state.promptSaved, PROMPT_META.segments)) return false;
    if (!rolesEqual(state.dircolorsDraft, state.dircolorsSaved, DIRCOLOR_META.segments)) return false;
    if ((effectiveDraftLookId() || null) !== (state.activeLookId || null)) return false;
    return true;
  }

  function isComparing() {
    return state.workspace === "editors" ? state.editorCompareIdx >= 0 : Boolean(state.termCompareLookId);
  }

  function currentTerminalSnapshot() {
    if (state.peekingActive && !state.termCompareLookId) {
      const actLk = state.activeLookId ? getLookById(state.activeLookId) : null;
      return {
        pal: liveTerminalPalette(),
        bgShift: state.termBgSaved,
        surface: state.surfaceSaved,
        prompt: state.promptSaved,
        dircolors: state.dircolorsSaved,
        look: actLk,
        title: actLk ? actLk.name : `${liveTerminalPalette().name} (Active)`,
        isEdited: false,
      };
    }
    const pal = DATA.palettes[state.termPaletteIdx] || DATA.palettes[0];
    const nodeLook = state.termNodeId !== "__draft__" ? getLookById(state.termNodeId) : null;
    const edited = nodeLook ? !lookMatchesDraft(nodeLook) : false;
    const title = nodeLook
      ? nodeLook.name
      : state.termIsNewDraft
      ? "New Look"
      : `${pal.name} (Unsaved)`;
    return {
      pal,
      bgShift: state.termBgDraft,
      surface: state.surfaceDraft,
      prompt: state.promptDraft,
      dircolors: state.dircolorsDraft,
      look: nodeLook,
      title,
      isEdited: edited,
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

  function visibleEditorPalettes() {
    const q = state.searchQuery.trim().toLowerCase();
    const out = [];
    DATA.palettes.forEach((p, idx) => {
      if (!q || p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q)) {
        out.push({ idx, pal: p });
      }
    });
    return out;
  }

  function visibleTerminalLooks() {
    const q = state.searchQuery.trim().toLowerCase();
    return state.looks.filter((lk) => {
      const pal = PALETTE_BY_ID.get(lk.palette);
      if (!pal) return false;
      if (!q) return true;
      return (
        lk.name.toLowerCase().includes(q) ||
        lk.id.toLowerCase().includes(q) ||
        pal.name.toLowerCase().includes(q)
      );
    });
  }

  function canMutateSelected() {
    if (state.connectionState !== "live" || state.busy || state.peekingActive) return false;
    if (state.workspace === "terminal") return true;
    return visibleEditorPalettes().some((it) => it.idx === state.editorThemeIdx);
  }

  function loadLiveTerminalIntoDraft() {
    const livePalId = liveTerminalPaletteId();
    const idx = DATA.palettes.findIndex((p) => p.id === livePalId);
    if (idx >= 0) state.termPaletteIdx = idx;
    state.termIsNewDraft = false;
    state.termNodeId = state.activeLookId && getLookById(state.activeLookId) ? state.activeLookId : "__draft__";
    state.termBgDraft = state.termBgSaved;
    state.surfaceDraft = { ...state.surfaceSaved };
    state.promptDraft = { ...state.promptSaved };
    state.dircolorsDraft = { ...state.dircolorsSaved };
    state.surfaceImportedFrom = null;
    state.promptImportedFrom = null;
    state.dircolorsImportedFrom = null;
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
    const nextLookId = nextStudio.terminalLook || null;
    state.activeLookId = nextLookId && getLookById(nextLookId) ? nextLookId : null;
    if (nextStudio.surface) state.surfaceSaved = { ...SURFACE_META.defaults, ...nextStudio.surface };
    if (nextStudio.prompt) state.promptSaved = { ...PROMPT_META.defaults, ...nextStudio.prompt };
    if (nextStudio.dircolors) state.dircolorsSaved = { ...DIRCOLOR_META.defaults, ...nextStudio.dircolors };
    if (typeof nextStudio.terminalBgShift === "number") state.termBgSaved = nextStudio.terminalBgShift;

    const deletedSelected = state.termNodeId !== "__draft__" && !getLookById(state.termNodeId);
    if (deletedSelected) {
      state.termNodeId = state.activeLookId && getLookById(state.activeLookId) ? state.activeLookId : "__draft__";
    }
    if (state.termCompareLookId && state.termCompareLookId !== "__live__" && !getLookById(state.termCompareLookId)) {
      state.termCompareLookId = null;
    }
    if (syncTerminal || wasSynced || deletedSelected) {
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

  function renderShellLines({ bgPal, ansiArr, promptPal, surfaceColors, promptRoles, dircolorRoles, scheme, compact }) {
    const r = scheme.roles;
    const sf = surfaceColors || { bg: bgPal.bg, fg: bgPal.fg, cursor: bgPal.cursor, selection: bgPal.selection };
    const fgHex = sf.fg || bgPal.fg;
    const selHex = sf.selection || bgPal.selection;
    const curHex = sf.cursor || bgPal.cursor;
    const pRoles = promptRoles || PROMPT_META.defaults;
    const dRoles = dircolorRoles || DIRCOLOR_META.defaults;
    const rs = (txt, key) => roleSpan(txt, r[key], { ...bgPal, fg: fgHex }, ansiArr);
    const ps = (txt, seg) => styleSpecSpan(txt, pRoles[seg] || PROMPT_META.defaults[seg] || "fg", promptPal || bgPal, promptPal || bgPal);
    const ds = (txt, cat) => styleSpecSpan(txt, dRoles[cat] || DIRCOLOR_META.defaults[cat] || "fg", promptPal || bgPal, { ...bgPal, fg: fgHex });
    if (compact) {
      return [
        ps("dev", "username") + "@" + ps("box", "hostname") + " " + ps("~/project", "directory") + " on " + ps(" main", "git_branch") + " " + ps("[!+]", "git_status") + " " + ps("$", "character_ok") + " " + sSpan("git status -sb", fgHex),
        rs("## main...origin/main [ahead 1]", "prompt_branch"),
        rs("A ", "git_added") + " " + sSpan("lib/theme/actions.py", fgHex),
        rs("M ", "git_changed") + " " + sSpan("lib/theme/web/studio.js", fgHex),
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

  // ─── Static Controls Init ─────────────────────────────────────────────────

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

    document.getElementById("btn-new-look").addEventListener("click", () => {
      state.termNodeId = "__draft__";
      state.termIsNewDraft = true;
      state.termSubView = "theme";
      state.termCompareLookId = null;
      state.termBgDraft = 0;
      state.surfaceDraft = { ...SURFACE_META.defaults };
      state.promptDraft = { ...PROMPT_META.defaults };
      state.dircolorsDraft = { ...DIRCOLOR_META.defaults };
      state.surfaceImportedFrom = null;
      state.promptImportedFrom = null;
      state.dircolorsImportedFrom = null;
      render();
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
        if (delBtn.dataset.delConfirm !== "1") {
          delBtn.dataset.delConfirm = "1";
          delBtn.textContent = "Delete?";
          delBtn.title = "Click again to permanently delete this Look";
          setTimeout(() => {
            if (delBtn.isConnected && delBtn.dataset.delConfirm === "1") {
              delBtn.dataset.delConfirm = "0";
              delBtn.textContent = "×";
            }
          }, 3000);
          return;
        }
        sendMutation("/api/looks/delete", { id: delBtn.dataset.delLook });
        return;
      }
      const childBtn = e.target.closest("[data-term-sub]");
      if (childBtn) {
        state.termSubView = childBtn.dataset.termSub;
        state.termCompareLookId = null;
        render();
        return;
      }
      const lookBtn = e.target.closest(".tbtn[data-look-node]");
      if (lookBtn) {
        selectTerminalLookNode(lookBtn.dataset.lookNode, { moveFocus: true });
        return;
      }
      const palBtn = e.target.closest(".tbtn[data-pal-idx]");
      if (palBtn) {
        selectEditorPalette(Number(palBtn.dataset.palIdx), { moveFocus: true });
      }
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
    state.openImportMenu = null;
    if (window.history && window.history.replaceState) {
      window.history.replaceState(null, "", ws === "terminal" ? "#terminal" : "#editors");
    }
    render();
    railList.querySelector(".tbtn.active")?.scrollIntoView({ block: "nearest" });
  }

  function selectEditorPalette(idx, opts) {
    if (idx < 0 || idx >= DATA.palettes.length) return;
    state.editorThemeIdx = idx;
    if (state.editorCompareIdx === idx && DATA.palettes.length > 1) {
      state.editorCompareIdx = (idx + 1) % DATA.palettes.length;
    }
    render();
    const rowBtn = railList.querySelector(`.tbtn[data-pal-idx="${idx}"]`);
    if (rowBtn) {
      rowBtn.scrollIntoView({ block: "nearest" });
      if (opts && opts.moveFocus) rowBtn.focus({ preventScroll: true });
    }
  }

  function showTerminalDraftNode() {
    return state.termNodeId === "__draft__" || (!state.activeLookId && !state.searchQuery.trim());
  }

  function visibleTerminalNodeIds() {
    const ids = [];
    if (showTerminalDraftNode()) ids.push("__draft__");
    for (const lk of visibleTerminalLooks()) ids.push(lk.id);
    return ids;
  }

  function selectTerminalLookNode(nodeId, opts) {
    if (nodeId === "__draft__") {
      if (state.termNodeId !== "__draft__") {
        loadLiveTerminalIntoDraft();
        state.termNodeId = "__draft__";
      }
      state.termSubView = "overview";
    } else if (state.termNodeId === nodeId) {
      // Clicking the already-expanded Look header returns to Overview without discarding edits
      state.termSubView = "overview";
    } else {
      const lk = getLookById(nodeId);
      if (!lk) return;
      const palIdx = DATA.palettes.findIndex((p) => p.id === lk.palette);
      if (palIdx < 0) return;
      state.termNodeId = lk.id;
      state.termIsNewDraft = false;
      state.termPaletteIdx = palIdx;
      state.termBgDraft = lk.bgShift || 0;
      state.surfaceDraft = { ...SURFACE_META.defaults, ...(lk.surface || {}) };
      state.promptDraft = { ...PROMPT_META.defaults, ...lk.prompt };
      state.dircolorsDraft = { ...DIRCOLOR_META.defaults, ...lk.dircolors };
      state.surfaceImportedFrom = null;
      state.promptImportedFrom = null;
      state.dircolorsImportedFrom = null;
      state.termSubView = "overview";
      if (state.termCompareLookId === lk.id) {
        const other = state.looks.find((x) => x.id !== lk.id);
        state.termCompareLookId = other ? other.id : null;
      }
    }
    render();
    const rowBtn = railList.querySelector(`.tbtn[data-look-node="${CSS.escape(nodeId)}"]`);
    if (rowBtn) {
      rowBtn.scrollIntoView({ block: "nearest" });
      if (opts && opts.moveFocus) rowBtn.focus({ preventScroll: true });
    }
  }

  // ─── Rail Renderer (Editors Palettes vs Expandable Terminal Look Tree) ────

  function buildLookChildrenHtml(snap) {
    const pal = snap.pal;
    const sfColors = resolveSurfaceColors(pal, snap.bgShift, snap.surface);
    const ownerName = snap.look ? snap.look.name : null;
    const sfLbl = surfaceRecipeLabel(snap.bgShift, snap.surface, ownerName, state.surfaceImportedFrom);
    const prLbl = recipeLabel("prompt", snap.prompt, ownerName, state.promptImportedFrom);
    const dcLbl = recipeLabel("dircolors", snap.dircolors, ownerName, state.dircolorsImportedFrom);

    const rows = [
      {
        id: "theme",
        label: "Theme",
        val: pal.name,
        swatch: pal.bg,
      },
      {
        id: "surface",
        label: "Surface",
        val: sfLbl,
        swatch: sfColors.bg,
      },
      {
        id: "prompt",
        label: "Prompt",
        val: prLbl,
        swatch: (pal.promptTokens && pal.promptTokens[parsePromptStyle(snap.prompt.directory).token]) || pal.accent,
      },
      {
        id: "dircolors",
        label: "Dircolors",
        val: dcLbl,
        swatch: (pal.promptTokens && pal.promptTokens[parsePromptStyle(snap.dircolors.dir).token]) || pal.accent,
      },
    ];

    return `<div class="look-tree-children" role="group" aria-label="Look components">
      ${rows
        .map(
          (r) => `<button type="button" class="look-child-btn${state.termSubView === r.id ? " active" : ""}" data-term-sub="${r.id}">
            <span class="look-child-lbl">${esc(r.label)}</span>
            <span class="look-child-val" title="${esc(r.val)}">
              <span class="prompt-swatch" style="background:${r.swatch}"></span>
              <span>${esc(r.val)}</span>
            </span>
          </button>`
        )
        .join("")}
    </div>`;
  }

  function patchRail() {
    document.querySelectorAll("#ws-switch [data-ws]").forEach((b) => {
      const act = b.dataset.ws === state.workspace;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });

    const newLookBtn = document.getElementById("btn-new-look");
    newLookBtn.hidden = state.workspace !== "terminal";

    const searchEl = document.getElementById("theme-search");
    const activeFocusAttr =
      document.activeElement && railList.contains(document.activeElement)
        ? document.activeElement.dataset.lookNode || document.activeElement.dataset.palIdx || document.activeElement.dataset.termSub || null
        : null;

    if (state.workspace === "editors") {
      const vis = visibleEditorPalettes();
      document.getElementById("rail-heading").textContent = "Editor Palettes";
      document.getElementById("rail-count").textContent = state.searchQuery.trim()
        ? `${vis.length}/${DATA.palettes.length}`
        : `${DATA.palettes.length}`;
      searchEl.placeholder = "Filter themes…";

      const mainId = activeMainId();
      const pinnedEditorByPal = {};
      if (state.studio && state.studio.exceptions) {
        for (const [app, pid] of Object.entries(state.studio.exceptions)) {
          if (pid === "default" || !EDITOR_APPS.includes(app)) continue;
          if (!pinnedEditorByPal[pid]) pinnedEditorByPal[pid] = [];
          pinnedEditorByPal[pid].push(app);
        }
      }

      const repoItems = vis.filter((it) => it.pal.source === "repo");
      const privItems = vis.filter((it) => it.pal.source !== "repo");
      const hasPriv = DATA.palettes.some((p) => p.source !== "repo");

      const renderGroup = (label, list) => {
        if (!list.length) return "";
        const hdr = hasPriv ? `<div class="rail-section">${esc(label)}</div>` : "";
        return (
          hdr +
          list
            .map(({ idx, pal: p }) => {
              const isSel = idx === state.editorThemeIdx;
              const dots = p.dots.slice(2, 5).map((c) => `<i style="background:${c}"></i>`).join("");
              const pins = pinnedEditorByPal[p.id] || [];
              const pinLbl = pins.length === 1 ? pins[0] : pins.length > 1 ? `${pins.length} apps` : "";
              const isMain = p.id === mainId;
              return `<button type="button" class="tbtn${isSel ? " active" : ""}" role="option" aria-selected="${String(isSel)}" tabindex="${isSel ? 0 : -1}" data-pal-idx="${idx}">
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
        (vis.length === 0 ? `<div class="rail-section">No matching themes</div>` : "");
    } else {
      const visLooks = visibleTerminalLooks();
      document.getElementById("rail-heading").textContent = "Saved Looks";
      document.getElementById("rail-count").textContent = state.searchQuery.trim()
        ? `${visLooks.length}/${state.looks.length}`
        : `${state.looks.length}`;
      searchEl.placeholder = "Filter saved looks…";

      const snap = currentTerminalSnapshot();
      const isLive = state.connectionState === "live";
      const showDraftNode = showTerminalDraftNode();

      let html = "";
      if (showDraftNode) {
        const isSel = state.termNodeId === "__draft__";
        const draftPal = isSel ? snap.pal : liveTerminalPalette();
        const draftBg = adjustTerminalBg(draftPal.bg, isSel ? snap.bgShift : state.termBgSaved);
        const draftPr = isSel ? snap.prompt : state.promptSaved;
        const draftDc = isSel ? snap.dircolors : state.dircolorsSaved;
        const draftDots = [
          (draftPal.promptTokens && draftPal.promptTokens[parsePromptStyle(draftPr.directory).token]) || draftPal.accent,
          (draftPal.promptTokens && draftPal.promptTokens[parsePromptStyle(draftPr.git_branch).token]) || draftPal.accent,
          (draftPal.promptTokens && draftPal.promptTokens[parsePromptStyle(draftDc.dir).token]) || draftPal.accent,
        ]
          .map((c) => `<i style="background:${c}"></i>`)
          .join("");
        const draftTitle = state.termIsNewDraft ? "New Look" : `${draftPal.name}`;
        html += `<div class="tbtn-row">
          <button type="button" class="tbtn${isSel && state.termSubView === "overview" ? " active" : ""}" role="option" aria-selected="${String(isSel)}" tabindex="${isSel ? 0 : -1}" data-look-node="__draft__">
            <span class="look-chevron">${isSel ? "▾" : "▸"}</span>
            <span class="ttile" style="background:${draftBg}">${draftDots}</span>
            <span class="tinfo">
              <span class="tname">${esc(draftTitle)}</span>
              <span class="tbadges">
                <span class="tpin-tag">unsaved</span>
                ${!state.activeLookId && !state.termIsNewDraft ? `<span class="tdot-main" title="Active live terminal"></span>` : ""}
              </span>
            </span>
          </button>
        </div>`;
        if (isSel) html += buildLookChildrenHtml(snap);
      }

      if (visLooks.length) {
        html += visLooks
          .map((lk) => {
            const pal = PALETTE_BY_ID.get(lk.palette) || DATA.palettes[0];
            const isSel = state.termNodeId === lk.id;
            const isAct = state.activeLookId === lk.id;
            const edited = isSel && !lookMatchesDraft(lk);
            const tileBg = isSel ? adjustTerminalBg(snap.pal.bg, snap.bgShift) : lk.bgHex || pal.bg;
            const dots = (lk.dots || pal.dots.slice(2, 5)).map((c) => `<i style="background:${c}"></i>`).join("");
            const delBtn =
              isLive && lk.source === "private"
                ? `<button type="button" class="tbtn-del" data-del-look="${esc(lk.id)}" title="Delete saved look '${esc(lk.name)}'" aria-label="Delete ${esc(lk.name)}">×</button>`
                : "";
            return `<div class="tbtn-row">
              <button type="button" class="tbtn${isSel && state.termSubView === "overview" ? " active" : ""}" role="option" aria-selected="${String(isSel)}" tabindex="${isSel ? 0 : -1}" data-look-node="${esc(lk.id)}">
                <span class="look-chevron">${isSel ? "▾" : "▸"}</span>
                <span class="ttile" style="background:${tileBg}">${dots}</span>
                <span class="tinfo">
                  <span class="tname">${esc(lk.name)}</span>
                  <span class="tbadges">${
                    edited ? `<span class="tpin-tag">edited</span>` : ""
                  }${isAct ? `<span class="tdot-main" title="Active Terminal Look"></span>` : ""}</span>
                </span>
              </button>${delBtn}
            </div>${isSel ? buildLookChildrenHtml(snap) : ""}`;
          })
          .join("");
      } else if (!showDraftNode) {
        html += `<div class="rail-section">No matching looks</div>`;
      }

      railList.innerHTML = html;
    }

    if (activeFocusAttr) {
      const sel =
        state.workspace === "editors"
          ? `.tbtn[data-pal-idx="${CSS.escape(activeFocusAttr)}"]`
          : `.tbtn[data-look-node="${CSS.escape(activeFocusAttr)}"], .look-child-btn[data-term-sub="${CSS.escape(activeFocusAttr)}"]`;
      railList.querySelector(sel)?.focus({ preventScroll: true });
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
    const sfColors = resolveSurfaceColors(snap.pal, snap.bgShift, snap.surface);
    const ownerName = snap.look ? snap.look.name : null;
    const sfLbl = surfaceRecipeLabel(snap.bgShift, snap.surface, ownerName, state.surfaceImportedFrom);
    const prLbl = recipeLabel("prompt", snap.prompt, ownerName, state.promptImportedFrom);
    const dcLbl = recipeLabel("dircolors", snap.dircolors, ownerName, state.dircolorsImportedFrom);
    const subParts = [
      `Theme: ${snap.pal.name}`,
      `Surface: ${sfLbl}`,
      `Prompt: ${prLbl}`,
      `Dircolors: ${dcLbl}`,
    ];

    document.getElementById("top-name").textContent = snap.title + (snap.isEdited ? " · edited" : "");
    const descEl = document.getElementById("top-desc");
    descEl.textContent = subParts.join("  ·  ");
    descEl.title = `${subParts.join(" · ")} (bg ${sfColors.bg})`;
    document.getElementById("peek-badge").hidden = !(state.peekingActive && !state.termCompareLookId);
    topCenter.hidden = true;

    const cmpTargets = [
      ...(!state.activeLookId && state.termNodeId !== "__draft__" ? [{ id: "__live__", label: "Active Terminal" }] : []),
      ...state.looks
        .filter((lk) => lk.id !== state.termNodeId)
        .map((lk) => ({ id: lk.id, label: lk.name })),
    ];
    cmpBtn.hidden = cmpTargets.length === 0;
    const comparing = Boolean(state.termCompareLookId);
    cmpBtn.classList.toggle("active", comparing);
    cmpBtn.textContent = comparing ? "Exit Compare" : "Compare";
    cmpSel.hidden = !comparing;
    if (comparing) {
      if (!cmpTargets.some((t) => t.id === state.termCompareLookId)) {
        state.termCompareLookId = cmpTargets[0] ? cmpTargets[0].id : null;
      }
      cmpSel.innerHTML = cmpTargets
        .map((t) => `<option value="${esc(t.id)}"${t.id === state.termCompareLookId ? " selected" : ""}>vs ${esc(t.label)}</option>`)
        .join("");
      if (state.termCompareLookId) cmpSel.value = state.termCompareLookId;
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

  // ─── Terminal Stage (Pinned Ghostty + Focused Sub-View) ───────────────────

  function resolveCompareLook(id) {
    if (id === "__live__") {
      const pal = liveTerminalPalette();
      return {
        label: `Active (${pal.name})`,
        pal,
        bgShift: state.termBgSaved,
        surface: state.surfaceSaved,
        prompt: state.promptSaved,
        dircolors: state.dircolorsSaved,
      };
    }
    const lk = getLookById(id);
    if (!lk) return null;
    const pal = PALETTE_BY_ID.get(lk.palette);
    if (!pal) return null;
    return {
      label: lk.name,
      pal,
      bgShift: lk.bgShift || 0,
      surface: lk.surface || SURFACE_META.defaults,
      prompt: lk.prompt,
      dircolors: lk.dircolors,
    };
  }

  function renderTerminalStage(stage, prevStageScroll) {
    const scheme = (DATA.shellSchemes && DATA.shellSchemes[0]) || { roles: {} };
    const snap = currentTerminalSnapshot();
    const pal = snap.pal;
    const a = pal.ansi;
    const crs = pal.ansiContrast;
    const lints = pal.lint;
    const sfColors = resolveSurfaceColors(pal, snap.bgShift, snap.surface);
    const adjBg = sfColors.bg;
    const ownerName = snap.look ? snap.look.name : null;

    if (state.termCompareLookId) {
      const rhs = resolveCompareLook(state.termCompareLookId);
      if (rhs) {
        const rhsSf = resolveSurfaceColors(rhs.pal, rhs.bgShift, rhs.surface);
        stage.innerHTML = `<div class="split-grid">
          ${renderWorkbench({
            pal,
            bgOverride: sfColors.bg,
            title: `${snap.title} — Ghostty`,
            rightHtml: `<span class="wb-sub">bg ${esc(sfColors.bg)}</span>`,
            bodyHtml: `<pre class="term-pre" style="color:${sfColors.fg};background:${sfColors.bg};" data-sync-scroll="1">${renderShellLines({
              bgPal: pal,
              ansiArr: a,
              promptPal: pal,
              surfaceColors: sfColors,
              promptRoles: snap.prompt,
              dircolorRoles: snap.dircolors,
              scheme,
              compact: false,
            })}</pre>`,
          })}
          ${renderWorkbench({
            pal: rhs.pal,
            bgOverride: rhsSf.bg,
            title: `${rhs.label} — Ghostty`,
            rightHtml: `<span class="wb-sub">bg ${esc(rhsSf.bg)}</span>`,
            bodyHtml: `<pre class="term-pre" style="color:${rhsSf.fg};background:${rhsSf.bg};" data-sync-scroll="1">${renderShellLines({
              bgPal: rhs.pal,
              ansiArr: rhs.pal.ansi,
              promptPal: rhs.pal,
              surfaceColors: rhsSf,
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

    state.openColorMenu = null;
    state.openImportMenu = null;

    const ghosttyHtml = renderWorkbench({
      pal,
      bgOverride: sfColors.bg,
      title: `${snap.title} — Ghostty`,
      rightHtml: `<span class="wb-sub" id="shell-wb-sub">${esc(pal.name)} · bg ${esc(sfColors.bg)}</span>`,
      extraClass: "shell-wb",
      bodyHtml: `<pre class="term-pre" id="shell-term-pre" style="color:${sfColors.fg};background:${sfColors.bg};">${renderShellLines({
        bgPal: pal,
        ansiArr: a,
        promptPal: pal,
        surfaceColors: sfColors,
        promptRoles: snap.prompt,
        dircolorRoles: snap.dircolors,
        scheme,
        compact: false,
      })}</pre>`,
    });

    const audit = computeAnsiAudit(a, adjBg);
    const chips = audit.names
      .map((nm, i) => {
        const cr = audit.crs[i];
        const thr = i === 8 ? 3.0 : i === 0 ? 1.0 : 4.5;
        const cls = i === 0 ? "cr-ok" : cr >= thr ? "cr-ok" : cr >= 3.0 ? "cr-warn" : "cr-bad";
        return `<div class="ansi-chip" data-ansi-chip="${i}" style="background:${adjBg}">
          <span class="ansi-dot" style="background:${a[i]}"></span>
          <span><span class="ansi-lbl">c${i} ${nm}</span><span class="ansi-cr ${cls}" data-ansi-cr="${i}">${i === 0 ? a[i] : cr.toFixed(1) + ":1"}</span></span>
        </div>`;
      })
      .join("");
    const auditStatus = audit.notes.length === 0 ? "No contrast warnings" : `${audit.notes.length} contrast note(s)`;
    const auditHtml = `<details class="audit-drawer" id="audit-drawer"${state.auditOpen ? " open" : ""}>
      <summary><span>Palette Details &amp; Contrast Audit</span><span id="audit-status">${esc(auditStatus)} ▾</span></summary>
      <div class="audit-body">
        <div class="ansi-grid">${chips}</div>
        <div class="lint-note" id="audit-lint-note">${
          audit.notes.length === 0
            ? "All checked ANSI slots meet readability thresholds against " + esc(adjBg) + "."
            : audit.notes.map((m) => esc(m)).join(" · ")
        }</div>
      </div>
    </details>`;

    let panelHtml = "";

    if (state.termSubView === "overview") {
      const sfLbl = surfaceRecipeLabel(snap.bgShift, snap.surface, ownerName, state.surfaceImportedFrom);
      const prLbl = recipeLabel("prompt", snap.prompt, ownerName, state.promptImportedFrom);
      const dcLbl = recipeLabel("dircolors", snap.dircolors, ownerName, state.dircolorsImportedFrom);
      const themeSwatches = [pal.bg, a[1], a[2], a[3], a[4], a[5], a[6]]
        .map((c) => `<span class="ov-sw" style="background:${c}" title="${esc(c)}"></span>`)
        .join("");
      const surfaceSwatches = [
        { c: sfColors.bg, t: `bg ${sfColors.bg}` },
        { c: sfColors.fg, t: `fg ${sfColors.fg}` },
        { c: sfColors.cursor, t: `cursor ${sfColors.cursor}` },
        { c: sfColors.selection, t: `selection ${sfColors.selection}` },
      ]
        .map((it) => `<span class="ov-sw" style="background:${it.c}" title="${esc(it.t)}"></span>`)
        .join("");
      const prSwatches = ["directory", "git_branch", "git_status", "python", "character_ok", "hostname"]
        .map((seg) => {
          const hx = (pal.promptTokens && pal.promptTokens[parsePromptStyle(snap.prompt[seg]).token]) || sfColors.fg;
          return `<span class="ov-sw" style="background:${hx}" title="${esc(seg)}: ${esc(hx)}"></span>`;
        })
        .join("");
      const dcSwatches = ["dir", "executable", "link", "code", "data", "archive"]
        .map((cat) => {
          const hx = (pal.promptTokens && pal.promptTokens[parsePromptStyle(snap.dircolors[cat]).token]) || sfColors.fg;
          return `<span class="ov-sw" style="background:${hx}" title="${esc(cat)}: ${esc(hx)}"></span>`;
        })
        .join("");

      panelHtml = `<section class="inspector-card" aria-label="Look overview">
        <div class="inspector-head">
          <div class="prompt-title-group">
            <span class="prompt-title">${esc(snap.title)} — Look Composition</span>
            <span class="prompt-badge">Theme + Surface + Prompt + Dircolors</span>
          </div>
          <span class="wb-sub">Base Theme stays pure · all overrides live in Surface, Prompt &amp; Dircolors</span>
        </div>
        <div class="inspector-body">
          <div class="overview-grid">
            <button type="button" class="ov-card" data-jump-sub="theme">
              <div class="ov-card-top">
                <span class="ov-card-kicker">1 · Theme</span>
                <span class="ov-card-cta">Pick →</span>
              </div>
              <div class="ov-card-title">${esc(pal.name)}</div>
              <div class="ov-card-sub">Unchanged base 16-color ANSI palette (${esc(pal.bg)})</div>
              <div class="ov-swatches">${themeSwatches}</div>
            </button>

            <button type="button" class="ov-card" data-jump-sub="surface">
              <div class="ov-card-top">
                <span class="ov-card-kicker">2 · Surface</span>
                <span class="ov-card-cta">Edit →</span>
              </div>
              <div class="ov-card-title">${esc(sfLbl)}</div>
              <div class="ov-card-sub">bg ${esc(sfColors.bg)} · cursor ${esc(tokenLabel(snap.surface.cursor || "default"))}</div>
              <div class="ov-swatches">${surfaceSwatches}</div>
            </button>

            <button type="button" class="ov-card" data-jump-sub="prompt">
              <div class="ov-card-top">
                <span class="ov-card-kicker">3 · Prompt</span>
                <span class="ov-card-cta">Edit →</span>
              </div>
              <div class="ov-card-title">${esc(prLbl)}</div>
              <div class="ov-card-sub">Starship segments (~/.config/dot/starship.toml)</div>
              <div class="ov-swatches">${prSwatches}</div>
            </button>

            <button type="button" class="ov-card" data-jump-sub="dircolors">
              <div class="ov-card-top">
                <span class="ov-card-kicker">4 · Dircolors</span>
                <span class="ov-card-cta">Edit →</span>
              </div>
              <div class="ov-card-title">${esc(dcLbl)}</div>
              <div class="ov-card-sub">ls &amp; eza file categories (~/.config/dot/dircolors.sh)</div>
              <div class="ov-swatches">${dcSwatches}</div>
            </button>
          </div>
        </div>
      </section>${auditHtml}`;
    } else if (state.termSubView === "theme") {
      const palBtns = DATA.palettes
        .map((p, idx) => {
          const isCur = idx === state.termPaletteIdx;
          const dots = p.dots.slice(2, 5).map((c) => `<i style="background:${c}"></i>`).join("");
          return `<button type="button" class="pal-pick-btn${isCur ? " active" : ""}" data-pick-term-pal="${idx}">
            <span class="ttile" style="background:${p.bg}">${dots}</span>
            <span class="pal-pick-name">${esc(p.name)}</span>
          </button>`;
        })
        .join("");

      panelHtml = `<section class="inspector-card" aria-label="Base theme">
        <div class="inspector-head">
          <div class="prompt-title-group">
            <span class="prompt-title">Base Theme (Pure Palette)</span>
            <span class="prompt-badge">${esc(pal.name)} · native bg ${esc(pal.bg)}</span>
          </div>
          <span class="wb-sub">Unmodified upstream palette · adjust background/cursor in Surface</span>
        </div>
        <div class="inspector-body">
          <div class="pal-pick-grid">${palBtns}</div>
        </div>
      </section>${auditHtml}`;
    } else if (state.termSubView === "surface") {
      const matchedSfPr = matchingSurfacePreset(snap.bgShift, snap.surface);
      const sfLbl = surfaceRecipeLabel(snap.bgShift, snap.surface, ownerName, state.surfaceImportedFrom);
      const presetBtns = (SURFACE_META.presets || [])
        .map(
          (pr) =>
            `<button type="button" class="pbtn${matchedSfPr && matchedSfPr.id === pr.id ? " active" : ""}" data-surface-preset="${esc(pr.id)}" title="${esc(pr.description)}">${esc(pr.label)}</button>`
        )
        .join("");

      const importItems = [
        ...(!state.activeLookId
          ? [
              {
                val: "__live__",
                name: "Active Terminal (unsaved)",
                sub: surfaceRecipeLabel(state.termBgSaved, state.surfaceSaved, null, null),
              },
            ]
          : []),
        ...state.looks.map((lk) => ({
          val: `look:${lk.id}`,
          name: lk.name,
          sub: surfaceRecipeLabel(lk.bgShift || 0, lk.surface || SURFACE_META.defaults, lk.name, null),
        })),
      ];
      const importMenuHtml = `<div class="import-wrap" data-imp-wrap="surface">
        <button type="button" class="import-btn" id="btn-import-role" data-imp-trig="surface" aria-haspopup="menu" aria-expanded="false" title="Import Surface settings from another Look">+</button>
        <div class="import-menu" role="menu" id="import-role-menu" data-imp-menu="surface" hidden>
          <div class="import-menu-hdr">Import Surface from Look</div>
          ${importItems
            .map(
              (it) => `<button type="button" class="import-opt" role="menuitem" data-imp-val="${esc(it.val)}" data-imp-name="${esc(it.name)}">
                <span>${esc(it.name)}</span>
                <span class="import-opt-sub">${esc(it.sub)}</span>
              </button>`
            )
            .join("")}
        </div>
      </div>`;

      const slotCards = (SURFACE_META.segments || [])
        .map((seg) => {
          const key = `surface:${seg.id}`;
          const curTok = snap.surface[seg.id] || "default";
          const curHex = sfColors[seg.id] || pal[seg.id];
          const opts = (SURFACE_META.tokens || [])
            .map((tk) => {
              const tkHex = tk.id === "default" ? pal[seg.id] : (pal.promptTokens && pal.promptTokens[tk.id]) || pal.fg;
              const isSel = tk.id === curTok;
              return `<button type="button" class="color-opt${isSel ? " selected" : ""}" role="option" aria-selected="${String(isSel)}" data-popt-key="${esc(key)}" data-popt-tok="${esc(tk.id)}">
                <span class="color-opt-left">
                  <span class="prompt-swatch" style="background:${tkHex}" title="${esc(tkHex)}"></span>
                  <span>${esc(tk.label)}</span>
                </span>
                <span class="color-opt-chk">${isSel ? "✓" : ""}</span>
              </button>`;
            })
            .join("");
          return `<div class="surface-slot-card" data-prow="${esc(key)}">
            <div class="surface-slot-meta">
              <span class="prompt-seg-lbl">${esc(seg.label)}</span>
              <span class="surface-slot-sub" data-sfhex="${esc(seg.id)}">${esc(curHex)}</span>
            </div>
            <div class="color-pick" data-cpick="${esc(key)}">
              <button type="button" class="color-pick-btn" data-ptrig="${esc(key)}" aria-haspopup="listbox" aria-expanded="false" aria-label="${esc(seg.label)} color">
                <span class="color-pick-val">
                  <span class="prompt-swatch" data-pswatch="${esc(key)}" style="background:${curHex}" title="${esc(curHex)}"></span>
                  <span data-plbl="${esc(key)}">${esc(tokenLabel(curTok))}</span>
                </span>
                <span class="color-pick-caret">▾</span>
              </button>
              <div class="color-pick-menu" role="listbox" data-pmenu="${esc(key)}" hidden>${opts}</div>
            </div>
          </div>`;
        })
        .join("");

      panelHtml = `<section class="inspector-card" aria-label="Terminal surface">
        <div class="inspector-head">
          <div class="prompt-title-group">
            <span class="prompt-title">Terminal Surface</span>
            <span class="prompt-badge" id="tbg-badge">${esc(sfLbl)}</span>
          </div>
          <div class="prompt-controls">
            ${presetBtns ? `<div class="pill-group">${presetBtns}</div>` : ""}
            ${importMenuHtml}
          </div>
        </div>
        <div class="inspector-body">
          <div class="tbg-slider-row">
            <span class="tbg-end-lbl">Darker (-100%)</span>
            <input type="range" class="tbg-range" id="tbg-slider" min="-100" max="100" step="5" value="${snap.bgShift}" aria-label="Terminal background darkness or lightness shift" />
            <span class="tbg-end-lbl">Lighter (+100%)</span>
            <span class="tbg-readout">
              <span class="prompt-swatch" style="background:${pal.bg}" title="Theme native ${esc(pal.bg)}"></span>
              <span>${esc(pal.bg)}</span>
              <span>→</span>
              <span class="prompt-swatch" id="tbg-cur-swatch" style="background:${adjBg}" title="${esc(adjBg)}"></span>
              <strong id="tbg-cur-hex">${esc(adjBg)}</strong>
              <span id="tbg-cur-pct">(${esc(formatShiftLabel(snap.bgShift))})</span>
            </span>
            <button type="button" class="btn sm ghost" id="btn-tbg-reset"${snap.bgShift === 0 ? " disabled" : ""}>0%</button>
          </div>
          <div class="surface-slots-grid">${slotCards}</div>
        </div>
      </section>` + auditHtml;
    } else {
      const kind = state.termSubView; // "prompt" or "dircolors"
      const meta = roleGroupMeta(kind);
      const rolesObj = kind === "dircolors" ? snap.dircolors : snap.prompt;
      const matchedPr = matchingPresetFor(kind, rolesObj);
      const curLbl = recipeLabel(
        kind,
        rolesObj,
        ownerName,
        kind === "dircolors" ? state.dircolorsImportedFrom : state.promptImportedFrom
      );
      const title = kind === "dircolors" ? "File & Directory Colors (LS_COLORS / eza)" : "Starship Prompt Colors";

      const presetBtns = (meta.presets || [])
        .map(
          (pr) =>
            `<button type="button" class="pbtn${matchedPr && matchedPr.id === pr.id ? " active" : ""}" data-role-preset="${esc(kind)}:${esc(pr.id)}" title="${esc(pr.description)}">${esc(pr.label)}</button>`
        )
        .join("");

      const importItems = [
        ...(!state.activeLookId
          ? [
              {
                val: "__live__",
                name: "Active Terminal (unsaved)",
                sub: recipeLabel(kind, kind === "dircolors" ? state.dircolorsSaved : state.promptSaved, null, null),
              },
            ]
          : []),
        ...state.looks.map((lk) => ({
          val: `look:${lk.id}`,
          name: lk.name,
          sub: recipeLabel(kind, kind === "dircolors" ? lk.dircolors : lk.prompt, lk.name, null),
        })),
      ];
      const importMenuHtml = `<div class="import-wrap" data-imp-wrap="${esc(kind)}">
        <button type="button" class="import-btn" id="btn-import-role" data-imp-trig="${esc(kind)}" aria-haspopup="menu" aria-expanded="false" title="Import ${esc(kind)} colors from another Look">+</button>
        <div class="import-menu" role="menu" id="import-role-menu" data-imp-menu="${esc(kind)}" hidden>
          <div class="import-menu-hdr">Import ${kind === "dircolors" ? "Dircolors" : "Prompt"} from Look</div>
          ${importItems
            .map(
              (it) => `<button type="button" class="import-opt" role="menuitem" data-imp-val="${esc(it.val)}" data-imp-name="${esc(it.name)}">
                <span>${esc(it.name)}</span>
                <span class="import-opt-sub">${esc(it.sub)}</span>
              </button>`
            )
            .join("")}
        </div>
      </div>`;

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

      panelHtml = `<section class="inspector-card" aria-label="${esc(title)}">
        <div class="inspector-head">
          <div class="prompt-title-group">
            <span class="prompt-title">${esc(title)}</span>
            <span class="prompt-badge" data-role-badge="${esc(kind)}">${esc(curLbl)}</span>
          </div>
          <div class="prompt-controls">
            ${presetBtns ? `<div class="pill-group">${presetBtns}</div>` : ""}
            ${importMenuHtml}
          </div>
        </div>
        <div class="prompt-grid">${segRows}</div>
      </section>`;
    }

    stage.innerHTML = ghosttyHtml + panelHtml;

    // ─── Event Wiring for Focused Terminal Sub-View ─────────────────────────

    const closeColorMenus = (restoreFocus) => {
      if (!state.openColorMenu) return;
      const prevKey = state.openColorMenu;
      state.openColorMenu = null;
      const menu = stage.querySelector(`[data-pmenu="${CSS.escape(prevKey)}"]`);
      const trig = stage.querySelector(`[data-ptrig="${CSS.escape(prevKey)}"]`);
      if (menu) menu.hidden = true;
      if (trig) {
        trig.setAttribute("aria-expanded", "false");
        if (restoreFocus) trig.focus();
      }
    };

    const closeImportMenu = (restoreFocus) => {
      if (!state.openImportMenu) return;
      state.openImportMenu = null;
      const menu = document.getElementById("import-role-menu");
      const trig = document.getElementById("btn-import-role");
      if (menu) menu.hidden = true;
      if (trig) {
        trig.setAttribute("aria-expanded", "false");
        if (restoreFocus) trig.focus();
      }
    };

    const syncTerminalLive = (kind) => {
      const curSnap = currentTerminalSnapshot();
      const curSf = resolveSurfaceColors(curSnap.pal, curSnap.bgShift, curSnap.surface);
      const nextBg = curSf.bg;
      const wb = stage.querySelector(".shell-wb");
      if (wb) wb.style.background = nextBg;
      const termPre = document.getElementById("shell-term-pre");
      if (termPre) {
        termPre.style.background = nextBg;
        termPre.style.color = curSf.fg;
        termPre.innerHTML = renderShellLines({
          bgPal: curSnap.pal,
          ansiArr: curSnap.pal.ansi,
          promptPal: curSnap.pal,
          surfaceColors: curSf,
          promptRoles: curSnap.prompt,
          dircolorRoles: curSnap.dircolors,
          scheme,
          compact: false,
        });
      }
      const wbSub = document.getElementById("shell-wb-sub");
      if (wbSub) wbSub.textContent = `${curSnap.pal.name} · bg ${nextBg}`;
      const liveAudit = computeAnsiAudit(curSnap.pal.ansi, nextBg);
      stage.querySelectorAll("[data-ansi-chip]").forEach((c) => {
        c.style.background = nextBg;
        const idx = Number(c.dataset.ansiChip);
        const crEl = c.querySelector("[data-ansi-cr]");
        if (crEl && idx > 0) {
          const cr = liveAudit.crs[idx];
          const thr = idx === 8 ? 3.0 : 4.5;
          crEl.textContent = cr.toFixed(1) + ":1";
          crEl.className = "ansi-cr " + (cr >= thr ? "cr-ok" : cr >= 3.0 ? "cr-warn" : "cr-bad");
        }
      });
      const statusEl = document.getElementById("audit-status");
      if (statusEl) {
        statusEl.textContent =
          (liveAudit.notes.length === 0 ? "No contrast warnings" : `${liveAudit.notes.length} contrast note(s)`) + " ▾";
      }
      const lintNoteEl = document.getElementById("audit-lint-note");
      if (lintNoteEl) {
        lintNoteEl.textContent =
          liveAudit.notes.length === 0
            ? `All checked ANSI slots meet readability thresholds against ${nextBg}.`
            : liveAudit.notes.join(" · ");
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
      if (tbgBadge) {
        tbgBadge.textContent = surfaceRecipeLabel(
          curSnap.bgShift,
          curSnap.surface,
          curSnap.look ? curSnap.look.name : null,
          state.surfaceImportedFrom
        );
      }
      const slider = document.getElementById("tbg-slider");
      if (slider && Number(slider.value) !== curSnap.bgShift) slider.value = String(curSnap.bgShift);
      const rstBtn = document.getElementById("btn-tbg-reset");
      if (rstBtn) rstBtn.disabled = curSnap.bgShift === 0;

      if (kind === "surface") {
        const nowSfPr = matchingSurfacePreset(curSnap.bgShift, curSnap.surface);
        stage.querySelectorAll("[data-surface-preset]").forEach((b) => {
          b.classList.toggle("active", Boolean(nowSfPr && b.dataset.surfacePreset === nowSfPr.id));
        });
        for (const seg of SURFACE_META.segments || []) {
          const key = `surface:${seg.id}`;
          const tok = curSnap.surface[seg.id] || "default";
          const hx = curSf[seg.id] || curSnap.pal[seg.id];
          const sw = stage.querySelector(`[data-pswatch="${key}"]`);
          if (sw) {
            sw.style.background = hx;
            sw.title = hx;
          }
          const lbl = stage.querySelector(`[data-plbl="${key}"]`);
          if (lbl) lbl.textContent = tokenLabel(tok);
          const hexEl = stage.querySelector(`[data-sfhex="${seg.id}"]`);
          if (hexEl) hexEl.textContent = hx;
          const menu = stage.querySelector(`[data-pmenu="${key}"]`);
          if (menu) {
            menu.querySelectorAll("[data-popt-tok]").forEach((optBtn) => {
              const isSel = optBtn.dataset.poptTok === tok;
              optBtn.classList.toggle("selected", isSel);
              optBtn.setAttribute("aria-selected", String(isSel));
              const chk = optBtn.querySelector(".color-opt-chk");
              if (chk) chk.textContent = isSel ? "✓" : "";
            });
          }
        }
      } else if (kind) {
        const meta = roleGroupMeta(kind);
        const draft = roleGroupDraft(kind);
        const nowPr = matchingPresetFor(kind, draft);
        const nowLbl = recipeLabel(
          kind,
          draft,
          curSnap.look ? curSnap.look.name : null,
          kind === "dircolors" ? state.dircolorsImportedFrom : state.promptImportedFrom
        );
        const badge = stage.querySelector(`[data-role-badge="${kind}"]`);
        if (badge) badge.textContent = nowLbl;
        stage.querySelectorAll(`[data-role-preset^="${kind}:"]`).forEach((b) => {
          b.classList.toggle("active", Boolean(nowPr && b.dataset.rolePreset.split(":")[1] === nowPr.id));
        });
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
      patchRail();
      patchTopBar();
      patchDock();
    };

    stage.querySelectorAll("[data-jump-sub]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.termSubView = btn.dataset.jumpSub;
        render();
      });
    });

    stage.querySelectorAll("[data-pick-term-pal]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.termPaletteIdx = Number(btn.dataset.pickTermPal);
        render();
      });
    });

    document.getElementById("tbg-slider")?.addEventListener("input", (ev) => {
      state.termBgDraft = Number(ev.target.value) || 0;
      state.surfaceImportedFrom = null;
      syncTerminalLive("surface");
    });
    document.getElementById("btn-tbg-reset")?.addEventListener("click", () => {
      state.termBgDraft = 0;
      state.surfaceImportedFrom = null;
      syncTerminalLive("surface");
    });

    stage.querySelectorAll("[data-surface-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeColorMenus(false);
        closeImportMenu(false);
        const pr = (SURFACE_META.presets || []).find((p) => p.id === btn.dataset.surfacePreset);
        if (!pr) return;
        state.termBgDraft = pr.bgShift || 0;
        state.surfaceDraft = { ...SURFACE_META.defaults, ...(pr.roles || {}) };
        state.surfaceImportedFrom = null;
        syncTerminalLive("surface");
      });
    });

    document.getElementById("audit-drawer")?.addEventListener("toggle", (ev) => {
      state.auditOpen = ev.target.open;
    });

    document.getElementById("btn-import-role")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      closeColorMenus(false);
      const kind = ev.currentTarget.dataset.impTrig;
      const menu = document.getElementById("import-role-menu");
      if (!menu) return;
      const open = state.openImportMenu !== kind;
      state.openImportMenu = open ? kind : null;
      menu.hidden = !open;
      ev.currentTarget.setAttribute("aria-expanded", String(open));
    });

    stage.querySelectorAll("[data-imp-val]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = btn.dataset.impVal;
        const impName = btn.dataset.impName;
        const kind = state.termSubView;
        closeImportMenu(true);
        if (kind === "surface") {
          if (val === "__live__") {
            state.termBgDraft = state.termBgSaved;
            state.surfaceDraft = { ...SURFACE_META.defaults, ...state.surfaceSaved };
          } else if (val.startsWith("look:")) {
            const lk = getLookById(val.slice(5));
            if (!lk) return;
            state.termBgDraft = lk.bgShift || 0;
            state.surfaceDraft = { ...SURFACE_META.defaults, ...(lk.surface || {}) };
          } else {
            return;
          }
          state.surfaceImportedFrom = impName;
          syncTerminalLive("surface");
          return;
        }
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
        if (kind === "dircolors") {
          state.dircolorsDraft = next;
          state.dircolorsImportedFrom = impName;
        } else {
          state.promptDraft = next;
          state.promptImportedFrom = impName;
        }
        syncTerminalLive(kind);
      });
    });

    stage.querySelectorAll("[data-role-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeColorMenus(false);
        closeImportMenu(false);
        const [kind, prId] = btn.dataset.rolePreset.split(":");
        const meta = roleGroupMeta(kind);
        const pr = (meta.presets || []).find((p) => p.id === prId);
        if (!pr) return;
        const next = { ...meta.defaults, ...pr.roles };
        if (kind === "dircolors") {
          state.dircolorsDraft = next;
          state.dircolorsImportedFrom = null;
        } else {
          state.promptDraft = next;
          state.promptImportedFrom = null;
        }
        syncTerminalLive(kind);
      });
    });

    stage.querySelectorAll("[data-ptrig]").forEach((trig) => {
      trig.addEventListener("click", (ev) => {
        ev.stopPropagation();
        closeImportMenu(false);
        const key = trig.dataset.ptrig;
        const wasOpen = state.openColorMenu === key;
        closeColorMenus(false);
        if (wasOpen) return;
        const menu = stage.querySelector(`[data-pmenu="${CSS.escape(key)}"]`);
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
        if (kind === "surface") {
          state.surfaceDraft[segId] = tokId;
          state.surfaceImportedFrom = null;
          syncTerminalLive("surface");
          closeColorMenus(true);
          return;
        }
        const meta = roleGroupMeta(kind);
        const draft = roleGroupDraft(kind);
        const prev = parsePromptStyle(draft[segId] || meta.defaults[segId]);
        draft[segId] = formatPromptStyle({ ...prev, token: tokId });
        if (kind === "dircolors") state.dircolorsImportedFrom = null;
        else state.promptImportedFrom = null;
        syncTerminalLive(kind);
        closeColorMenus(true);
      });
    });

    stage.querySelectorAll("[data-pbold]").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeColorMenus(false);
        closeImportMenu(false);
        const [kind, segId] = btn.dataset.pbold.split(":");
        const meta = roleGroupMeta(kind);
        const draft = roleGroupDraft(kind);
        const prev = parsePromptStyle(draft[segId] || meta.defaults[segId]);
        draft[segId] = formatPromptStyle({ ...prev, bold: !prev.bold });
        if (kind === "dircolors") state.dircolorsImportedFrom = null;
        else state.promptImportedFrom = null;
        syncTerminalLive(kind);
      });
    });

    stage.scrollTop = prevStageScroll;
  }

  // ─── Editors Stage ────────────────────────────────────────────────────────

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
          engineId: eng.id,
          title: `${pal.name} — ${fname}`,
          rightHtml: `<span class="wb-sub">${esc(eng.label)}</span>`,
          bodyHtml: `<pre class="code-pre" style="color:${pal.fg};" data-sync-scroll="1">${renderCodeLines(eng.lines, pal)}</pre>`,
        })}
        ${renderWorkbench({
          pal: palB,
          engineId: eng.id,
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
              engineId: e.id,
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

    const eng = activeEngine(lang.id) || engines[0];
    const termPal = liveTerminalPalette();
    const heroSf = resolveSurfaceColors(pal, state.termBgSaved, state.surfaceSaved);
    const activeLk = state.activeLookId ? getLookById(state.activeLookId) : null;
    const termCaption = activeLk
      ? `Integrated Terminal · ${activeLk.name} (${termPal.name})`
      : `Integrated Terminal · ${termPal.name}`;

    stage.innerHTML = renderWorkbench({
      pal,
      engineId: eng.id,
      title: fname,
      rightHtml: `<select class="wb-sel" id="stage-engine-sel" aria-label="Syntax engine">${engineOptionsHtml}</select>`,
      extraClass: "hero-wb",
      bodyHtml: `<pre class="code-pre" style="color:${pal.fg};">${renderCodeLines(eng.lines, pal)}</pre>
        <div class="wb-term-head" style="background:${pal.bg_surface};color:${pal.fg_muted};border-color:${pal.border};">
          <span>${esc(termCaption)}</span>
          <button type="button" class="wb-term-toggle" id="btn-jump-terminal">Edit in Terminal →</button>
        </div>
        <pre class="term-pre" style="color:${heroSf.fg};background:${heroSf.bg};">${renderShellLines({
          bgPal: pal,
          ansiArr: termPal.ansi,
          promptPal: termPal,
          surfaceColors: heroSf,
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
        if (mIdx >= 0) selectEditorPalette(mIdx);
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
        ? "Apply to Editors"
        : `Apply ${pal.name}`;
      applyBtn.title = isMain ? "Already your active Main theme" : `Set ${pal.name} for editors (${mod}↵)`;

      appsBtn.disabled = !eligible;
      appsBtn.textContent = editorExcCount ? `Apps (${editorExcCount}) ▾` : "Apps ▾";
      appsBtn.setAttribute("aria-expanded", String(state.popoverOpen));

      undoBtn.disabled = state.busy || !histN;
      undoBtn.textContent = "Undo";
      undoBtn.title = histN
        ? `Undo last applied change${st.lastUndoLabel ? ` (${st.lastUndoLabel})` : ""} (${mod}Z or U)`
        : "Nothing to undo";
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
    const unapplied = !terminalDraftMatchesLive();
    const canSaveInPlace = Boolean(!IS_PUBLIC_ONLY && snap.look && snap.look.source === "private" && snap.isEdited);
    const hasUnsavedEdits = snap.look ? snap.isEdited : unapplied || state.termIsNewDraft;
    const activeLk = state.activeLookId ? getLookById(state.activeLookId) : null;
    const activeTermLbl = activeLk ? activeLk.name : displayName(liveTerminalPaletteId());

    pillsEl.innerHTML =
      `<button type="button" class="dock-pill live" id="pill-jump-active-term" title="Jump to active live Terminal Look">Active: ${esc(activeTermLbl)}</button>` +
      (snap.look && snap.isEdited
        ? `<span class="dock-pill pin">Unsaved edits</span>`
        : snap.look && !snap.isEdited && unapplied && snap.look.id === state.activeLookId
        ? `<span class="dock-pill pin" title="Saved Look on disk differs from your live terminal — click Apply to sync">Live differs</span>`
        : !snap.look
        ? `<span class="dock-pill pin">Unsaved look</span>`
        : "");
    document.getElementById("pill-jump-active-term")?.addEventListener("click", () => {
      loadLiveTerminalIntoDraft();
      state.termSubView = "overview";
      render();
    });

    if (actionsEl.dataset.mode !== "terminal") {
      actionsEl.dataset.mode = "terminal";
      actionsEl.innerHTML = `
        <button type="button" class="btn ghost" id="btn-term-discard"></button>
        <button type="button" class="btn" id="btn-save-current">Save</button>
        <button type="button" class="btn" id="btn-save-look" aria-haspopup="dialog">Save As…</button>
        <button type="button" class="btn primary" id="btn-apply-term"></button>
        <button type="button" class="btn ghost" id="btn-undo"></button>
        <button type="button" class="btn ghost" id="btn-done" title="Stop local Studio server (keeps applied themes)">Done</button>
      `;
      document.getElementById("btn-term-discard").addEventListener("click", () => {
        const curLk = state.termNodeId !== "__draft__" ? getLookById(state.termNodeId) : null;
        if (curLk) {
          const pIdx = DATA.palettes.findIndex((p) => p.id === curLk.palette);
          if (pIdx >= 0) state.termPaletteIdx = pIdx;
          state.termBgDraft = curLk.bgShift || 0;
          state.surfaceDraft = { ...SURFACE_META.defaults, ...(curLk.surface || {}) };
          state.promptDraft = { ...PROMPT_META.defaults, ...curLk.prompt };
          state.dircolorsDraft = { ...DIRCOLOR_META.defaults, ...curLk.dircolors };
          state.surfaceImportedFrom = null;
          state.promptImportedFrom = null;
          state.dircolorsImportedFrom = null;
        } else {
          loadLiveTerminalIntoDraft();
        }
        render();
      });
      document.getElementById("btn-save-current").addEventListener("click", () => {
        const curSnap = currentTerminalSnapshot();
        if (!canMutateSelected() || !curSnap.look || curSnap.look.source !== "private" || !curSnap.isEdited) return;
        const p = DATA.palettes[state.termPaletteIdx];
        sendMutation("/api/looks/save", {
          id: curSnap.look.id,
          name: curSnap.look.name,
          palette: p.id,
          bgShift: state.termBgDraft,
          surface: { ...state.surfaceDraft },
          prompt: { ...state.promptDraft },
          dircolors: { ...state.dircolorsDraft },
          apply: false,
        });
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
          surface: { ...state.surfaceDraft },
          prompt: { ...state.promptDraft },
          dircolors: { ...state.dircolorsDraft },
          lookId: effectiveDraftLookId(),
        });
      });
      document.getElementById("btn-undo").addEventListener("click", () => sendMutation("/api/undo", {}));
      document.getElementById("btn-done").addEventListener("click", () => shutdownStudio());
    }

    const discBtn = document.getElementById("btn-term-discard");
    const saveCurBtn = document.getElementById("btn-save-current");
    const saveBtn = document.getElementById("btn-save-look");
    const applyBtn = document.getElementById("btn-apply-term");
    const undoBtn = document.getElementById("btn-undo");
    const doneBtn = document.getElementById("btn-done");

    discBtn.hidden = !hasUnsavedEdits;
    discBtn.disabled = state.busy;
    discBtn.textContent = "Discard";
    discBtn.title = snap.look ? `Revert edits back to saved '${snap.look.name}'` : "Discard edits and return to active live terminal";

    saveCurBtn.hidden = IS_PUBLIC_ONLY || !(snap.look && snap.look.source === "private");
    saveCurBtn.disabled = !eligible || !canSaveInPlace;
    saveCurBtn.title = canSaveInPlace
      ? `Save edits to '${snap.look.name}' without changing your live terminal`
      : "No unsaved edits to this Look";

    saveBtn.hidden = IS_PUBLIC_ONLY;
    saveBtn.disabled = !eligible || IS_PUBLIC_ONLY;
    saveBtn.setAttribute("aria-expanded", String(state.savePopoverOpen));
    saveBtn.title = "Save as a new named Look (with or without applying)";

    applyBtn.disabled = !eligible || !unapplied;
    applyBtn.textContent = unapplied
      ? snap.look && !snap.isEdited
        ? `Apply ${snap.look.name}`
        : "Apply to Terminal"
      : "✓ Active Terminal";
    applyBtn.title = unapplied
      ? `Apply theme, surface, prompt & dircolors atomically (${mod}↵)`
      : "Matches your active live Terminal settings";

    undoBtn.disabled = state.busy || !histN;
    undoBtn.textContent = "Undo";
    undoBtn.title = histN
      ? `Undo last applied change${st.lastUndoLabel ? ` (${st.lastUndoLabel})` : ""} (${mod}Z or U)`
      : "Nothing to undo";
    doneBtn.disabled = state.busy;

    if (!state.savePopoverOpen) {
      savePopEl.hidden = true;
    } else if (!savePopEl.hidden && document.activeElement && savePopEl.contains(document.activeElement)) {
      // Preserve typing focus inside Save Look form
    } else {
      savePopEl.hidden = false;
      const defaultName =
        snap.look && snap.look.source === "private"
          ? `${snap.look.name} Copy`
          : snap.bgShift < 0
          ? `${snap.pal.name} Deep`
          : snap.pal.name;
      savePopEl.innerHTML = `
        <div class="popover-head">
          <span>Save Look As…</span>
          <button type="button" class="btn sm ghost" id="close-save-pop">Close</button>
        </div>
        <form class="save-form" id="save-look-form">
          <input type="text" class="save-input" id="save-look-name" value="${esc(defaultName)}" placeholder="e.g. Nosferatu Deep" maxlength="60" required />
          <div class="save-hint" id="save-look-hint"></div>
          <div class="save-actions">
            <button type="button" class="btn sm ghost" id="cancel-save-look">Cancel</button>
            <button type="submit" class="btn sm" id="confirm-save-only" data-apply="0">Save</button>
            <button type="button" class="btn sm primary" id="confirm-save-apply" data-apply="1">Save &amp; Apply</button>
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
          hintEl.textContent = `Overwrites '${slug}' — custom Surface, Prompt & Dircolors inherit this name.`;
        } else if (existing && existing.source === "repo") {
          hintEl.textContent = `Warning: shadows built-in Look '${slug}' in ~/.config/dot/looks/${slug}.toml.`;
        } else {
          hintEl.textContent = `Saves ~/.config/dot/looks/${slug}.toml — custom Surface, Prompt & Dircolors inherit this name.`;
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
      const submitSaveAs = (applyNow) => {
        const nm = nameInp.value.trim();
        if (!nm) {
          nameInp.focus();
          return;
        }
        state.savePopoverOpen = false;
        const p = DATA.palettes[state.termPaletteIdx];
        sendMutation("/api/looks/save", {
          name: nm,
          palette: p.id,
          bgShift: state.termBgDraft,
          surface: { ...state.surfaceDraft },
          prompt: { ...state.promptDraft },
          dircolors: { ...state.dircolorsDraft },
          apply: applyNow,
        });
      };
      document.getElementById("save-look-form")?.addEventListener("submit", (ev) => {
        ev.preventDefault();
        submitSaveAs(false);
      });
      document.getElementById("confirm-save-apply")?.addEventListener("click", () => {
        submitSaveAs(true);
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
    if (state.openImportMenu) {
      const wrap = document.querySelector(`[data-imp-wrap="${CSS.escape(state.openImportMenu)}"]`);
      if (!wrap || !wrap.contains(e.target)) {
        const menu = document.getElementById("import-role-menu");
        const trig = document.getElementById("btn-import-role");
        if (menu) menu.hidden = true;
        if (trig) trig.setAttribute("aria-expanded", "false");
        state.openImportMenu = null;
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
      const isSaveOnly = endpoint === "/api/looks/save" && body && body.apply === false;
      adoptState(json.state, {
        syncTerminal:
          endpoint === "/api/terminal" ||
          (endpoint === "/api/looks/save" && !isSaveOnly) ||
          endpoint === "/api/undo" ||
          endpoint === "/api/prompt" ||
          endpoint === "/api/dircolors" ||
          endpoint === "/api/terminal-bg",
      });
      if (isSaveOnly && json.ok && json.savedLookId) {
        const savedLk = getLookById(json.savedLookId);
        if (savedLk) {
          const pIdx = DATA.palettes.findIndex((p) => p.id === savedLk.palette);
          if (pIdx >= 0) state.termPaletteIdx = pIdx;
          state.termNodeId = savedLk.id;
          state.termIsNewDraft = false;
          state.termBgDraft = savedLk.bgShift || 0;
          state.surfaceDraft = { ...SURFACE_META.defaults, ...(savedLk.surface || {}) };
          state.promptDraft = { ...PROMPT_META.defaults, ...savedLk.prompt };
          state.dircolorsDraft = { ...DIRCOLOR_META.defaults, ...savedLk.dircolors };
          state.surfaceImportedFrom = null;
          state.promptImportedFrom = null;
          state.dircolorsImportedFrom = null;
        }
      }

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
      if (mySeq !== state.reqSeq || state.connectionState !== "live") return;
      state.connectionState = "lost";
      state.popoverOpen = false;
      state.savePopoverOpen = false;
      render();
    }
  }

  async function shutdownStudio() {
    if (state.connectionState !== "live" || state.busy) return;
    ++state.reqSeq;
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
    if (state.workspace === "editors") {
      const vis = visibleEditorPalettes();
      if (vis.length && !vis.some((it) => it.idx === state.editorThemeIdx)) {
        selectEditorPalette(vis[0].idx);
        return;
      }
    }
    patchRail();
    patchDock();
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
      if (state.termCompareLookId) {
        state.termCompareLookId = null;
      } else {
        const other = state.looks.find((lk) => lk.id !== state.termNodeId);
        state.termCompareLookId = other ? other.id : !state.activeLookId && state.termNodeId !== "__draft__" ? "__live__" : null;
      }
    }
    render();
  });

  document.getElementById("compare-sel").addEventListener("change", (e) => {
    const val = e.target.value;
    if (state.workspace === "editors" && val.startsWith("palidx:")) {
      state.editorCompareIdx = Number(val.slice(7));
    } else {
      state.termCompareLookId = val || null;
    }
    render();
  });

  window.addEventListener("keydown", (e) => {
    const target = e.target;
    const inSearch = target === searchInput;
    const inInput = target && (target.tagName === "INPUT" || target.tagName === "SELECT" || target.tagName === "TEXTAREA");
    const onInteractive = target && Boolean(target.closest("button, summary, a, select, input, textarea"));
    const onRailRow = target && Boolean(target.closest(".tbtn, .look-child-btn"));

    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey) {
      if (e.key.toLowerCase() === "z" && !inInput && state.connectionState === "live" && !e.repeat) {
        if (state.studio && Number(state.studio.historyCount || 0) > 0 && !state.busy) {
          e.preventDefault();
          sendMutation("/api/undo", {});
        }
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
            surface: { ...state.surfaceDraft },
            prompt: { ...state.promptDraft },
            dircolors: { ...state.dircolorsDraft },
            lookId: effectiveDraftLookId(),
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
      if (state.openImportMenu) {
        state.openImportMenu = null;
        const menu = document.getElementById("import-role-menu");
        const trig = document.getElementById("btn-import-role");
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
        state.termCompareLookId = null;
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

    if (state.popoverOpen || state.savePopoverOpen || state.openImportMenu) return;

    if (inSearch && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      if (state.workspace === "editors") {
        const vis = visibleEditorPalettes();
        if (!vis.length) return;
        const pos = vis.findIndex((it) => it.idx === state.editorThemeIdx);
        const next = e.key === "ArrowDown" ? vis[(pos + 1) % vis.length] : vis[(pos - 1 + vis.length) % vis.length];
        selectEditorPalette(next.idx);
      } else {
        const vis = visibleTerminalNodeIds();
        if (!vis.length) return;
        const pos = vis.indexOf(state.termNodeId);
        const nextIdx =
          pos < 0
            ? e.key === "ArrowDown"
              ? 0
              : vis.length - 1
            : e.key === "ArrowDown"
            ? (pos + 1) % vis.length
            : (pos - 1 + vis.length) % vis.length;
        selectTerminalLookNode(vis[nextIdx]);
      }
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
      if (state.workspace === "editors") {
        const vis = visibleEditorPalettes();
        if (!vis.length) return;
        const pos = vis.findIndex((it) => it.idx === state.editorThemeIdx);
        selectEditorPalette(vis[(pos + 1) % vis.length].idx, { moveFocus: onRailRow });
      } else {
        const vis = visibleTerminalNodeIds();
        if (!vis.length) return;
        const pos = vis.indexOf(state.termNodeId);
        const nextIdx = pos < 0 ? 0 : (pos + 1) % vis.length;
        selectTerminalLookNode(vis[nextIdx], { moveFocus: onRailRow });
      }
    } else if (e.key === "ArrowUp" || e.key === "k") {
      e.preventDefault();
      if (state.workspace === "editors") {
        const vis = visibleEditorPalettes();
        if (!vis.length) return;
        const pos = vis.findIndex((it) => it.idx === state.editorThemeIdx);
        selectEditorPalette(vis[(pos - 1 + vis.length) % vis.length].idx, { moveFocus: onRailRow });
      } else {
        const vis = visibleTerminalNodeIds();
        if (!vis.length) return;
        const pos = vis.indexOf(state.termNodeId);
        const nextIdx = pos < 0 ? vis.length - 1 : (pos - 1 + vis.length) % vis.length;
        selectTerminalLookNode(vis[nextIdx], { moveFocus: onRailRow });
      }
    } else if (e.key === "ArrowRight" || e.key === "l") {
      e.preventDefault();
      if (state.workspace === "editors") {
        state.langIdx = (state.langIdx + 1) % CODE_LANGS.length;
        render();
      } else if (!isComparing()) {
        const curI = TERM_SUBVIEWS.indexOf(state.termSubView);
        state.termSubView = TERM_SUBVIEWS[(curI + 1) % TERM_SUBVIEWS.length];
        render();
      }
    } else if (e.key === "ArrowLeft" || e.key === "h") {
      e.preventDefault();
      if (state.workspace === "editors") {
        state.langIdx = (state.langIdx - 1 + CODE_LANGS.length) % CODE_LANGS.length;
        render();
      } else if (!isComparing()) {
        const curI = TERM_SUBVIEWS.indexOf(state.termSubView);
        state.termSubView = TERM_SUBVIEWS[(curI - 1 + TERM_SUBVIEWS.length) % TERM_SUBVIEWS.length];
        render();
      }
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
      if (state.studio && Number(state.studio.historyCount || 0) > 0 && !state.busy) {
        sendMutation("/api/undo", {});
      }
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
        if (state.connectionState !== "live") return;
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
