/* Theme Studio & Static Gallery client — zero dependencies */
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

  let themeIdx = Math.max(0, DATA.palettes.findIndex((p) => p.id === DATA.initialTheme));
  let langIdx = 0;
  let engineMode = "hero"; // "hero" | "all" | specific engine id
  let compareIdx = -1;
  let shellSchemeIdx = 0;
  let ansiMode = "terminal";
  let searchQuery = "";
  let peekingActive = false;
  let popoverOpen = false;
  let busy = false;
  let studioAlive = !!(DATA.studio && DATA.studio.live);
  let studioState = (DATA.studio && DATA.studio.state) || null;
  let lastAttention = [];
  let toast = null;

  const esc = (s) =>
    String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  function activeMainIdx() {
    const mainId = studioState ? studioState.main : DATA.initialTheme;
    return DATA.palettes.findIndex((p) => p.id === mainId);
  }

  function displayPalette() {
    if (peekingActive) {
      const idx = activeMainIdx();
      if (idx >= 0) return DATA.palettes[idx];
    }
    return DATA.palettes[themeIdx];
  }

  function applyChromeTheme(pal) {
    const r = document.documentElement.style;
    r.setProperty("--bg", pal.bg);
    r.setProperty("--chrome", pal.bg_chrome);
    r.setProperty("--surface", pal.bg_surface);
    r.setProperty("--hover", pal.bg_hover);
    r.setProperty("--border", pal.border);
    r.setProperty("--fg", pal.fg);
    r.setProperty("--fg-muted", pal.fg_muted);
    r.setProperty("--fg-subtle", pal.fg_subtle);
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

  function filteredIndices() {
    const q = searchQuery.trim().toLowerCase();
    const out = [];
    for (let i = 0; i < DATA.palettes.length; i++) {
      const p = DATA.palettes[i];
      if (!q || p.id.toLowerCase().includes(q) || p.name.toLowerCase().includes(q)) {
        out.push(i);
      }
    }
    return out;
  }

  function showToast(msg, isErr) {
    toast = { msg, isErr: !!isErr };
    renderDock();
    clearTimeout(window._studioToastTimer);
    window._studioToastTimer = setTimeout(() => {
      toast = null;
      renderDock();
    }, 4500);
  }

  function enginesForLang(langId) {
    const tok = DATA.tokens[langId];
    if (!tok) return [];
    const list = [];
    if (tok.vscode_pylance) list.push({ id: "vscode_pylance", label: "VS Code + Pylance", badge: "LSP semantic", lines: tok.vscode_pylance });
    if (tok.zed) list.push({ id: "zed", label: "Zed", badge: "Tree-sitter", lines: tok.zed });
    if (tok.sublime) list.push({ id: "sublime", label: "Sublime Text", badge: "syntect", lines: tok.sublime });
    if (tok.vscode) list.push({ id: "vscode", label: "VS Code", badge: "TextMate", lines: tok.vscode });
    if (tok.bat) list.push({ id: "bat", label: "bat / delta", badge: "tmTheme", lines: tok.bat });
    return list;
  }

  function activeEngine(langId) {
    const engines = enginesForLang(langId);
    if (!engines.length) return null;
    if (engineMode === "hero") return engines[0];
    return engines.find((e) => e.id === engineMode) || engines[0];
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

  function renderShellLines(pal, scheme, a, compact) {
    const r = scheme.roles;
    const rs = (txt, key) => roleSpan(txt, r[key], pal, a);
    const sel = pal.selection;
    if (compact) {
      return [
        rs("~/dotfiles", "prompt_dir") + " on " + rs(" main", "prompt_branch") + " " + rs("[!+]", "prompt_status") + " " + rs("$", "prompt_ok") + " " + sSpan("eza -la --git", pal.fg),
        rs("drwxr-xr-x  - 27 Dec", "meta") + " " + rs("-M", "git_changed") + " " + rs("lib/", "dir") + "   " + rs("-rwxr-xr-x 2k", "meta") + " " + rs("dot*", "executable") + "   " + rs("-rw-r--r-- 4k", "meta") + " " + rs("renderers.py", "code") + "   " + rs("old.link", "orphan"),
        rs("stipnis", "prompt_user") + "@" + rs("atlas", "prompt_host") + " " + rs("~/olympus", "prompt_dir") + " " + rs("$", "prompt_ok") + " " + sSpan("git status -sb", pal.fg) + "   " + rs("A", "git_added") + " theme.py  " + rs("M", "git_changed") + " config  " + rs("D", "git_deleted") + " legacy.sh",
      ].join("\n");
    }
    return [
      rs("~/dotfiles", "prompt_dir") + " on " + rs(" main", "prompt_branch") + " " + rs("[!+?]", "prompt_status") + " via " + rs("🐍 3.15.0 (.venv)", "prompt_python"),
      rs("$", "prompt_ok") + " " + sSpan("eza -la --git", pal.fg),
      rs("drwxr-xr-x", "meta") + " " + rs("     -", "meta") + " " + rs("27 Dec 11:42", "meta") + " " + rs("-M", "git_changed") + " " + rs("bin/", "dir"),
      rs("drwxr-xr-x", "meta") + " " + rs("     -", "meta") + " " + rs("27 Dec 11:58", "meta") + " " + rs("MM", "git_changed") + " " + rs("lib/", "dir"),
      rs("-rwxr-xr-x", "meta") + " " + rs("  4.2k", "meta") + " " + rs("27 Dec 10:15", "meta") + " " + rs("--", "meta") + " " + rs("dot", "executable") + rs("*", "meta"),
      rs("-rw-r--r--", "meta") + " " + rs(" 19.4k", "meta") + " " + rs("27 Dec 11:58", "meta") + " " + rs("M-", "git_changed") + " " + rs("renderers.py", "code"),
      rs("-rw-r--r--", "meta") + " " + rs("  2.3k", "meta") + " " + rs("27 Dec 11:12", "meta") + " " + rs("-M", "git_changed") + " " + rs("dark-modern.toml", "data"),
      rs("-rw-r--r--", "meta") + " " + rs("  842k", "meta") + " " + rs("20 Dec 09:30", "meta") + " " + rs("--", "meta") + " " + rs("architecture.pdf", "doc"),
      rs("-rw-r--r--", "meta") + " " + rs(" 12.6M", "meta") + " " + rs("19 Dec 22:18", "meta") + " " + rs("--", "meta") + " " + rs("backup-v2.tar.gz", "archive"),
      rs("lrwxr-xr-x", "meta") + " " + rs("    10", "meta") + " " + rs("20 Dec 12:36", "meta") + " " + rs("--", "meta") + " " + rs("CLAUDE.md", "link") + " " + rs("->", "meta") + " " + rs("AGENTS.md", "doc"),
      rs("lrwxr-xr-x", "meta") + " " + rs("    15", "meta") + " " + rs("21 Dec 19:20", "meta") + " " + rs("--", "meta") + " " + rs("old.json", "orphan") + " " + rs("->", "meta") + " " + rs("missing.json", "orphan"),
      rs("-rw-r--r--", "meta") + " " + rs("  9.8k", "meta") + " " + rs("25 Dec 09:11", "meta") + " " + rs("I-", "meta") + " " + rs("build-debug.log", "log"),
      "",
      rs("$", "prompt_ok") + " " + sSpan("git status -sb", pal.fg),
      rs("## main...origin/main [ahead 1]", "prompt_branch"),
      rs("A ", "git_added") + " " + sSpan("lib/theme/actions.py", pal.fg),
      rs("M ", "git_changed") + " " + sSpan("shell/.dircolors", pal.fg),
      rs("D ", "git_deleted") + " " + sSpan("legacy/old-colors.sh", pal.fg),
      rs("??", "git_untracked") + " " + sSpan("notes.md", pal.fg),
      "",
      rs("stipnis", "prompt_user") + "@" + rs("atlas", "prompt_host") + " " + rs("~/olympus", "prompt_dir") + " on " + rs(" main", "prompt_branch") + " " + rs("[⇡1]", "prompt_status") + " took " + rs("3s", "prompt_duration"),
      rs("$", "prompt_err") + " " + sSpan("theme lint", pal.fg, { bg: sel }) + " " + `<span class="cur-blk" style="background:${pal.cursor}"></span>`,
    ].join("\n");
  }

  function renderWindowCard(pal, title, tag, preHtml, opts) {
    const o = opts || {};
    const cls = "win-card" + (o.span2 ? " span2" : "");
    const preCls = o.term ? "term-pre" : "code-pre" + (o.compact ? " compact" : "");
    const dots = o.traffic
      ? `<span class="traffic"><i style="background:#ff5f57"></i><i style="background:#febc2e"></i><i style="background:#28c840"></i></span>`
      : "";
    return `<article class="${cls}" style="background:${pal.bg};border-color:${pal.border};">
      <div class="win-bar" style="background:${pal.bg_chrome};color:${pal.fg};">
        <div class="win-bar-left">${dots}<span class="win-title">${esc(title)}</span></div>
        <span class="win-tag">${esc(tag)}</span>
      </div>
      <pre class="${preCls}" style="color:${pal.fg};"${o.syncScroll ? ' data-sync-scroll="1"' : ""}>${preHtml}</pre>
    </article>`;
  }

  function renderRail() {
    const indices = filteredIndices();
    const list = document.getElementById("theme-list");
    document.getElementById("rail-count").textContent =
      searchQuery.trim() ? `${indices.length}/${DATA.palettes.length}` : `${DATA.palettes.length}`;

    const mainId = studioState ? studioState.main : DATA.initialTheme;
    const pinnedByPal = {};
    if (studioState && studioState.exceptions) {
      for (const [app, pid] of Object.entries(studioState.exceptions)) {
        if (pid === "default") continue;
        if (!pinnedByPal[pid]) pinnedByPal[pid] = [];
        pinnedByPal[pid].push(app);
      }
    }

    const repoItems = indices.filter((i) => DATA.palettes[i].source === "repo");
    const privItems = indices.filter((i) => DATA.palettes[i].source !== "repo");

    const renderGroup = (title, group) => {
      if (!group.length) return "";
      const hdr = privItems.length ? `<div class="rail-section">${esc(title)}</div>` : "";
      return (
        hdr +
        group
          .map((idx) => {
            const p = DATA.palettes[idx];
            const isSel = idx === themeIdx;
            const isMain = p.id === mainId;
            const pins = pinnedByPal[p.id] || [];
            const pinLbl =
              pins.length === 2 && pins.includes("ghostty") && pins.includes("shell")
                ? "term"
                : pins.length
                ? pins.length === 1
                  ? pins[0]
                  : `${pins.length} apps`
                : "";
            const stripe = p.dots.slice(1).map((c) => `<span style="background:${c}"></span>`).join("");
            return `<button type="button" class="tbtn${isSel ? " active" : ""}" role="option" aria-selected="${isSel}" data-i="${idx}">
              <div class="trow">
                <span class="tname">${esc(p.name)}</span>
                <span class="tbadges">
                  ${pinLbl ? `<span class="tpin-tag" title="Pinned apps: ${esc(pins.join(", "))}">${esc(pinLbl)}</span>` : ""}
                  ${isMain ? `<span class="tdot-main" title="Active Main theme"></span>` : ""}
                </span>
              </div>
              <div class="tstripe">${stripe}</div>
            </button>`;
          })
          .join("")
      );
    };

    list.innerHTML =
      renderGroup("Built-in", repoItems) + renderGroup("Private", privItems) ||
      `<div class="rail-section">No matching themes</div>`;

    list.querySelectorAll(".tbtn").forEach((btn) => {
      btn.addEventListener("click", () => {
        themeIdx = Number(btn.dataset.i);
        render();
      });
    });
  }

  function renderTopBar(pal) {
    document.getElementById("top-name").textContent = pal.name;
    document.getElementById("top-meta").textContent = pal.id;
    document.getElementById("peek-badge").hidden = !peekingActive;

    const lbar = document.getElementById("lang-bar");
    lbar.innerHTML = DATA.langs
      .map(
        (l, idx) =>
          `<button type="button" class="lbtn${idx === langIdx ? " active" : ""}" role="tab" aria-selected="${idx === langIdx}" data-l="${idx}">${esc(l.label)}</button>`
      )
      .join("");
    lbar.querySelectorAll(".lbtn").forEach((b) => {
      b.addEventListener("click", () => {
        langIdx = Number(b.dataset.l);
        render();
      });
    });

    const lang = DATA.langs[langIdx];
    const engBtn = document.getElementById("engine-btn");
    if (lang.id === "shell") {
      engBtn.hidden = true;
    } else {
      engBtn.hidden = false;
      const eng = activeEngine(lang.id);
      engBtn.textContent = engineMode === "all" ? "All Engines" : eng ? eng.label : "Editor";
      engBtn.classList.toggle("active", engineMode === "all");
    }

    const cmpBtn = document.getElementById("compare-btn");
    const cmpSel = document.getElementById("compare-sel");
    const comparing = compareIdx >= 0;
    cmpBtn.classList.toggle("active", comparing);
    cmpBtn.textContent = comparing ? "Comparing" : "Compare";
    cmpSel.hidden = !comparing;
    if (comparing) {
      cmpSel.innerHTML = DATA.palettes
        .map((p, i) => `<option value="${i}"${i === compareIdx ? " selected" : ""}>vs ${esc(p.name)}</option>`)
        .join("");
    }
  }

  function renderAttention() {
    const bar = document.getElementById("attention-bar");
    if (!lastAttention.length) {
      bar.hidden = true;
      bar.innerHTML = "";
      return;
    }
    const hasErr = lastAttention.some((a) => a.kind === "error");
    bar.hidden = false;
    bar.className = "attention-bar " + (hasErr ? "has-err" : "has-warn");
    bar.innerHTML = `
      <div class="attention-list">
        ${lastAttention
          .map(
            (a) =>
              `<div class="attention-item"><strong>${esc(APP_LABELS[a.app] || a.app)}</strong> — ${esc(a.detail)}</div>`
          )
          .join("")}
      </div>
      <button type="button" class="btn sm ghost" id="dismiss-attn">Dismiss</button>
    `;
    document.getElementById("dismiss-attn").addEventListener("click", () => {
      lastAttention = [];
      renderAttention();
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

  function renderStage(pal) {
    const stage = document.getElementById("stage");
    const lang = DATA.langs[langIdx];
    const palB = compareIdx >= 0 && compareIdx < DATA.palettes.length ? DATA.palettes[compareIdx] : null;
    const scheme = (DATA.shellSchemes && DATA.shellSchemes[shellSchemeIdx]) || DATA.shellSchemes[0];

    if (lang.id === "shell") {
      const useRaw = ansiMode === "raw" && pal.hasTerminalOverrides;
      const a = useRaw ? pal.ansiRaw : pal.ansi;
      const crs = useRaw ? pal.ansiRawContrast : pal.ansiContrast;
      const lints = useRaw ? pal.lintRaw : pal.lint;

      const schemeBtns = (DATA.shellSchemes || [])
        .map(
          (sc, i) =>
            `<button type="button" class="pbtn${i === shellSchemeIdx ? " active" : ""}" data-scheme="${i}" title="${esc(sc.description)}">${esc(sc.label)}</button>`
        )
        .join("");

      const ansiBtns = pal.hasTerminalOverrides
        ? `<div class="pill-group">
            <span class="pill-lbl">ANSI:</span>
            <button type="button" class="pbtn${!useRaw ? " active" : ""}" data-ansimode="terminal">Tuned</button>
            <button type="button" class="pbtn${useRaw ? " active" : ""}" data-ansimode="raw">Upstream</button>
          </div>`
        : "";

      if (palB) {
        const aB = ansiMode === "raw" && palB.hasTerminalOverrides ? palB.ansiRaw : palB.ansi;
        stage.innerHTML = `
          <div class="shell-bar">
            <div class="pill-group"><span class="pill-lbl">Style:</span>${schemeBtns}</div>
            ${ansiBtns}
          </div>
          <div class="split-grid">
            ${renderWindowCard(pal, pal.name + " — Ghostty", scheme.label, renderShellLines(pal, scheme, a, false), { term: true, traffic: true, syncScroll: true })}
            ${renderWindowCard(palB, palB.name + " — Ghostty", scheme.label, renderShellLines(palB, scheme, aB, false), { term: true, traffic: true, syncScroll: true })}
          </div>`;
      } else {
        const ansiNames = ["blk","red","grn","yel","blu","mag","cyn","wht","br-blk","br-red","br-grn","br-yel","br-blu","br-mag","br-cyn","br-wht"];
        const chips = ansiNames
          .map((nm, i) => {
            const cr = crs[i];
            const thr = i === 8 ? 3.0 : i === 0 ? 1.0 : 4.5;
            const cls = i === 0 ? "cr-ok" : cr >= thr ? "cr-ok" : cr >= 3.0 ? "cr-warn" : "cr-bad";
            return `<div class="ansi-chip" style="background:${pal.bg}">
              <span class="ansi-dot" style="background:${a[i]}"></span>
              <span><span class="ansi-lbl">c${i} ${nm}</span><span class="ansi-cr ${cls}">${i === 0 ? a[i] : cr.toFixed(1) + ":1"}</span></span>
            </div>`;
          })
          .join("");
        const auditStatus = lints.length === 0 ? "✓ WCAG clean" : `${lints.length} contrast note(s)`;

        stage.innerHTML = `
          <div class="shell-bar">
            <div class="pill-group"><span class="pill-lbl">Style:</span>${schemeBtns}</div>
            ${ansiBtns}
          </div>
          <div class="hero-stack">
            ${renderWindowCard(pal, "Ghostty — Starship · eza · git", scheme.label, renderShellLines(pal, scheme, a, false), { term: true, traffic: true })}
          </div>
          <details class="audit-drawer">
            <summary><span>Palette ANSI 0–15 &amp; Contrast Audit</span><span>${esc(auditStatus)} ▾</span></summary>
            <div class="audit-body">
              <div class="ansi-grid">${chips}</div>
              <div class="lint-note">${
                lints.length === 0
                  ? "All ANSI foreground slots meet WCAG readability targets against " + esc(pal.bg) + "."
                  : lints.map((i) => esc(i.message)).join(" · ")
              }</div>
            </div>
          </details>`;
      }

      stage.querySelectorAll("[data-scheme]").forEach((btn) => {
        btn.addEventListener("click", () => {
          shellSchemeIdx = Number(btn.dataset.scheme);
          render();
        });
      });
      stage.querySelectorAll("[data-ansimode]").forEach((btn) => {
        btn.addEventListener("click", () => {
          ansiMode = btn.dataset.ansimode;
          render();
        });
      });
      bindSyncScroll(stage);
      return;
    }

    // Code language views
    const engines = enginesForLang(lang.id);
    if (palB) {
      const eng = activeEngine(lang.id) || engines[0];
      stage.innerHTML = `<div class="split-grid">
        ${renderWindowCard(pal, `${pal.name} — ${eng.label}`, `${lang.label} · ${eng.badge}`, renderCodeLines(eng.lines, pal), { traffic: true, syncScroll: true })}
        ${renderWindowCard(palB, `${palB.name} — ${eng.label}`, `${lang.label} · ${eng.badge}`, renderCodeLines(eng.lines, palB), { traffic: true, syncScroll: true })}
      </div>`;
      bindSyncScroll(stage);
      return;
    }

    if (engineMode === "all") {
      stage.innerHTML = `<div class="split-grid">
        ${engines
          .map((e, idx) =>
            renderWindowCard(pal, e.label, e.badge, renderCodeLines(e.lines, pal), {
              compact: true,
              span2: engines.length % 2 === 1 && idx === engines.length - 1,
            })
          )
          .join("")}
      </div>`;
      return;
    }

    // Hero Composed Scene: generous primary editor + calm integrated terminal strip
    const eng = activeEngine(lang.id) || engines[0];
    const termPal = pal;
    const termAnsi = termPal.ansi;
    stage.innerHTML = `<div class="hero-stack">
      ${renderWindowCard(pal, `${lang.label} — ${eng.label}`, eng.badge, renderCodeLines(eng.lines, pal), { traffic: true })}
      ${renderWindowCard(termPal, "Integrated Terminal", scheme.label, renderShellLines(termPal, scheme, termAnsi, true), { term: true })}
    </div>`;
  }

  function renderDock() {
    const dock = document.getElementById("dock");
    const pal = DATA.palettes[themeIdx];

    if (!DATA.studio || !DATA.studio.live) {
      dock.innerHTML = `
        <div class="dock-status">
          <span class="dock-pill">Read-only gallery</span>
          <span>Run <code>theme studio</code> in your terminal to apply themes directly from here.</span>
        </div>
        <div class="dock-actions">
          <span class="top-meta">Hold <kbd>Space</kbd> to peek active · <kbd>C</kbd> compare · <kbd>E</kbd> engines</span>
        </div>`;
      return;
    }

    if (!studioAlive) {
      dock.innerHTML = `
        <div class="dock-status">
          <span class="dock-pill">Studio closed</span>
          <span>Read-only preview — your applied themes are saved. Run <code>theme studio</code> to reconnect.</span>
        </div>`;
      return;
    }

    const st = studioState || { main: "", exceptions: {}, perApp: {}, perAppSource: {}, installed: {}, historyCount: 0 };
    const isMain = st.main === pal.id;
    const histN = st.historyCount || 0;
    const excPairs = Object.entries(st.exceptions || {});
    const apps = (DATA.studio.apps || []).filter((a) => !st.installed || st.installed[a] !== false);
    const termBothHere = st.perApp.ghostty === pal.id && st.perApp.shell === pal.id && (st.exceptions.ghostty === pal.id || st.exceptions.shell === pal.id);

    const statusPills = [
      `<span class="dock-pill live">Main: ${esc(st.main)}</span>`,
      ...excPairs.map(([a, v]) => `<span class="dock-pill pin">${esc(APP_LABELS[a] || a)}: ${v === "default" ? "App default" : esc(v)}</span>`),
    ].join("");

    const toastHtml = toast ? `<span class="dock-toast${toast.isErr ? " err" : ""}">${esc(toast.msg)}</span>` : "";

    const popHtml = popoverOpen
      ? `<div class="popover" id="apps-popover" role="dialog" aria-label="Apply to specific apps">
          <div class="popover-head">
            <span>Apply "${esc(pal.name)}" to specific apps</span>
            <button type="button" class="btn sm ghost" id="close-pop">Esc</button>
          </div>
          <div class="pop-row">
            <div>
              <div class="pop-app">Terminal (Ghostty + Shell)</div>
              <div class="pop-state">Pin terminal separately from editors</div>
            </div>
            <div class="pop-btns">
              <button type="button" class="btn sm primary" id="pop-term-pin"${busy || termBothHere ? " disabled" : ""}>${termBothHere ? "Pinned" : "Pin"}</button>
              <button type="button" class="btn sm ghost" id="pop-term-follow"${busy || (!st.exceptions.ghostty && !st.exceptions.shell) ? " disabled" : ""}>Follow Main</button>
            </div>
          </div>
          ${apps
            .map((a) => {
              const cur = st.perApp[a] || st.main;
              const src = st.perAppSource[a] || "main";
              const stateLbl = src === "unmanaged" ? "App default" : src === "exception" ? `Pinned: ${cur}` : `Main (${cur})`;
              const pinnedHere = src === "exception" && cur === pal.id;
              return `<div class="pop-row">
                <div>
                  <div class="pop-app">${esc(APP_LABELS[a] || a)}</div>
                  <div class="pop-state">${esc(stateLbl)}</div>
                </div>
                <div class="pop-btns">
                  <button type="button" class="btn sm" data-pin="${a}"${busy || pinnedHere ? " disabled" : ""}>Pin</button>
                  <button type="button" class="btn sm ghost" data-follow="${a}"${busy || src === "main" ? " disabled" : ""}>Main</button>
                  <button type="button" class="btn sm ghost" data-unmanage="${a}"${busy || src === "unmanaged" ? " disabled" : ""} title="Stop managing this app">Default</button>
                </div>
              </div>`;
            })
            .join("")}
        </div>`
      : "";

    dock.innerHTML = `
      <div class="dock-status">
        ${toast ? toastHtml : statusPills}
      </div>
      <div class="dock-actions">
        <button type="button" class="btn primary" id="btn-apply-main"${busy || isMain ? " disabled" : ""} title="Apply ${esc(pal.name)} as your Main theme (Enter)">${isMain ? "✓ Active Main" : "Apply to Main"}</button>
        <button type="button" class="btn" id="btn-apps-menu"${busy ? " disabled" : ""} title="Pin Terminal or individual apps">Apps ▾</button>
        <button type="button" class="btn ghost" id="btn-undo"${busy || !histN ? " disabled" : ""} title="Undo last change (U or ⌘Z)">Undo${histN ? ` (${histN})` : ""}</button>
        <button type="button" class="btn ghost" id="btn-done" title="Stop local Studio server (keeps applied themes)">Done</button>
      </div>
      ${popHtml}
    `;

    const applyMain = document.getElementById("btn-apply-main");
    if (applyMain) applyMain.addEventListener("click", () => sendMutation("/api/apply", { palette: pal.id, scope: "main" }));
    const appsBtn = document.getElementById("btn-apps-menu");
    if (appsBtn)
      appsBtn.addEventListener("click", () => {
        popoverOpen = !popoverOpen;
        renderDock();
      });
    const undoBtn = document.getElementById("btn-undo");
    if (undoBtn) undoBtn.addEventListener("click", () => sendMutation("/api/undo", {}));
    const doneBtn = document.getElementById("btn-done");
    if (doneBtn) doneBtn.addEventListener("click", () => shutdownStudio());

    if (popoverOpen) {
      document.getElementById("close-pop")?.addEventListener("click", () => {
        popoverOpen = false;
        renderDock();
      });
      document.getElementById("pop-term-pin")?.addEventListener("click", () => sendMutation("/api/apply", { palette: pal.id, scope: "terminal" }));
      document.getElementById("pop-term-follow")?.addEventListener("click", () => sendMutation("/api/apply", { palette: "follow", scope: "terminal" }));
      dock.querySelectorAll("[data-pin]").forEach((b) => b.addEventListener("click", () => sendMutation("/api/apply", { palette: pal.id, scope: b.dataset.pin })));
      dock.querySelectorAll("[data-follow]").forEach((b) => b.addEventListener("click", () => sendMutation("/api/apply", { palette: "follow", scope: b.dataset.follow })));
      dock.querySelectorAll("[data-unmanage]").forEach((b) => b.addEventListener("click", () => sendMutation("/api/apply", { palette: "default", scope: b.dataset.unmanage })));
    }
  }

  async function sendMutation(endpoint, body) {
    if (!studioAlive || busy) return;
    busy = true;
    renderDock();
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Dot-Token": DATA.studio.token },
        body: JSON.stringify(body || {}),
      });
      const json = await res.json();
      if (json.state) {
        studioState = json.state;
        DATA.palettes.forEach((p) => {
          p.active = p.id === studioState.main;
        });
      }
      lastAttention = Array.isArray(json.attention) ? json.attention : [];
      if (!json.ok && json.error && !lastAttention.length) {
        lastAttention = [{ app: "studio", kind: "error", detail: json.error }];
      }
      showToast(json.message || json.error || "Done", !json.ok);
    } catch (_err) {
      studioAlive = false;
      popoverOpen = false;
      showToast("Theme Studio disconnected — switched to read-only preview", true);
    } finally {
      busy = false;
      render();
    }
  }

  async function refreshState() {
    if (!studioAlive || busy) return;
    try {
      const res = await fetch("/api/state", {
        headers: { "X-Dot-Token": DATA.studio.token },
      });
      if (!res.ok) return;
      const json = await res.json();
      if (json.state) {
        studioState = json.state;
        DATA.palettes.forEach((p) => {
          p.active = p.id === studioState.main;
        });
        renderRail();
        renderDock();
      }
    } catch (_err) {
      studioAlive = false;
      popoverOpen = false;
      renderDock();
    }
  }

  async function shutdownStudio() {
    if (!studioAlive) return;
    try {
      await fetch("/api/shutdown", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Dot-Token": DATA.studio.token },
        body: "{}",
      });
    } catch (_err) {
      // ignore if already stopped
    }
    studioAlive = false;
    popoverOpen = false;
    renderDock();
  }

  function render() {
    const pal = displayPalette();
    applyChromeTheme(pal);
    renderRail();
    renderTopBar(pal);
    renderAttention();
    renderStage(pal);
    renderDock();
  }

  // Static event listeners
  document.getElementById("theme-search").addEventListener("input", (e) => {
    searchQuery = e.target.value;
    renderRail();
  });

  document.getElementById("engine-btn").addEventListener("click", () => {
    const lang = DATA.langs[langIdx];
    const engines = enginesForLang(lang.id);
    if (!engines.length) return;
    if (engineMode === "hero") {
      engineMode = engines.length > 1 ? engines[1].id : "all";
    } else if (engineMode === "all") {
      engineMode = "hero";
    } else {
      const idx = engines.findIndex((e) => e.id === engineMode);
      engineMode = idx >= 0 && idx + 1 < engines.length ? engines[idx + 1].id : "all";
    }
    render();
  });

  document.getElementById("compare-btn").addEventListener("click", () => {
    if (compareIdx >= 0) {
      compareIdx = -1;
    } else {
      const mIdx = activeMainIdx();
      compareIdx = mIdx >= 0 && mIdx !== themeIdx ? mIdx : (themeIdx + 1) % DATA.palettes.length;
    }
    render();
  });

  document.getElementById("compare-sel").addEventListener("change", (e) => {
    compareIdx = Number(e.target.value);
    render();
  });

  // Keyboard navigation (strictly preserves browser Cmd/Ctrl/Alt shortcuts!)
  window.addEventListener("keydown", (e) => {
    const inInput = e.target && (e.target.tagName === "INPUT" || e.target.tagName === "SELECT" || e.target.tagName === "TEXTAREA");

    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "z" && !inInput && studioAlive) {
      e.preventDefault();
      sendMutation("/api/undo", {});
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return;

    if (e.key === "Escape") {
      if (popoverOpen) {
        popoverOpen = false;
        renderDock();
        return;
      }
      if (inInput) {
        e.target.value = "";
        searchQuery = "";
        e.target.blur();
        renderRail();
      }
      return;
    }

    if (inInput) return;

    if (e.key === "/") {
      e.preventDefault();
      document.getElementById("theme-search").focus();
    } else if (e.key === "ArrowDown" || e.key === "j") {
      e.preventDefault();
      const vis = filteredIndices();
      if (!vis.length) return;
      const pos = vis.indexOf(themeIdx);
      themeIdx = vis[(pos + 1) % vis.length];
      render();
      document.querySelector(".tbtn.active")?.scrollIntoView({ block: "nearest" });
    } else if (e.key === "ArrowUp" || e.key === "k") {
      e.preventDefault();
      const vis = filteredIndices();
      if (!vis.length) return;
      const pos = vis.indexOf(themeIdx);
      themeIdx = vis[(pos - 1 + vis.length) % vis.length];
      render();
      document.querySelector(".tbtn.active")?.scrollIntoView({ block: "nearest" });
    } else if (e.key === "ArrowRight" || e.key === "l") {
      e.preventDefault();
      langIdx = (langIdx + 1) % DATA.langs.length;
      render();
    } else if (e.key === "ArrowLeft" || e.key === "h") {
      e.preventDefault();
      langIdx = (langIdx - 1 + DATA.langs.length) % DATA.langs.length;
      render();
    } else if (e.key === "c" || e.key === "C") {
      document.getElementById("compare-btn").click();
    } else if (e.key === "e" || e.key === "E") {
      engineMode = engineMode === "all" ? "hero" : "all";
      render();
    } else if (e.key === " " && !e.repeat) {
      e.preventDefault();
      peekingActive = true;
      render();
    } else if (e.key === "Enter" && studioAlive && !popoverOpen) {
      const pal = DATA.palettes[themeIdx];
      if (!studioState || studioState.main !== pal.id) {
        e.preventDefault();
        sendMutation("/api/apply", { palette: pal.id, scope: "main" });
      }
    } else if ((e.key === "u" || e.key === "U") && studioAlive) {
      sendMutation("/api/undo", {});
    }
  });

  window.addEventListener("keyup", (e) => {
    if (e.key === " " && peekingActive) {
      peekingActive = false;
      render();
    }
  });

  window.addEventListener("blur", () => {
    if (peekingActive) {
      peekingActive = false;
      render();
    }
  });

  window.addEventListener("focus", () => {
    if (studioAlive) refreshState();
  });

  // Keep Studio alive while tab is actively visible (fixes 15m client-side browsing timeout)
  if (studioAlive) {
    setInterval(() => {
      if (!studioAlive || document.hidden) return;
      fetch("/api/ping", {
        method: "POST",
        headers: { "X-Dot-Token": DATA.studio.token },
      }).catch(() => {
        studioAlive = false;
        popoverOpen = false;
        renderDock();
      });
    }, 60000);
  }

  render();
  document.querySelector(".tbtn.active")?.scrollIntoView({ block: "nearest" });
})();
