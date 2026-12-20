#!/usr/bin/env bash

# Kill Google Chrome (cross-OS)
killchrome() {
	if [[ "$OSTYPE" == darwin* ]]; then
		pkill -x "Google Chrome"
	else
		pkill -x chrome || pkill -x google-chrome
	fi
}

forcekillchrome() {
	if [[ "$OSTYPE" == darwin* ]]; then
		pkill -9 -x "Google Chrome"
	else
		pkill -9 -x chrome || pkill -9 -x google-chrome
	fi
}

# Merge PDFs via poppler `pdfunite`: mergepdf output.pdf input1.pdf [input2.pdf ...]
mergepdf() {
	if [[ $# -lt 2 ]]; then
		echo "Usage: mergepdf <output.pdf> <input1.pdf> [input2.pdf ...]" >&2
		return 1
	fi
	pdfunite "${@:2}" "$1"
}

# Create a new directory and enter it
mkd() {
	mkdir -p "$1" && cd "$1" || return
}

# Show directory contents when moving into it
cdls() {
	cd "$1" || return
	la
}

# Open current directory (or given paths) in Sublime Text
s() {
	if [[ $# -eq 0 ]]; then
		subl .
	else
		subl "$@"
	fi
}

# Open current directory (or given paths) in VS Code
v() {
	if [[ $# -eq 0 ]]; then
		code .
	else
		code "$@"
	fi
}

# Open current directory (or given paths) in Zed (named `ze` to avoid colliding with zoxide `z`)
ze() {
	if [[ $# -eq 0 ]]; then
		zed .
	else
		zed "$@"
	fi
}

# Open current directory (or given paths) in Finder / default file manager (cross-OS)
o() {
	if [[ "$OSTYPE" == darwin* ]]; then
		if [[ $# -eq 0 ]]; then
			open .
		else
			open "$@"
		fi
	else
		local target
		if [[ $# -eq 0 ]]; then
			nohup xdg-open . >/dev/null 2>&1 &
		else
			for target in "$@"; do
				nohup xdg-open "$target" >/dev/null 2>&1 &
			done
		fi
	fi
}

# Official Yazi shell wrapper: `q` exits and cd's into last visited dir (`Q` keeps old dir)
y() {
	local tmp cwd rc=0
	tmp="$(mktemp -t "yazi-cwd.XXXXXX")" || return 1
	yazi "$@" --cwd-file="$tmp" || rc=$?
	if cwd="$(command cat -- "$tmp" 2>/dev/null)" && [[ -n "$cwd" && "$cwd" != "$PWD" ]]; then
		builtin cd -- "$cwd" || true
	fi
	rm -f -- "$tmp"
	return "$rc"
}

# Fetch a per-project .gitignore template from gitignore.io (e.g. `gi tex > .gitignore`)
gi() {
	if [[ $# -eq 0 ]]; then
		echo "Usage: gi <template[,template...]>  (e.g. gi tex,python > .gitignore)" >&2
		return 1
	fi
	local joined
	joined="$(IFS=,; echo "$*")"
	curl -fsSL "https://www.toptal.com/developers/gitignore/api/${joined}"
}

# Cross-OS desktop notification (e.g. `./build.sh; notify "Build done"`)
notify() {
	local msg="${1:-Done}"
	local title="${2:-Terminal}"
	if [[ "$OSTYPE" == darwin* ]] && command -v terminal-notifier >/dev/null 2>&1; then
		terminal-notifier -title "$title" -message "$msg"
	elif command -v notify-send >/dev/null 2>&1; then
		notify-send "$title" "$msg"
	else
		printf '\a'
	fi
}

# Shorthand for `tree` with hidden files, color, dirs first, piped to `less`
tre() {
	if [[ "$1" == "-d" ]]; then
		tree -aC -I '.git|node_modules|bower_components' -L "$2" --dirsfirst "${@:3}" | less -FRNX
	else
		tree -aC -I '.git|node_modules|bower_components' --dirsfirst "$@" | less -FRNX
	fi
}

# Rename terminal tab
renametab() {
	printf '\033]0;%s\007' "$1"
}

# Use Git's colored diff (with delta) outside a repo without shadowing `diff`
if command -v git >/dev/null 2>&1; then
	gdiff() {
		git diff --no-index "$@"
	}
fi

# macOS-only helpers
if [[ "$OSTYPE" == darwin* ]]; then
	# Change working directory to the top-most Finder window location
	cdf() {
		local dir
		dir="$(osascript -e 'tell app "Finder" to POSIX path of (insertion location as alias)')" || return
		cd "$dir" || return
	}

	# Empty the Trash via Finder
	emptytrash() {
		if osascript -e 'tell application "Finder" to empty trash'; then
			echo "Successfully emptied the Trash"
		else
			echo "Failed to empty the Trash" >&2
			return 1
		fi
	}

	# Open a man page as a PDF in Preview (macOS 14+ compatible)
	manp() {
		local page
		page="$(man -w "$1" 2>/dev/null)" || { echo "No manual entry for $1" >&2; return 1; }
		mandoc -T pdf "$page" | open -f -a Preview
	}

	# Get Bundle ID of an app (useful for duti & defaults)
	bundleid() {
		osascript -e "id of app \"$1\""
	}
fi

# Print configured LS_COLORS
colors() {
	local ls_color color ext
	local -a ls_colors_array
	IFS=: read -ra ls_colors_array <<< "$LS_COLORS"
	for ls_color in "${ls_colors_array[@]}"; do
		[[ -z "$ls_color" ]] && continue
		color="${ls_color##*=}"
		ext="${ls_color%%=*}"
		printf '\033[%sm%s\033[0m\n' "$color" "$ext"
	done
	echo
}

# Print all xterm 256 foreground colors
colors256() {
	local bold color i j
	for bold in 0 1; do
		for color in {0..15}; do
			printf "\e[${bold};38;5;%sm  %3s  \e[0m" "$color" "$color"
			(( color % 8 == 7 )) && echo
		done
		echo
		for i in {0..5}; do for j in {16..33}; do
			color=$((j + 36*i))
			printf "\e[${bold};38;5;%sm  %3s  \e[0m" "$color" "$color"
			(( color % 18 == 15 )) && echo
		done; done
		echo
		for i in {0..5}; do for j in {34..51}; do
			color=$((j + 36*i))
			printf "\e[${bold};38;5;%sm  %3s  \e[0m" "$color" "$color"
			(( color % 18 == 15 )) && echo
		done; done
		echo
		for color in {232..255}; do
			printf "\e[${bold};38;5;%sm  %3s  \e[0m" "$color" "$color"
			(( color % 8 == 7 )) && echo
		done
		echo
	done
}

# Print all xterm 256 background colors
colors256b() {
	local color i j
	for color in {0..15}; do
		printf "\e[48;5;%sm  %3s  \e[0m" "$color" "$color"
		(( color % 8 == 7 )) && echo
	done
	echo
	for i in {0..5}; do for j in {16..33}; do
		color=$((j + 36*i))
		printf "\e[48;5;%sm  %3s  \e[0m" "$color" "$color"
		(( color % 18 == 15 )) && echo
	done; done
	echo
	for i in {0..5}; do for j in {34..51}; do
		color=$((j + 36*i))
		printf "\e[48;5;%sm  %3s  \e[0m" "$color" "$color"
		(( color % 18 == 15 )) && echo
	done; done
	echo
	for color in {232..255}; do
		printf "\e[48;5;%sm  %3s  \e[0m" "$color" "$color"
		(( color % 8 == 7 )) && echo
	done
}

# Print all ANSI color combinations
allcolors() {
	local colour background bold
	for colour in 3{0..7} 9{0..7}; do
		for background in 4{0..7} 10{0..7}; do
			for bold in 0 1 2; do
				printf "%s;%s;%s \e[%s;%s;%smSubdermatoglyphic text\e[0m\n\n" \
					"$bold" "$colour" "$background" "$bold" "$colour" "$background"
			done
		done
	done
}
