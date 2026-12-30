  // Terminal workspace stage (Ghostty preview, Look inspector, and live wiring).

  // ─── Terminal Stage (Pinned Ghostty + Focused Sub-View) ───────────────────

  function resolveCompareLook(id) {
    if (id === FOLLOW_MAIN_NODE) {
      const fm = followMainLookObject();
      return {
        label: fm.name,
        pal: activeMainPalette(),
        bgShift: 0,
        surface: fm.surface,
        prompt: fm.prompt,
        dircolors: fm.dircolors,
      };
    }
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

    const readOnly = !snap.isEditable;
    const roBannerHtml =
      readOnly && state.connectionState === "live" && !IS_PUBLIC_ONLY
        ? `<button type="button" class="btn sm" data-open-duplicate="1">${snap.look ? "Duplicate to edit…" : "Save as Look…"}</button>`
        : "";
    const subCta = readOnly ? "Inspect →" : "Edit →";
    const themeCta = readOnly ? "Inspect →" : "Pick →";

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

      const ovBadge = readOnly
        ? snap.isFollowMain
          ? "Built-in · follows Main"
          : snap.look
          ? "Built-in preset (read-only)"
          : "Custom (CLI)"
        : "Private Look (editable)";

      panelHtml = `<section class="inspector-card" aria-label="Look overview">
        <div class="inspector-head">
          <div class="prompt-title-group">
            <span class="prompt-title">${esc(snap.title)} — Look Composition</span>
            <span class="prompt-badge">${esc(ovBadge)}</span>
          </div>
          <div class="prompt-controls">
            ${roBannerHtml || `<span class="wb-sub">Base Theme stays pure · all overrides live in Surface, Prompt &amp; Dircolors</span>`}
          </div>
        </div>
        <div class="inspector-body">
          <div class="overview-grid">
            <button type="button" class="ov-card" data-jump-sub="theme">
              <div class="ov-card-top">
                <span class="ov-card-kicker">1 · Theme</span>
                <span class="ov-card-cta">${themeCta}</span>
              </div>
              <div class="ov-card-title">${esc(pal.name)}</div>
              <div class="ov-card-sub">Unchanged base 16-color ANSI palette (${esc(pal.bg)})</div>
              <div class="ov-swatches">${themeSwatches}</div>
            </button>

            <button type="button" class="ov-card" data-jump-sub="surface">
              <div class="ov-card-top">
                <span class="ov-card-kicker">2 · Surface</span>
                <span class="ov-card-cta">${subCta}</span>
              </div>
              <div class="ov-card-title">${esc(sfLbl)}</div>
              <div class="ov-card-sub">bg ${esc(sfColors.bg)} · cursor ${esc(tokenLabel(snap.surface.cursor || "default"))}</div>
              <div class="ov-swatches">${surfaceSwatches}</div>
            </button>

            <button type="button" class="ov-card" data-jump-sub="prompt">
              <div class="ov-card-top">
                <span class="ov-card-kicker">3 · Prompt</span>
                <span class="ov-card-cta">${subCta}</span>
              </div>
              <div class="ov-card-title">${esc(prLbl)}</div>
              <div class="ov-card-sub">Starship segments (~/.config/dot/starship.toml)</div>
              <div class="ov-swatches">${prSwatches}</div>
            </button>

            <button type="button" class="ov-card" data-jump-sub="dircolors">
              <div class="ov-card-top">
                <span class="ov-card-kicker">4 · Dircolors</span>
                <span class="ov-card-cta">${subCta}</span>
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
          const isCur = p.id === pal.id;
          const dots = p.dots.slice(2, 5).map((c) => `<i style="background:${c}"></i>`).join("");
          return `<button type="button" class="pal-pick-btn${isCur ? " active" : ""}" data-pick-term-pal="${idx}"${readOnly ? " disabled" : ""}>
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
          <div class="prompt-controls">
            ${roBannerHtml || `<span class="wb-sub">Unmodified upstream palette · adjust background/cursor in Surface</span>`}
          </div>
        </div>
        <div class="inspector-body">
          <div class="pal-pick-grid">${palBtns}</div>
        </div>
      </section>${auditHtml}`;
    } else if (state.termSubView === "surface") {
      const sfLbl = surfaceRecipeLabel(snap.bgShift, snap.surface, ownerName, state.surfaceImportedFrom);

      const importItems = [
        ...(isLiveCustomCli()
          ? [
              {
                val: "__live__",
                name: "Active Terminal (CLI)",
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
      const importMenuHtml = readOnly
        ? roBannerHtml
        : `<div class="import-wrap" data-imp-wrap="surface">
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
              <button type="button" class="color-pick-btn" data-ptrig="${esc(key)}" aria-haspopup="listbox" aria-expanded="false" aria-label="${esc(seg.label)} color"${readOnly ? " disabled" : ""}>
                <span class="color-pick-val">
                  <span class="prompt-swatch" data-pswatch="${esc(key)}" style="background:${curHex}" title="${esc(curHex)}"></span>
                  <span data-plbl="${esc(key)}">${esc(tokenLabel(curTok))}</span>
                </span>
                ${readOnly ? "" : `<span class="color-pick-caret">▾</span>`}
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
            ${importMenuHtml}
          </div>
        </div>
        <div class="inspector-body">
          <div class="tbg-slider-row">
            <span class="tbg-end-lbl">Darker (-100%)</span>
            <input type="range" class="tbg-range" id="tbg-slider" min="-100" max="100" step="5" value="${snap.bgShift}" aria-label="Terminal background darkness or lightness shift"${readOnly ? " disabled" : ""} />
            <span class="tbg-end-lbl">Lighter (+100%)</span>
            <span class="tbg-readout">
              <span class="prompt-swatch" style="background:${pal.bg}" title="Theme native ${esc(pal.bg)}"></span>
              <span>${esc(pal.bg)}</span>
              <span>→</span>
              <span class="prompt-swatch" id="tbg-cur-swatch" style="background:${adjBg}" title="${esc(adjBg)}"></span>
              <strong id="tbg-cur-hex">${esc(adjBg)}</strong>
              <span id="tbg-cur-pct">(${esc(formatShiftLabel(snap.bgShift))})</span>
            </span>
            ${readOnly ? "" : `<button type="button" class="btn sm ghost" id="btn-tbg-reset"${snap.bgShift === 0 ? " disabled" : ""}>0%</button>`}
          </div>
          <div class="surface-slots-grid">${slotCards}</div>
        </div>
      </section>` + auditHtml;
    } else {
      const kind = state.termSubView; // "prompt" or "dircolors"
      const meta = roleGroupMeta(kind);
      const rolesObj = kind === "dircolors" ? snap.dircolors : snap.prompt;
      const curLbl = recipeLabel(
        kind,
        rolesObj,
        ownerName,
        kind === "dircolors" ? state.dircolorsImportedFrom : state.promptImportedFrom
      );
      const title = kind === "dircolors" ? "File & Directory Colors (LS_COLORS / eza)" : "Starship Prompt Colors";

      const importItems = [
        ...(isLiveCustomCli()
          ? [
              {
                val: "__live__",
                name: "Active Terminal (CLI)",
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
      const importMenuHtml = readOnly
        ? roBannerHtml
        : `<div class="import-wrap" data-imp-wrap="${esc(kind)}">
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
                <button type="button" class="color-pick-btn" data-ptrig="${esc(key)}" aria-haspopup="listbox" aria-expanded="false" aria-label="${esc(seg.label)} color"${readOnly ? " disabled" : ""}>
                  <span class="color-pick-val">
                    <span class="prompt-swatch" data-pswatch="${esc(key)}" style="background:${hex}" title="${esc(hex)}"></span>
                    <span data-plbl="${esc(key)}">${esc(tokenLabel(parsed.token))}</span>
                  </span>
                  ${readOnly ? "" : `<span class="color-pick-caret">▾</span>`}
                </button>
                <div class="color-pick-menu" role="listbox" data-pmenu="${esc(key)}" hidden>${opts}</div>
              </div>
              <button type="button" class="prompt-bold-btn${parsed.bold ? " active" : ""}" data-pbold="${esc(key)}" aria-pressed="${String(parsed.bold)}" title="Toggle bold for ${esc(seg.label)}"${readOnly ? " disabled" : ""}>B</button>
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
        const nowLbl = recipeLabel(
          kind,
          draft,
          curSnap.look ? curSnap.look.name : null,
          kind === "dircolors" ? state.dircolorsImportedFrom : state.promptImportedFrom
        );
        const badge = stage.querySelector(`[data-role-badge="${kind}"]`);
        if (badge) badge.textContent = nowLbl;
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

    stage.querySelectorAll("[data-open-duplicate]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.savePopoverOpen = true;
        patchDock();
        const inp = document.getElementById("save-look-name");
        inp?.focus();
        inp?.select();
      });
    });

    stage.querySelectorAll("[data-jump-sub]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.termSubView = btn.dataset.jumpSub;
        render();
      });
    });

    stage.querySelectorAll("[data-pick-term-pal]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!isSelectedLookEditable()) return;
        state.termPaletteIdx = Number(btn.dataset.pickTermPal);
        render();
      });
    });

    document.getElementById("tbg-slider")?.addEventListener("input", (ev) => {
      if (!isSelectedLookEditable()) return;
      state.termBgDraft = Number(ev.target.value) || 0;
      state.surfaceImportedFrom = null;
      syncTerminalLive("surface");
    });
    document.getElementById("btn-tbg-reset")?.addEventListener("click", () => {
      if (!isSelectedLookEditable()) return;
      state.termBgDraft = 0;
      state.surfaceImportedFrom = null;
      syncTerminalLive("surface");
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
