#!/usr/bin/env bash

# Prepend directory (if it exists) to PATH while keeping PATH deduplicated (pure shell, no awk fork)
prepend-path() {
	[[ -d "$1" ]] || return 0
	case ":$PATH:" in
		*":$1:"*)
			PATH="${PATH//:$1:/:}"
			PATH="${PATH#"$1:"}"
			PATH="${PATH%":$1"}"
			;;
	esac
	PATH="$1${PATH:+:$PATH}"
}

# Add /usr/local/bin and $HOME/.local/bin
prepend-path "/usr/local/bin"
prepend-path "$HOME/.local/bin"

# Static Homebrew environment (avoids `brew shellenv` subprocess fork on every shell start)
if [[ -d "$HOMEBREW_PREFIX/bin" ]]; then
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

# Add GNU utils (macOS Homebrew gnubin)
for d in "$HOMEBREW_PREFIX"/opt/*/libexec/gnubin; do
	[[ -d "$d" ]] && prepend-path "$d"
done
unset d

# Make own utilities available
prepend-path "$DOTFILES_DIR/bin"

export PATH
