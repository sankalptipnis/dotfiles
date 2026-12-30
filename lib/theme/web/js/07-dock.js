  // Bottom action dock, toast notifications, and popovers.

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
    const isPrivate = Boolean(snap.look && snap.look.source === "private");
    const isEdited = Boolean(isPrivate && snap.isEdited);
    const activeLk = state.activeLookId ? getLookById(state.activeLookId) : null;
    const activeTermLbl = activeLk
      ? activeLk.name
      : isLiveFollowMain()
      ? "Follow Main"
      : `${displayName(liveTerminalPaletteId())} (CLI)`;

    pillsEl.innerHTML =
      `<button type="button" class="dock-pill live" id="pill-jump-active-term" title="Jump to active live Terminal Look">Active: ${esc(activeTermLbl)}</button>` +
      (isEdited
        ? `<span class="dock-pill pin">Unsaved edits</span>`
        : snap.look && !isEdited && unapplied && snap.look.id === state.activeLookId
        ? `<span class="dock-pill pin" title="Saved Look on disk differs from your live terminal — click Apply to sync">Live differs</span>`
        : !snap.look
        ? `<span class="dock-pill pin">Custom (CLI)</span>`
        : "");
    document.getElementById("pill-jump-active-term")?.addEventListener("click", () => {
      loadLiveTerminalIntoDraft();
      state.termSubView = "overview";
      render();
    });

    if (actionsEl.dataset.mode !== "terminal") {
      actionsEl.dataset.mode = "terminal";
      actionsEl.innerHTML = `
        <button type="button" class="btn ghost" id="btn-term-discard">Discard</button>
        <button type="button" class="btn" id="btn-save-current">Save</button>
        <button type="button" class="btn" id="btn-save-look" aria-haspopup="dialog">Duplicate…</button>
        <button type="button" class="btn primary" id="btn-apply-term"></button>
        <button type="button" class="btn ghost" id="btn-undo"></button>
        <button type="button" class="btn ghost" id="btn-done" title="Stop local Studio server (keeps applied themes)">Done</button>
      `;
      document.getElementById("btn-term-discard").addEventListener("click", () => {
        const curLk = getLookById(state.termNodeId);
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
          render();
        }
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
        if (!canMutateSelected()) return;
        const curSnap = currentTerminalSnapshot();
        if (curSnap.isFollowMain) {
          if (isLiveFollowMain()) return;
          sendMutation("/api/terminal", {
            followMain: true,
            bgShift: 0,
            surface: { ...SURFACE_META.defaults },
            prompt: { ...PROMPT_META.defaults },
            dircolors: { ...DIRCOLOR_META.defaults },
          });
          return;
        }
        if (!curSnap.look) return;
        if (curSnap.look.source === "private" && curSnap.isEdited) {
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
          return;
        }
        if (terminalDraftMatchesLive()) return;
        sendMutation("/api/terminal", { lookId: curSnap.look.id });
      });
      document.getElementById("btn-undo").addEventListener("click", () => sendMutation("/api/undo", {}));
      document.getElementById("btn-done").addEventListener("click", () => shutdownStudio());
    }

    const discBtn = document.getElementById("btn-term-discard");
    const saveCurBtn = document.getElementById("btn-save-current");
    const dupBtn = document.getElementById("btn-save-look");
    const applyBtn = document.getElementById("btn-apply-term");
    const undoBtn = document.getElementById("btn-undo");
    const doneBtn = document.getElementById("btn-done");

    discBtn.hidden = !isEdited;
    discBtn.disabled = state.busy;
    discBtn.title = snap.look ? `Revert unsaved edits back to '${snap.look.name}'` : "";

    saveCurBtn.hidden = IS_PUBLIC_ONLY || !isEdited;
    saveCurBtn.disabled = !eligible || !isEdited;
    saveCurBtn.title = snap.look ? `Save edits to '${snap.look.name}' without changing your live terminal` : "";

    dupBtn.hidden = IS_PUBLIC_ONLY || isEdited;
    dupBtn.disabled = !eligible || IS_PUBLIC_ONLY;
    dupBtn.textContent = snap.look ? "Duplicate…" : "Save as Look…";
    dupBtn.setAttribute("aria-expanded", String(state.savePopoverOpen));
    dupBtn.title = snap.look
      ? `Create an editable private copy of '${snap.look.name}'`
      : "Save current CLI terminal settings as a named Private Look";

    if (!snap.look) {
      applyBtn.hidden = true;
    } else if (isEdited) {
      applyBtn.hidden = false;
      applyBtn.disabled = !eligible;
      applyBtn.textContent = "Save & Apply";
      applyBtn.title = `Save edits to '${snap.look.name}' and apply to your live terminal (${mod}↵)`;
    } else {
      applyBtn.hidden = false;
      applyBtn.disabled = !eligible || !unapplied;
      applyBtn.textContent = unapplied ? `Apply ${snap.look.name}` : "✓ Active";
      applyBtn.title = unapplied
        ? `Apply '${snap.look.name}' to your live terminal (${mod}↵)`
        : "Currently active on your live terminal";
    }

    undoBtn.disabled = state.busy || !histN;
    undoBtn.textContent = "Undo";
    undoBtn.title = histN
      ? `Undo last applied change${st.lastUndoLabel ? ` (${st.lastUndoLabel})` : ""} (${mod}Z or U)`
      : "Nothing to undo";
    doneBtn.disabled = state.busy;

    if (!state.savePopoverOpen) {
      savePopEl.hidden = true;
    } else if (!savePopEl.hidden && document.activeElement && savePopEl.contains(document.activeElement)) {
      // Preserve typing focus inside Duplicate Look form
    } else {
      savePopEl.hidden = false;
      const defaultName = snap.isFollowMain
        ? `${snap.pal.name} Custom`
        : snap.look
        ? `${snap.look.name} Copy`
        : snap.bgShift < 0
        ? `${snap.pal.name} Deep`
        : `${snap.pal.name} Custom`;
      const popTitle = snap.look ? `Duplicate '${snap.look.name}'` : "Save as Private Look";
      savePopEl.innerHTML = `
        <div class="popover-head">
          <span>${esc(popTitle)}</span>
          <button type="button" class="btn sm ghost" id="close-save-pop">Close</button>
        </div>
        <form class="save-form" id="save-look-form">
          <input type="text" class="save-input" id="save-look-name" value="${esc(defaultName)}" placeholder="e.g. Ember Deep" maxlength="60" required />
          <div class="save-hint" id="save-look-hint"></div>
          <div class="save-actions">
            <button type="button" class="btn sm ghost" id="cancel-save-look">Cancel</button>
            <button type="submit" class="btn sm" id="confirm-save-only" data-apply="0">Create</button>
            <button type="button" class="btn sm primary" id="confirm-save-apply" data-apply="1">Create &amp; Apply</button>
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
          hintEl.textContent = `Overwrites private Look '${slug}' in ~/.config/dot/looks/${slug}.toml.`;
        } else if (existing && existing.source === "repo") {
          hintEl.textContent = `Warning: shadows built-in Look '${slug}' in ~/.config/dot/looks/${slug}.toml.`;
        } else {
          hintEl.textContent = `Creates editable ~/.config/dot/looks/${slug}.toml (Create opens it without changing live terminal).`;
        }
      };
      updateHint();
      nameInp.addEventListener("input", updateHint);
      document.getElementById("close-save-pop")?.addEventListener("click", () => {
        state.savePopoverOpen = false;
        patchDock();
        dupBtn.focus();
      });
      document.getElementById("cancel-save-look")?.addEventListener("click", () => {
        state.savePopoverOpen = false;
        patchDock();
        dupBtn.focus();
      });
      const submitCreate = (applyNow) => {
        const nm = nameInp.value.trim();
        if (!nm) {
          nameInp.focus();
          return;
        }
        state.savePopoverOpen = false;
        const curSnap = currentTerminalSnapshot();
        sendMutation("/api/looks/save", {
          name: nm,
          palette: curSnap.pal.id,
          bgShift: curSnap.bgShift,
          surface: { ...curSnap.surface },
          prompt: { ...curSnap.prompt },
          dircolors: { ...curSnap.dircolors },
          apply: applyNow,
        });
      };
      document.getElementById("save-look-form")?.addEventListener("submit", (ev) => {
        ev.preventDefault();
        submitCreate(false);
      });
      document.getElementById("confirm-save-apply")?.addEventListener("click", () => {
        submitCreate(true);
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
      const newBtn = document.getElementById("btn-new-look");
      const dupTrigger = e.target && e.target.closest ? e.target.closest("[data-open-duplicate]") : null;
      if (
        !spop.contains(e.target) &&
        (!trigger || !trigger.contains(e.target)) &&
        (!newBtn || !newBtn.contains(e.target)) &&
        !dupTrigger
      ) {
        state.savePopoverOpen = false;
        patchDock();
      }
    }
  });
