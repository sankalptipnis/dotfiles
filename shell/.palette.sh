#!/usr/bin/env bash

# Terminal colour palette: what each of the 16 ANSI colour slots looks like.
#
# The prompt (.colors.sh), LS_COLORS (.dircolors.sh) and most CLI tools only
# pick a slot by number, and the terminal decides the actual colour. Sending
# the palette from here (with the OSC 4 escape code) makes every terminal that
# supports it look the same (iTerm, VS Code, T3 Code, ...) without setting the
# palette up in each app.
#
# Values taken from the iTerm "Default Login Shell" profile.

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
	"#8ee19d" # 10 bright green (pastel)
	"#f7f297" # 11 bright yellow (pastel)
	"#bfc2f7" # 12 bright blue (lighter)
	"#e591e5" # 13 bright magenta (pastel)
	"#85f3f5" # 14 bright cyan (pastel)
	"#ffffff" # 15 bright white
)

# Send the palette to the terminal. Run it by hand if an app resets its
# colours (T3 Code does when you switch themes).
apply_palette() {
	local seq='' i=0 hex
	for hex in "${PALETTE[@]}"; do
		seq+=$'\e]4;'"${i};${hex}"$'\a'
		i=$((i + 1))
	done
	# Write straight to the terminal, so the codes never end up in piped
	# output or trip powerlevel10k's instant prompt check in zsh.
	{ printf '%s' "$seq" > /dev/tty; } 2> /dev/null
}

# Only in interactive shells with a terminal. tmux and screen would need the
# codes wrapped, and the Linux console uses different ones, so skip those.
if [[ $- == *i* ]] && { : > /dev/tty; } 2> /dev/null; then
	case "$TERM" in
		dumb|linux|screen*|tmux*) ;;
		*) apply_palette ;;
	esac
fi
