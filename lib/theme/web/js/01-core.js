  // Constants and pure color/contrast/style/slug helpers.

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

  const EDITOR_APPS = ["zed", "vscode", "sublime", "bat", "t3"];
  const TERM_SUBVIEWS = ["overview", "theme", "surface", "prompt", "dircolors"];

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

  const CODE_LANGS = DATA.langs || [];
  const PRIMARY_LANG_IDS = new Set(["python", "bash", "markdown"]);
  const PALETTE_BY_ID = new Map(DATA.palettes.map((p) => [p.id, p]));
  const SURFACE_META = DATA.surface || { segments: [], tokens: [], defaults: { fg: "default", cursor: "default", selection: "default" }, roles: {} };
  const PROMPT_META = DATA.prompt || { segments: [], tokens: [], defaults: {}, roles: {} };
  const DIRCOLOR_META = DATA.dircolors || { segments: [], tokens: [], defaults: {}, roles: {} };

  const VSCODE_CHROME = DATA.vscodeChrome || null;
  const IS_PUBLIC_ONLY = Boolean(DATA.studio && DATA.studio.publicOnly);

  const esc = (s) =>
    String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  function relLum(hex) {
    const h = String(hex || "#000000").replace(/^#/, "");
    if (h.length !== 6) return 0;
    const ch = [0, 2, 4].map((o) => {
      const v = parseInt(h.slice(o, o + 2), 16) / 255;
      return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
  }

  function wcagContrast(hexA, hexB) {
    const l1 = relLum(hexA);
    const l2 = relLum(hexB);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  }

  function computeAnsiAudit(ansiArr, bgHex) {
    const names = ["blk","red","grn","yel","blu","mag","cyn","wht","br-blk","br-red","br-grn","br-yel","br-blu","br-mag","br-cyn","br-wht"];
    const crs = [];
    const notes = [];
    for (let i = 0; i < 16; i++) {
      const hex = ansiArr[i] || "#000000";
      const cr = i === 0 ? 1.0 : wcagContrast(hex, bgHex);
      crs.push(cr);
      if (i === 8 && cr < 3.0) {
        notes.push(`c8 ${names[i]} (${hex}) ${cr.toFixed(1)}:1 < 3.0:1`);
      } else if (i > 0 && i !== 8 && cr < 4.5) {
        notes.push(`c${i} ${names[i]} (${hex}) ${cr.toFixed(1)}:1 < 4.5:1`);
      }
    }
    return { names, crs, notes };
  }

  function displayName(pid) {
    if (pid === "default") return "App default";
    const p = PALETTE_BY_ID.get(pid);
    return p ? p.name : pid;
  }

  function tokenLabel(tokenId) {
    if (tokenId === "default") return "Theme default";
    const found = (PROMPT_META.tokens || []).find((t) => t.id === tokenId);
    return found ? found.label : tokenId;
  }

  function resolveSurfaceColors(pal, bgShift, surfaceRoles) {
    const sf = surfaceRoles || SURFACE_META.defaults || { fg: "default", cursor: "default", selection: "default" };
    const pick = (slot) => {
      const tok = sf[slot] || "default";
      if (tok === "default") return pal[slot];
      return (pal.promptTokens && pal.promptTokens[tok]) || pal[slot];
    };
    return {
      bg: adjustTerminalBg(pal.bg, bgShift),
      fg: pick("fg"),
      cursor: pick("cursor"),
      selection: pick("selection"),
    };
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

  function slugifyName(name) {
    return String(name || "")
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 48)
      .replace(/-+$/, "");
  }
