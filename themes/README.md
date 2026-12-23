# Palettes (`themes/`)

Single-source-of-truth dark TOML color palettes rendered by the standalone `bin/theme` tool across Ghostty, shell ANSI (`palette.sh`), `bat`/`git-delta`, Zed, Sublime Text, VS Code, and T3 Code (two-layer composition: UI base theme + injected code/diff/terminal palette).

## Layout
- `active.toml` — Shared default palette (`default`), T3 Code UI base (`t3_base`), and optional `[apps]` overrides across `athena`, `atlas`, and `vulcan`.
- `palettes/*.toml` — Open / custom dark palettes tracked in Git (`classic`, `dark-modern`, `monokai-night`, `monokai-pro`, `monokai-pro-spectrum`, `catppuccin-mocha-transparent`, `blume`, `dracula`).
- `${XDG_CONFIG_HOME:-~/.config}/dot/palettes/*.toml` — Optional **private local overlay** (not in Git) for licensed/personal palettes such as **Dracula Pro**, **Dracula Pro Van Helsing**, and **Nosferatu** variants.
- `${XDG_CONFIG_HOME:-~/.config}/dot/theme.toml` — Optional machine-local override (`default`, `t3_base`, `[apps]`) for live switching without dirtying Git.

## Schema
Every palette defines four tables with uppercase 6-digit `#RRGGBB` hex values:
- `[meta]` — `id` (must match filename stem), `name`, `appearance` (`"dark"`), `description`
- `[ui]` — `bg`, `bg_chrome`, `bg_surface`, `bg_hover`, `border`, `selection`, `fg`, `fg_muted`, `fg_subtle`, `accent`, `accent_hover`, `accent_fg`, `cursor`
- `[syntax]` — `comment`, `string`, `number`, `constant`, `keyword`, `function`, `type`, `variable`, `parameter`, `property`, `operator`, `punctuation`, `error`, `warning`, `added`, `deleted`, `modified`
- `[ansi]` — `c0`..`c15` (16 standard + bright ANSI terminal slots)
