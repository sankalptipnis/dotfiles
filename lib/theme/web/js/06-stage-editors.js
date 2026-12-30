  // Editors workspace stage (hero, all-engines, compare) and stage dispatcher.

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
      : isLiveFollowMain()
      ? `Integrated Terminal · Follow Main (${termPal.name})`
      : `Integrated Terminal · ${termPal.name} (CLI)`;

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
