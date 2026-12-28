# `bin/theme` — Unified Theme & Palette Switcher

Standalone, zero-dependency (Python 3.9+ stdlib) theme switcher that renders one dark TOML palette across **Ghostty**, **shell ANSI**, **`bat`/`git-delta`**, **Zed**, **Sublime Text**, **VS Code**, and **T3 Code** — with interactive live preview and per-app overrides.

```text
  Inputs (Git + private)          Machine selection (local)            Generated outputs (installed apps only)
  ──────────────────────          ─────────────────────────            ───────────────────────────────────────
  themes/palettes/*.toml (12) ─┐                                   ┌─► T3 Code   ~/.t3/userdata/themes/global-theme.json
  ~/.config/dot/palettes/    ─┼─► ~/.config/dot/theme.toml ──► bin/theme ─► VS Code   ~/.vscode/extensions/dot.dot-theme-*/themes/global-theme.json
  t3/themes/t3-clawd-custom  ─┘   (seed: themes/active.toml)       ├─► Sublime   Packages/Dot/global-theme.sublime-color-scheme
                                                                   ├─► Zed       ~/.config/zed/themes/global-theme.json
                                                                   ├─► bat/delta ~/.config/bat/themes/global-theme.tmTheme (+ cache & config)
                                                                   ├─► Ghostty   ~/.config/ghostty/themes/global-theme
                                                                   └─► Shell     ~/.config/dot/palette.sh + starship.toml + dircolors.sh
```

---

## 1. Mental Model (Two Rules)

1. **Every app follows your `Main` theme**, unless you give that app its own theme under `[apps]`.
2. **This machine's file (`~/.config/dot/theme.toml`) owns live state once created.** `themes/active.toml` is strictly the starter seed for fresh machines and `theme reset`.
   - `theme`, `theme set`, `theme follow`, `theme reset`, and `theme t3-base` **never touch Git-tracked files**.
   - Only the explicit CLI command `theme seed` updates `themes/active.toml`.

---

## 2. Usage & Commands

### Interactive Switcher (`theme` / `theme pick`)
- **`↑ / ↓` (`j / k`, `PgUp / PgDn`, `g / G`)** — Browse palettes with debounced live preview (`zed`, `sublime`, `t3`, and local terminal OSC where applicable).
- **`← / →` (`h / l`, `Tab`, `0–7`)** — Switch between **`Main`** (`0`) and any individual app tab (`1–7`). App tabs include Row 0 **`↩ Follow main (<main>)`** to drop an exception.
- **`Space`** — Stage the active tab's selection (`+`) and **stay open** to edit more tabs (staged tabs keep their live preview across tab switches while `*` stays on the saved choice).
- **`u`** — Toggle **`App default` (unmanaged)** on an individual app tab (removes generated theme files for that app and silences `! Inactive`).
- **`Backspace`** — Unstage the current tab back to its saved (`*`) choice without losing other staged tabs.
- **`Enter`** — Save all staged choices **plus** the active tab to `~/.config/dot/theme.toml`, apply to installed targets, and exit.
- **`Esc` / `q` / `Ctrl-C`** — Cancel everything: leaves `~/.config/dot/theme.toml` untouched and rolls back every live-previewed file and terminal OSC color.
- **`?`** — Quick guide overlay.

