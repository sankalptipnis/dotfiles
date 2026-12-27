/* Theme Studio & Static Gallery client — Loop 2 stable DOM & craft */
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

  const PRIMARY_LANG_IDS = new Set(["python", "bash", "markdown", "shell"]);
  const PALETTE_BY_ID = new Map(DATA.palettes.map((p) => [p.id, p]));

  const esc = (s) =>
    String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  function displayName(pid) {
    if (pid === "default") return "App default";
    const p = PALETTE_BY_ID.get(pid);
    return p ? p.name : pid;
  }

  // Centralized state
  const state = {
    themeIdx: Math.max(0, DATA.palettes.findIndex((p) => p.id === DATA.initialTheme)),
    langIdx: 0,
    engineMode: "hero", // "hero" | "all" | engineId
    compareIdx: -1,
    shellSchemeIdx: 0,
    ansiMode: "terminal",
    terminalPreviewPinned: true, // When shell is pinned, reflect actual effective pair by default
    auditOpen: false,
    searchQuery: "",
    peekingActive: false,
    popoverOpen: false,
    busy: false,
    connectionState: DATA.studio && DATA.studio.live ? "live" : "static", // "static" | "live" | "closed" | "lost"
    studio: (DATA.studio && DATA.studio.state) || null,
    attention: [],
    failedApps: [],
    toast: null,
  };

  // Seed initial malformed-config warning if present on load
  if (state.studio && state.studio.localMalformed) {
    state.attention = [
      { app: "config", kind: "error", detail: "~/.config/dot/theme.toml is malformed — fix it or run 'theme reset'" },
    ];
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

  function displayPalette() {
    if (state.peekingActive) {
      const idx = activeMainIdx();
      if (idx >= 0) return DATA.palettes[idx];
    }
    return DATA.palettes[state.themeIdx];
  }

  function applyChromeTheme(pal) {
    const r = document.documentElement.style;
    if (state.compareIdx >= 0) {
      // Neutralize outer chrome during comparison so neither palette biases the other
      r.setProperty("--bg", "#1c1c1e");
      r.setProperty("--chrome", "#141416");
      r.setProperty("--surface", "#232326");
      r.setProperty("--hover", "#2d2d31");
      r.setProperty("--border", "#303036");
      r.setProperty("--fg", "#ececef");
      r.setProperty("--fg-muted", "#b4b4bc");
      r.setProperty("--fg-subtle", "#84848e");
      r.setProperty("--accent", pal.accent);
      r.setProperty("--accent-fg", pal.accent_fg);
      return;
    }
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

  function visibleIndices() {
    const q = state.searchQuery.trim().toLowerCase();
    const out = [];
    for (let i = 0; i < DATA.palettes.length; i++) {
      const p = DATA.palettes[i];
      if (!q || p.id.toLowerCase().includes(q) || p.name.toLowerCase().includes(q)) {
        out.push(i);
      }
    }
    return out;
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

  function renderShellLines(bgPal, ansiArr, scheme, compact) {
    const r = scheme.roles;
    const rs = (txt, key) => roleSpan(txt, r[key], bgPal, ansiArr);
    const sel = bgPal.selection;
    if (compact) {
      return [
        rs("~/project", "prompt_dir") + " on " + rs(" main", "prompt_branch") + " " + rs("[!+]", "prompt_status") + " " + rs("$", "prompt_ok") + " " + sSpan("git status -sb", bgPal.fg),
        rs("## main...origin/main [ahead 1]", "prompt_branch"),
        rs("A ", "git_added") + " " + sSpan("lib/theme/actions.py", bgPal.fg),
        rs("M ", "git_changed") + " " + sSpan("lib/theme/web/studio.js", bgPal.fg),
        rs("D ", "git_deleted") + " " + sSpan("legacy/old-colors.sh", bgPal.fg) + "   " + rs("✓ 111 tests passed in 1.7s", "git_added"),
      ].join("\n");
    }
    return [
      rs("~/project", "prompt_dir") + " on " + rs(" main", "prompt_branch") + " " + rs("[!+?]", "prompt_status") + " via " + rs("🐍 3.13 (.venv)", "prompt_python"),
      rs("$", "prompt_ok") + " " + sSpan("eza -la --git", bgPal.fg),
      rs("drwxr-xr-x", "meta") + " " + rs("     -", "meta") + " " + rs("27 Dec 11:42", "meta") + " " + rs("-M", "git_changed") + " " + rs("bin/", "dir"),
      rs("drwxr-xr-x", "meta") + " " + rs("     -", "meta") + " " + rs("27 Dec 11:58", "meta") + " " + rs("MM", "git_changed") + " " + rs("src/", "dir"),
      rs("-rwxr-xr-x", "meta") + " " + rs("  4.2k", "meta") + " " + rs("27 Dec 10:15", "meta") + " " + rs("--", "meta") + " " + rs("dot", "executable") + rs("*", "meta"),
      rs("-rw-r--r--", "meta") + " " + rs(" 19.4k", "meta") + " " + rs("27 Dec 11:58", "meta") + " " + rs("M-", "git_changed") + " " + rs("renderers.py", "code"),
      rs("-rw-r--r--", "meta") + " " + rs("  2.3k", "meta") + " " + rs("27 Dec 11:12", "meta") + " " + rs("-M", "git_changed") + " " + rs("palette.toml", "data"),
      rs("-rw-r--r--", "meta") + " " + rs("  842k", "meta") + " " + rs("20 Dec 09:30", "meta") + " " + rs("--", "meta") + " " + rs("architecture.pdf", "doc"),
      rs("-rw-r--r--", "meta") + " " + rs(" 12.6M", "meta") + " " + rs("19 Dec 22:18", "meta") + " " + rs("--", "meta") + " " + rs("release-v2.tar.gz", "archive"),
      rs("lrwxr-xr-x", "meta") + " " + rs("    10", "meta") + " " + rs("20 Dec 12:36", "meta") + " " + rs("--", "meta") + " " + rs("CLAUDE.md", "link") + " " + rs("->", "meta") + " " + rs("AGENTS.md", "doc"),
      rs("lrwxr-xr-x", "meta") + " " + rs("    15", "meta") + " " + rs("21 Dec 19:20", "meta") + " " + rs("--", "meta") + " " + rs("old.json", "orphan") + " " + rs("->", "meta") + " " + rs("missing.json", "orphan"),
      rs("-rw-r--r--", "meta") + " " + rs("  9.8k", "meta") + " " + rs("25 Dec 09:11", "meta") + " " + rs("I-", "meta") + " " + rs("build-debug.log", "log"),
      "",
      rs("$", "prompt_ok") + " " + sSpan("git status -sb", bgPal.fg),
      rs("## main...origin/main [ahead 1]", "prompt_branch"),
      rs("A ", "git_added") + " " + sSpan("lib/theme/actions.py", bgPal.fg),
      rs("M ", "git_changed") + " " + sSpan("shell/.dircolors", bgPal.fg),
      rs("D ", "git_deleted") + " " + sSpan("legacy/old-colors.sh", bgPal.fg),
      rs("??", "git_untracked") + " " + sSpan("notes.md", bgPal.fg),
      "",
      rs("dev", "prompt_user") + "@" + rs("box", "prompt_host") + " " + rs("~/workspace", "prompt_dir") + " on " + rs(" main", "prompt_branch") + " " + rs("[⇡1]", "prompt_status") + " took " + rs("3s", "prompt_duration"),
      rs("$", "prompt_err") + " " + sSpan("theme lint", bgPal.fg, { bg: sel }) + " " + `<span class="cur-blk" style="background:${bgPal.cursor}"></span>`,
    ].join("\n");
  }

  // ─── Stable DOM Initialization (built once, patched on state changes) ──────

  const railList = document.getElementById("theme-list");
  const railButtons = new Map();
  let railEmptyEl = null;

  function initRailDOM() {
    const repoIdx = [];
    const privIdx = [];
    DATA.palettes.forEach((p, i) => (p.source === "repo" ? repoIdx : privIdx).push(i));

    const makeGroup = (label, indices) => {
      if (!indices.length) return "";
      const hdr = privIdx.length ? `<div class="rail-section" data-section="${esc(label)}">${esc(label)}</div>` : "";
      return (
        hdr +
        indices
          .map((idx) => {
            const p = DATA.palettes[idx];
            const dots = p.dots.slice(2, 5).map((c) => `<i style="background:${c}"></i>`).join("");
            return `<button type="button" class="tbtn" role="option" data-i="${idx}">
              <span class="ttile" style="background:${p.bg}">${dots}</span>
              <span class="tinfo">
                <span class="tname">${esc(p.name)}</span>
                <span class="tbadges" data-badges="${idx}"></span>
              </span>
            </button>`;
          })
          .join("")
      );
    };

    railList.innerHTML =
      makeGroup("Built-in", repoIdx) +
      makeGroup("Private", privIdx) +
      `<div class="rail-section" id="rail-empty" hidden>No matching themes</div>`;

    railEmptyEl = document.getElementById("rail-empty");
    railList.querySelectorAll(".tbtn").forEach((btn) => {
      railButtons.set(Number(btn.dataset.i), btn);
    });
    railList.addEventListener("click", (e) => {
      const btn = e.target.closest(".tbtn");
      if (!btn) return;
      selectTheme(Number(btn.dataset.i));
    });
  }

  const langBar = document.getElementById("lang-bar");
  const moreLangSel = document.getElementById("more-lang-sel");
  const langButtons = new Map();

  function initTopBarDOM() {
    const primary = [];
    const secondary = [];
    DATA.langs.forEach((l, idx) => (PRIMARY_LANG_IDS.has(l.id) ? primary : secondary).push({ ...l, idx }));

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
  }

  // ─── Targeted DOM Patchers ────────────────────────────────────────────────

  function patchRail() {
    const vis = new Set(visibleIndices());
    document.getElementById("rail-count").textContent =
      state.searchQuery.trim() ? `${vis.size}/${DATA.palettes.length}` : `${DATA.palettes.length}`;

    const mainId = activeMainId();
    const pinnedByPal = {};
    if (state.studio && state.studio.exceptions) {
      for (const [app, pid] of Object.entries(state.studio.exceptions)) {
        if (pid === "default") continue;
        if (!pinnedByPal[pid]) pinnedByPal[pid] = [];
        pinnedByPal[pid].push(app);
      }
    }

    for (const [idx, btn] of railButtons.entries()) {
      const p = DATA.palettes[idx];
      const show = vis.has(idx);
      btn.hidden = !show;
      const isSel = idx === state.themeIdx;
      btn.classList.toggle("active", isSel);
      btn.setAttribute("aria-selected", String(isSel));

      const pins = pinnedByPal[p.id] || [];
      const pinLbl =
        pins.length === 2 && pins.includes("ghostty") && pins.includes("shell")
          ? "term"
          : pins.length === 1
          ? pins[0]
          : pins.length > 1
          ? `${pins.length} apps`
          : "";
      const isMain = p.id === mainId;
      const badgeEl = btn.querySelector(`[data-badges="${idx}"]`);
      const nextHtml =
        (pinLbl ? `<span class="tpin-tag" title="Pinned: ${esc(pins.join(", "))}">${esc(pinLbl)}</span>` : "") +
        (isMain ? `<span class="tdot-main" title="Active Main theme"></span>` : "");
      if (badgeEl.innerHTML !== nextHtml) badgeEl.innerHTML = nextHtml;
    }

    if (railEmptyEl) railEmptyEl.hidden = vis.size > 0;
  }

  function patchTopBar(pal) {
    document.getElementById("top-name").textContent = pal.name;
    const descEl = document.getElementById("top-desc");
    descEl.textContent = pal.description || pal.id;
    descEl.title = pal.description || pal.id;
    document.getElementById("peek-badge").hidden = !state.peekingActive;

    const curLang = DATA.langs[state.langIdx];
    for (const [idx, btn] of langButtons.entries()) {
      const act = idx === state.langIdx;
      btn.classList.toggle("active", act);
      btn.setAttribute("aria-selected", String(act));
    }
    if (!PRIMARY_LANG_IDS.has(curLang.id)) {
      moreLangSel.value = String(state.langIdx);
      moreLangSel.classList.add("active");
    } else {
      moreLangSel.value = "-1";
      moreLangSel.classList.remove("active");
    }

    const cmpBtn = document.getElementById("compare-btn");
    const cmpSel = document.getElementById("compare-sel");
    const comparing = state.compareIdx >= 0;
    cmpBtn.classList.toggle("active", comparing);
    cmpBtn.textContent = comparing ? "Exit Compare" : "Compare";
    cmpSel.hidden = !comparing;
    if (comparing) {
      // Never allow comparing a theme with itself
      if (state.compareIdx === state.themeIdx && DATA.palettes.length > 1) {
        state.compareIdx = (state.themeIdx + 1) % DATA.palettes.length;
      }
      const opts = DATA.palettes
        .map((p, i) =>
          i === state.themeIdx
            ? ""
            : `<option value="${i}"${i === state.compareIdx ? " selected" : ""}>vs ${esc(p.name)}</option>`
        )
        .join("");
      if (cmpSel.dataset.forTheme !== String(state.themeIdx) || cmpSel.value !== String(state.compareIdx)) {
        cmpSel.innerHTML = opts;
        cmpSel.value = String(state.compareIdx);
        cmpSel.dataset.forTheme = String(state.themeIdx);
      }
    }
  }

  function patchAttention() {
    const bar = document.getElementById("attention-bar");
    const listEl = document.getElementById("attention-list");
    const actEl = document.getElementById("attention-actions");
    if (!state.attention.length && state.connectionState !== "lost") {
      bar.hidden = true;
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
      rows.unshift(
        `<div class="attention-item"><strong>Connection lost</strong> — couldn't confirm the last action. Reconnect to check live state.</div>`
      );
    }
    listEl.innerHTML = rows.join("");

    const btns = [];
    if (state.connectionState === "lost") {
      btns.push(`<button type="button" class="btn sm primary" id="btn-reconnect">Reconnect</button>`);
    } else if (state.failedApps.length && state.connectionState === "live") {
      btns.push(`<button type="button" class="btn sm primary" id="btn-retry-failed">Retry failed apps</button>`);
    }
    btns.push(`<button type="button" class="btn sm ghost" id="btn-dismiss-attn">Dismiss</button>`);
    actEl.innerHTML = btns.join("");

    document.getElementById("btn-reconnect")?.addEventListener("click", () => reconnectStudio());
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

  function renderStage(pal) {
    const stage = document.getElementById("stage");
    const prevScrollTop = stage.scrollTop;
    const lang = DATA.langs[state.langIdx];
    const palB = state.compareIdx >= 0 && state.compareIdx < DATA.palettes.length ? DATA.palettes[state.compareIdx] : null;
    const scheme = (DATA.shellSchemes && DATA.shellSchemes[state.shellSchemeIdx]) || DATA.shellSchemes[0];

    if (lang.id === "shell") {
      const useRaw = state.ansiMode === "raw" && pal.hasTerminalOverrides;
      const a = useRaw ? pal.ansiRaw : pal.ansi;
      const crs = useRaw ? pal.ansiRawContrast : pal.ansiContrast;
      const lints = useRaw ? pal.lintRaw : pal.lint;

      if (palB) {
        const aB = state.ansiMode === "raw" && palB.hasTerminalOverrides ? palB.ansiRaw : palB.ansi;
        stage.innerHTML = `<div class="split-grid">
          <article class="workbench" style="background:${pal.bg};border-color:${pal.border};">
            <div class="wb-bar" style="background:${pal.bg_surface};color:${pal.fg};border-color:${pal.border};">
              <span class="wb-tab">${esc(pal.name)} — Ghostty</span>
              <span class="wb-sub">${esc(scheme.label)}</span>
            </div>
            <pre class="term-pre" style="color:${pal.fg};" data-sync-scroll="1">${renderShellLines(pal, a, scheme, false)}</pre>
          </article>
          <article class="workbench" style="background:${palB.bg};border-color:${palB.border};">
            <div class="wb-bar" style="background:${palB.bg_surface};color:${palB.fg};border-color:${palB.border};">
              <span class="wb-tab">${esc(palB.name)} — Ghostty</span>
              <span class="wb-sub">${esc(scheme.label)}</span>
            </div>
            <pre class="term-pre" style="color:${palB.fg};" data-sync-scroll="1">${renderShellLines(palB, aB, scheme, false)}</pre>
          </article>
        </div>`;
        bindSyncScroll(stage);
        stage.scrollTop = prevScrollTop;
        return;
      }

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

      const schemeBtns = (DATA.shellSchemes || [])
        .map(
          (sc, i) =>
            `<button type="button" class="pbtn${i === state.shellSchemeIdx ? " active" : ""}" data-scheme="${i}" title="${esc(sc.description)}">${esc(sc.label)}</button>`
        )
        .join("");

      const ansiBtns = pal.hasTerminalOverrides
        ? `<div class="pill-group">
            <span class="pill-lbl">ANSI:</span>
            <button type="button" class="pbtn${!useRaw ? " active" : ""}" data-ansimode="terminal">Tuned</button>
            <button type="button" class="pbtn${useRaw ? " active" : ""}" data-ansimode="raw">Upstream</button>
          </div>`
        : "";

      const auditStatus = lints.length === 0 ? "✓ WCAG clean" : `${lints.length} contrast note(s)`;
      stage.innerHTML = `
        <article class="workbench" style="background:${pal.bg};border-color:${pal.border};">
          <div class="wb-bar" style="background:${pal.bg_surface};color:${pal.fg};border-color:${pal.border};">
            <span class="wb-tab">Ghostty — Starship · eza · git</span>
            <span class="wb-sub">${esc(scheme.label)}</span>
          </div>
          <pre class="term-pre" style="color:${pal.fg};">${renderShellLines(pal, a, scheme, false)}</pre>
        </article>
        <details class="audit-drawer" id="audit-drawer"${state.auditOpen ? " open" : ""}>
          <summary><span>Palette Details &amp; Contrast Audit</span><span>${esc(auditStatus)} ▾</span></summary>
          <div class="audit-body">
            <div class="audit-controls">
              <div class="pill-group"><span class="pill-lbl">Preview style:</span>${schemeBtns}</div>
              ${ansiBtns}
            </div>
            <div class="ansi-grid">${chips}</div>
            <div class="lint-note">${
              lints.length === 0
                ? "All ANSI slots meet WCAG readability targets against " + esc(pal.bg) + "."
                : lints.map((i) => esc(i.message)).join(" · ")
            }</div>
          </div>
        </details>`;

      const drawer = document.getElementById("audit-drawer");
      drawer?.addEventListener("toggle", () => {
        state.auditOpen = drawer.open;
      });
      stage.querySelectorAll("[data-scheme]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.shellSchemeIdx = Number(btn.dataset.scheme);
          renderStage(displayPalette());
        });
      });
      stage.querySelectorAll("[data-ansimode]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.ansiMode = btn.dataset.ansimode;
          renderStage(displayPalette());
        });
      });
      stage.scrollTop = prevScrollTop;
      return;
    }

    // Code views
    const engines = enginesForLang(lang.id);
    const fname = SAMPLE_FILES[lang.id] || `${lang.id}.txt`;

    if (palB) {
      const eng = activeEngine(lang.id) || engines[0];
      stage.innerHTML = `<div class="split-grid">
        <article class="workbench" style="background:${pal.bg};border-color:${pal.border};">
          <div class="wb-bar" style="background:${pal.bg_surface};color:${pal.fg};border-color:${pal.border};">
            <span class="wb-tab">${esc(pal.name)} — ${esc(fname)}</span>
            <span class="wb-sub">${esc(eng.label)}</span>
          </div>
          <pre class="code-pre" style="color:${pal.fg};" data-sync-scroll="1">${renderCodeLines(eng.lines, pal)}</pre>
        </article>
        <article class="workbench" style="background:${palB.bg};border-color:${palB.border};">
          <div class="wb-bar" style="background:${palB.bg_surface};color:${palB.fg};border-color:${palB.border};">
            <span class="wb-tab">${esc(palB.name)} — ${esc(fname)}</span>
            <span class="wb-sub">${esc(eng.label)}</span>
          </div>
          <pre class="code-pre" style="color:${palB.fg};" data-sync-scroll="1">${renderCodeLines(eng.lines, palB)}</pre>
        </article>
      </div>`;
      bindSyncScroll(stage);
      stage.scrollTop = prevScrollTop;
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
          .map((e, idx) => {
            const span2 = engines.length % 2 === 1 && idx === engines.length - 1 ? " span2" : "";
            const engCtrl =
              idx === 0
                ? `<select class="wb-sel" id="stage-engine-sel" aria-label="Syntax engine">${engineOptionsHtml}</select>`
                : `<span class="wb-sub">${esc(e.badge)}</span>`;
            return `<article class="workbench${span2}" style="background:${pal.bg};border-color:${pal.border};">
              <div class="wb-bar" style="background:${pal.bg_surface};color:${pal.fg};border-color:${pal.border};">
                <span class="wb-tab">${esc(e.label)} — ${esc(fname)}</span>
                <div class="wb-right">${engCtrl}</div>
              </div>
              <pre class="code-pre compact" style="color:${pal.fg};">${renderCodeLines(e.lines, pal)}</pre>
            </article>`;
          })
          .join("")}
      </div>`;
      document.getElementById("stage-engine-sel")?.addEventListener("change", (ev) => {
        state.engineMode = ev.target.value;
        renderStage(displayPalette());
      });
      stage.scrollTop = prevScrollTop;
      return;
    }

    // Unified IDE Workbench: Hero Editor + Hairline + Realistic Docked Integrated Terminal
    const eng = activeEngine(lang.id) || engines[0];
    const pinnedShellId = state.studio && state.studio.exceptions ? state.studio.exceptions.shell : null;
    const pinnedShellPal = pinnedShellId && pinnedShellId !== "default" && pinnedShellId !== pal.id ? PALETTE_BY_ID.get(pinnedShellId) : null;
    const usePinnedAnsi = Boolean(pinnedShellPal && state.terminalPreviewPinned);
    const termAnsi = usePinnedAnsi ? pinnedShellPal.ansi : pal.ansi;
    const termCaption = usePinnedAnsi
      ? `Integrated Terminal · ${pal.name} bg + pinned Shell (${pinnedShellPal.name})`
      : `Integrated Terminal · ${pal.name}`;
    const termToggleBtn = pinnedShellPal
      ? `<button type="button" class="wb-term-toggle" id="toggle-pinned-term">${
          usePinnedAnsi ? `Preview ${esc(pal.name)} ANSI` : `Show pinned (${esc(pinnedShellPal.name)})`
        }</button>`
      : `<span class="wb-sub">${esc(scheme.label)}</span>`;

    stage.innerHTML = `<article class="workbench" style="background:${pal.bg};border-color:${pal.border};">
      <div class="wb-bar" style="background:${pal.bg_surface};color:${pal.fg};border-color:${pal.border};">
        <span class="wb-tab">${esc(fname)}</span>
        <div class="wb-right">
          <select class="wb-sel" id="stage-engine-sel" aria-label="Syntax engine">${engineOptionsHtml}</select>
        </div>
      </div>
      <pre class="code-pre" style="color:${pal.fg};">${renderCodeLines(eng.lines, pal)}</pre>
      <div class="wb-term-head" style="background:${pal.bg_surface};color:${pal.fg_muted};border-color:${pal.border};">
        <span>${esc(termCaption)}</span>
        ${termToggleBtn}
      </div>
      <pre class="term-pre" style="color:${pal.fg};">${renderShellLines(pal, termAnsi, scheme, true)}</pre>
    </article>`;

    document.getElementById("stage-engine-sel")?.addEventListener("change", (ev) => {
      state.engineMode = ev.target.value;
      renderStage(displayPalette());
    });
    document.getElementById("toggle-pinned-term")?.addEventListener("click", () => {
      state.terminalPreviewPinned = !state.terminalPreviewPinned;
      renderStage(displayPalette());
    });
    stage.scrollTop = prevScrollTop;
  }

  // ─── Dock & Popover Patching (never destroys open popover or toast cleanly) ─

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
    clearTimeout(window._studioToastTimer);
    window._studioToastTimer = setTimeout(() => {
      state.toast = null;
      patchToast();
    }, 4500);
  }

  function patchDock() {
    const dock = document.getElementById("dock");
    dock.classList.toggle("peeking", state.peekingActive);
    const pillsEl = document.getElementById("dock-pills");
    const actionsEl = document.getElementById("dock-actions");
    const popEl = document.getElementById("apps-popover");
    const pal = DATA.palettes[state.themeIdx];

    if (state.connectionState === "static") {
      pillsEl.innerHTML = `<span class="dock-pill">Read-only gallery</span><span>Run <code>theme studio</code> to apply themes from your browser.</span>`;
      actionsEl.innerHTML = `<span class="wb-sub">Hold <kbd>Space</kbd> peek active · <kbd>C</kbd> compare</span>`;
      popEl.hidden = true;
      patchToast();
      return;
    }

    if (state.connectionState === "closed") {
      pillsEl.innerHTML = `<span class="dock-pill">Studio closed</span><span>Read-only preview — your applied themes are saved.</span>`;
      actionsEl.innerHTML = "";
      popEl.hidden = true;
      patchToast();
      return;
    }

    if (state.connectionState === "lost") {
      pillsEl.innerHTML = `<span class="dock-pill pin">Disconnected</span><span>Connection to local Studio lost.</span>`;
      actionsEl.innerHTML = `<button type="button" class="btn primary" id="dock-reconnect">Reconnect</button>`;
      document.getElementById("dock-reconnect")?.addEventListener("click", () => reconnectStudio());
      popEl.hidden = true;
      patchToast();
      return;
    }

    const st = state.studio || { main: "", exceptions: {}, perApp: {}, perAppSource: {}, installed: {}, inactive: {}, historyCount: 0 };
    const isMain = st.main === pal.id;
    const histN = st.historyCount || 0;
    const excPairs = Object.entries(st.exceptions || {});
    const apps = (DATA.studio.apps || []).filter((a) => !st.installed || st.installed[a] !== false);
    const inactiveMap = st.inactive || {};
    const termBothPinned = st.exceptions.ghostty === pal.id && st.exceptions.shell === pal.id;

    pillsEl.innerHTML =
      `<span class="dock-pill live">Main: ${esc(displayName(st.main))}</span>` +
      (excPairs.length
        ? `<span class="dock-pill pin">${excPairs.length} app exception${excPairs.length === 1 ? "" : "s"}</span>`
        : "");

    // Patch or initialize persistent dock buttons without losing focus unnecessarily
    if (!document.getElementById("btn-apply-main")) {
      actionsEl.innerHTML = `
        <button type="button" class="btn primary" id="btn-apply-main"></button>
        <button type="button" class="btn" id="btn-apps-menu" aria-haspopup="dialog"></button>
        <button type="button" class="btn ghost" id="btn-undo"></button>
        <button type="button" class="btn ghost" id="btn-done" title="Stop local Studio server (keeps applied themes)">Done</button>
      `;
      document.getElementById("btn-apply-main").addEventListener("click", () => {
        const cur = DATA.palettes[state.themeIdx];
        sendMutation("/api/apply", { palette: cur.id, scope: "main" });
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

    applyBtn.disabled = state.busy || isMain;
    applyBtn.textContent = isMain ? "✓ Active Main" : `Apply ${pal.name}`;
    applyBtn.title = isMain ? "Already your Main theme" : `Set ${pal.name} as your Main theme (⌘↵)`;

    appsBtn.disabled = state.busy;
    appsBtn.textContent = excPairs.length ? `Apps (${excPairs.length}) ▾` : "Apps ▾";
    appsBtn.setAttribute("aria-expanded", String(state.popoverOpen));

    undoBtn.disabled = state.busy || !histN;
    undoBtn.textContent = histN ? `Undo (${histN})` : "Undo";
    undoBtn.title = "Undo last theme change (⌘Z or U)";

    doneBtn.disabled = state.busy;

    if (!state.popoverOpen) {
      popEl.hidden = true;
    } else {
      popEl.hidden = false;
      popEl.innerHTML = `
        <div class="popover-head">
          <span>Apply "${esc(pal.name)}" to specific apps</span>
          <button type="button" class="btn sm ghost" id="close-pop">Close</button>
        </div>
        <div class="pop-row">
          <div>
            <div class="pop-app">Terminal (Ghostty + Shell)</div>
            <div class="pop-state">Pin terminal separately from editors</div>
          </div>
          <div class="pop-btns">
            <button type="button" class="btn sm primary" data-scope="terminal" data-action="pin"${state.busy || termBothPinned ? " disabled" : ""}>${termBothPinned ? "Pinned" : "Pin"}</button>
            <button type="button" class="btn sm ghost" data-scope="terminal" data-action="follow"${state.busy || (!st.exceptions.ghostty && !st.exceptions.shell) ? " disabled" : ""}>Main</button>
          </div>
        </div>
        ${apps
          .map((a) => {
            const cur = st.perApp[a] || st.main;
            const src = st.perAppSource[a] || "main";
            const inact = inactiveMap[a];
            const stateLbl =
              src === "unmanaged"
                ? "App default (unmanaged)"
                : src === "exception"
                ? `Pinned: ${displayName(cur)}`
                : `Main (${displayName(cur)})`;
            const pinnedHere = src === "exception" && cur === pal.id;
            return `<div class="pop-row">
              <div>
                <div class="pop-app">${esc(APP_LABELS[a] || a)}${inact ? ` <span class="pop-warn" title="${esc(inact)}">· Needs setup</span>` : ""}</div>
                <div class="pop-state">${esc(stateLbl)}</div>
              </div>
              <div class="pop-btns">
                <button type="button" class="btn sm" data-scope="${a}" data-action="pin"${state.busy || pinnedHere ? " disabled" : ""}>Pin</button>
                <button type="button" class="btn sm ghost" data-scope="${a}" data-action="follow"${state.busy || src === "main" ? " disabled" : ""}>Main</button>
                <button type="button" class="btn sm ghost" data-scope="${a}" data-action="default"${state.busy || src === "unmanaged" ? " disabled" : ""} title="Stop managing this app">Default</button>
              </div>
            </div>`;
          })
          .join("")}
      `;
    }

    patchToast();
  }

  // Delegated popover click handler (registered once!)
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
    const curPal = DATA.palettes[state.themeIdx];
    const palette = act === "pin" ? curPal.id : act;
    sendMutation("/api/apply", { palette, scope });
  });

  // Outside click closes popover cleanly
  document.addEventListener("mousedown", (e) => {
    if (!state.popoverOpen) return;
    const pop = document.getElementById("apps-popover");
    const trigger = document.getElementById("btn-apps-menu");
    if (pop.contains(e.target) || (trigger && trigger.contains(e.target))) return;
    state.popoverOpen = false;
    patchDock();
  });

  // ─── Live Server Mutations & Heartbeat ────────────────────────────────────

  async function sendMutation(endpoint, body) {
    if (state.connectionState !== "live" || state.busy) return;
    state.busy = true;
    patchDock();
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Dot-Token": DATA.studio.token },
        body: JSON.stringify(body || {}),
      });
      const json = await res.json();
      if (json.state) {
        state.studio = json.state;
        DATA.palettes.forEach((p) => {
          p.active = p.id === state.studio.main;
        });
      }
      state.attention = Array.isArray(json.attention) ? json.attention : [];
      state.failedApps = Array.isArray(json.failedApps) ? json.failedApps : [];
      if (!json.ok && json.error && !state.attention.length) {
        state.attention = [{ app: "studio", kind: "error", detail: json.error }];
      }
      const hintSuffix =
        json.ok && Array.isArray(json.hints) && json.hints.length
          ? ` · Reload ${json.hints.join(", ")}`
          : "";
      showToast((json.message || json.error || "Done") + hintSuffix, !json.ok);
    } catch (_err) {
      state.connectionState = "lost";
      state.popoverOpen = false;
    } finally {
      state.busy = false;
      render();
    }
  }

  async function reconnectStudio() {
    try {
      const res = await fetch("/api/state", {
        headers: { "X-Dot-Token": DATA.studio.token },
      });
      if (!res.ok) throw new Error("status " + res.status);
      const json = await res.json();
      if (json.state) {
        state.studio = json.state;
        DATA.palettes.forEach((p) => {
          p.active = p.id === state.studio.main;
        });
      }
      state.connectionState = "live";
      showToast("Reconnected to Theme Studio", false);
      render();
    } catch (_err) {
      state.connectionState = "closed";
      render();
    }
  }

  async function refreshState() {
    if (state.connectionState !== "live" || state.busy) return;
    try {
      const res = await fetch("/api/state", {
        headers: { "X-Dot-Token": DATA.studio.token },
      });
      if (!res.ok) return;
      const json = await res.json();
      if (json.state) {
        state.studio = json.state;
        DATA.palettes.forEach((p) => {
          p.active = p.id === state.studio.main;
        });
        patchRail();
        patchDock();
      }
    } catch (_err) {
      state.connectionState = "lost";
      state.popoverOpen = false;
      render();
    }
  }

  async function shutdownStudio() {
    if (state.connectionState !== "live") return;
    try {
      await fetch("/api/shutdown", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Dot-Token": DATA.studio.token },
        body: "{}",
      });
    } catch (_err) {
      // already closed
    }
    state.connectionState = "closed";
    state.popoverOpen = false;
    render();
  }

  function selectTheme(idx) {
    if (idx < 0 || idx >= DATA.palettes.length) return;
    state.themeIdx = idx;
    if (state.compareIdx === idx && DATA.palettes.length > 1) {
      state.compareIdx = (idx + 1) % DATA.palettes.length;
    }
    render();
    railButtons.get(idx)?.scrollIntoView({ block: "nearest" });
  }

  function render() {
    const pal = displayPalette();
    applyChromeTheme(pal);
    patchRail();
    patchTopBar(pal);
    patchAttention();
    renderStage(pal);
    patchDock();
  }

  // ─── Event Listeners & Keyboard Craft ─────────────────────────────────────

  const searchInput = document.getElementById("theme-search");
  searchInput.addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    const vis = visibleIndices();
    if (vis.length && !vis.includes(state.themeIdx)) {
      state.themeIdx = vis[0];
      render();
    } else {
      patchRail();
    }
  });

  document.getElementById("compare-btn").addEventListener("click", () => {
    if (state.compareIdx >= 0) {
      state.compareIdx = -1;
    } else if (DATA.palettes.length > 1) {
      const mIdx = activeMainIdx();
      state.compareIdx = mIdx >= 0 && mIdx !== state.themeIdx ? mIdx : (state.themeIdx + 1) % DATA.palettes.length;
    }
    render();
  });

  document.getElementById("compare-sel").addEventListener("change", (e) => {
    state.compareIdx = Number(e.target.value);
    render();
  });

  window.addEventListener("keydown", (e) => {
    const target = e.target;
    const inSearch = target === searchInput;
    const inInput = target && (target.tagName === "INPUT" || target.tagName === "SELECT" || target.tagName === "TEXTAREA");
    const onInteractive = target && Boolean(target.closest("button, summary, a, select, input, textarea"));
    const onRailRow = target && Boolean(target.closest(".tbtn"));

    // Intentional Cmd/Ctrl+Z (Undo) and Cmd/Ctrl+Enter (Apply Main)
    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey) {
      if (e.key.toLowerCase() === "z" && !inInput && state.connectionState === "live" && !e.repeat) {
        e.preventDefault();
        sendMutation("/api/undo", {});
        return;
      }
      if (e.key === "Enter" && state.connectionState === "live" && !e.repeat) {
        const pal = DATA.palettes[state.themeIdx];
        if (!state.studio || state.studio.main !== pal.id) {
          e.preventDefault();
          sendMutation("/api/apply", { palette: pal.id, scope: "main" });
        }
        return;
      }
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return;

    if (e.key === "Escape") {
      if (state.popoverOpen) {
        state.popoverOpen = false;
        patchDock();
        document.getElementById("btn-apps-menu")?.focus();
        return;
      }
      if (inSearch) {
        searchInput.value = "";
        state.searchQuery = "";
        searchInput.blur();
        patchRail();
      }
      return;
    }

    // Allow ArrowUp / ArrowDown directly from the filter input!
    if (inSearch && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      const vis = visibleIndices();
      if (!vis.length) return;
      const pos = vis.indexOf(state.themeIdx);
      const next = e.key === "ArrowDown" ? vis[(pos + 1) % vis.length] : vis[(pos - 1 + vis.length) % vis.length];
      selectTheme(next);
      return;
    }

    if (inInput) return;

    // Protect native activation of buttons/links/summaries (except rail browsing arrows)
    if (onInteractive && !onRailRow) {
      if (e.key === "Enter" || e.key === " ") return;
    }

    if (e.key === "/") {
      e.preventDefault();
      searchInput.focus();
      searchInput.select();
    } else if (e.key === "ArrowDown" || e.key === "j") {
      e.preventDefault();
      const vis = visibleIndices();
      if (!vis.length) return;
      const pos = vis.indexOf(state.themeIdx);
      selectTheme(vis[(pos + 1) % vis.length]);
    } else if (e.key === "ArrowUp" || e.key === "k") {
      e.preventDefault();
      const vis = visibleIndices();
      if (!vis.length) return;
      const pos = vis.indexOf(state.themeIdx);
      selectTheme(vis[(pos - 1 + vis.length) % vis.length]);
    } else if (e.key === "ArrowRight" || e.key === "l") {
      e.preventDefault();
      state.langIdx = (state.langIdx + 1) % DATA.langs.length;
      render();
    } else if (e.key === "ArrowLeft" || e.key === "h") {
      e.preventDefault();
      state.langIdx = (state.langIdx - 1 + DATA.langs.length) % DATA.langs.length;
      render();
    } else if (e.key === "c" || e.key === "C") {
      document.getElementById("compare-btn").click();
    } else if (e.key === "e" || e.key === "E") {
      if (state.compareIdx < 0 && DATA.langs[state.langIdx].id !== "shell") {
        state.engineMode = state.engineMode === "all" ? "hero" : "all";
        renderStage(displayPalette());
      }
    } else if (e.key === " " && !e.repeat) {
      const mIdx = activeMainIdx();
      if (mIdx >= 0 && mIdx !== state.themeIdx) {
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

  // Visibility-aware heartbeat (prevents 15m timeout while actively browsing)
  if (state.connectionState === "live") {
    setInterval(() => {
      if (state.connectionState !== "live" || document.hidden) return;
      fetch("/api/ping", {
        method: "POST",
        headers: { "X-Dot-Token": DATA.studio.token },
      }).catch(() => {
        state.connectionState = "lost";
        state.popoverOpen = false;
        render();
      });
    }, 60000);
  }

  initRailDOM();
  initTopBarDOM();
  render();
  railButtons.get(state.themeIdx)?.scrollIntoView({ block: "nearest" });
})();
