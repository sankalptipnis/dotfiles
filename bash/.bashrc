#!/usr/bin/env bash

# Define dotfiles directory
export DOTFILES_DIR="${DOTFILES_DIR:-$HOME/dotfiles}"

# Initialize shared PATH, colors, exports, and (if interactive) aliases/functions
[[ -r "$DOTFILES_DIR/shell/.init.sh" ]] && source "$DOTFILES_DIR/shell/.init.sh"

# Stop here for non-interactive shells
[[ $- != *i* ]] && return

# Load history settings
[[ -r "$DOTFILES_DIR/bash/.bash_hist.bash" ]] && source "$DOTFILES_DIR/bash/.bash_hist.bash"

# Add tab completion for Bash commands (macOS Homebrew or Ubuntu system)
if [[ -n "${HOMEBREW_PREFIX:-}" && -r "$HOMEBREW_PREFIX/etc/profile.d/bash_completion.sh" ]]; then
	source "$HOMEBREW_PREFIX/etc/profile.d/bash_completion.sh"
elif [[ -r /usr/share/bash-completion/bash_completion ]]; then
	source /usr/share/bash-completion/bash_completion
fi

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

# Shell options
shopt -s nocaseglob
shopt -s histappend
shopt -s cdspell
shopt -s checkwinsize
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

# Initialize Starship prompt (cached; fallback clean PS1 if not yet installed)
if _starship_bin="$(command -v starship)"; then
	_source_cached_init starship "$_starship_bin" init bash --print-full-init
else
	PS1="\n\[${BOLD}${BRIGHTBLUE}\]\u\[${BRIGHTWHITE}\] in \[${BRIGHTGREEN}\]\w\n\[${BRIGHTWHITE}\]\$ \[${RESET}\]"
fi
unset _starship_bin

# Initialize direnv (cached)
if _direnv_bin="$(command -v direnv)"; then
	_source_cached_init direnv "$_direnv_bin" hook bash
fi
unset _direnv_bin

# Initialize Zoxide (cached)
if _zoxide_bin="$(command -v zoxide)"; then
	_source_cached_init zoxide "$_zoxide_bin" init bash
fi
unset _zoxide_bin

# Initialize fzf (native `fzf --bash`, cached)
if _fzf_bin="$(command -v fzf)"; then
	_source_cached_init fzf "$_fzf_bin" --bash

	# Register fzf completion for custom file/dir helper functions
	_fzf_setup_completion path s v o subl ze zed
	_fzf_setup_completion dir cdls

	# Depth-ordered completion (top-level files & dirs first, then depth 2, then 3+)
	if command -v fd >/dev/null 2>&1 || command -v fdfind >/dev/null 2>&1; then
		_fzf_fd_depth() {
			local dir="$1"; shift
			local fd_cmd="fd"
			command -v fd >/dev/null 2>&1 || fd_cmd="fdfind"
			local common=(--hidden --follow --exclude .git "$@")
			if [[ "$dir" == "." ]]; then
				"$fd_cmd" --exact-depth 1 "${common[@]}" --strip-cwd-prefix
				"$fd_cmd" --exact-depth 2 "${common[@]}" --strip-cwd-prefix
				"$fd_cmd" --min-depth 3   "${common[@]}" --strip-cwd-prefix
			else
				"$fd_cmd" --exact-depth 1 "${common[@]}" . "$dir"
				"$fd_cmd" --exact-depth 2 "${common[@]}" . "$dir"
				"$fd_cmd" --min-depth 3   "${common[@]}" . "$dir"
			fi
		}
		_fzf_compgen_path() { _fzf_fd_depth "$1"; }
		_fzf_compgen_dir()  { _fzf_fd_depth "$1" --type d; }
	fi

	# Context-aware previews for ,<Tab> completion
	_fzf_comprun() {
		local command="$1"
		shift
		local _bat="bat"
		command -v bat >/dev/null 2>&1 || _bat="batcat"
		case "$command" in
			cd|cdls|rmdir)
				fzf --preview 'if command -v eza >/dev/null 2>&1; then eza --tree --level=2 --color=always --group-directories-first {} | head -200; elif command -v tree >/dev/null 2>&1; then tree -C -L 2 {} | head -200; else ls -la {}; fi' --preview-window=right:50% "$@" ;;
			export|unset)
				fzf --preview "eval 'echo \$'{}" "$@" ;;
			ssh)
				fzf --preview "ssh -G {} 2>/dev/null | grep -E '^(hostname|user|port|proxyjump|identityfile) '" --preview-window=right:50% "$@" ;;
			kill)
				fzf "$@" ;;
			*)
				fzf --preview "if [ -d {} ]; then if command -v eza >/dev/null 2>&1; then eza -la --color=always --group-directories-first {}; else ls -la {}; fi; elif command -v $_bat >/dev/null 2>&1; then $_bat --color=always --style=numbers --line-range :200 {}; else head -n 200 {}; fi" --preview-window=right:50% "$@" ;;
		esac
	}
fi
unset _fzf_bin _dot_cache_dir
unset -f _source_cached_init

# Machine-local overrides (untracked in Git)
[[ -r "$HOME/.bashrc.local" ]] && source "$HOME/.bashrc.local"