### CLI Commands
| Command | Effect |
| :--- | :--- |
| `theme` / `theme pick [--app APP] [--no-live]` | Open the interactive tabbed switcher (optionally focused on one app tab). |
| `theme list [--swatch \| --no-swatch]` | List built-in and private palettes with color swatches. |
| `theme status` | Show `Main`, starter `Seed` (if different), `T3 UI` base, every target's mode/sync state, and diagnostics. |
| `theme verify [file] [--app a[,b]] [--with-t3] [--t3-new] [--clean-t3]` | Open `themes/showcase.py` (or a custom file) in new windows across installed editors (`sublime`, `vscode`, `zed`) and Ghostty (`status` + `bat` + `delta` + ANSI `0..15`). Pass `--with-t3` to opt into the async `Theme verify` thread in T3 Code's `sandbox` project (`--clean-t3` removes `sandbox`). |
| `theme index [--out PATH] [--theme ID] [--public \| --include-private] [--no-open]` | Generate a self-contained single-file HTML gallery (`~/.local/state/dot/theme-index.html`) rendered from `lib/theme/web/{index.html,studio.css,studio.js}` across 9 languages + Shell, with adaptive palette chrome, a unified Hero Editor + Integrated Terminal workbench (or `All Engines` grid via `E`), side-by-side 50/50 Compare (`C`), hold-`Space` peek at your active theme, `/` quick-filter, and a collapsed Palette Details & Contrast Audit drawer in Shell view. External `--out` paths automatically exclude private palettes unless `--include-private` is passed. |
| `theme studio` / `theme index --live [--port PORT] [--theme ID]` | Launch an ephemeral localhost (`127.0.0.1`) Theme Studio split into two top-level workspaces — **`Editors`** (code specimens, per-editor `Apps ▾` popover, 50/50 Compare) and **`Terminal`** (saved **Terminal Looks** bundling palette + background shift + Starship prompt + `LS_COLORS`, atomic `Apply to Terminal`, `Save Look…`, and side-by-side Look Compare) — with CSRF protection, `Undo` (`⌘Z` / `U`), `Retry failed apps`, and `Done` graceful shutdown. |
| `theme look [list \| use <id> \| save <name> \| delete <id>]` | Manage saved **Terminal Looks** (`themes/looks/*.toml` + private `~/.config/dot/looks/*.toml`) bundling `(palette + bg_shift + [prompt] + [dircolors])` into one 1-click profile. |
| `theme prompt [show \| set <seg> <style> \| preset <id> \| reset]` | Show or customize Starship prompt segment colors (`directory`, `git_branch`, `git_status`, `python`, `character_ok`, `character_err`, `username`, `hostname`, `jobs`, `cmd_duration`) using ANSI paint pots (`red`…`bright_white`, `fg`, `accent` + optional `bold`/`dimmed`). Stored locally under `[prompt]` in `~/.config/dot/theme.toml` and synced to `~/.config/dot/starship.toml`. |
| `theme dircolors [show \| set <cat> <style> \| preset <id> \| reset]` | Show or customize `ls`/`eza` file & directory colors (`dir`, `executable`, `link`, `orphan`, `code`, `data`, `doc`, `archive`, `media`, `log`) using ANSI paint pots (`red`…`bright_white`, `fg`, `accent` + optional `bold`/`dimmed`). Stored locally under `[dircolors]` in `~/.config/dot/theme.toml` and synced to `~/.config/dot/dircolors.sh` (auto-reloaded on next prompt). |
| `theme terminal-bg [show \| <-100..+100> \| reset]` | Shift terminal background darker (`-100..0` toward `#000000`) or lighter (`0..+100` gently lifted) across **Ghostty, Zed, VS Code & T3 Code** while keeping editor code backgrounds unchanged. Stored locally as `terminal_bg_shift` in `~/.config/dot/theme.toml`. |
| `theme lint` / `theme audit [--palette ID] [--raw-ansi] [--strict]` | Audit WCAG contrast (`c1–c6`/`c9–c14 ≥ 4.5:1`, `c8 ≥ 3.0:1`), normal/bright distinctness, `c4` blue hue sanity, and effective embedded-terminal pairs (`shell` ANSI × host `bg`). |
| `theme set <id> [--app a[,b] \| --all]` | Change `Main` theme locally (or pin specific app(s) / the **`terminal`** group = `ghostty` + `shell`). Use `theme set default --app <app>` to mark an app **unmanaged** (removes generated theme files & silences `! Inactive`). |
| `theme follow <app...> \| --all` | Return app(s) or group (`terminal`) to following `Main`. |
| `theme undo` | Revert the previous theme change from local history (`~/.local/state/dot/theme-history.json`, last 20 snapshots). |
| `theme diff [--app a[,b]]` | Read-only dry-run preview of files that `theme apply` would create, update, or remove. |
| `theme explain [--app a[,b]]` | Show per-app palette provenance, `[terminal]` override status, managed output paths, and embedded-terminal host/shell pairs. |
| `theme import <file> [--id SLUG] [--name NAME] [--force] [--dry-run]` | Convert a VS Code JSON/JSONC, iTerm2 `.itermcolors`, Ghostty, or Zed theme into a validated `~/.config/dot/palettes/<id>.toml` and lint it immediately. |
| `theme apply [--app a[,b]] [-v]` | Re-render generated files without changing config (`-v` prints per-target file paths; emits live OSC to local TTYs and bumps `theme.gen`). |
| `theme reset` | Delete `~/.config/dot/theme.toml` and fall back to the repo starter seed (`themes/active.toml`). |
| `theme seed [<id> \| --from-local] [--t3-base <id>]` | Update Git-tracked `themes/active.toml` (CLI-only; rejects private and private-shadowed IDs). |
| `theme t3-base <id \| default>` | Change this machine's T3 Code UI base theme JSON (or `"default"` synthetic dark base). |

