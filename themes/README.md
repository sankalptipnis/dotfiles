# Palettes (`themes/`)

Single-source-of-truth dark TOML color palettes rendered by `bin/theme` across Ghostty, shell ANSI (`palette.sh`), `bat`/`git-delta`, Zed, Sublime Text, VS Code, and T3 Code (two-layer composition: UI base theme + injected code/diff/terminal palette).

## How It Works (Two Rules)
1. **Every app follows your Main theme**, unless you give that app its own theme.
2. **This machine's file (`~/.config/dot/theme.toml`) is used if it exists**; otherwise the repo starter (`themes/active.toml`) is used. Interactive `theme` and `theme set` only touch `~/.config/dot/theme.toml`, so switching themes never dirties Git.

## Layout
- `active.toml` — Git-tracked starter seed (`default`, `t3_base`) for fresh machines and `theme reset`. Updated deliberately via `theme seed <palette>` (repo palettes only).
- `palettes/*.toml` — Open / custom dark palettes tracked in Git (`classic`, `dark-modern`, `monokai-night`, `monokai-pro`, `monokai-pro-spectrum`, `monokai-sublime`, `catppuccin-mocha-transparent`, `blume`, `dracula`).
- `${XDG_CONFIG_HOME:-~/.config}/dot/palettes/*.toml` — Optional **private local overlay** (not in Git) for licensed/personal palettes such as **Dracula Pro**, **Dracula Pro Van Helsing**, and **Nosferatu** variants.
- `${XDG_CONFIG_HOME:-~/.config}/dot/theme.toml` — Machine-local theme settings (`default`, optional `t3_base`, optional `[apps]` exceptions).

## Quick Commands
- `theme` — Open the interactive switcher (`↑/↓` palette, `←/→` or `0–7` switch between `Main` and any app, `Space` select & keep browsing, `Enter` apply all, `Esc` cancel, `?` help)
- `theme list` / `theme status` — Browse palettes with swatches or inspect active themes
- `theme set <id>` / `theme set <id> --app shell` / `theme set <id> --all`
- `theme follow shell` / `theme follow --all` — Make app(s) follow the main theme again
- `theme reset` — Remove `~/.config/dot/theme.toml` and return to the repo seed
- `theme seed <id>` — Update tracked `themes/active.toml`

## Palette Schema
Every palette defines four tables with uppercase 6-digit `#RRGGBB` hex values:
- `[meta]` — `id` (must match filename stem), `name`, `appearance` (`"dark"`), `description`
- `[ui]` — `bg`, `bg_chrome`, `bg_surface`, `bg_hover`, `border`, `selection`, `fg`, `fg_muted`, `fg_subtle`, `accent`, `accent_hover`, `accent_fg`, `cursor`
- `[syntax]` — `comment`, `string`, `number`, `constant`, `keyword`, `function`, `type`, `variable`, `parameter`, `property`, `operator`, `punctuation`, `error`, `warning`, `added`, `deleted`, `modified`
- `[ansi]` — `c0`..`c15` (16 standard + bright ANSI terminal slots)
