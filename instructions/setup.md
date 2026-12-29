# Setup & Post-Install Checklist

## 1. Prerequisites

- Clone this repo directly to `~/dotfiles` (outside Google Drive / iCloud / Dropbox) — use HTTPS (`https://github.com/sankalptipnis/dotfiles.git`) on a brand-new machine before SSH keys are configured.
- **macOS:** Install Xcode Command Line Tools (`xcode-select --install`) if not present.
- **Ubuntu:** Ensure `curl`, `git`, and `python3` are available.

## 2. Automated Bootstrap (`./dot`)

```bash
cd ~/dotfiles
./dot list              # Show modules, groups, and opt-in status
./dot diff              # Dry-run preview (read-only)
./dot apply             # Full apply (use --test for near-production VM rehearsal)
./bin/theme apply       # Generate active "Global Theme" across Ghostty, shell, bat/delta, Zed, VS Code, Sublime & T3
./dot apply duti        # Opt-in (macOS): default file handlers (Finder prompts per file type)
./dot cleanup           # Opt-in: remove untracked Brew/VS Code items or old backups/logs
./dot doctor            # Audit CLT/license, FileVault, op CLI, stale ~/.gitconfig, and leftover sudoers
```

## 3. Machine-Local Overrides (Untracked)

Create these only on machines that need them:

- `~/.config/git/config.local` — work email, signing keys, or host-specific `includeIf` rules.
- `~/.ssh/config.local` — private/work SSH host blocks (e.g. homelab servers, university clusters).
- `~/.bashrc.local` — machine-specific env vars or aliases.

## 4. Manual Post-Install Steps (macOS)

1. **Hostname (optional, per machine):**
   ```bash
   sudo scutil --set ComputerName <hostname> && sudo scutil --set HostName <hostname> && sudo scutil --set LocalHostName <hostname>
   ```