### Output Conventions
- Green **`✓ Updated`** — apps whose generated files changed (including live-previewed apps changed during `theme pick`).
- Yellow **`● Unchanged`** — apps left untouched, always grouped with the exact reason:
  - `(own theme: <id>)` — kept on a per-app exception
  - `(already on <id>)` — already matched the target palette
  - `(not installed)` — skipped because the app isn't installed on this machine
- Yellow **`! Inactive`** — installed apps whose `global-theme` file was written, but the app itself isn't currently configured for **`Global Theme`** (also shown as a `!` tab badge inside `theme`).
- Cyan **`→ Reload`** — OS-aware reload hints (`Cmd+Shift+,` on macOS, `Ctrl+Shift+,` on Linux, `Shell (apply_palette)` when T3 reloads alongside `shell`) shown only when needed.

---

## 3. Target Apps, Install Detection & Reload Behavior

Every app's Git-tracked config points once at **`Global Theme`** / **`global-theme`**, so switching palettes never edits tracked dotfiles. Apps not installed on the current machine are cleanly skipped (no orphan files, no reload hints).

| Target | Generated output(s) | Install detection (macOS / Linux) | Reload behavior |
| :--- | :--- | :--- | :--- |
| **`ghostty`** | `~/.config/ghostty/themes/global-theme` (included by `ghostty/config`) | `ghostty` binary or `Ghostty.app` | Auto-reloads via `SIGUSR2` on Linux (Ghostty 1.2+); prints `Cmd+Shift+,` reload hint on macOS |
| **`shell`** | `~/.config/dot/palette.sh` + `~/.config/dot/starship.toml` (sourced/wired by `shell/.palette.sh`) | Always available | Live OSC 4 on CLI/picker + fork-free `PROMPT_COMMAND` auto-sync (`theme.gen` + `STARSHIP_CONFIG`) — Starship updates on next prompt |
| **`bat`** | `~/.config/bat/themes/global-theme.tmTheme`, `~/.cache/bat/themes.bin`, `~/.config/bat/config`, `~/.config/dot/delta.gitconfig` | `bat` / `batcat` binary (`delta` wired independently if present) | Rebuilds `bat cache --build` automatically; takes effect immediately |
| **`zed`** | `~/.config/zed/themes/global-theme.json` | `zed` / `zeditor` binary, `Zed.app`, or `~/.local/zed.app` | Live-reloads immediately |
| **`sublime`** | `Packages/Dot/global-theme.sublime-color-scheme` + `Packages/Dot/Preferences.sublime-settings` | `subl` / `sublime_text`, `Sublime Text.app`, or `/opt/sublime_text` | Live-reloads immediately *(unless `Packages/User/Preferences.sublime-settings` hardcodes `color_scheme`; flagged as `! Inactive`)* |
| **`vscode`** | Installs local VSIX `dot.dot-theme` once, then updates `themes/global-theme.json` in place | `code` CLI (reports `code CLI not in PATH` if `.app` exists without CLI) | Best-effort `_watch: true`; run `Developer: Reload Window` if needed |
| **`t3`** | `~/.t3/userdata/themes/global-theme.json` (regular file, `O_NOFOLLOW`-safe) | `${T3CODE_HOME:-~/.t3}/userdata` directory | Live-reloads immediately via T3 server folder watcher |

