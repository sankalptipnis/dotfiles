# dotfiles

Portable cross-OS workstation configuration for **macOS (Apple Silicon)** and **Ubuntu (GNOME / Wayland)**.

> **Zero secrets:** This repository intentionally contains zero secrets, private hostnames, or homelab-specific infrastructure. Machine-local overrides live in `~/.ssh/config.local`, `~/.config/git/config.local`, and `~/.bashrc.local`.

## Highlights

- **Unified Bash + Starship** shell across macOS and Ubuntu (`eza`, `fzf`, `zoxide`, `ripgrep`, `fd`, `bat`, `yazi`, `direnv`, `lazygit`, `lazydocker`, `topgrade`).
- **Ghostty** terminal with custom softened ANSI palette and Natural Text Editing keybindings.
- **Zed**, **VS Code**, **Sublime Text**, and **T3 Code** (Clawd UI base + portable skills) with unified palette switching via `bin/theme` (see [themes/README.md](themes/README.md)).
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
./dot apply duti    # Optional (macOS): set default file handlers (prompts per file type)
./dot cleanup       # Optional: remove untracked Brew/VS Code items or old state
./dot doctor        # Verify health & drift
```

See [instructions/setup.md](instructions/setup.md) for the complete bootstrap and post-install checklist.
