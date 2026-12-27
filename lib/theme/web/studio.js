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

  let toastTimer = null;
  const PROMPT_META = DATA.prompt || { segments: [], tokens: [], defaults: {}, presets: [], roles: {}, overrides: {} };
  const initialPrompt = Object.assign(
    {},
    PROMPT_META.defaults || {},
    (DATA.studio && DATA.studio.state && DATA.studio.state.prompt) || PROMPT_META.roles || {}
  );

  const state = {
    themeIdx: Math.max(0, DATA.palettes.findIndex((p) => p.id === DATA.initialTheme)),
    langIdx: 0,
    engineMode: "hero", // "hero" | "all" | engineId
    compareIdx: -1,
    terminalPreviewPinned: true,
    promptOpen: false,
    auditOpen: false,
    searchQuery: "",
    peekingActive: false,
    popoverOpen: false,
    openColorMenu: null,
    busy: false,
    reqSeq: 0,
    connectionState: DATA.studio && DATA.studio.live ? "live" : "static", // "static" | "live" | "closed" | "lost"
    reconnectFailed: false,
    studio: (DATA.studio && DATA.studio.state) || null,
    promptSaved: { ...initialPrompt },
    promptDraft: { ...initialPrompt },
    attention: [],
    failedApps: [],
    toast: null,
  };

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

  function promptIsDirty() {
    for (const seg of PROMPT_META.segments) {
      if ((state.promptDraft[seg.id] || "") !== (state.promptSaved[seg.id] || "")) return true;
    }
    return false;
  }

  function matchingPromptPreset() {
    for (const pr of PROMPT_META.presets || []) {
      const ok = PROMPT_META.segments.every((seg) => (state.promptDraft[seg.id] || "") === (pr.roles[seg.id] || ""));
      if (ok) return pr.id;
    }
    return null;
  }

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

  function displayPalette() {
    if (state.peekingActive && state.compareIdx < 0) {
      const idx = activeMainIdx();
      if (idx >= 0) return DATA.palettes[idx];
    }
    return DATA.palettes[state.themeIdx];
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

  function canMutateSelected() {
    if (state.connectionState !== "live" || state.busy || state.peekingActive) return false;
    return visibleIndices().includes(state.themeIdx);
  }

  function adoptState(nextStudio, opts) {
    if (!nextStudio) return;
    const syncPrompt = opts && opts.syncPrompt;
    const wasDirty = promptIsDirty();
    state.studio = nextStudio;
    DATA.palettes.forEach((p) => {
      p.active = p.id === state.studio.main;
    });
    if (nextStudio.prompt) {
      state.promptSaved = { ...PROMPT_META.defaults, ...nextStudio.prompt };
      if (syncPrompt || !wasDirty) {
        state.promptDraft = { ...state.promptSaved };
      }
    }
  }

  function applyChromeTheme(pal) {
    const r = document.documentElement.style;
    if (state.compareIdx >= 0) {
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

  function promptSpan(text, segId, promptPal) {
    const spec = state.promptDraft[segId] || PROMPT_META.defaults[segId] || "fg";
    const parsed = parsePromptStyle(spec);
    const tokMap = (promptPal && promptPal.promptTokens) || {};
    const fg = tokMap[parsed.token] || (promptPal && promptPal.fg) || "#ECECEF";
    return sSpan(text, fg, { bold: parsed.bold, dim: parsed.dimmed });
  }

  function tokenLabel(tokenId) {
    const found = (PROMPT_META.tokens || []).find((t) => t.id === tokenId);
    return found ? found.label : tokenId;
  }

  function renderShellLines(bgPal, ansiArr, promptPal, scheme, compact) {
    const r = scheme.roles;
    const rs = (txt, key) => roleSpan(txt, r[key], bgPal, ansiArr);
    const ps = (txt, seg) => promptSpan(txt, seg, promptPal || bgPal);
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

  function renderWorkbench({ pal, title, rightHtml, bodyHtml, extraClass }) {
    const cls = "workbench" + (extraClass ? " " + extraClass : "");
    return `<article class="${cls}" style="background:${pal.bg};border-color:${pal.border};">
      <div class="wb-bar" style="background:${pal.bg_surface};color:${pal.fg};border-color:${pal.border};">
        <span class="wb-tab">${esc(title)}</span>
        <div class="wb-right">${rightHtml || ""}</div>
      </div>
      ${bodyHtml}
    </article>`;
  }

  // ─── Stable DOM Initialization ────────────────────────────────────────────

  const railList = document.getElementById("theme-list");
  const railButtons = new Map();
  const railSectionEls = new Map();
  let railEmptyEl = null;

  function initRailDOM() {
    const repoIdx = [];
    const privIdx = [];
    DATA.palettes.forEach((p, i) => (p.source === "repo" ? repoIdx : privIdx).push(i));

    const makeGroup = (key, label, indices) => {
      if (!indices.length) return "";
      const hdr = privIdx.length ? `<div class="rail-section" data-section="${key}">${esc(label)}</div>` : "";
      return (
        hdr +
        indices
          .map((idx) => {
            const p = DATA.palettes[idx];
            const dots = p.dots.slice(2, 5).map((c) => `<i style="background:${c}"></i>`).join("");
            return `<button type="button" class="tbtn" role="option" tabindex="-1" data-i="${idx}" data-group="${key}">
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
      makeGroup("repo", "Built-in", repoIdx) +
      makeGroup("private", "Private", privIdx) +
      `<div class="rail-section" id="rail-empty" hidden>No matching themes</div>`;

    railEmptyEl = document.getElementById("rail-empty");
    railList.querySelectorAll("[data-section]").forEach((el) => railSectionEls.set(el.dataset.section, el));
    railList.querySelectorAll(".tbtn").forEach((btn) => railButtons.set(Number(btn.dataset.i), btn));
    railList.addEventListener("click", (e) => {
      const btn = e.target.closest(".tbtn");
      if (!btn) return;
      selectTheme(Number(btn.dataset.i), { moveFocus: true });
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

    if (DATA.palettes.length < 2) {
      document.getElementById("compare-btn").hidden = true;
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

    const groupVisibleCount = { repo: 0, private: 0 };
    for (const [idx, btn] of railButtons.entries()) {
      const p = DATA.palettes[idx];
      const show = vis.has(idx);
      btn.hidden = !show;
      if (show) groupVisibleCount[btn.dataset.group] = (groupVisibleCount[btn.dataset.group] || 0) + 1;

      const isSel = idx === state.themeIdx;
      btn.classList.toggle("active", isSel);
      btn.setAttribute("aria-selected", String(isSel));
      btn.tabIndex = isSel ? 0 : -1;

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

    for (const [key, el] of railSectionEls.entries()) {
      el.hidden = (groupVisibleCount[key] || 0) === 0;
    }
    if (railEmptyEl) railEmptyEl.hidden = vis.size > 0;
  }

  function patchTopBar(pal) {
    document.getElementById("top-name").textContent = pal.name;
    const descEl = document.getElementById("top-desc");
    descEl.textContent = pal.description || pal.id;
    descEl.title = pal.description || pal.id;
    document.getElementById("peek-badge").hidden = !(state.peekingActive && state.compareIdx < 0);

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
    if (DATA.palettes.length < 2) return;
    const comparing = state.compareIdx >= 0;
    cmpBtn.classList.toggle("active", comparing);
    cmpBtn.textContent = comparing ? "Exit Compare" : "Compare";
    cmpSel.hidden = !comparing;
    if (comparing) {
      if (state.compareIdx === state.themeIdx) {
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

  function renderStage(pal) {
    const stage = document.getElementById("stage");
    const prevStageScroll = stage.scrollTop;
    const prevCodeEl = stage.querySelector(".code-pre");
    const prevCodeScroll = prevCodeEl ? prevCodeEl.scrollTop : 0;
    const lang = DATA.langs[state.langIdx];
    const palB = state.compareIdx >= 0 && state.compareIdx < DATA.palettes.length ? DATA.palettes[state.compareIdx] : null;
    const scheme = (DATA.shellSchemes && DATA.shellSchemes[0]) || { roles: {} };

    if (lang.id === "shell") {
      const a = pal.ansi;
      const crs = pal.ansiContrast;
      const lints = pal.lint;

      if (palB) {
        const aB = palB.ansi;
        stage.innerHTML = `<div class="split-grid">
          ${renderWorkbench({
            pal,
            title: `${pal.name} — Ghostty`,
            rightHtml: `<span class="wb-sub">Starship · eza · git</span>`,
            bodyHtml: `<pre class="term-pre" style="color:${pal.fg};" data-sync-scroll="1">${renderShellLines(pal, a, pal, scheme, false)}</pre>`,
          })}
          ${renderWorkbench({
            pal: palB,
            title: `${palB.name} — Ghostty`,
            rightHtml: `<span class="wb-sub">Starship · eza · git</span>`,
            bodyHtml: `<pre class="term-pre" style="color:${palB.fg};" data-sync-scroll="1">${renderShellLines(palB, aB, palB, scheme, false)}</pre>`,
          })}
        </div>`;
        bindSyncScroll(stage);
        stage.scrollTop = prevStageScroll;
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

      const dirty = promptIsDirty();
      const matchedPreset = matchingPromptPreset();
      const isLive = state.connectionState === "live";
      const presetBtns = (PROMPT_META.presets || [])
        .map(
          (pr) =>
            `<button type="button" class="pbtn${matchedPreset === pr.id ? " active" : ""}" data-prompt-preset="${esc(pr.id)}" title="${esc(pr.description)}">${esc(pr.label)}</button>`
        )
        .join("");

      state.openColorMenu = null;
      const segRows = (PROMPT_META.segments || [])
        .map((seg) => {
          const parsed = parsePromptStyle(state.promptDraft[seg.id] || PROMPT_META.defaults[seg.id]);
          const hex = (pal.promptTokens && pal.promptTokens[parsed.token]) || pal.fg;
          const opts = (PROMPT_META.tokens || [])
            .map((tk) => {
              const tkHex = (pal.promptTokens && pal.promptTokens[tk.id]) || pal.fg;
              const isSel = tk.id === parsed.token;
              return `<button type="button" class="color-opt${isSel ? " selected" : ""}" role="option" aria-selected="${String(isSel)}" data-popt-seg="${esc(seg.id)}" data-popt-tok="${esc(tk.id)}">
                <span class="color-opt-left">
                  <span class="prompt-swatch" style="background:${tkHex}" title="${esc(tkHex)}"></span>
                  <span>${esc(tk.label)}</span>
                </span>
                <span class="color-opt-chk">${isSel ? "✓" : ""}</span>
              </button>`;
            })
            .join("");
          return `<div class="prompt-row" data-prow="${esc(seg.id)}">
            <div class="prompt-seg-info">
              <span class="prompt-seg-lbl">${esc(seg.label)}</span>
            </div>
            <div class="prompt-seg-ctrl">
              <div class="color-pick" data-cpick="${esc(seg.id)}">
                <button type="button" class="color-pick-btn" data-ptrig="${esc(seg.id)}" aria-haspopup="listbox" aria-expanded="false" aria-label="${esc(seg.label)} color">
                  <span class="color-pick-val">
                    <span class="prompt-swatch" data-pswatch="${esc(seg.id)}" style="background:${hex}" title="${esc(hex)}"></span>
                    <span data-plbl="${esc(seg.id)}">${esc(tokenLabel(parsed.token))}</span>
                  </span>
                  <span class="color-pick-caret">▾</span>
                </button>
                <div class="color-pick-menu" role="listbox" data-pmenu="${esc(seg.id)}" hidden>${opts}</div>
              </div>
              <button type="button" class="prompt-bold-btn${parsed.bold ? " active" : ""}" data-pbold="${esc(seg.id)}" aria-pressed="${String(parsed.bold)}" title="Toggle bold for ${esc(seg.label)}">B</button>
            </div>
          </div>`;
        })
        .join("");

      const promptActionBtns = isLive
        ? `<button type="button" class="btn sm ghost" id="btn-prompt-discard"${dirty ? "" : " hidden"}>Discard</button>
           <button type="button" class="btn sm primary" id="btn-prompt-apply"${!dirty || state.busy ? " disabled" : ""}>${dirty ? "Apply Prompt" : "✓ Saved"}</button>`
        : `<span class="prompt-badge">Preview only · run theme studio to save</span>`;

      const promptCardHtml = (PROMPT_META.segments || []).length
        ? `<details class="prompt-card" id="prompt-drawer"${state.promptOpen || dirty ? " open" : ""}>
            <summary class="prompt-summary">
              <div class="prompt-title-group">
                <span class="prompt-title">Starship Prompt Colors</span>
                <span class="prompt-badge${dirty ? " dirty" : ""}" id="prompt-status-badge">${
                  dirty ? "Unsaved edits" : matchedPreset === "default" ? "Classic" : matchedPreset ? `Preset: ${matchedPreset}` : "Custom"
                }</span>
              </div>
              <span class="prompt-chevron">${state.promptOpen || dirty ? "Hide ▴" : "Customize ▾"}</span>
            </summary>
            <div class="prompt-head">
              <div class="prompt-note">
                Updates your generated Starship prompt (<code>~/.config/dot/starship.toml</code>) via <code>~/.config/dot/theme.toml</code>. Does not change <code>ls</code>/<code>eza</code> (<code>.dircolors</code>) or <code>git</code> colors.
              </div>
              <div class="prompt-controls">
                <div class="pill-group">${presetBtns}</div>
                ${promptActionBtns}
              </div>
            </div>
            <div class="prompt-grid">${segRows}</div>
          </details>`
        : "";

      const auditStatus = lints.length === 0 ? "No palette warnings" : `${lints.length} contrast note(s)`;
      stage.innerHTML =
        renderWorkbench({
          pal,
          title: "Ghostty — Starship · eza · git",
          rightHtml: `<span class="wb-sub">Palette-matched Starship</span>`,
          extraClass: "shell-wb",
          bodyHtml: `<pre class="term-pre" id="shell-term-pre" style="color:${pal.fg};">${renderShellLines(pal, a, pal, scheme, false)}</pre>`,
        }) +
        promptCardHtml +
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
        const prevSeg = state.openColorMenu;
        state.openColorMenu = null;
        const menu = stage.querySelector(`[data-pmenu="${prevSeg}"]`);
        const trig = stage.querySelector(`[data-ptrig="${prevSeg}"]`);
        if (menu) menu.hidden = true;
        if (trig) {
          trig.setAttribute("aria-expanded", "false");
          if (restoreFocus) trig.focus();
        }
      };

      const syncPromptPreviewInPlace = () => {
        const curPal = displayPalette();
        const termEl = document.getElementById("shell-term-pre");
        if (termEl) termEl.innerHTML = renderShellLines(curPal, curPal.ansi, curPal, scheme, false);
        const nowDirty = promptIsDirty();
        const nowPreset = matchingPromptPreset();
        const badge = document.getElementById("prompt-status-badge");
        if (badge) {
          badge.classList.toggle("dirty", nowDirty);
          badge.textContent = nowDirty
            ? "Unsaved edits"
            : nowPreset === "default"
            ? "Classic"
            : nowPreset
            ? `Preset: ${nowPreset}`
            : "Custom";
        }
        stage.querySelectorAll("[data-prompt-preset]").forEach((b) => {
          b.classList.toggle("active", b.dataset.promptPreset === nowPreset);
        });
        for (const seg of PROMPT_META.segments) {
          const parsed = parsePromptStyle(state.promptDraft[seg.id] || PROMPT_META.defaults[seg.id]);
          const hx = (curPal.promptTokens && curPal.promptTokens[parsed.token]) || curPal.fg;
          const sw = stage.querySelector(`[data-pswatch="${seg.id}"]`);
          if (sw) {
            sw.style.background = hx;
            sw.title = hx;
          }
          const lbl = stage.querySelector(`[data-plbl="${seg.id}"]`);
          if (lbl) lbl.textContent = tokenLabel(parsed.token);
          const menu = stage.querySelector(`[data-pmenu="${seg.id}"]`);
          if (menu) {
            menu.querySelectorAll("[data-popt-tok]").forEach((optBtn) => {
              const isSel = optBtn.dataset.poptTok === parsed.token;
              optBtn.classList.toggle("selected", isSel);
              optBtn.setAttribute("aria-selected", String(isSel));
              const chk = optBtn.querySelector(".color-opt-chk");
              if (chk) chk.textContent = isSel ? "✓" : "";
            });
          }
          const bBtn = stage.querySelector(`[data-pbold="${seg.id}"]`);
          if (bBtn) {
            bBtn.classList.toggle("active", parsed.bold);
            bBtn.setAttribute("aria-pressed", String(parsed.bold));
          }
        }
        const applyBtn = document.getElementById("btn-prompt-apply");
        if (applyBtn) {
          applyBtn.disabled = !nowDirty || state.busy || state.connectionState !== "live";
          applyBtn.textContent = nowDirty ? "Apply Prompt" : "✓ Saved";
        }
        const discBtn = document.getElementById("btn-prompt-discard");
        if (discBtn) discBtn.hidden = !nowDirty;
      };

      const promptDrawer = document.getElementById("prompt-drawer");
      promptDrawer?.addEventListener("toggle", () => {
        state.promptOpen = promptDrawer.open;
        if (!promptDrawer.open) closeColorMenus(false);
        const chev = promptDrawer.querySelector(".prompt-chevron");
        if (chev) chev.textContent = promptDrawer.open ? "Hide ▴" : "Customize ▾";
      });
      const drawer = document.getElementById("audit-drawer");
      drawer?.addEventListener("toggle", () => {
        state.auditOpen = drawer.open;
      });
      stage.querySelectorAll("[data-ptrig]").forEach((trig) => {
        trig.addEventListener("click", (ev) => {
          ev.stopPropagation();
          const segId = trig.dataset.ptrig;
          const wasOpen = state.openColorMenu === segId;
          closeColorMenus(false);
          if (wasOpen) return;
          const menu = stage.querySelector(`[data-pmenu="${segId}"]`);
          if (!menu) return;
          const rect = trig.getBoundingClientRect();
          const spaceBelow = window.innerHeight - rect.bottom;
          menu.classList.toggle("flip-up", spaceBelow < 275);
          menu.hidden = false;
          trig.setAttribute("aria-expanded", "true");
          state.openColorMenu = segId;
          const selOpt = menu.querySelector(".color-opt.selected") || menu.querySelector(".color-opt");
          selOpt?.focus();
        });
      });
      stage.querySelectorAll("[data-popt-seg]").forEach((optBtn) => {
        optBtn.addEventListener("click", () => {
          const segId = optBtn.dataset.poptSeg;
          const tokId = optBtn.dataset.poptTok;
          const prev = parsePromptStyle(state.promptDraft[segId] || PROMPT_META.defaults[segId]);
          state.promptDraft[segId] = formatPromptStyle({ ...prev, token: tokId });
          syncPromptPreviewInPlace();
          closeColorMenus(true);
        });
      });
      stage.querySelectorAll("[data-pbold]").forEach((btn) => {
        btn.addEventListener("click", () => {
          closeColorMenus(false);
          const segId = btn.dataset.pbold;
          const prev = parsePromptStyle(state.promptDraft[segId] || PROMPT_META.defaults[segId]);
          state.promptDraft[segId] = formatPromptStyle({ ...prev, bold: !prev.bold });
          syncPromptPreviewInPlace();
        });
      });
      stage.querySelectorAll("[data-prompt-preset]").forEach((btn) => {
        btn.addEventListener("click", () => {
          closeColorMenus(false);
          const pr = (PROMPT_META.presets || []).find((p) => p.id === btn.dataset.promptPreset);
          if (!pr) return;
          state.promptDraft = { ...PROMPT_META.defaults, ...pr.roles };
          syncPromptPreviewInPlace();
        });
      });
      document.getElementById("btn-prompt-discard")?.addEventListener("click", () => {
        closeColorMenus(false);
        state.promptDraft = { ...state.promptSaved };
        syncPromptPreviewInPlace();
      });
      document.getElementById("btn-prompt-apply")?.addEventListener("click", () => {
        closeColorMenus(false);
        if (!promptIsDirty()) return;
        sendMutation("/api/prompt", { roles: { ...state.promptDraft } });
      });
      stage.scrollTop = prevStageScroll;
      return;
    }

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
        renderStage(displayPalette());
      });
      stage.scrollTop = prevStageScroll;
      return;
    }

    // Unified Hero IDE Workbench (fixed docked terminal + scrolling editor)
    const eng = activeEngine(lang.id) || engines[0];
    const pinnedShellId = state.studio && state.studio.exceptions ? state.studio.exceptions.shell : null;
    const pinnedShellPal =
      pinnedShellId && pinnedShellId !== "default" && pinnedShellId !== pal.id
        ? PALETTE_BY_ID.get(pinnedShellId)
        : null;
    const usePinnedAnsi = Boolean(pinnedShellPal && state.terminalPreviewPinned);
    const termAnsi = usePinnedAnsi ? pinnedShellPal.ansi : pal.ansi;
    const termPromptPal = usePinnedAnsi ? pinnedShellPal : pal;
    const termCaption = usePinnedAnsi
      ? `Integrated Terminal · ${pal.name} bg + pinned Shell (${pinnedShellPal.name})`
      : `Integrated Terminal · ${pal.name}`;
    const termToggleBtn = pinnedShellPal
      ? `<button type="button" class="wb-term-toggle" id="toggle-pinned-term">${
          usePinnedAnsi ? `Preview ${esc(pal.name)} Shell` : `Show pinned (${esc(pinnedShellPal.name)})`
        }</button>`
      : `<span class="wb-sub">Palette-matched Starship</span>`;

    stage.innerHTML = renderWorkbench({
      pal,
      title: fname,
      rightHtml: `<select class="wb-sel" id="stage-engine-sel" aria-label="Syntax engine">${engineOptionsHtml}</select>`,
      extraClass: "hero-wb",
      bodyHtml: `<pre class="code-pre" style="color:${pal.fg};">${renderCodeLines(eng.lines, pal)}</pre>
        <div class="wb-term-head" style="background:${pal.bg_surface};color:${pal.fg_muted};border-color:${pal.border};">
          <span>${esc(termCaption)}</span>
          ${termToggleBtn}
        </div>
        <pre class="term-pre" style="color:${pal.fg};">${renderShellLines(pal, termAnsi, termPromptPal, scheme, true)}</pre>`,
    });

    const newCodeEl = stage.querySelector(".code-pre");
    if (newCodeEl) newCodeEl.scrollTop = prevCodeScroll;

    document.getElementById("stage-engine-sel")?.addEventListener("change", (ev) => {
      state.engineMode = ev.target.value;
      renderStage(displayPalette());
    });
    document.getElementById("toggle-pinned-term")?.addEventListener("click", () => {
      state.terminalPreviewPinned = !state.terminalPreviewPinned;
      renderStage(displayPalette());
    });
  }

  // ─── Dock & Popover Patching (focus-preserving, stable) ───────────────────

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
    dock.classList.toggle("peeking", state.peekingActive && state.compareIdx < 0);
    const pillsEl = document.getElementById("dock-pills");
    const actionsEl = document.getElementById("dock-actions");
    const popEl = document.getElementById("apps-popover");
    const pal = DATA.palettes[state.themeIdx];
    const mod = modKeyLabel();

    if (state.connectionState === "static") {
      pillsEl.innerHTML = `<span class="dock-pill">Read-only gallery</span><span>Run <code>theme studio</code> to apply themes from your browser.</span>`;
      actionsEl.innerHTML = `<span class="wb-sub"><kbd>C</kbd> compare · <kbd>E</kbd> engines</span>`;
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
      pillsEl.innerHTML = `<span class="dock-pill pin">Disconnected</span><span>Could not reach local Theme Studio.</span>`;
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
    const hasTerminalApp = apps.includes("ghostty") || apps.includes("shell");
    const inactiveMap = st.inactive || {};
    const termBothPinned = st.exceptions.ghostty === pal.id && st.exceptions.shell === pal.id;
    const eligible = canMutateSelected();

    pillsEl.innerHTML =
      `<button type="button" class="dock-pill live" id="pill-jump-main" title="Jump to your active Main theme">Main: ${esc(displayName(st.main))}</button>` +
      (excPairs.length
        ? `<span class="dock-pill pin">${excPairs.length} app exception${excPairs.length === 1 ? "" : "s"}</span>`
        : "");
    document.getElementById("pill-jump-main")?.addEventListener("click", () => {
      const mIdx = activeMainIdx();
      if (mIdx >= 0) selectTheme(mIdx);
    });

    if (!document.getElementById("btn-apply-main")) {
      actionsEl.innerHTML = `
        <button type="button" class="btn primary" id="btn-apply-main"></button>
        <button type="button" class="btn" id="btn-apps-menu" aria-haspopup="dialog"></button>
        <button type="button" class="btn ghost" id="btn-undo"></button>
        <button type="button" class="btn ghost" id="btn-done" title="Stop local Studio server (keeps applied themes)">Done</button>
      `;
      document.getElementById("btn-apply-main").addEventListener("click", () => {
        if (!canMutateSelected()) return;
        sendMutation("/api/apply", { palette: DATA.palettes[state.themeIdx].id, scope: "main" });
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
    applyBtn.textContent = isMain ? "✓ Active Main" : `Apply ${pal.name}`;
    applyBtn.title = isMain ? "Already your Main theme" : `Set ${pal.name} as your Main theme (${mod}↵)`;

    appsBtn.disabled = !eligible;
    appsBtn.textContent = excPairs.length ? `Apps (${excPairs.length}) ▾` : "Apps ▾";
    appsBtn.setAttribute("aria-expanded", String(state.popoverOpen));

    undoBtn.disabled = state.busy || !histN;
    undoBtn.textContent = histN ? `Undo (${histN})` : "Undo";
    undoBtn.title = `Undo last theme change (${mod}Z or U)`;

    doneBtn.disabled = state.busy;

    if (!state.popoverOpen) {
      popEl.hidden = true;
    } else if (state.busy && !popEl.hidden && popEl.children.length > 0) {
      // Disable popover buttons in place during busy without losing focus
      popEl.querySelectorAll("button").forEach((b) => {
        b.disabled = true;
      });
    } else {
      // Preserve focused popover control across re-render
      const activeEl = document.activeElement;
      const focusKey =
        activeEl && popEl.contains(activeEl) && activeEl.dataset
          ? { scope: activeEl.dataset.scope, action: activeEl.dataset.action, id: activeEl.id }
          : null;

      popEl.hidden = false;
      const termRowHtml = hasTerminalApp
        ? `<div class="pop-row">
            <div>
              <div class="pop-app">Terminal (Ghostty + Shell)</div>
              <div class="pop-state">Pin terminal separately from editors</div>
            </div>
            <div class="pop-btns">
              <button type="button" class="btn sm primary" data-scope="terminal" data-action="pin"${!eligible || termBothPinned ? " disabled" : ""}>${termBothPinned ? "Pinned" : "Pin"}</button>
              <button type="button" class="btn sm ghost" data-scope="terminal" data-action="follow"${!eligible || (!st.exceptions.ghostty && !st.exceptions.shell) ? " disabled" : ""}>Follow</button>
            </div>
          </div>`
        : "";

      popEl.innerHTML = `
        <div class="popover-head">
          <span>Apply "${esc(pal.name)}" to specific apps</span>
          <button type="button" class="btn sm ghost" id="close-pop">Close</button>
        </div>
        ${termRowHtml}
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
                <button type="button" class="btn sm" data-scope="${a}" data-action="pin"${!eligible || pinnedHere ? " disabled" : ""}>Pin</button>
                <button type="button" class="btn sm ghost" data-scope="${a}" data-action="follow"${!eligible || src === "main" ? " disabled" : ""}>Follow</button>
                <button type="button" class="btn sm ghost" data-scope="${a}" data-action="default"${!eligible || src === "unmanaged" ? " disabled" : ""} title="Stop managing this app">Default</button>
              </div>
            </div>`;
          })
          .join("")}
      `;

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
    const curPal = DATA.palettes[state.themeIdx];
    const palette = act === "pin" ? curPal.id : act;
    sendMutation("/api/apply", { palette, scope });
  });

  document.addEventListener("mousedown", (e) => {
    if (state.openColorMenu) {
      const wrap = document.querySelector(`[data-cpick="${state.openColorMenu}"]`);
      if (!wrap || !wrap.contains(e.target)) {
        const menu = document.querySelector(`[data-pmenu="${state.openColorMenu}"]`);
        const trig = document.querySelector(`[data-ptrig="${state.openColorMenu}"]`);
        if (menu) menu.hidden = true;
        if (trig) trig.setAttribute("aria-expanded", "false");
        state.openColorMenu = null;
      }
    }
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
      adoptState(json.state, { syncPrompt: endpoint === "/api/prompt" || endpoint === "/api/undo" });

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
      const res = await fetch("/api/state", {
        headers: { "X-Dot-Token": DATA.studio.token },
      });
      if (!res.ok) throw new Error("status " + res.status);
      const json = await res.json();
      if (mySeq !== state.reqSeq) return;
      adoptState(json.state, { syncPrompt: endpoint === "/api/prompt" || endpoint === "/api/undo" });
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
      const res = await fetch("/api/state", {
        headers: { "X-Dot-Token": DATA.studio.token },
      });
      if (!res.ok) return;
      const json = await res.json();
      if (mySeq !== state.reqSeq || state.busy) return;
      adoptState(json.state);
      render();
    } catch (_err) {
      if (mySeq !== state.reqSeq) return;
      state.connectionState = "lost";
      state.popoverOpen = false;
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
    } catch (_err) {
      state.connectionState = "lost";
      state.popoverOpen = false;
    } finally {
      state.busy = false;
      render();
    }
  }

  function selectTheme(idx, opts) {
    if (idx < 0 || idx >= DATA.palettes.length) return;
    state.themeIdx = idx;
    if (state.compareIdx === idx && DATA.palettes.length > 1) {
      state.compareIdx = (idx + 1) % DATA.palettes.length;
    }
    render();
    const btn = railButtons.get(idx);
    if (btn) {
      btn.scrollIntoView({ block: "nearest" });
      if (opts && opts.moveFocus) btn.focus({ preventScroll: true });
    }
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
      patchDock();
    }
  });

  document.getElementById("compare-btn").addEventListener("click", () => {
    if (state.compareIdx >= 0) {
      state.compareIdx = -1;
    } else if (DATA.palettes.length > 1) {
      state.peekingActive = false;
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

    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey) {
      if (e.key.toLowerCase() === "z" && !inInput && state.connectionState === "live" && !e.repeat) {
        e.preventDefault();
        sendMutation("/api/undo", {});
        return;
      }
      if (e.key === "Enter" && canMutateSelected() && !e.repeat) {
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
      if (state.openColorMenu) {
        const seg = state.openColorMenu;
        state.openColorMenu = null;
        const menu = document.querySelector(`[data-pmenu="${seg}"]`);
        const trig = document.querySelector(`[data-ptrig="${seg}"]`);
        if (menu) menu.hidden = true;
        if (trig) {
          trig.setAttribute("aria-expanded", "false");
          trig.focus();
        }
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
      if (state.compareIdx >= 0) {
        state.compareIdx = -1;
        render();
        return;
      }
      if (inSearch) searchInput.blur();
      return;
    }

    // Keyboard navigation inside open color swatch dropdown
    if (state.openColorMenu) {
      const menu = document.querySelector(`[data-pmenu="${state.openColorMenu}"]`);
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

    // Scope single-key shortcuts outside open popover dialog
    if (state.popoverOpen) return;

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
      selectTheme(vis[(pos + 1) % vis.length], { moveFocus: onRailRow });
    } else if (e.key === "ArrowUp" || e.key === "k") {
      e.preventDefault();
      const vis = visibleIndices();
      if (!vis.length) return;
      const pos = vis.indexOf(state.themeIdx);
      selectTheme(vis[(pos - 1 + vis.length) % vis.length], { moveFocus: onRailRow });
    } else if (e.key === "ArrowRight" || e.key === "l") {
      e.preventDefault();
      state.langIdx = (state.langIdx + 1) % DATA.langs.length;
      render();
    } else if (e.key === "ArrowLeft" || e.key === "h") {
      e.preventDefault();
      state.langIdx = (state.langIdx - 1 + DATA.langs.length) % DATA.langs.length;
      render();
    } else if ((e.key === "c" || e.key === "C") && DATA.palettes.length >= 2) {
      document.getElementById("compare-btn").click();
    } else if (e.key === "e" || e.key === "E") {
      if (state.compareIdx < 0 && DATA.langs[state.langIdx].id !== "shell") {
        state.engineMode = state.engineMode === "all" ? "hero" : "all";
        renderStage(displayPalette());
      }
    } else if (e.key === " " && !e.repeat && state.compareIdx < 0) {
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
