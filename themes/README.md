# Palettes (`themes/`)

Single-source-of-truth TOML color palettes used across Ghostty, shell ANSI (`palette.sh`), `bat`/`git-delta`, Zed, Sublime Text, VS Code, and T3 Code.

## Layout
- `active.toml` — Shared default palette across `athena`, `atlas`, and `vulcan`.
- `palettes/*.toml` — Open / custom palettes tracked in Git.
- `~/.config/dot/palettes/*.toml` — Optional **private local overlay** (not in Git) for paid/licensed palettes such as **Dracula Pro** and **Dracula Pro Van Helsing** (or local overrides).
- `~/.config/dot/active-theme` — Optional machine-local override (`--local`) for live test-driving without dirtying Git.

## Schema
Every palette defines four tables with 6-digit `#RRGGBB` hex values:
- `[meta]` — `id`, `name`, `appearance` (`"dark"`), `description`
- `[ui]` — `bg`, `bg_chrome`, `bg_surface`, `bg_hover`, `border`, `selection`, `fg`, `fg_muted`, `fg_subtle`, `accent`, `accent_hover`, `accent_fg`, `cursor`
- `[syntax]` — `comment`, `string`, `number`, `constant`, `keyword`, `function`, `type`, `variable`, `parameter`, `property`, `operator`, `punctuation`, `error`, `warning`, `added`, `deleted`, `modified`
- `[ansi]` — `c0`..`c15` (16 standard + bright ANSI terminal slots)