2. **1Password:** Sign in, enable **Settings → Developer → Use the SSH Agent**, and enable **Integrate with 1Password CLI**. (`./dot` creates the `~/.1password/agent.sock` symlink pointing to `~/Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock`.)
3. **Tailscale (standalone app):** Approve the one-time **Add VPN Configurations** and **Network Extension** prompts in **System Settings → Login Items & Extensions**, then sign in.
4. **Default File Handlers (`duti`):** Run `./dot apply duti` interactively at your desk and click **Use ...** on the macOS Finder confirmation prompts (excluded from default `./dot apply` so unattended runs aren't interrupted).
5. **Raycast (Pro):**
   - Sign in and enable **Cloud Sync** *(restores Extensions, Quicklinks, Snippets, Notes, Hotkeys, and Settings automatically — keep the Cloud Sync recovery key in 1Password)*.
   - Confirm **Caps Lock → Hyper Key** is `Ctrl+Opt+Cmd` with **"Include Shift" OFF** *(so `Caps Lock` triggers Hammerspoon `hyper` and `Shift + Caps Lock` triggers `ultra`)*.
   - *Note:* `./dot apply` already unbinds macOS Spotlight's `Cmd + Space` shortcut (`symbolic_hotkeys."64"`, keeping Spotlight indexing ON for Raycast File Search). If `Cmd + Space` still triggers Spotlight before your first re-login, verify **System Settings → Keyboard → Keyboard Shortcuts → Spotlight → "Show Spotlight search"** is unchecked.
6. **Multitouch:** Activate license (trackpad gestures — `4 Finger Tap` → Middle Click and `4 Finger Click` → `⇧⌃⌥⌘G` Hammerspoon Search with Google in default browser — are already pre-seeded by `macos/defaults.toml`, preserving macOS Three-Finger Drag).
7. **AltTab & DockDoor:** Preferences (including DockDoor Window Switcher OFF so `AltTab` owns `Opt+Tab` / `Opt+\``) are pre-seeded by `macos/defaults.toml`; open each once and toggle **Launch at login** ON (if DockDoor's onboarding resets anything, re-run `./dot apply defaults`).
8. **FileVault & Privacy/TCC Permissions (System Settings → Privacy & Security):** Verify **FileVault** is ON, then grant permissions in one pass:
   - **App Management:** `Ghostty`, `Latest` *(+ `T3 Code (Nightly)` optional if running Brew cask updates from T3 Code)*
   - **Full Disk Access:** `Ghostty` *(prevents TCC blocks for `restic`, `mole`, `fd`/`rg`, `defaults`)*
   - **System & App Protection Override *(Accessibility on older macOS)*:** `Hammerspoon`, `Raycast`, `Wispr Flow`, `AltTab`, `DockDoor`, `LinearMouse`, `Multitouch`, `AeroSpace` *(if enabled)*, `Thaw`, `CleanShot X`, `SoundSource`, `1Password`, `Google Drive` *(+ `BetterDisplay` if using display hotkeys, `Claude` if prompted)*
   - **Screen & System Audio Recording:** `CleanShot X`, `AltTab`, `DockDoor`, `Thaw`, `SoundSource` *(ARK audio backend)*; `Zoom`, `Google Chrome`, `WhatsApp`, `Wispr Flow` *(optional screen context)* *(on first use)*
   - **Input Monitoring:** `Raycast` *(for Caps Lock Hyper Key)*, `LinearMouse` *(if prompted)*
   - **Local Network:** `Airflow`, `Tailscale`, `Google Chrome`, `Firefox`, `OrbStack`, `T3 Code (Nightly)`
   - **Calendars:** `Dato`, `Notion Calendar`, `Raycast`
   - **Camera & Microphone:** `Zoom`, `WhatsApp`, `Google Chrome`, `Firefox`, `ChatGPT`, `Gemini`, `Wispr Flow` *(on first call/voice use)*
9. **Login Items & Extensions (System Settings → General → Login Items & Extensions):**
   - **Network Extensions / VPN:** `Tailscale`, `AdGuard`, `AdGuard VPN`
   - **Quick Look Extensions:** Open `Syntax Highlight`, `QLMarkdown`, and `QuickLook Video` once each, then enable all 3 under **Quick Look**
   - **File Provider / Background Items:** `Google Drive`, `OrbStack`, `SoundSource` *(ARK — no Reduced Security/kext needed)*, `1Password`
10. **First-Run App Notes:**
   - **Ghostty:** If `macos-icon = retro` doesn't update on a Dock-pinned icon (macOS 27 Liquid Glass cache quirk), right-click Ghostty in the Dock → **Options → uncheck Keep in Dock**, quit & reopen Ghostty, then re-pin.
   - **Zed:** Close the first-run Welcome tab (`Cmd+W`) without clicking a theme card so symlinked `zed/settings.json` stays on `"Global Theme"`. For remote-to-local `rzed`, run `rzed --install-agent` once and add `Host <remote>\n  RemoteForward 127.0.0.1:52699 %d/.local/state/rzed/rzed.sock` to `~/.ssh/config.local` (use `rzed --copy-to <host>` on servers without `~/dotfiles`).
   - **OrbStack:** Open once after install to finish initial setup.
   - **Wispr Flow:** Sign in, set push-to-talk to `Right Option` *(or `Right Command`)*, disable Notetaker auto-detection/menu-bar countdown, and hide the `[A]` Input Source menu bar icon that appears after `WisprInputMethod.app` registers (**System Settings → Keyboard → Text Input → Input Sources → Edit… → toggle OFF "Show Input menu in menu bar"**, keeping `British – PC` active).
11. **Manual App Installs (not in Homebrew / MAS):**
   - **Amphetamine Enhancer** — DMG download (enables closed-lid awake on battery via PowerProtect; note PowerProtect installs `/etc/sudoers.d/amphetamine_PowerProtect` — run `sudo chmod 0440 /etc/sudoers.d/amphetamine_PowerProtect` if you want `visudo -c` warning-free).
   - **Z-Library** — manual desktop app download (optional).
   - **LearnHarness** — manual app install/transfer (optional).

## 5. Manual Post-Install Steps (Ubuntu / GNOME)

1. **1Password:** Sign in and enable SSH agent (`~/.1password/agent.sock`).
2. **Toshy (macOS keyboard muscle memory):** From a **desktop Wayland terminal (Ghostty)** — not headless SSH — clone and install:
   ```bash
   git clone https://github.com/RedBearAK/toshy ~/.local/src/toshy
   cd ~/.local/src/toshy
   ./setup_toshy.py install
   ```
3. **GNOME Extensions:** Verify `tilingshell@ferrarodomenico.com`, `clipboard-indicator@tudmotu.com`, and `focused-window-dbus@flexagoon.com` are enabled, and `tiling-assistant@ubuntu.com` is disabled.
4. **Zed:** Close the first-run Welcome tab (`Ctrl+W`) without clicking a theme card so symlinked `zed/settings.json` stays on `"Global Theme"`.
5. **Updates:** Run `topgrade` to update `apt`, Flatpak, `uv`, and standalone `~/.local/bin` GitHub release binaries (`yq`, `yazi`/`ya`, `lazydocker`, `topgrade`) via `bin/update-linux-binaries` (`zed` and `vicinae` are updated via their own updaters).

## 6. Post-OS-Upgrade Checklist (macOS & Ubuntu)

Run this after any major macOS or Ubuntu upgrade:

1. **Re-install / re-accept Xcode CLT (macOS only, if reset):** `xcode-select --install` (and `sudo xcodebuild -license accept` if full Xcode is installed).
2. **Audit & preview what the upgrade changed:**
   ```bash
   cd ~/dotfiles
   ./dot doctor      # Checks CLT/license, FileVault, op, stale ~/.gitconfig, leftover sudoers
   ./dot diff        # Flags any symlinks, /etc/shells, Firewall, or defaults the upgrade reset
   ```
3. **Re-converge:** `./dot apply` — restores reset settings and flags any broken/rejected keys or packages.
4. **Update packages & runtimes:** `up quick` *(or `up all` / `up pick` — wraps `topgrade` with `up diff` outdated previews and `-i` interactive mode)*
5. **Prune stale/renamed `defaults` (macOS only, if a preference stopped working):** Snapshot `defaults read > /tmp/before`, toggle the setting in System Settings, snapshot `defaults read > /tmp/after`, `diff /tmp/before /tmp/after`, and update `macos/defaults.toml`.
6. **Optional spring clean:** `./dot cleanup` to review and remove untracked Brew/VS Code items and old backups/logs.
7. **Sync:** Commit & push `~/dotfiles`, then run `git pull && ./dot apply` on your other machines.
