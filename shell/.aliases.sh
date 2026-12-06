#!/usr/bin/env bash

# Navigation
alias ..="cd .."
alias ...="cd ../.."
alias ....="cd ../../.."
alias .....="cd ../../../.."

# Directory shortcuts
alias dl="cd ~/Downloads"
alias dt="cd ~/Desktop"
alias drive="cd ~/Drive"
alias notes="cd ~/Drive/Notes"
alias cdot='cd "$DOTFILES_DIR"'
alias vdot='code "$DOTFILES_DIR"'

# Print each PATH entry on a separate line
alias path='printf "%s\n" "${PATH//:/$'\''\n'\''}"'

# Enable aliases to be sudo'ed
alias sudo="sudo "

# Reload the shell as a login shell
alias reload='exec "$SHELL" -l'

# List declared aliases / functions
alias aliases="alias | sed 's/^alias //; s/=.*//'"
alias functions="declare -F | awk '{print \$3}' | grep -v '^_'"

# Always enable colored `grep` output
alias grep="grep --color=auto"
alias fgrep="grep -F --color=auto"
alias egrep="grep -E --color=auto"

# Detect which `ls` flavor is in use without forking `ls`
if [[ "$OSTYPE" != darwin* || ":$PATH:" == *"/coreutils/libexec/gnubin:"* ]]; then # GNU `ls`
	_ls_color_flag="--color=auto"
	_ls_group_flag="--group-directories-first"
else # BSD `ls`
	_ls_color_flag="-G"
	_ls_group_flag=""
	export LSCOLORS='BxGxFxFxCxDxDxCxCxbxbx'
fi

alias ls="ls ${_ls_color_flag}"
alias l="ls -lhF ${_ls_group_flag}"
alias la="ls -lhAF ${_ls_group_flag}"
alias lsd="ls -lhF ${_ls_group_flag} | grep --color=never '^d'"
alias lad="ls -lhAF ${_ls_group_flag} | grep --color=never '^d'"
alias ldot="ls -ld .* ${_ls_group_flag}"
unset _ls_color_flag _ls_group_flag

# Disk usage
if command -v gdu-go >/dev/null 2>&1; then
	alias gfs="gdu-go"
elif command -v gdu >/dev/null 2>&1; then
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

# Cross-OS clipboard helpers
if [[ "$OSTYPE" == darwin* ]]; then
	alias c="tr -d '\n' | pbcopy"
	alias cpwd="pwd | tr -d '\n' | pbcopy"
elif [[ -n "${WAYLAND_DISPLAY:-}" ]] && command -v wl-copy >/dev/null 2>&1; then
	alias c="tr -d '\n' | wl-copy"
	alias cpwd="pwd | tr -d '\n' | wl-copy"
elif command -v xclip >/dev/null 2>&1; then
	alias c="tr -d '\n' | xclip -selection clipboard"
	alias cpwd="pwd | tr -d '\n' | xclip -selection clipboard"
fi

# Git shortcuts
alias gst="git status"
alias gmerge="git merge"
alias gfetch="git fetch"
alias gpull="git pull"
alias gpush="git push"
alias gadd="git add"
alias gbr="git branch"
alias gc="git commit -m"
alias gd="git diff"
alias gdst="git diff --staged"
alias gco="git checkout"
alias grestore="git restore"
alias gunstage="git restore --staged"
alias vdiff="code --diff"

alias glog1="git log --graph --abbrev-commit --decorate --format=format:'%C(bold brightblue)%h%C(reset) - %C(bold brightgreen)(%ar)%C(reset) %C(white)%s%C(reset) %C(dim white)- %an%C(reset)%C(auto)%d%C(reset)'"
alias glog2="git log --graph --abbrev-commit --decorate --format=format:'%C(bold brightblue)%h%C(reset) - %C(bold brightcyan)%aD%C(reset) %C(bold brightgreen)(%ar)%C(reset)%C(auto)%d%C(reset)%n''          %C(white)%s%C(reset) %C(dim white)- %an%C(reset)'"
alias glog3="git log --graph --abbrev-commit --decorate --format=format:'%C(bold brightblue)%h%C(reset) - %C(bold brightcyan)%aD%C(reset) %C(bold brightgreen)(%ar)%C(reset) %C(white)(committed: %cD)%C(reset) %C(auto)%d%C(reset)%n''          %C(white)%s%C(reset)%n''          %C(dim white)- %an <%ae> %C(reset) %C(dim white)(committer: %cn <%ce>)%C(reset)'"
alias glog="glog1 -10"

alias ghist1="glog1 --all"
alias ghist2="glog2 --all"
alias ghist3="glog3 --all"
alias ghist="ghist1 -10"

# Misc
alias weather='curl wttr.in/London'

# macOS-only aliases
if [[ "$OSTYPE" == darwin* ]]; then
	# Homebrew shortcuts
	alias buz="brew uninstall --zap --cask"
	alias bout="brew update && brew outdated"
	alias bup="brew update && brew upgrade --formula && brew cleanup"
	alias bdeps="brew deps --tree"
	alias buses="brew uses --installed"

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
fi
