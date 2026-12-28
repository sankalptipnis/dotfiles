#!/usr/bin/env bash

# Terminal colour palette: what each of the 16 ANSI colour slots looks like.
#
# The prompt (.colors.sh), LS_COLORS (.dircolors.sh) and most CLI tools only
# pick a slot by number, and the terminal decides the actual colour. Sending
# the palette from here (with the OSC 4 escape code) keeps terminals like
# VS Code and T3 Code aligned with the active `bin/theme` palette automatically.

_load_palette_colors() {
	PALETTE=(
		"#14191e" # 0  black
		"#cc6b64" # 1  red (softened)
		"#5cc97a" # 2  green (softened)
		"#e0d88a" # 3  yellow (pastel)
		"#9f9de7" # 4  blue (softened)
		"#c96fbd" # 5  magenta (pastel)
		"#5ccfd2" # 6  cyan (pastel)
		"#c7c7c7" # 7  white
		"#686868" # 8  bright black
		"#e8918d" # 9  bright red (lighter salmon)
		"#58e790" # 10 bright green
		"#f7f297" # 11 bright yellow (pastel)
		"#a7abf2" # 12 bright blue
		"#e591e5" # 13 bright magenta (pastel)
		"#85f3f5" # 14 bright cyan (pastel)
		"#ffffff" # 15 bright white
	)

	local f="${XDG_CONFIG_HOME:-$HOME/.config}/dot/palette.sh"
	if [[ -f "$f" && ! -L "$f" && -O "$f" ]]; then
		local mode=''
		if [[ "${OSTYPE:-}" == darwin* ]]; then
			mode="$(stat -f '%Lp' "$f" 2> /dev/null)" || mode=''
		else
			mode="$(stat -c '%a' "$f" 2> /dev/null)" || mode=''
		fi
		if [[ "$mode" =~ ^[0-7]+$ ]] && (( (8#$mode & 8#002) == 0 )); then
			local -a _fallback=("${PALETTE[@]}")
			# shellcheck source=/dev/null
			source "$f" 2> /dev/null || PALETTE=("${_fallback[@]}")
			if (( ${#PALETTE[@]} != 16 )); then
				PALETTE=("${_fallback[@]}")
			fi
		fi
	fi
}

# Send the palette to the terminal. Run it by hand if an app resets its
# colours (T3 Code does when you switch themes).
apply_palette() {
	_load_palette_colors
	local seq='' i=0 hex
	for hex in "${PALETTE[@]}"; do
		seq+=$'\e]4;'"${i};${hex}"$'\a'
		i=$((i + 1))
	done
	# Write straight to /dev/tty so escape sequences never pollute piped output.
	{ printf '%s' "$seq" > /dev/tty; } 2> /dev/null
}

_DOT_THEME_GEN=""

_dot_read_theme_gen() {
	local gf="${XDG_STATE_HOME:-$HOME/.local/state}/dot/theme.gen"
	if [[ -r "$gf" ]]; then
		IFS= read -r _DOT_THEME_GEN_NEXT < "$gf" 2> /dev/null || _DOT_THEME_GEN_NEXT=""
	else
		_DOT_THEME_GEN_NEXT=""
	fi
}

_dot_sync_starship_config() {
	local sf="${XDG_CONFIG_HOME:-$HOME/.config}/dot/starship.toml"
	if [[ -f "$sf" && ! -L "$sf" && -O "$sf" ]]; then
		export STARSHIP_CONFIG="$sf"
	elif [[ "${STARSHIP_CONFIG:-}" == "$sf" ]]; then
		unset STARSHIP_CONFIG
	fi
}

_dot_sync_dircolors() {
	local df="${XDG_CONFIG_HOME:-$HOME/.config}/dot/dircolors.sh"
	if [[ -f "$df" && ! -L "$df" && -O "$df" ]]; then
		local mode=''
		if [[ "${OSTYPE:-}" == darwin* ]]; then
			mode="$(stat -f '%Lp' "$df" 2> /dev/null)" || mode=''
		else
			mode="$(stat -c '%a' "$df" 2> /dev/null)" || mode=''
		fi
		if [[ "$mode" =~ ^[0-7]+$ ]] && (( (8#$mode & 8#002) == 0 )); then
			# shellcheck source=/dev/null
			source "$df" 2> /dev/null && return 0
		fi
	fi
	return 1
}

# Fork-free PROMPT_COMMAND check (<0.2 ms): re-applies OSC 4 and LS_COLORS whenever
# `bin/theme` bumps ~/.local/state/dot/theme.gen so open tabs stay synced.
# Must preserve `$?` so Starship's error_symbol sees the user's real exit status.
_dot_sync_palette_if_stale() {
	local rc=$?
	_dot_sync_starship_config
	local _DOT_THEME_GEN_NEXT=""
	_dot_read_theme_gen
	if [[ -n "$_DOT_THEME_GEN_NEXT" && "$_DOT_THEME_GEN_NEXT" != "$_DOT_THEME_GEN" ]]; then
		_DOT_THEME_GEN="$_DOT_THEME_GEN_NEXT"
		apply_palette
		_dot_sync_dircolors || true
	fi
	return "$rc"
}

_dot_sync_shell_if_stale() {
	local rc=$?
	_dot_sync_starship_config
	local _DOT_THEME_GEN_NEXT=""
	_dot_read_theme_gen
	if [[ -n "$_DOT_THEME_GEN_NEXT" && "$_DOT_THEME_GEN_NEXT" != "$_DOT_THEME_GEN" ]]; then
		_DOT_THEME_GEN="$_DOT_THEME_GEN_NEXT"
		_dot_sync_dircolors || true
	fi
	return "$rc"
}

# Always point Starship at the palette-synced config in interactive shells (including Ghostty)
# when ~/.config/dot/starship.toml exists, and keep it + LS_COLORS synced across prompts.
if [[ $- == *i* ]]; then
	_dot_sync_starship_config
fi

# Only emit OSC 4 in local interactive shells with a truecolor-capable terminal.
# Skip Ghostty (sets its own palette natively), SSH sessions (avoid repainting
# the client's terminal), multiplexers, and the Linux console.
_dot_osc_ok=0
if [[ $- == *i* && "${TERM_PROGRAM:-}" != "ghostty" && -z "${SSH_CONNECTION:-}" && -z "${TMUX:-}" && -z "${STY:-}" ]] && { : > /dev/tty; } 2> /dev/null; then
	case "${TERM:-}" in
		dumb|linux|screen*|tmux*) ;;
		*) _dot_osc_ok=1 ;;
	esac
fi

if (( _dot_osc_ok )); then
	_DOT_THEME_GEN_NEXT=""
	_dot_read_theme_gen
	_DOT_THEME_GEN="$_DOT_THEME_GEN_NEXT"
	unset _DOT_THEME_GEN_NEXT
	apply_palette
	if [[ -n "${BASH_VERSION:-}" && "${PROMPT_COMMAND:-}" != *_dot_sync_palette_if_stale* ]]; then
		PROMPT_COMMAND="_dot_sync_palette_if_stale${PROMPT_COMMAND:+; ${PROMPT_COMMAND}}"
	fi
elif [[ $- == *i* && -n "${BASH_VERSION:-}" ]]; then
	_DOT_THEME_GEN_NEXT=""
	_dot_read_theme_gen
	_DOT_THEME_GEN="$_DOT_THEME_GEN_NEXT"
	unset _DOT_THEME_GEN_NEXT
	if [[ "${PROMPT_COMMAND:-}" != *_dot_sync_shell_if_stale* && "${PROMPT_COMMAND:-}" != *_dot_sync_palette_if_stale* ]]; then
		PROMPT_COMMAND="_dot_sync_shell_if_stale${PROMPT_COMMAND:+; ${PROMPT_COMMAND}}"
	fi
fi
unset _dot_osc_ok
