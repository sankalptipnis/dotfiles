#!/usr/bin/env bash

# Navigation
alias ..="cd .."
alias ...="cd ../.."
alias ....="cd ../../.."
alias .....="cd ../../../.."

# Directory shortcuts
alias dl="cd ~/Downloads"
alias dt="cd ~/Desktop"
alias drive="cd ~/Drive"             # Optional local Drive shortcut
alias notes="cd ~/Drive/Notes"       # Optional local Notes shortcut
alias cdot='cd "$DOTFILES_DIR"'
alias vdot='code "$DOTFILES_DIR"'
alias zdot='zed "$DOTFILES_DIR"'

# Print each PATH entry on a separate line
alias path='printf "%s\n" "${PATH//:/$'\''\n'\''}"'

# Enable aliases to be sudo'ed
alias sudo="sudo "

# Reload the active shell as a login shell
alias reload='exec "${BASH:-$SHELL}" -l'

# List declared aliases / functions
alias aliases="alias | sed 's/^alias //; s/=.*//'"
alias functions="declare -F | awk '{print \$3}' | grep -v '^_'"

# Always enable colored `grep` output
alias grep="grep --color=auto"
alias fgrep="grep -F --color=auto"
alias egrep="grep -E --color=auto"

# File listing (3-tier fallback: eza -> GNU ls/gls -> BSD ls)
if command -v eza >/dev/null 2>&1; then
	alias ls="eza --group-directories-first"
	alias l="eza -l --group-directories-first --git"
	alias la="eza -la --group-directories-first --git"
	alias lsd="eza -lD --group-directories-first --git"
	alias lad="eza -laD --group-directories-first --git"
	alias lt="eza --tree --level=2 --group-directories-first"
	alias ldot="eza -ld .*"
elif [[ "$OSTYPE" != darwin* ]] || command -v gls >/dev/null 2>&1; then
	_ls_cmd="ls"
	[[ "$OSTYPE" == darwin* ]] && _ls_cmd="gls"
	alias ls="${_ls_cmd} --color=auto"
	alias l="${_ls_cmd} -lhF --color=auto --group-directories-first"
	alias la="${_ls_cmd} -lhAF --color=auto --group-directories-first"
	alias lsd="${_ls_cmd} -lhF --color=auto --group-directories-first | grep --color=never '^d'"
	alias lad="${_ls_cmd} -lhAF --color=auto --group-directories-first | grep --color=never '^d'"
	alias ldot="${_ls_cmd} -ld .* --color=auto --group-directories-first"
	unset _ls_cmd
else
	export LSCOLORS='BxGxFxFxCxDxDxCxCxbxbx'
	alias ls="ls -G"
	alias l="ls -lhFG"
	alias la="ls -lhAFG"
	alias lsd="ls -lhFG | grep --color=never '^d'"
	alias lad="ls -lhAFG | grep --color=never '^d'"
	alias ldot="ls -ldG .*"
fi

# Disk usage (on macOS avoid GNU coreutils `gdu`; use `gdu-go` from Homebrew)
if command -v gdu-go >/dev/null 2>&1; then
	alias gfs="gdu-go"
elif [[ "$OSTYPE" != darwin* ]] && command -v gdu >/dev/null 2>&1; then
	alias gfs="gdu"
fi

# Move files to Trash (native macOS /usr/bin/trash; Linux gio/trash-put)
if [[ "$OSTYPE" == darwin* ]] && [[ -x /usr/bin/trash ]]; then
	alias del="/usr/bin/trash"
elif command -v gio >/dev/null 2>&1; then
	alias del="gio trash"
elif command -v trash-put >/dev/null 2>&1; then
	alias del="trash-put"
fi

# Cross-OS clipboard helpers (with pbcopy/pbpaste parity on Linux)
if [[ "$OSTYPE" == darwin* ]]; then
	alias c="tr -d '\n' | pbcopy"
	alias cpwd="pwd | tr -d '\n' | pbcopy"
elif [[ -n "${WAYLAND_DISPLAY:-}" ]] && command -v wl-copy >/dev/null 2>&1; then
	alias pbcopy="wl-copy"
	alias pbpaste="wl-paste"
	alias c="tr -d '\n' | wl-copy"
	alias cpwd="pwd | tr -d '\n' | wl-copy"
