  // Live server mutations, heartbeat, keyboard navigation, and bootstrap.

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
          endpoint === "/api/undo",
      });
      if (isSaveOnly && json.ok && json.savedLookId) {
        const savedLk = getLookById(json.savedLookId);
        if (savedLk) {
          const pIdx = DATA.palettes.findIndex((p) => p.id === savedLk.palette);
          if (pIdx >= 0) state.termPaletteIdx = pIdx;
          state.termNodeId = savedLk.id;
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
        state.termCompareLookId = other
          ? other.id
          : state.termNodeId !== FOLLOW_MAIN_NODE
          ? FOLLOW_MAIN_NODE
          : isLiveCustomCli() && state.termNodeId !== "__draft__"
          ? "__live__"
          : null;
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
        } else {
          const curSnap = currentTerminalSnapshot();
          if (curSnap.isFollowMain && !isLiveFollowMain()) {
            e.preventDefault();
            sendMutation("/api/terminal", {
              followMain: true,
              bgShift: 0,
              surface: { ...SURFACE_META.defaults },
              prompt: { ...PROMPT_META.defaults },
              dircolors: { ...DIRCOLOR_META.defaults },
            });
          } else if (curSnap.look && curSnap.look.source === "private" && curSnap.isEdited) {
            e.preventDefault();
            const p = DATA.palettes[state.termPaletteIdx];
            sendMutation("/api/looks/save", {
              id: curSnap.look.id,
              name: curSnap.look.name,
              palette: p.id,
              bgShift: state.termBgDraft,
              surface: { ...state.surfaceDraft },
              prompt: { ...state.promptDraft },
              dircolors: { ...state.dircolorsDraft },
              apply: true,
            });
          } else if (curSnap.look && !terminalDraftMatchesLive()) {
            e.preventDefault();
            sendMutation("/api/terminal", { lookId: curSnap.look.id });
          }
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
