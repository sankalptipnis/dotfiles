#!/usr/bin/env bash

# Define dotfiles directory
export DOTFILES_DIR="${DOTFILES_DIR:-$HOME/dotfiles}"

# Initialize shared PATH, colors, exports, and (if interactive) aliases/functions
[[ -r "$DOTFILES_DIR/shell/.init.sh" ]] && source "$DOTFILES_DIR/shell/.init.sh"

# Stop here for non-interactive shells
[[ $- != *i* ]] && return

# Load history settings and fast prompt
[[ -r "$DOTFILES_DIR/bash/.bash_hist.bash" ]] && source "$DOTFILES_DIR/bash/.bash_hist.bash"
[[ -r "$DOTFILES_DIR/bash/.bash_prompt.bash" ]] && source "$DOTFILES_DIR/bash/.bash_prompt.bash"

# Add tab completion for Bash commands
[[ -r "$HOMEBREW_PREFIX/etc/profile.d/bash_completion.sh" ]] && source "$HOMEBREW_PREFIX/etc/profile.d/bash_completion.sh"

# Add tab completion for SSH hostnames based on ~/.ssh/config{,.local}, ignoring wildcards (pure Bash, no forks)
_ssh_hosts=""
for _ssh_cfg in "$HOME/.ssh/config" "$HOME/.ssh/config.local"; do
	[[ -r "$_ssh_cfg" ]] || continue
	while read -r _kw _rest; do
		if [[ "$_kw" == "Host" ]]; then
			for _h in $_rest; do
				[[ "$_h" != *[\*\?]* ]] && _ssh_hosts+=" $_h"
			done
		fi
	done < "$_ssh_cfg"
done
[[ -n "$_ssh_hosts" ]] && complete -o "default" -o "nospace" -W "$_ssh_hosts" scp sftp ssh
unset _ssh_hosts _ssh_cfg _kw _rest _h

# Case-insensitive globbing (used in pathname expansion)
shopt -s nocaseglob

# Append to the Bash history file, rather than overwriting it
shopt -s histappend

# Autocorrect typos in path names when using `cd`
shopt -s cdspell

# Enable Bash 4+ features when possible:
# * `autocd`, e.g. `**/qux` will enter `./foo/bar/baz/qux`
# * Recursive globbing, e.g. `echo **/*.txt`
for option in autocd globstar; do
	shopt -s "$option" 2>/dev/null
done
unset option

# Cached init helper: regenerates cache only when the tool binary is newer
_dot_cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}/dot"
_source_cached_init() {
	local name="$1" bin="$2"
	shift 2
	local cache="$_dot_cache_dir/${name}.bash"
	if [[ ! -r "$cache" || "$bin" -nt "$cache" ]]; then
		mkdir -p "$_dot_cache_dir"
		if "$bin" "$@" > "${cache}.tmp" 2>/dev/null; then
			mv -f "${cache}.tmp" "$cache"
		else
			rm -f "${cache}.tmp"
			return 1
		fi
	fi
	source "$cache"
}

# Initialize Zoxide (cached)
if _zoxide_bin="$(command -v zoxide)"; then
	_source_cached_init zoxide "$_zoxide_bin" init bash
fi
unset _zoxide_bin

# Initialize fzf (native `fzf --bash`, cached — replaces slow fzf/.fzf.bash + fzf-obc)
if _fzf_bin="$(command -v fzf)"; then
	_source_cached_init fzf "$_fzf_bin" --bash

	# Register fzf **<Tab> completion for custom file/dir helper functions
	_fzf_setup_completion path s v o subl
	_fzf_setup_completion dir cdls

	# Context-aware previews for **<Tab> completion (FZF_CTRL_T_OPTS only applies to Ctrl-T)
	_fzf_comprun() {
		local command="$1"
		shift
		local _bat="bat"
		command -v bat >/dev/null 2>&1 || _bat="batcat"
		case "$command" in
			cd|cdls|rmdir)
				fzf --preview 'if command -v tree >/dev/null 2>&1; then tree -C -L 2 {} | head -200; else ls -la --color=always {}; fi' --preview-window=right:50% "$@" ;;
			export|unset)
				fzf --preview "eval 'echo \$'{}" "$@" ;;
			ssh)
				fzf --preview "ssh -G {} 2>/dev/null | grep -E '^(hostname|user|port|proxyjump|identityfile) '" --preview-window=right:50% "$@" ;;
			kill)
				fzf "$@" ;;
			*)
				fzf --preview "if [ -d {} ]; then ls -la --color=always {}; elif command -v $_bat >/dev/null 2>&1; then $_bat --color=always --style=numbers --line-range :200 {}; else head -n 200 {}; fi" --preview-window=right:50% "$@" ;;
		esac
	}
fi
unset _fzf_bin _dot_cache_dir
unset -f _source_cached_init
