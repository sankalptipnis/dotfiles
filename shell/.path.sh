#!/usr/bin/env bash

# Prepend directory (if it exists) to PATH while removing any existing duplicates
prepend-path() {
	[[ -d "$1" ]] || return 0
	local p=":${PATH}:"
	while [[ "$p" == *":$1:"* ]]; do
		p="${p//:"$1":/:}"
	done
	p="${p#:}"
	p="${p%:}"
	PATH="$1${p:+:$p}"
}

# Standard local and TeX paths
prepend-path "/usr/local/bin"
prepend-path "/Library/TeX/texbin"

# Static Homebrew environment (avoids `brew shellenv` subprocess fork on every shell start)
if [[ -n "${HOMEBREW_PREFIX:-}" && -x "$HOMEBREW_PREFIX/bin/brew" ]]; then
	export HOMEBREW_PREFIX
	export HOMEBREW_CELLAR="$HOMEBREW_PREFIX/Cellar"
	export HOMEBREW_REPOSITORY="$HOMEBREW_PREFIX"
	[[ -d "$HOMEBREW_PREFIX/Homebrew" ]] && export HOMEBREW_REPOSITORY="$HOMEBREW_PREFIX/Homebrew"
	case ":${INFOPATH:-}:" in
		*":$HOMEBREW_PREFIX/share/info:"*) ;;
		*) export INFOPATH="$HOMEBREW_PREFIX/share/info:${INFOPATH:-}" ;;
	esac
	prepend-path "$HOMEBREW_PREFIX/sbin"
	prepend-path "$HOMEBREW_PREFIX/bin"
fi

# Dotfiles helpers and user-local binaries (~/.local/bin takes top priority on both OSes)
prepend-path "$DOTFILES_DIR/bin"
prepend-path "$HOME/.local/bin"

export PATH
