# dotfiles

Portable cross-OS workstation configuration for **macOS 27+ (Apple Silicon)** and **Ubuntu 26.04+ (GNOME / Wayland)**.

> **Portable & work-laptop-safe:** This repository intentionally contains zero secrets, private hostnames, or homelab-specific infrastructure. Machine-local overrides live in `~/.ssh/config.local`, `~/.config/git/config.local`, and `~/.bashrc.local`.

## Highlights

- **Unified Bash 5 + Starship** shell across macOS and Ubuntu (`eza`, `fzf`, `zoxide`, `ripgrep`, `fd`, `bat`, `yazi`, `direnv`, `lazygit`, `lazydocker`, `topgrade`).
- **Ghostty** terminal with custom softened ANSI palette and Natural Text Editing keybindings.
- **Zed**, **VS Code**, **Sublime Text**, and **T3 Code** (custom theme `t3-clawd-custom` + portable skills).
- **1Password SSH agent** (`~/.1password/agent.sock`) across both OSes.
- **Declarative macOS setup:** `homebrew/Brewfile.core` (work-safe) + `homebrew/Brewfile.personal` (opt-in), `homebrew/Masfile`, `macos/defaults.toml`, `macos/system.toml`, `macos/dock.toml`, `duti/Dutifile`, `hammerspoon/init.lua`, `linearmouse/linearmouse.json`, and `aerospace/aerospace.toml`.
- **Battle-tested Ubuntu 26.04.1 / GNOME 50 stack:** `linux/packages.toml` (stock `apt`, signed DEB822 repos, standalone `~/.local/bin` binaries + `bin/update-linux-binaries`, Flathub apps, GNOME 50 extensions, Nerd Fonts, and Toshy).

## Quick Start

Clone outside cloud-synced folders (never inside Google Drive or iCloud):

```bash
git clone git@github.com:sankalptipnis/dotfiles.git ~/dotfiles
cd ~/dotfiles
./dot plan          # Preview all changes (read-only)
./dot apply         # Apply packages, symlinks, and OS defaults
./dot doctor        # Verify health & drift
```

See [instructions/setup.md](instructions/setup.md) for the complete bootstrap and post-install checklist.
