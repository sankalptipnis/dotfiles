  // Studio state initialization, selectors, draft/live sync, and chrome theme.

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
    if (initLookId) {
      const lk = initLooks.find((l) => l.id === initLookId);
      if (lk) {
        const i = DATA.palettes.findIndex((p) => p.id === lk.palette);
        if (i >= 0) return i;
      }
    }
    if (DATA.terminalPalette) {
      const i = DATA.palettes.findIndex((p) => p.id === DATA.terminalPalette);
      if (i >= 0) return i;
    }
    const i = DATA.palettes.findIndex((p) => p.id === DATA.initialTheme);
    return Math.max(0, i);
  }

  const FOLLOW_MAIN_NODE = "__follow_main__";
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
    // Which Look node is expanded/selected in the rail ("__follow_main__", a look.id, or "__draft__" for CLI-custom)
    termNodeId: initValidLookId || FOLLOW_MAIN_NODE,
    termSubView: "overview", // "overview" | "theme" | "surface" | "prompt" | "dircolors"
    termPaletteIdx: findInitialTerminalPalIdx(),
    termCompareLookId: null, // look.id | "__follow_main__" | "__live__" | null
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
    openImportMenu: null, // "surface" | "prompt" | "dircolors" | null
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
    if (state.activeLookId) {
      const actLk = getLookById(state.activeLookId);
      if (actLk && PALETTE_BY_ID.has(actLk.palette)) return actLk.palette;
    }
    if (DATA.terminalPalette && PALETTE_BY_ID.has(DATA.terminalPalette)) {
      return DATA.terminalPalette;
    }
    return activeMainId() || DATA.palettes[0].id;
  }

  function liveTerminalPalette() {
    return PALETTE_BY_ID.get(liveTerminalPaletteId()) || DATA.palettes[0];
  }

  function getLookById(lid) {
    return state.looks.find((l) => l.id === lid) || null;
  }

  function activeMainPalette() {
    const idx = activeMainIdx();
    return (idx >= 0 ? DATA.palettes[idx] : null) || DATA.palettes[0];
  }

  function followMainLookObject() {
    const pal = activeMainPalette();
    return {
      id: FOLLOW_MAIN_NODE,
      name: "Follow Main",
      description: `Follows your Main theme (${pal.name}) with default terminal settings`,
      palette: pal.id,
      bgShift: 0,
      bgHex: pal.bg,
      surface: { ...SURFACE_META.defaults },
      prompt: { ...PROMPT_META.defaults },
      dircolors: { ...DIRCOLOR_META.defaults },
      source: "repo",
      isFollowMain: true,
      dots: pal.dots.slice(2, 5),
    };
  }

  function isLiveFollowMain() {
    if (state.activeLookId) return false;
    if (!state.studio) {
      if (typeof DATA.terminalFollowsMain === "boolean") return DATA.terminalFollowsMain;
      if (DATA.terminalLook) return false;
    }
    const exc = (state.studio && state.studio.exceptions) || {};
    if (exc.ghostty || exc.shell) return false;
    if (state.termBgSaved !== 0) return false;
    if (!rolesEqual(state.surfaceSaved, SURFACE_META.defaults, SURFACE_META.segments)) return false;
    if (!rolesEqual(state.promptSaved, PROMPT_META.defaults, PROMPT_META.segments)) return false;
    if (!rolesEqual(state.dircolorsSaved, DIRCOLOR_META.defaults, DIRCOLOR_META.segments)) return false;
    return true;
  }

  function isLiveCustomCli() {
    return !state.activeLookId && !isLiveFollowMain();
  }

  function activeTerminalNodeId() {
    if (state.activeLookId && getLookById(state.activeLookId)) return state.activeLookId;
    return isLiveFollowMain() ? FOLLOW_MAIN_NODE : "__draft__";
  }

  function isSelectedLookEditable() {
    if (state.connectionState !== "live" || IS_PUBLIC_ONLY) return false;
    if (state.termNodeId === FOLLOW_MAIN_NODE || state.termNodeId === "__draft__") return false;
    const lk = getLookById(state.termNodeId);
    return Boolean(lk && lk.source === "private");
  }

  function loadLookIntoDraft(lk) {
    if (!lk) return;
    const pIdx = DATA.palettes.findIndex((p) => p.id === lk.palette);
    if (pIdx >= 0) state.termPaletteIdx = pIdx;
    state.termNodeId = lk.id;
    state.termBgDraft = lk.bgShift || 0;
    state.surfaceDraft = { ...SURFACE_META.defaults, ...(lk.surface || {}) };
    state.promptDraft = { ...PROMPT_META.defaults, ...lk.prompt };
    state.dircolorsDraft = { ...DIRCOLOR_META.defaults, ...lk.dircolors };
    state.surfaceImportedFrom = null;
    state.promptImportedFrom = null;
    state.dircolorsImportedFrom = null;
  }

  function openSaveLookPopover() {
    if (state.connectionState !== "live" || IS_PUBLIC_ONLY || state.busy) return;
    state.savePopoverOpen = true;
    patchDock();
    const inp = document.getElementById("save-look-name");
    inp?.focus();
    inp?.select();
  }

  function saveEditedLook(lk, applyNow) {
    if (!lk || lk.source !== "private") return;
    const p = DATA.palettes[state.termPaletteIdx];
    sendMutation("/api/looks/save", {
      id: lk.id,
      name: lk.name,
      description: lk.description || "",
      palette: p.id,
      bgShift: state.termBgDraft,
      surface: { ...state.surfaceDraft },
      prompt: { ...state.promptDraft },
      dircolors: { ...state.dircolorsDraft },
      apply: Boolean(applyNow),
    });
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

  function surfaceEqual(bgA, sfA, bgB, sfB) {
    if ((bgA || 0) !== (bgB || 0)) return false;
    return rolesEqual(sfA || SURFACE_META.defaults, sfB || SURFACE_META.defaults, SURFACE_META.segments);
  }

  function surfaceRecipeLabel(bgShift, sfRoles, ownerLookName, importedFrom) {
    if (importedFrom) return importedFrom;
    if (surfaceEqual(bgShift, sfRoles, 0, SURFACE_META.defaults)) {
      return "Default";
    }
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
    if (importedFrom) return importedFrom;
    const meta = roleGroupMeta(kind);
    if (rolesEqual(rolesObj, meta.defaults, meta.segments)) {
      return "Default";
    }
    if (ownerLookName) {
      const owner = state.looks.find((lk) => lk.name === ownerLookName);
      if (owner) {
        const ownerRoles = kind === "dircolors" ? owner.dircolors : owner.prompt;
        if (rolesEqual(rolesObj, ownerRoles, meta.segments)) {
          return owner.name;
        }
      }
    }
    for (const lk of state.looks) {
      const lkRoles = kind === "dircolors" ? lk.dircolors : lk.prompt;
      if (rolesEqual(rolesObj, lkRoles, meta.segments)) {
        return lk.name;
      }
    }
    return "Custom";
  }

  function terminalDraftMatchesLive() {
    if (state.termNodeId === FOLLOW_MAIN_NODE) return isLiveFollowMain();
    if (state.termNodeId === "__draft__") return isLiveCustomCli();
    const draftPal = DATA.palettes[state.termPaletteIdx];
    if (!draftPal) return true;
    const lk = getLookById(state.termNodeId);
    const effLookId = lk && lookMatchesDraft(lk) ? lk.id : null;
    if (draftPal.id !== liveTerminalPaletteId()) return false;
    if (!surfaceEqual(state.termBgDraft, state.surfaceDraft, state.termBgSaved, state.surfaceSaved)) return false;
    if (!rolesEqual(state.promptDraft, state.promptSaved, PROMPT_META.segments)) return false;
    if (!rolesEqual(state.dircolorsDraft, state.dircolorsSaved, DIRCOLOR_META.segments)) return false;
    if ((effLookId || null) !== (state.activeLookId || null)) return false;
    return true;
  }

  function isComparing() {
    return state.workspace === "editors" ? state.editorCompareIdx >= 0 : Boolean(state.termCompareLookId);
  }

  function currentTerminalSnapshot() {
    if (state.peekingActive && !state.termCompareLookId) {
      const actLk = state.activeLookId
        ? getLookById(state.activeLookId)
        : isLiveFollowMain()
        ? followMainLookObject()
        : null;
      return {
        pal: liveTerminalPalette(),
        bgShift: state.termBgSaved,
        surface: state.surfaceSaved,
        prompt: state.promptSaved,
        dircolors: state.dircolorsSaved,
        look: actLk,
        title: actLk ? actLk.name : `${liveTerminalPalette().name} (Custom CLI)`,
        isEdited: false,
        isFollowMain: Boolean(actLk && actLk.isFollowMain),
        isEditable: false,
      };
    }
    if (state.termNodeId === FOLLOW_MAIN_NODE) {
      const fm = followMainLookObject();
      const pal = activeMainPalette();
      return {
        pal,
        bgShift: 0,
        surface: fm.surface,
        prompt: fm.prompt,
        dircolors: fm.dircolors,
        look: fm,
        title: fm.name,
        isEdited: false,
        isFollowMain: true,
        isEditable: false,
      };
    }
    if (state.termNodeId === "__draft__") {
      const pal = liveTerminalPalette();
      return {
        pal,
        bgShift: state.termBgSaved,
        surface: state.surfaceSaved,
        prompt: state.promptSaved,
        dircolors: state.dircolorsSaved,
        look: null,
        title: `${pal.name} (Custom CLI)`,
        isEdited: false,
        isFollowMain: false,
        isEditable: false,
      };
    }
    const pal = DATA.palettes[state.termPaletteIdx] || DATA.palettes[0];
    const nodeLook = getLookById(state.termNodeId);
    const editable = Boolean(nodeLook && nodeLook.source === "private" && !IS_PUBLIC_ONLY && state.connectionState === "live");
    const edited = editable && nodeLook ? !lookMatchesDraft(nodeLook) : false;
    return {
      pal,
      bgShift: state.termBgDraft,
      surface: state.surfaceDraft,
      prompt: state.promptDraft,
      dircolors: state.dircolorsDraft,
      look: nodeLook,
      title: nodeLook ? nodeLook.name : pal.name,
      isEdited: edited,
      isFollowMain: false,
      isEditable: editable,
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
    state.termNodeId = activeTerminalNodeId();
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
    const prevSelectedLook = getLookById(state.termNodeId);
    const prevSelectedSource = prevSelectedLook ? prevSelectedLook.source : null;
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

    const nextSelectedLook = getLookById(state.termNodeId);
    const shadowedDeleted = Boolean(
      prevSelectedSource === "private" && nextSelectedLook && nextSelectedLook.source !== "private"
    );
    const deletedSelected =
      state.termNodeId !== FOLLOW_MAIN_NODE &&
      ((state.termNodeId === "__draft__" && !isLiveCustomCli()) ||
        (state.termNodeId !== "__draft__" && !nextSelectedLook));
    if (deletedSelected) {
      state.termNodeId = activeTerminalNodeId();
    }
    if (
      state.termCompareLookId &&
      ((state.termCompareLookId === "__live__" && !isLiveCustomCli()) ||
        (state.termCompareLookId !== "__live__" &&
          state.termCompareLookId !== FOLLOW_MAIN_NODE &&
          !getLookById(state.termCompareLookId)))
    ) {
      state.termCompareLookId = null;
    }
    if (syncTerminal || wasSynced || deletedSelected) {
      loadLiveTerminalIntoDraft();
    } else if (shadowedDeleted && nextSelectedLook) {
      loadLookIntoDraft(nextSelectedLook);
    }
  }

  // Finalize initial selected Terminal Look node using unified helpers
  state.termNodeId = activeTerminalNodeId();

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
