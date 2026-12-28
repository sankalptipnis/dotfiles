#!/usr/bin/env bash

# Resolve dotfiles directory from symlinked .bashrc (falls back to $HOME/dotfiles)
if [[ -z "${DOTFILES_DIR:-}" ]]; then
	_bashrc_src="${BASH_SOURCE[0]}"
	while [[ -L "$_bashrc_src" ]]; do
		_bashrc_dir="$(cd -P "$(dirname "$_bashrc_src")" && pwd)"
		_bashrc_src="$(readlink "$_bashrc_src")"
		[[ "$_bashrc_src" != /* ]] && _bashrc_src="$_bashrc_dir/$_bashrc_src"
	done
	_dotfiles_candidate="$(cd -P "$(dirname "$_bashrc_src")/.." && pwd)"
	if [[ -r "$_dotfiles_candidate/shell/.init.sh" ]]; then
		export DOTFILES_DIR="$_dotfiles_candidate"
	else
		export DOTFILES_DIR="$HOME/dotfiles"
	fi
	unset _bashrc_src _bashrc_dir _dotfiles_candidate
fi

# Initialize shared PATH, colors, exports, and (if interactive) aliases/functions
[[ -r "$DOTFILES_DIR/shell/.init.sh" ]] && source "$DOTFILES_DIR/shell/.init.sh"

# Stop here for non-interactive shells
[[ $- != *i* ]] && return

# Load history settings
[[ -r "$DOTFILES_DIR/bash/.bash_hist.bash" ]] && source "$DOTFILES_DIR/bash/.bash_hist.bash"

_dot_cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}/dot"

# Add tab completion for Bash commands (macOS Homebrew or Ubuntu system).
# On Homebrew, redirect etc/bash_completion.d into a lazy completions dir so
# tool completions load on first <Tab> instead of eagerly at shell startup.
if [[ -n "${HOMEBREW_PREFIX:-}" && -r "$HOMEBREW_PREFIX/etc/profile.d/bash_completion.sh" ]]; then
	export BASH_COMPLETION_COMPAT_DIR="/dev/null"
	export BASH_COMPLETION_USER_DIR="$_dot_cache_dir/bash-completion"
	if [[ -d "$HOMEBREW_PREFIX/etc/bash_completion.d" && ! -L "$BASH_COMPLETION_USER_DIR/completions" ]]; then
		mkdir -p "$BASH_COMPLETION_USER_DIR"
		ln -sfn "$HOMEBREW_PREFIX/etc/bash_completion.d" "$BASH_COMPLETION_USER_DIR/completions"
	fi
	source "$HOMEBREW_PREFIX/etc/profile.d/bash_completion.sh"
elif [[ -r /usr/share/bash-completion/bash_completion ]]; then
	source /usr/share/bash-completion/bash_completion
fi

# Shell options
shopt -s nocaseglob
shopt -s histappend
shopt -s histverify
shopt -s cmdhist
shopt -s cdspell
shopt -s checkwinsize
for option in autocd globstar; do
	shopt -s "$option" 2>/dev/null
done
unset option

# Cached init helper: regenerates cache when empty or when the tool binary / .bashrc is newer
_source_cached_init() {
	local name="$1" bin="$2"
	shift 2
	local cache="$_dot_cache_dir/${name}.bash"
	if [[ ! -s "$cache" || "$bin" -nt "$cache" || "$DOTFILES_DIR/bash/.bashrc" -nt "$cache" ]]; then
		mkdir -p "$_dot_cache_dir"
		if "$bin" "$@" > "${cache}.tmp.$$" 2>/dev/null; then
			mv -f "${cache}.tmp.$$" "$cache"
		else
			rm -f "${cache}.tmp.$$"
			return 1
		fi
	fi
	source "$cache"
}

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

# Initialize Starship prompt last in PROMPT_COMMAND (cached; clean fallback PS1)
if _starship_bin="$(command -v starship)"; then
	_source_cached_init starship "$_starship_bin" init bash --print-full-init
else
	PS1="\n\[${BOLD}${BRIGHTBLUE}\]\u\[${BRIGHTWHITE}\] in \[${BRIGHTGREEN}\]\w\n\[${BRIGHTWHITE}\]\$ \[${RESET}\]"
fi
unset _starship_bin

# Initialize fzf (native `fzf --bash`, cached)
if _fzf_bin="$(command -v fzf)" && _source_cached_init fzf "$_fzf_bin" --bash; then
	# Register fzf completion for custom file/dir helper functions
	_fzf_setup_completion path s v o subl ze zed
	_fzf_setup_completion dir cdls

	# Depth-ordered completion (top-level files & dirs first, then depth 2, then 3+)
	if command -v fd >/dev/null 2>&1; then
		_fzf_fd_depth() {
			local dir="$1"; shift
			local common=(--hidden --follow --exclude .git "$@")
			if [[ "$dir" == "." ]]; then
				fd --exact-depth 1 "${common[@]}" --strip-cwd-prefix
				fd --exact-depth 2 "${common[@]}" --strip-cwd-prefix
				fd --min-depth 3   "${common[@]}" --strip-cwd-prefix
			else
				fd --exact-depth 1 "${common[@]}" . "$dir"
				fd --exact-depth 2 "${common[@]}" . "$dir"
				fd --min-depth 3   "${common[@]}" . "$dir"
			fi
		}
		_fzf_compgen_path() { _fzf_fd_depth "$1"; }
		_fzf_compgen_dir()  { _fzf_fd_depth "$1" --type d; }
	fi

	# Context-aware previews for ,<Tab> completion (reuses shared preview strings from .exports.sh)
	_fzf_comprun() {
		local command="$1"
		shift
		case "$command" in
			cd|cdls|rmdir)
				fzf --preview "$_FZF_DIR_PREVIEW" --preview-window=right:50% "$@" ;;
			export|unset)
				# Avoid previewing env-var values (may contain tokens/secrets during screen share)
				fzf "$@" ;;
			ssh)
				fzf --preview "ssh -G -- {} 2>/dev/null | grep -E '^(hostname|user|port|proxyjump|identityfile) '" --preview-window=right:50% "$@" ;;
			kill)
				fzf "$@" ;;
			*)
				fzf --preview "$_FZF_FILE_PREVIEW" --preview-window=right:50% "$@" ;;
		esac
	}
fi
unset _fzf_bin _dot_cache_dir
unset -f _source_cached_init

# Machine-local overrides (untracked in Git)
if [[ -r "$HOME/.bashrc.local" ]]; then
	source "$HOME/.bashrc.local"
fi
