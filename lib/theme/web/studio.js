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
  const DIRCOLOR_META = DATA.dircolors || { segments: [], tokens: [], defaults: {}, presets: [], roles: {}, overrides: {} };
  const initialPrompt = Object.assign(
    {},
    PROMPT_META.defaults || {},
    (DATA.studio && DATA.studio.state && DATA.studio.state.prompt) || PROMPT_META.roles || {}
  );
  const initialDircolors = Object.assign(
    {},
    DIRCOLOR_META.defaults || {},
    (DATA.studio && DATA.studio.state && DATA.studio.state.dircolors) || DIRCOLOR_META.roles || {}
  );
  const initialTermBgShift = Number(
    (DATA.studio && DATA.studio.state && DATA.studio.state.terminalBgShift) ?? DATA.terminalBgShift ?? 0
  ) || 0;

  const state = {
    themeIdx: Math.max(0, DATA.palettes.findIndex((p) => p.id === DATA.initialTheme)),
    langIdx: 0,
    engineMode: "hero", // "hero" | "all" | engineId
    compareIdx: -1,
    terminalPreviewPinned: true,
    termBgOpen: false,
    promptOpen: false,
    dircolorsOpen: false,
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
    dircolorsSaved: { ...initialDircolors },
    dircolorsDraft: { ...initialDircolors },
    termBgSaved: initialTermBgShift,
    termBgDraft: initialTermBgShift,
    attention: [],
    failedApps: [],
    toast: null,
  };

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

  function termBgIsDirty() {
    return state.termBgDraft !== state.termBgSaved;
  }

  function roleGroupMeta(kind) {
    return kind === "dircolors" ? DIRCOLOR_META : PROMPT_META;
  }

  function roleGroupSaved(kind) {
    return kind === "dircolors" ? state.dircolorsSaved : state.promptSaved;
  }

  function roleGroupDraft(kind) {
    return kind === "dircolors" ? state.dircolorsDraft : state.promptDraft;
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

  function roleGroupIsDirty(kind) {
    const meta = roleGroupMeta(kind);
    const saved = roleGroupSaved(kind);
    const draft = roleGroupDraft(kind);
    for (const seg of meta.segments || []) {
      if ((draft[seg.id] || "") !== (saved[seg.id] || "")) return true;
    }
    return false;
  }

  function matchingRolePreset(kind) {
    const meta = roleGroupMeta(kind);
    const draft = roleGroupDraft(kind);
    for (const pr of meta.presets || []) {
      const ok = (meta.segments || []).every((seg) => (draft[seg.id] || "") === (pr.roles[seg.id] || ""));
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
    const syncDircolors = opts && opts.syncDircolors;
    const syncTermBg = opts && opts.syncTermBg;
    const wasPromptDirty = roleGroupIsDirty("prompt");
    const wasDcDirty = roleGroupIsDirty("dircolors");
    const wasTermBgDirty = termBgIsDirty();
    state.studio = nextStudio;
    DATA.palettes.forEach((p) => {
      p.active = p.id === state.studio.main;
    });
    if (nextStudio.prompt) {
      state.promptSaved = { ...PROMPT_META.defaults, ...nextStudio.prompt };
      if (syncPrompt || !wasPromptDirty) {
        state.promptDraft = { ...state.promptSaved };
      }
    }
    if (nextStudio.dircolors) {
      state.dircolorsSaved = { ...DIRCOLOR_META.defaults, ...nextStudio.dircolors };
      if (syncDircolors || !wasDcDirty) {
        state.dircolorsDraft = { ...state.dircolorsSaved };
      }
    }
    if (typeof nextStudio.terminalBgShift === "number") {
      state.termBgSaved = nextStudio.terminalBgShift;
      if (syncTermBg || !wasTermBgDirty) {
        state.termBgDraft = state.termBgSaved;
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

  function styleSpecSpan(text, spec, promptPal, bgPal) {
    const parsed = parsePromptStyle(spec);
    const tokMap = (promptPal && promptPal.promptTokens) || {};
    const fg = parsed.token === "fg" ? (bgPal && bgPal.fg) || (promptPal && promptPal.fg) || "#ECECEF" : tokMap[parsed.token] || (promptPal && promptPal.fg) || "#ECECEF";
    return sSpan(text, fg, { bold: parsed.bold, dim: parsed.dimmed });
  }

  function promptSpan(text, segId, promptPal) {
    const spec = state.promptDraft[segId] || PROMPT_META.defaults[segId] || "fg";
    return styleSpecSpan(text, spec, promptPal, promptPal);
  }

  function dircolorSpan(text, catId, promptPal, bgPal) {
    const spec = state.dircolorsDraft[catId] || DIRCOLOR_META.defaults[catId] || "fg";
    return styleSpecSpan(text, spec, promptPal, bgPal);
  }

  function tokenLabel(tokenId) {
    const found = (PROMPT_META.tokens || []).find((t) => t.id === tokenId);
    return found ? found.label : tokenId;
  }

  function renderShellLines(bgPal, ansiArr, promptPal, scheme, compact) {
    const r = scheme.roles;
    const rs = (txt, key) => roleSpan(txt, r[key], bgPal, ansiArr);
    const ps = (txt, seg) => promptSpan(txt, seg, promptPal || bgPal);
    const ds = (txt, cat) => dircolorSpan(txt, cat, promptPal || bgPal, bgPal);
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

  function renderWorkbench({ pal, title, rightHtml, bodyHtml, extraClass, bgOverride }) {
    const cls = "workbench" + (extraClass ? " " + extraClass : "");
    const bg = bgOverride || pal.bg;
    return `<article class="${cls}" style="background:${bg};border-color:${pal.border};">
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
      const adjBg = adjustTerminalBg(pal.bg, state.termBgDraft);

      if (palB) {
        const aB = palB.ansi;
        const adjBgB = adjustTerminalBg(palB.bg, state.termBgDraft);
        stage.innerHTML = `<div class="split-grid">
          ${renderWorkbench({
            pal,
            bgOverride: adjBg,
            title: `${pal.name} — Ghostty`,
            rightHtml: `<span class="wb-sub">${esc(adjBg)}</span>`,
            bodyHtml: `<pre class="term-pre" style="color:${pal.fg};background:${adjBg};" data-sync-scroll="1">${renderShellLines(pal, a, pal, scheme, false)}</pre>`,
          })}
          ${renderWorkbench({
            pal: palB,
            bgOverride: adjBgB,
            title: `${palB.name} — Ghostty`,
            rightHtml: `<span class="wb-sub">${esc(adjBgB)}</span>`,
            bodyHtml: `<pre class="term-pre" style="color:${palB.fg};background:${adjBgB};" data-sync-scroll="1">${renderShellLines(palB, aB, palB, scheme, false)}</pre>`,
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
          return `<div class="ansi-chip" data-ansi-chip="1" style="background:${adjBg}">
            <span class="ansi-dot" style="background:${a[i]}"></span>
            <span><span class="ansi-lbl">c${i} ${nm}</span><span class="ansi-cr ${cls}">${i === 0 ? a[i] : cr.toFixed(1) + ":1"}</span></span>
          </div>`;
        })
        .join("");

      const isLive = state.connectionState === "live";
      state.openColorMenu = null;

      const buildRoleDrawerHtml = ({ kind, title, noteHtml, applyLabel, isOpen }) => {
        const meta = roleGroupMeta(kind);
        if (!(meta.segments || []).length) return "";
        const draft = roleGroupDraft(kind);
        const dirty = roleGroupIsDirty(kind);
        const matched = matchingRolePreset(kind);
        const presetBtns = (meta.presets || [])
          .map(
            (pr) =>
              `<button type="button" class="pbtn${matched === pr.id ? " active" : ""}" data-role-preset="${esc(kind)}:${esc(pr.id)}" title="${esc(pr.description)}">${esc(pr.label)}</button>`
          )
          .join("");

        const segRows = (meta.segments || [])
          .map((seg) => {
            const key = `${kind}:${seg.id}`;
            const parsed = parsePromptStyle(draft[seg.id] || meta.defaults[seg.id]);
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

        const actionBtns = isLive
          ? `<button type="button" class="btn sm ghost" data-role-discard="${esc(kind)}"${dirty ? "" : " hidden"}>Discard</button>
             <button type="button" class="btn sm primary" data-role-apply="${esc(kind)}"${!dirty || state.busy ? " disabled" : ""}>${dirty ? esc(applyLabel) : "✓ Saved"}</button>`
          : `<span class="prompt-badge">Preview only · run theme studio to save</span>`;

        const openNow = isOpen || dirty;
        const badgeTxt = dirty ? "Unsaved edits" : matched === "default" ? "Classic" : matched ? `Preset: ${matched}` : "Custom";
        return `<details class="prompt-card" data-role-drawer="${esc(kind)}"${openNow ? " open" : ""}>
          <summary class="prompt-summary">
            <div class="prompt-title-group">
              <span class="prompt-title">${esc(title)}</span>
              <span class="prompt-badge${dirty ? " dirty" : ""}" data-role-badge="${esc(kind)}">${esc(badgeTxt)}</span>
            </div>
            <span class="prompt-chevron">${openNow ? "Hide ▴" : "Customize ▾"}</span>
          </summary>
          <div class="prompt-head">
            <div class="prompt-note">${noteHtml}</div>
            <div class="prompt-controls">
              <div class="pill-group">${presetBtns}</div>
              ${actionBtns}
            </div>
          </div>
          <div class="prompt-grid">${segRows}</div>
        </details>`;
      };

      const promptCardHtml = buildRoleDrawerHtml({
        kind: "prompt",
        title: "Starship Prompt Colors",
        noteHtml:
          "Updates your generated Starship prompt (<code>~/.config/dot/starship.toml</code>) via <code>~/.config/dot/theme.toml</code>. Takes effect on your next prompt.",
        applyLabel: "Apply Prompt",
        isOpen: state.promptOpen,
      });

      const dircolorsCardHtml = buildRoleDrawerHtml({
        kind: "dircolors",
        title: "File & Directory Colors (LS_COLORS / eza)",
        noteHtml:
          "Updates generated <code>LS_COLORS</code> (<code>~/.config/dot/dircolors.sh</code>) via <code>~/.config/dot/theme.toml</code> for <code>ls</code> &amp; <code>eza</code>. Auto-syncs on your next prompt.",
        applyLabel: "Apply File Colors",
        isOpen: state.dircolorsOpen,
      });

      const tbgDirty = termBgIsDirty();
      const tbgOpenNow = state.termBgOpen || tbgDirty;
      const tbgBadgeTxt = tbgDirty
        ? `Unsaved · ${formatShiftLabel(state.termBgDraft)}`
        : `${formatShiftLabel(state.termBgDraft)} · ${adjBg}`;
      const tbgActionBtns = isLive
        ? `<button type="button" class="btn sm ghost" id="btn-tbg-reset"${state.termBgDraft === 0 ? " disabled" : ""}>Reset (0%)</button>
           <button type="button" class="btn sm ghost" id="btn-tbg-discard"${tbgDirty ? "" : " hidden"}>Discard</button>
           <button type="button" class="btn sm primary" id="btn-tbg-apply"${!tbgDirty || state.busy ? " disabled" : ""}>${tbgDirty ? "Apply Background" : "✓ Saved"}</button>`
        : `<button type="button" class="btn sm ghost" id="btn-tbg-reset"${state.termBgDraft === 0 ? " disabled" : ""}>Reset (0%)</button>
           <span class="prompt-badge">Preview only · run theme studio to save</span>`;

      const termBgCardHtml = `<details class="prompt-card" id="tbg-drawer"${tbgOpenNow ? " open" : ""}>
        <summary class="prompt-summary">
          <div class="prompt-title-group">
            <span class="prompt-swatch" id="tbg-sum-swatch" style="background:${adjBg}" title="${esc(adjBg)}"></span>
            <span class="prompt-title">Terminal Background</span>
            <span class="prompt-badge${tbgDirty ? " dirty" : ""}" id="tbg-badge">${esc(tbgBadgeTxt)}</span>
          </div>
          <span class="prompt-chevron">${tbgOpenNow ? "Hide ▴" : "Adjust ▾"}</span>
        </summary>
        <div class="prompt-head">
          <div class="prompt-note">
            Shifts terminal background darker or lighter in <strong>Ghostty, Zed, VS Code &amp; T3 Code</strong> (saved locally in <code>~/.config/dot/theme.toml</code>). Keeps editor code backgrounds unchanged.
          </div>
          <div class="prompt-controls">${tbgActionBtns}</div>
        </div>
        <div class="tbg-body">
          <div class="tbg-slider-row">
            <span class="tbg-end-lbl">Darker (-100%)</span>
            <input type="range" class="tbg-range" id="tbg-slider" min="-100" max="100" step="5" value="${state.termBgDraft}" aria-label="Terminal background darkness or lightness shift" />
            <span class="tbg-end-lbl">Lighter (+100%)</span>
            <span class="tbg-readout" id="tbg-readout">
              <span class="prompt-swatch" style="background:${pal.bg}" title="Palette default ${esc(pal.bg)}"></span>
              <span>${esc(pal.bg)}</span>
              <span>→</span>
              <span class="prompt-swatch" id="tbg-cur-swatch" style="background:${adjBg}" title="${esc(adjBg)}"></span>
              <strong id="tbg-cur-hex">${esc(adjBg)}</strong>
              <span id="tbg-cur-pct">(${esc(formatShiftLabel(state.termBgDraft))})</span>
            </span>
          </div>
        </div>
      </details>`;

      const auditStatus = lints.length === 0 ? "No palette warnings" : `${lints.length} contrast note(s)`;
      stage.innerHTML =
        renderWorkbench({
          pal,
          bgOverride: adjBg,
          title: "Ghostty — Starship · eza · git",
          rightHtml: `<span class="wb-sub" id="shell-wb-sub">bg ${esc(adjBg)}</span>`,
          extraClass: "shell-wb",
          bodyHtml: `<pre class="term-pre" id="shell-term-pre" style="color:${pal.fg};background:${adjBg};">${renderShellLines(pal, a, pal, scheme, false)}</pre>`,
        }) +
        termBgCardHtml +
        promptCardHtml +
        dircolorsCardHtml +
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

      const syncTermBgInPlace = () => {
        const curPal = displayPalette();
        const nextBg = adjustTerminalBg(curPal.bg, state.termBgDraft);
        const nowDirty = termBgIsDirty();
        const wb = stage.querySelector(".shell-wb");
        if (wb) wb.style.background = nextBg;
        const termPre = document.getElementById("shell-term-pre");
        if (termPre) termPre.style.background = nextBg;
        const wbSub = document.getElementById("shell-wb-sub");
        if (wbSub) wbSub.textContent = `bg ${nextBg}`;
        stage.querySelectorAll('[data-ansi-chip="1"]').forEach((c) => {
          c.style.background = nextBg;
        });
        const sumSw = document.getElementById("tbg-sum-swatch");
        if (sumSw) {
          sumSw.style.background = nextBg;
          sumSw.title = nextBg;
        }
        const curSw = document.getElementById("tbg-cur-swatch");
        if (curSw) {
          curSw.style.background = nextBg;
          curSw.title = nextBg;
        }
        const curHex = document.getElementById("tbg-cur-hex");
        if (curHex) curHex.textContent = nextBg;
        const curPct = document.getElementById("tbg-cur-pct");
        if (curPct) curPct.textContent = `(${formatShiftLabel(state.termBgDraft)})`;
        const badge = document.getElementById("tbg-badge");
        if (badge) {
          badge.classList.toggle("dirty", nowDirty);
          badge.textContent = nowDirty
            ? `Unsaved · ${formatShiftLabel(state.termBgDraft)}`
            : `${formatShiftLabel(state.termBgDraft)} · ${nextBg}`;
        }
        const slider = document.getElementById("tbg-slider");
        if (slider && Number(slider.value) !== state.termBgDraft) slider.value = String(state.termBgDraft);
        const rstBtn = document.getElementById("btn-tbg-reset");
        if (rstBtn) rstBtn.disabled = state.termBgDraft === 0;
        const discBtn = document.getElementById("btn-tbg-discard");
        if (discBtn) discBtn.hidden = !nowDirty;
        const appBtn = document.getElementById("btn-tbg-apply");
        if (appBtn) {
          appBtn.disabled = !nowDirty || state.busy || state.connectionState !== "live";
          appBtn.textContent = nowDirty ? "Apply Background" : "✓ Saved";
        }
      };

      const tbgDrawer = document.getElementById("tbg-drawer");
      tbgDrawer?.addEventListener("toggle", () => {
        state.termBgOpen = tbgDrawer.open;
        const chev = tbgDrawer.querySelector(".prompt-chevron");
        if (chev) chev.textContent = tbgDrawer.open ? "Hide ▴" : "Adjust ▾";
      });
      document.getElementById("tbg-slider")?.addEventListener("input", (ev) => {
        state.termBgDraft = Number(ev.target.value) || 0;
        syncTermBgInPlace();
      });
      document.getElementById("btn-tbg-reset")?.addEventListener("click", () => {
        state.termBgDraft = 0;
        syncTermBgInPlace();
      });
      document.getElementById("btn-tbg-discard")?.addEventListener("click", () => {
        state.termBgDraft = state.termBgSaved;
        syncTermBgInPlace();
      });
      document.getElementById("btn-tbg-apply")?.addEventListener("click", () => {
        if (!termBgIsDirty()) return;
        sendMutation("/api/terminal-bg", { shift: state.termBgDraft });
      });

      const closeColorMenus = (restoreFocus) => {
        if (!state.openColorMenu) return;
        const prevKey = state.openColorMenu;
        state.openColorMenu = null;
        const menu = stage.querySelector(`[data-pmenu="${prevKey}"]`);
        const trig = stage.querySelector(`[data-ptrig="${prevKey}"]`);
        if (menu) menu.hidden = true;
        if (trig) {
          trig.setAttribute("aria-expanded", "false");
          if (restoreFocus) trig.focus();
        }
      };

      const syncRoleDrawerInPlace = (kind) => {
        const curPal = displayPalette();
        const termEl = document.getElementById("shell-term-pre");
        if (termEl) termEl.innerHTML = renderShellLines(curPal, curPal.ansi, curPal, scheme, false);

        const meta = roleGroupMeta(kind);
        const draft = roleGroupDraft(kind);
        const nowDirty = roleGroupIsDirty(kind);
        const nowPreset = matchingRolePreset(kind);
        const applyLabel = kind === "dircolors" ? "Apply File Colors" : "Apply Prompt";

        const badge = stage.querySelector(`[data-role-badge="${kind}"]`);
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
        stage.querySelectorAll(`[data-role-preset^="${kind}:"]`).forEach((b) => {
          const prId = b.dataset.rolePreset.split(":")[1];
          b.classList.toggle("active", prId === nowPreset);
        });
        for (const seg of meta.segments || []) {
          const key = `${kind}:${seg.id}`;
          const parsed = parsePromptStyle(draft[seg.id] || meta.defaults[seg.id]);
          const hx = (curPal.promptTokens && curPal.promptTokens[parsed.token]) || curPal.fg;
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
        const applyBtn = stage.querySelector(`[data-role-apply="${kind}"]`);
        if (applyBtn) {
          applyBtn.disabled = !nowDirty || state.busy || state.connectionState !== "live";
          applyBtn.textContent = nowDirty ? applyLabel : "✓ Saved";
        }
        const discBtn = stage.querySelector(`[data-role-discard="${kind}"]`);
        if (discBtn) discBtn.hidden = !nowDirty;
      };

      stage.querySelectorAll("[data-role-drawer]").forEach((drEl) => {
        drEl.addEventListener("toggle", () => {
          const kind = drEl.dataset.roleDrawer;
          if (kind === "prompt") state.promptOpen = drEl.open;
          else if (kind === "dircolors") state.dircolorsOpen = drEl.open;
          if (!drEl.open) closeColorMenus(false);
          const chev = drEl.querySelector(".prompt-chevron");
          if (chev) chev.textContent = drEl.open ? "Hide ▴" : "Customize ▾";
        });
      });
      const drawer = document.getElementById("audit-drawer");
      drawer?.addEventListener("toggle", () => {
        state.auditOpen = drawer.open;
      });
      stage.querySelectorAll("[data-ptrig]").forEach((trig) => {
        trig.addEventListener("click", (ev) => {
          ev.stopPropagation();
          const key = trig.dataset.ptrig;
          const wasOpen = state.openColorMenu === key;
          closeColorMenus(false);
          if (wasOpen) return;
          const menu = stage.querySelector(`[data-pmenu="${key}"]`);
          if (!menu) return;
          const rect = trig.getBoundingClientRect();
          const spaceBelow = window.innerHeight - rect.bottom;
          menu.classList.toggle("flip-up", spaceBelow < 275);
          menu.hidden = false;
          trig.setAttribute("aria-expanded", "true");
          state.openColorMenu = key;
          const selOpt = menu.querySelector(".color-opt.selected") || menu.querySelector(".color-opt");
          selOpt?.focus();
        });
      });
      stage.querySelectorAll("[data-popt-key]").forEach((optBtn) => {
        optBtn.addEventListener("click", () => {
          const [kind, segId] = optBtn.dataset.poptKey.split(":");
          const tokId = optBtn.dataset.poptTok;
          const meta = roleGroupMeta(kind);
          const draft = roleGroupDraft(kind);
          const prev = parsePromptStyle(draft[segId] || meta.defaults[segId]);
          draft[segId] = formatPromptStyle({ ...prev, token: tokId });
          syncRoleDrawerInPlace(kind);
          closeColorMenus(true);
        });
      });
      stage.querySelectorAll("[data-pbold]").forEach((btn) => {
        btn.addEventListener("click", () => {
          closeColorMenus(false);
          const [kind, segId] = btn.dataset.pbold.split(":");
          const meta = roleGroupMeta(kind);
          const draft = roleGroupDraft(kind);
          const prev = parsePromptStyle(draft[segId] || meta.defaults[segId]);
          draft[segId] = formatPromptStyle({ ...prev, bold: !prev.bold });
          syncRoleDrawerInPlace(kind);
        });
      });
      stage.querySelectorAll("[data-role-preset]").forEach((btn) => {
        btn.addEventListener("click", () => {
          closeColorMenus(false);
          const [kind, prId] = btn.dataset.rolePreset.split(":");
          const meta = roleGroupMeta(kind);
          const pr = (meta.presets || []).find((p) => p.id === prId);
          if (!pr) return;
          const next = { ...meta.defaults, ...pr.roles };
          if (kind === "dircolors") state.dircolorsDraft = next;
          else state.promptDraft = next;
          syncRoleDrawerInPlace(kind);
        });
      });
      stage.querySelectorAll("[data-role-discard]").forEach((btn) => {
        btn.addEventListener("click", () => {
          closeColorMenus(false);
          const kind = btn.dataset.roleDiscard;
          if (kind === "dircolors") state.dircolorsDraft = { ...state.dircolorsSaved };
          else state.promptDraft = { ...state.promptSaved };
          syncRoleDrawerInPlace(kind);
        });
      });
      stage.querySelectorAll("[data-role-apply]").forEach((btn) => {
        btn.addEventListener("click", () => {
          closeColorMenus(false);
          const kind = btn.dataset.roleApply;
          if (!roleGroupIsDirty(kind)) return;
          const ep = kind === "dircolors" ? "/api/dircolors" : "/api/prompt";
          sendMutation(ep, { roles: { ...roleGroupDraft(kind) } });
        });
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

    const heroTermBg = adjustTerminalBg(pal.bg, state.termBgDraft);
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
        <pre class="term-pre" style="color:${pal.fg};background:${heroTermBg};">${renderShellLines(pal, termAnsi, termPromptPal, scheme, true)}</pre>`,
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
      adoptState(json.state, {
        syncPrompt: endpoint === "/api/prompt" || endpoint === "/api/undo",
        syncDircolors: endpoint === "/api/dircolors" || endpoint === "/api/undo",
        syncTermBg: endpoint === "/api/terminal-bg" || endpoint === "/api/undo",
      });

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
      adoptState(json.state, {
        syncPrompt: endpoint === "/api/prompt" || endpoint === "/api/undo",
        syncDircolors: endpoint === "/api/dircolors" || endpoint === "/api/undo",
        syncTermBg: endpoint === "/api/terminal-bg" || endpoint === "/api/undo",
      });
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