elif [[ -n "${DISPLAY:-}" ]] && command -v xclip >/dev/null 2>&1; then
	alias pbcopy="xclip -selection clipboard"
	alias pbpaste="xclip -selection clipboard -o"
	alias c="tr -d '\n' | xclip -selection clipboard"
	alias cpwd="pwd | tr -d '\n' | xclip -selection clipboard"
fi

# Git & TUI shortcuts
alias gst="git status -sb"
alias gmerge="git merge"
alias gfetch="git fetch"
alias gpull="git pull"
alias gpush="git push"
alias gpf="git push --force-with-lease"
alias gadd="git add"
alias gap="git add -p"
alias gbr="git branch"
alias gc="git commit"
alias gcm="git commit -m"
alias gca="git commit --amend --no-edit"
alias gd="git diff"
alias gdst="git diff --staged"
alias gdiff="git diff --no-index"
alias gsw="git switch"
alias grestore="git restore"
alias gunstage="git restore --staged"
alias vdiff="code --diff"
alias zediff="zed --diff"
alias lg="lazygit"
alias lzd="lazydocker"

alias glog1="git log --graph --abbrev-commit --decorate --format=format:'%C(bold brightblue)%h%C(reset) - %C(bold brightgreen)(%ar)%C(reset) %C(white)%s%C(reset) %C(dim white)- %an%C(reset)%C(auto)%d%C(reset)'"
alias glog2="git log --graph --abbrev-commit --decorate --format=format:'%C(bold brightblue)%h%C(reset) - %C(bold brightcyan)%aD%C(reset) %C(bold brightgreen)(%ar)%C(reset)%C(auto)%d%C(reset)%n''          %C(white)%s%C(reset) %C(dim white)- %an%C(reset)'"
alias glog3="git log --graph --abbrev-commit --decorate --format=format:'%C(bold brightblue)%h%C(reset) - %C(bold brightcyan)%aD%C(reset) %C(bold brightgreen)(%ar)%C(reset) %C(white)(committed: %cD)%C(reset) %C(auto)%d%C(reset)%n''          %C(white)%s%C(reset)%n''          %C(dim white)- %an <%ae> %C(reset) %C(dim white)(committer: %cn <%ce>)%C(reset)'"
alias glog="glog1 -10"

alias ghist1="glog1 --all"
alias ghist2="glog2 --all"
alias ghist3="glog3 --all"
alias ghist="ghist1 -10"

# Topgrade update shortcuts
alias up="topgrade"
alias updry="topgrade -n"

# Misc
alias weather='curl -fsSL https://wttr.in'

# macOS-only aliases
if [[ "$OSTYPE" == darwin* ]]; then
	# Homebrew & Topgrade macOS shortcuts
	alias buz="brew uninstall --zap --cask"
	alias bout="brew update && brew outdated"
	alias buses="brew uses --installed"
	alias upcli="topgrade --only brew_formula"
	alias upcask="topgrade --only brew_cask"

	# MacTeX update shortcut
	alias lup="sudo tlmgr update --self --all --reinstall-forcibly-removed"

	# Recursively delete `.DS_Store` files
	alias cleanup="find . -type f -name '*.DS_Store' -ls -delete"

	# Eject all ejectable volumes
	alias ejectall='osascript -e "tell application \"Finder\" to eject (every disk whose ejectable is true)"'

	# Print Command Line Tools version
	alias cltv='pkgutil --pkg-info=com.apple.pkg.CLTools_Executables | grep version'

	# Print sleep and wake log
	alias sleeplog='pmset -g log | grep -e " Sleep  " -e " Wake  "'

	# Kill Google Chrome
	alias killchrome='pkill -x "Google Chrome"'
	alias forcekillchrome='pkill -9 -x "Google Chrome"'
else
	# Linux Topgrade shortcuts
	alias upbin="topgrade --only custom_commands"

	# Kill Google Chrome
	alias killchrome='pkill -x chrome || pkill -x google-chrome'
	alias forcekillchrome='pkill -9 -x chrome || pkill -9 -x google-chrome'
fi
