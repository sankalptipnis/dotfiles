#!/usr/bin/env bash

# Detect Homebrew prefix only if `brew` is actually installed (avoids bogus vars on Ubuntu)
if [[ -x /opt/homebrew/bin/brew ]]; then
	HOMEBREW_PREFIX=/opt/homebrew
elif [[ -x /home/linuxbrew/.linuxbrew/bin/brew ]]; then
	HOMEBREW_PREFIX=/home/linuxbrew/.linuxbrew
elif [[ -x /usr/local/bin/brew ]]; then
	HOMEBREW_PREFIX=/usr/local
else
	HOMEBREW_PREFIX=""
fi

# Always initialize PATH, colors (static, 0ms), and exports
for file in "$DOTFILES_DIR"/shell/.{path,colors,exports}.sh; do
	[[ -r "$file" ]] && source "$file"
done
unset file

# Interactive-only setup (load aliases before functions so helpers like `cdls` see `la`)
if [[ $- == *i* ]]; then
	for file in "$DOTFILES_DIR"/shell/.{palette,aliases,functions}.sh; do
		[[ -r "$file" ]] && source "$file"
	done
	unset file

	# Load LS_COLORS: prefer bin/theme-generated ~/.config/dot/dircolors.sh when present,
	# falling back cleanly to gdircolors/dircolors on tracked shell/.dircolors.
	_dot_dc="${XDG_CONFIG_HOME:-$HOME/.config}/dot/dircolors.sh"
	if [[ -f "$_dot_dc" && ! -L "$_dot_dc" && -O "$_dot_dc" ]]; then
		# shellcheck source=/dev/null
		source "$_dot_dc" 2>/dev/null
	else
		_dc_bin=""
		if command -v gdircolors >/dev/null 2>&1; then
			_dc_bin="gdircolors"
		elif command -v dircolors >/dev/null 2>&1; then
			_dc_bin="dircolors"
		fi
		if [[ -n "$_dc_bin" && -r "$DOTFILES_DIR/shell/.dircolors" ]]; then
			_dc_cache="${XDG_CACHE_HOME:-$HOME/.cache}/dot/dircolors.sh"
			if [[ ! -s "$_dc_cache" || "$DOTFILES_DIR/shell/.dircolors" -nt "$_dc_cache" || "$DOTFILES_DIR/shell/.init.sh" -nt "$_dc_cache" ]]; then
				mkdir -p "${_dc_cache%/*}"
				if TERM=xterm-256color "$_dc_bin" -b "$DOTFILES_DIR/shell/.dircolors" > "${_dc_cache}.tmp.$$" 2>/dev/null; then
					mv -f "${_dc_cache}.tmp.$$" "$_dc_cache"
				else
					rm -f "${_dc_cache}.tmp.$$"
				fi
			fi
			[[ -r "$_dc_cache" ]] && source "$_dc_cache"
			unset _dc_cache
		fi
		unset _dc_bin
	fi
	unset _dot_dc
fi
