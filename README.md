# dotfiles

Portable cross-OS workstation configuration for **macOS (Apple Silicon)** and **Ubuntu (GNOME / Wayland)**.

> **Zero secrets:** This repository intentionally contains zero secrets, private hostnames, or homelab-specific infrastructure. Machine-local overrides live in `~/.ssh/config.local`, `~/.config/git/config.local`, and `~/.bashrc.local`.

## Highlights

- **Unified Bash + Starship** shell across macOS and Ubuntu (`eza`, `fzf`, `zoxide`, `ripgrep`, `fd`, `bat`, `yazi`, `direnv`, `lazygit`, `lazydocker`, `topgrade`), plus `bin/up` (`up list` / `up diff` / `up quick` / `up pick`) for targeted cross-OS upgrades on top of Topgrade.
- **Ghostty** terminal with Natural Text Editing keybindings and theme-synced palettes.
- **Zed**, **VS Code**, **Sublime Text**, and **T3 Code** (Clawd UI base + portable skills) with unified palette switching, Terminal Looks, and interactive `theme studio` via `bin/theme` (see [themes/README.md](themes/README.md)), plus on-demand remote-to-local Zed opening via `bin/rzed`.
- **1Password SSH agent** (`~/.1password/agent.sock`) across both OSes.
- **Declarative macOS setup:** `homebrew/Brewfile`, `homebrew/Masfile`, `macos/defaults.toml`, `macos/system.toml`, `macos/dock.toml`, `duti/Dutifile`, `hammerspoon/init.lua`, `linearmouse/linearmouse.json`, and `aerospace/aerospace.toml`.
- **Ubuntu / GNOME stack:** `linux/packages.toml` (stock `apt`, signed DEB822 repos, standalone `~/.local/bin` binaries + `bin/update-linux-binaries`, Flathub apps, GNOME extensions, Nerd Fonts, and Toshy).

## Quick Start

Clone outside cloud-synced folders (never inside Google Drive or iCloud):

```bash
git clone git@github.com:sankalptipnis/dotfiles.git ~/dotfiles
cd ~/dotfiles
./dot list          # Show all modules, groups, and OS applicability
./dot diff          # Preview all changes (read-only)
./dot apply         # Apply packages, symlinks, and OS defaults
./bin/theme apply   # Generate active "Global Theme" across Ghostty, shell, editors & T3
./dot apply duti    # Optional (macOS): set default file handlers (prompts per file type)
./dot unlink        # Optional: safely remove repo-owned symlinks
./dot cleanup       # Optional: remove untracked Brew/VS Code items or old state
./dot doctor        # Read-only host & security health audit
```

See [instructions/setup.md](instructions/setup.md) for the complete bootstrap and post-install checklist.
