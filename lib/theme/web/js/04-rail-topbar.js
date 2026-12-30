  // Static controls, sidebar rail tree, top bar, attention bar, and sync scroll.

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
      if (state.connectionState !== "live" || IS_PUBLIC_ONLY) return;
      state.savePopoverOpen = true;
      patchDock();
      const inp = document.getElementById("save-look-name");
      inp?.focus();
      inp?.select();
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
    return isLiveCustomCli() && !state.searchQuery.trim();
  }

  function showFollowMainNode() {
    const q = state.searchQuery.trim().toLowerCase();
    if (!q) return true;
    const pal = activeMainPalette();
    return "follow main".includes(q) || pal.name.toLowerCase().includes(q) || pal.id.toLowerCase().includes(q);
  }

  function visibleTerminalNodeIds() {
    const ids = [];
    if (showTerminalDraftNode()) ids.push("__draft__");
    const vis = visibleTerminalLooks();
    const repoLooks = vis.filter((lk) => lk.source !== "private");
    const privLooks = vis.filter((lk) => lk.source === "private");
    if (showFollowMainNode()) ids.push(FOLLOW_MAIN_NODE);
    for (const lk of repoLooks) ids.push(lk.id);
    for (const lk of privLooks) ids.push(lk.id);
    return ids;
  }

  function selectTerminalLookNode(nodeId, opts) {
    if (nodeId === "__draft__") {
      if (state.termNodeId !== "__draft__") {
        loadLiveTerminalIntoDraft();
        state.termNodeId = "__draft__";
      }
      state.termSubView = "overview";
    } else if (nodeId === FOLLOW_MAIN_NODE) {
      const fm = followMainLookObject();
      const palIdx = DATA.palettes.findIndex((p) => p.id === fm.palette);
      if (palIdx >= 0) state.termPaletteIdx = palIdx;
      state.termNodeId = FOLLOW_MAIN_NODE;
      state.termBgDraft = 0;
      state.surfaceDraft = { ...SURFACE_META.defaults };
      state.promptDraft = { ...PROMPT_META.defaults };
      state.dircolorsDraft = { ...DIRCOLOR_META.defaults };
      state.surfaceImportedFrom = null;
      state.promptImportedFrom = null;
      state.dircolorsImportedFrom = null;
      state.termSubView = "overview";
      if (state.termCompareLookId === FOLLOW_MAIN_NODE) {
        const other = state.looks[0];
        state.termCompareLookId = other ? other.id : null;
      }
    } else if (state.termNodeId === nodeId) {
      // Clicking the already-expanded Look header returns to Overview without discarding edits
      state.termSubView = "overview";
    } else {
      const lk = getLookById(nodeId);
      if (!lk) return;
      const palIdx = DATA.palettes.findIndex((p) => p.id === lk.palette);
      if (palIdx < 0) return;
      state.termNodeId = lk.id;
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
        state.termCompareLookId = other ? other.id : FOLLOW_MAIN_NODE;
      }
    }
    state.savePopoverOpen = false;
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
      const repoLooks = visLooks.filter((lk) => lk.source !== "private");
      const privLooks = visLooks.filter((lk) => lk.source === "private");
      const showFM = showFollowMainNode();
      const totalLooks = state.looks.length + 1;
      const shownLooks = visLooks.length + (showFM ? 1 : 0);
      document.getElementById("rail-heading").textContent = "Terminal Looks";
      document.getElementById("rail-count").textContent = state.searchQuery.trim()
        ? `${shownLooks}/${totalLooks}`
        : `${totalLooks}`;
      searchEl.placeholder = "Filter terminal looks…";

      const snap = currentTerminalSnapshot();
      const isLive = state.connectionState === "live";
      const showDraftNode = showTerminalDraftNode();
      const liveFollowMain = isLiveFollowMain();

      const renderLookItem = (lk) => {
        const isFM = Boolean(lk.isFollowMain);
        const pal = isFM ? activeMainPalette() : PALETTE_BY_ID.get(lk.palette) || DATA.palettes[0];
        const isSel = state.termNodeId === lk.id;
        const isAct = isFM ? liveFollowMain : state.activeLookId === lk.id;
        const edited = !isFM && lk.source === "private" && isSel && !lookMatchesDraft(lk);
        const tileBg = isSel ? adjustTerminalBg(snap.pal.bg, snap.bgShift) : lk.bgHex || pal.bg;
        const dots = (lk.dots || pal.dots.slice(2, 5)).map((c) => `<i style="background:${c}"></i>`).join("");
        const delBtn =
          isLive && !isFM && lk.source === "private"
            ? `<button type="button" class="tbtn-del" data-del-look="${esc(lk.id)}" title="Delete private look '${esc(lk.name)}'" aria-label="Delete ${esc(lk.name)}">×</button>`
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
      };

      let html = "";
      if (showDraftNode) {
        const isSel = state.termNodeId === "__draft__";
        const draftPal = liveTerminalPalette();
        const draftBg = adjustTerminalBg(draftPal.bg, state.termBgSaved);
        const draftPr = state.promptSaved;
        const draftDc = state.dircolorsSaved;
        const draftDots = [
          (draftPal.promptTokens && draftPal.promptTokens[parsePromptStyle(draftPr.directory).token]) || draftPal.accent,
          (draftPal.promptTokens && draftPal.promptTokens[parsePromptStyle(draftPr.git_branch).token]) || draftPal.accent,
          (draftPal.promptTokens && draftPal.promptTokens[parsePromptStyle(draftDc.dir).token]) || draftPal.accent,
        ]
          .map((c) => `<i style="background:${c}"></i>`)
          .join("");
        html += `<div class="tbtn-row">
          <button type="button" class="tbtn${isSel && state.termSubView === "overview" ? " active" : ""}" role="option" aria-selected="${String(isSel)}" tabindex="${isSel ? 0 : -1}" data-look-node="__draft__">
            <span class="look-chevron">${isSel ? "▾" : "▸"}</span>
            <span class="ttile" style="background:${draftBg}">${draftDots}</span>
            <span class="tinfo">
              <span class="tname">${esc(draftPal.name)}</span>
              <span class="tbadges">
                <span class="tpin-tag">CLI</span>
                <span class="tdot-main" title="Active live terminal"></span>
              </span>
            </span>
          </button>
        </div>`;
        if (isSel) html += buildLookChildrenHtml(snap);
      }

      const builtInItems = [...(showFM ? [followMainLookObject()] : []), ...repoLooks];
      if (builtInItems.length) {
        html += `<div class="rail-section">Built-in</div>` + builtInItems.map(renderLookItem).join("");
      }
      if (privLooks.length) {
        html += `<div class="rail-section">Private</div>` + privLooks.map(renderLookItem).join("");
      }
      if (!builtInItems.length && !privLooks.length && !showDraftNode) {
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
      ...(state.termNodeId !== FOLLOW_MAIN_NODE ? [{ id: FOLLOW_MAIN_NODE, label: "Follow Main" }] : []),
      ...(isLiveCustomCli() && state.termNodeId !== "__draft__" ? [{ id: "__live__", label: "Active Terminal (CLI)" }] : []),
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