### Integrated Terminals (`shell` vs. Host App)
For terminals embedded inside **T3 Code**, **VS Code**, and **Zed**, colors split cleanly into two halves:
1. **Background, default text, cursor & selection** → set by the **host app's tab** (`t3`, `vscode`, `zed`).
2. **16 ANSI colors (`0..15` — prompt, `eza`/`ls`, `git`, CLI tools)** → set by the **`shell` tab** (`~/.config/dot/palette.sh`) via OSC 4 whenever a local interactive Bash shell opens.
   - **Ghostty** intentionally skips `shell/.palette.sh` so the **`ghostty` tab** stays authoritative for all colors in Ghostty.
   - SSH sessions, `tmux`, `screen`, and `TERM=dumb|linux` also skip OSC 4.
   - **T3 Code quirk:** when T3 live-reloads `global-theme.json`, it resets its embedded terminal's ANSI colors to defaults — `shell/.palette.sh`'s fork-free `PROMPT_COMMAND` hook watches `~/.local/state/dot/theme.gen` and auto-reapplies your `shell` palette on your next prompt (or run `apply_palette` immediately).

---

## 4. How T3 Code Themes Work (Server, Clients & Composition)

### Server-to-Client Theme Model
Each machine running T3 Code runs a **server (environment)** that serves one or more **clients** (desktop app, web browsers, mobile apps):

1. **Theme folder (`~/.t3/userdata/themes/*.json`) — one-way catalog:**
   - The T3 server watches this folder (`~100 ms` debounce, regular files only — symlinks are rejected via `O_NOFOLLOW`) and streams every valid `.json` over WebSocket to connected clients (`t3code:environment-themes:v1`).
   - Dropping a **new** `.json` file into this folder adds it to **Settings → Theme**, but does **not** switch your active theme by itself.
   - Editing the `.json` file of a theme your client is **already using** (such as `global-theme.json`) live-reloads that client immediately.
   - Sync is **one-way only** (server folder → app menu). Custom themes imported or created inside the app's UI live in client `localStorage` (`t3code:themes:v1`) and are **not** written back to `~/.t3/userdata/themes/`.
2. **Server default (`defaultTheme` + `defaultThemeSetAt` in `~/.t3/userdata/settings.json`) — last-change-wins:**
   - Updated by `t3 theme set <id>` (or `t3_theme_set`). Each call stamps a fresh `defaultThemeSetAt` timestamp.
   - Same-machine desktop and web clients apply a given `theme@timestamp` **once** and record it in `localStorage`. Remote desktop/mobile apps on other machines are **not** switched.
   - If you then pick a different theme in **Settings → Theme**, your client stays on your local choice across restarts (ignoring the already-applied timestamp) until a newer `t3 theme set` push arrives.
3. **Pruning old themes:**
   - Nothing auto-prunes `~/.t3/userdata/themes/` (`t3 theme clear` only unsets `defaultTheme`, and `bin/theme` never deletes other files). Delete unwanted `.json` files directly (`rm ~/.t3/userdata/themes/<name>.json`) and the server watcher removes them from Settings → Theme. *(T3 Nightly caps this folder at 32 files.)*

### How `bin/theme` Composes `global-theme.json`
- **`bin/theme` only writes `~/.t3/userdata/themes/global-theme.json`** — it never edits `settings.json`, never runs `t3 theme set`, and never touches other theme files.
- **Stay on `Global Theme` in T3 Code** (set once via `t3 theme set global-theme` or Settings → Theme) so every palette switch live-reloads automatically.
- **Two-layer composition:** `bin/theme` starts from a complete, standalone dark T3 theme — by default [`t3/themes/t3-clawd-custom.json`](../t3/themes/t3-clawd-custom.json) (whose 8 layout CSS sections are mirrored in human-readable [`t3/themes/clawd-layout.css`](../t3/themes/clawd-layout.css)), or another base selected via `theme t3-base <id>` — leaves its entire dark UI and layout CSS intact (compose-time minified), and **only** injects:
  1. The **6 embedded color keys** (`codeBackground`, `codeForeground`, `terminalBackground`, `terminalForeground`, `terminalCursor`, `terminalSelection`).
  2. The **3 dark diff override variables** (`--diffs-addition/deletion/modified-color-override`).
  3. A regenerated **`syntax.dark`** token table (forward-compatible for native published-theme syntax support).
  4. A delimited **`/* dot-theme:start */` … `/* dot-theme:end */` CSS block** remapping Shiki chat code-block & diff token colors (plus a subtle code-block border when `ui.bg` vs. base canvas contrast `< 1.06`).
