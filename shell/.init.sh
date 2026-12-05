#!/usr/bin/env bash

# Detect Homebrew prefix without forking `uname`
if [[ -d /opt/homebrew ]]; then
	HOMEBREW_PREFIX=/opt/homebrew
elif [[ -d /home/linuxbrew/.linuxbrew ]]; then
	HOMEBREW_PREFIX=/home/linuxbrew/.linuxbrew
else
	HOMEBREW_PREFIX=/usr/local
fi

# Always initialize PATH, colors (static, 0ms), and exports
for file in "$DOTFILES_DIR"/shell/.{path,colors,exports}.sh; do
	[[ -r "$file" ]] && source "$file"
done
unset file

# Interactive-only setup
if [[ $- == *i* ]]; then
	for file in "$DOTFILES_DIR"/shell/.{palette,functions,aliases}.sh; do
		[[ -r "$file" ]] && source "$file"
	done
	unset file

	# Load LS_COLORS (cached; regenerated automatically when .dircolors.sh changes)
	if command -v dircolors >/dev/null 2>&1 && [[ -r "$DOTFILES_DIR/shell/.dircolors.sh" ]]; then
		_dc_cache="${XDG_CACHE_HOME:-$HOME/.cache}/dot/dircolors.sh"
		if [[ ! -s "$_dc_cache" || "$DOTFILES_DIR/shell/.dircolors.sh" -nt "$_dc_cache" || "$DOTFILES_DIR/shell/.init.sh" -nt "$_dc_cache" ]]; then
			mkdir -p "${_dc_cache%/*}"
			if TERM=xterm-256color dircolors -b "$DOTFILES_DIR/shell/.dircolors.sh" > "${_dc_cache}.tmp" 2>/dev/null; then
				mv -f "${_dc_cache}.tmp" "$_dc_cache"
			else
				rm -f "${_dc_cache}.tmp"
			fi
		fi
		[[ -r "$_dc_cache" ]] && source "$_dc_cache"
		unset _dc_cache
	fi
fi