- **Editing T3 Clawd UI/layout:** Always edit [`t3/themes/t3-clawd-custom.json`](../t3/themes/t3-clawd-custom.json) (and keep [`t3/themes/clawd-layout.css`](../t3/themes/clawd-layout.css) in sync — verified by `tests/test_theme.py`), then run **`bin/theme apply --app t3`**. **Never** hand-edit `~/.t3/userdata/themes/global-theme.json`, because `bin/theme` overwrites it on every run.
- **Note on Shadow DOM viewers:** Chat markdown code blocks recolor live via Shiki CSS rules; T3's `@pierre/diffs` files/diff viewer renders inside Shadow DOM where `codeBackground` updates live via CSS custom properties while syntax tokens await native published `syntax` loading in T3 Nightly.

---

## 5. Palettes & Schema

### Built-In vs. Private Overlay
- **Built-in (`themes/palettes/*.toml`, 12 tracked in Git):** See the provenance table below.
- **Private local overlay (`${XDG_CONFIG_HOME:-~/.config}/dot/palettes/*.toml`, never in Git):** Licensed or personal palettes (e.g., Dracula Pro, Van Helsing, Nosferatu variants). Private IDs work everywhere locally and are blocked from `theme seed` so tracked `themes/active.toml` never breaks on another machine.

### Palette Provenance & Intentional Deviations
All 12 built-in palettes are cross-referenced against their upstream sources and guarded by automated contrast (`fg/bg ≥ 4.5`, `accent_fg/accent ≥ 3.0`, `syntax.* ≥ 3.0`) and elevation (`bg < bg_surface < bg_hover`) tests in [`tests/test_theme.py`](../tests/test_theme.py).

| Palette | Upstream Source | Changes Made From Upstream |
| :--- | :--- | :--- |
| **`blume`** | [SunkenInTime/t3-themes (`blume.json`)](https://github.com/SunkenInTime/t3-themes/blob/main/themes/blume.json) · [t3themes.com](https://t3themes.com/themes/blume) | Converted OKLCH UI tokens to `#RRGGBB` hex (exact match on UI & syntax); added matched 16-slot ANSI palette *(upstream has no ANSI table)*. |
| **`catppuccin-mocha-transparent`** | [catppuccin/palette (`mocha`)](https://github.com/catppuccin/palette) | Replaced Mocha's blue-tinted `#1E1E2E` base with pure neutral matte charcoal (`#1A1A1A` / `#141414`), set Catppuccin pink (`#F5C2E7`) as primary accent, kept `variable`/`parameter`/`property` calm neutral `#E7E7E7`, and built matched neutral+accent 16-slot ANSI. |
| **`velvet-chalk`** | Evolved from original iTerm2 "Default Login Shell" profile (`shell/.palette.sh`) | Tuned velvet-chalk pastel 16 ANSI slots + `#020202` bg / `#DBDBDB` fg / `#FF9200` amber cursor (paired with the `velvet-chalk` Look at `bg +30%` `#191919`). |
| **`dark-modern`** | [microsoft/vscode (`dark_modern.json` + `dark_plus.json`)](https://github.com/microsoft/vscode/tree/main/extensions/theme-defaults/themes) | Verbatim UI, syntax, and VS Code default ANSI colors *(single `keyword` slot maps all keywords to `#C586C0`; declaration `storage` `#569CD6` split queued)*. |
| **`dark-plus-syntax`** | [tcd/dark-plus-syntax (`dark-plus-syntax-color-theme.json`)](https://github.com/tcd/dark-plus-syntax/blob/master/dist/theme/dark-plus-syntax-color-theme.json) | Verbatim UI, syntax, and ANSI (`c1`–`c15`); only darkened `ansi.c0` (`#808080` → `#252526`) so ANSI black is dark. |
| **`dracula`** | [dracula/dracula-theme](https://github.com/dracula/dracula-theme) | Verbatim UI, syntax, and official 16 ANSI colors. |
| **`monokai-dark-soda`** | [AdamCaviness/vs-code-theme-monokai-dark-soda](https://github.com/AdamCaviness/vs-code-theme-monokai-dark-soda/blob/master/themes/monokai-dark-soda-color-theme.json) | Verbatim core UI & syntax; adjusted `bg_surface` (`#2E2E2E`) < `bg_hover` (`#3A3A3A`) for proper elevation, replaced low-contrast diff-background hexes (`#D3201F`/`#BF3904`) with `#F92672`/`#FD971F` (≥ 3:1 foreground contrast), and added matched 16-slot ANSI *(upstream omits `terminal.ansi*`)*. |
| **`monokai-night`** | [fabiospampinato/vscode-monokai-night (`default.json`)](https://github.com/fabiospampinato/vscode-monokai-night/blob/master/themes/default.json) | Verbatim UI, syntax, and all 16 official ANSI colors. |
| **`monokai-pro`** | [Monokai Pro](https://monokai.pro) + [iTerm2-Color-Schemes (`Monokai Pro.itermcolors`)](https://github.com/mbadolato/iTerm2-Color-Schemes/blob/master/schemes/Monokai%20Pro.itermcolors) | Verbatim UI, syntax, and all 16 official ANSI colors. |
| **`monokai-pro-spectrum`** | [Monokai Pro (Filter Spectrum)](https://monokai.pro) + [iTerm2-Color-Schemes (`Monokai Pro Spectrum.itermcolors`)](https://github.com/mbadolato/iTerm2-Color-Schemes/blob/master/schemes/Monokai%20Pro%20Spectrum.itermcolors) | Verbatim UI, syntax, and all 16 official ANSI colors. |
| **`monokai-sublime`** | [jonschlinkert/sublime-monokai-extended (`Monokai Extended.tmTheme`)](https://github.com/jonschlinkert/sublime-monokai-extended) | Verbatim `#222222` UI & syntax; added 16-slot ANSI following Monokai Pro's mapping *(upstream `.tmTheme` has no ANSI table)*. |
| **`panda-syntax`** | [tinkertrain/panda-syntax-vscode (`Panda.json`)](https://github.com/tinkertrain/panda-syntax-vscode/blob/master/dist/Panda.json) | Verbatim UI & syntax; changed `ansi.c6`/`c14` from lavender (`#B084EB`/`#BCAAFE`) → mint cyan (`#19F9D8`/`#6BFBE4`) so terminal cyan renders as cyan. |

### Palette TOML Schema
Every standalone palette defines four required tables (plus optional `[terminal]` overrides and `[meta].extends` inheritance) with uppercase 6-digit `#RRGGBB` hex values:
- **`[meta]`** — `id` (must match filename stem), `name`, `appearance` (`"dark"`), `description`, optional `extends = "<base-id>"` (allows partial override palettes in `~/.config/dot/palettes/` that inherit omitted keys from a base palette)
- **`[ui]`** — `bg`, `bg_chrome`, `bg_surface`, `bg_hover`, `border`, `selection`, `fg`, `fg_muted`, `fg_subtle`, `accent`, `accent_hover`, `accent_fg`, `cursor`
- **`[syntax]`** — `comment`, `string`, `number`, `constant`, `keyword`, `function`, `type`, `variable`, `parameter`, `property`, `operator`, `punctuation`, `error`, `warning`, `added`, `deleted`, `modified`
- **`[ansi]`** — `c0`..`c15` (verbatim upstream 16 standard + bright ANSI slots)
- **`[terminal]` *(optional)*** — per-slot overrides (`c0`..`c15`) preferred by terminal renderers (`ghostty`, `shell`, OSC) so upstream `[ansi]` stays 100% verbatim while fixing low WCAG contrast, collapsed normal/bright slots, or non-blue `c4` hues (verified by `theme lint`)
