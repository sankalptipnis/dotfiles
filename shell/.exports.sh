#!/usr/bin/env bash

# Make Sublime Text the default editor (wait for file to close).
export EDITOR='subl -w'

# Make Python use UTF-8 encoding for output to stdin, stdout, and stderr
export PYTHONIOENCODING='UTF-8'

# Don’t clear the screen after quitting a manual page
export MANPAGER='less -X'

# Highlight section titles in manual pages.
export LESS_TERMCAP_md="${BOLD}${BRIGHTYELLOW}"

# Silence "default interactive shell is now zsh" warning
export BASH_SILENCE_DEPRECATION_WARNING=1

# Highlight Grep matches in bold bright red
export GREP_COLORS='ms=01;91'

# fzf: inline drawer + depth-ordered `fd` search (top-level first) + side-by-side previews
export FZF_COMPLETION_TRIGGER=','
export FZF_DEFAULT_OPTS='--height 40% --layout=reverse --border'
if command -v fd >/dev/null 2>&1; then
	_fzf_fd='fd'
elif command -v fdfind >/dev/null 2>&1; then
	_fzf_fd='fdfind'
fi
if [[ -n "${_fzf_fd:-}" ]]; then
	_fzf_fd_opts='--hidden --follow --exclude .git --strip-cwd-prefix'
	export FZF_DEFAULT_COMMAND="$_fzf_fd --exact-depth 1 $_fzf_fd_opts; $_fzf_fd --exact-depth 2 $_fzf_fd_opts; $_fzf_fd --min-depth 3 $_fzf_fd_opts"
	export FZF_CTRL_T_COMMAND="$FZF_DEFAULT_COMMAND"
	export FZF_ALT_C_COMMAND="$_fzf_fd --type d --exact-depth 1 $_fzf_fd_opts; $_fzf_fd --type d --exact-depth 2 $_fzf_fd_opts; $_fzf_fd --type d --min-depth 3 $_fzf_fd_opts"
	unset _fzf_fd _fzf_fd_opts
fi
if command -v bat >/dev/null 2>&1; then
	export FZF_CTRL_T_OPTS="--preview 'if [ -d {} ]; then ls -la --color=always {}; else bat --color=always --style=numbers --line-range :200 {}; fi' --preview-window=right:50%"
elif command -v batcat >/dev/null 2>&1; then
	export FZF_CTRL_T_OPTS="--preview 'if [ -d {} ]; then ls -la --color=always {}; else batcat --color=always --style=numbers --line-range :200 {}; fi' --preview-window=right:50%"
fi
if command -v tree >/dev/null 2>&1; then
	export FZF_ALT_C_OPTS="--preview 'tree -C -L 2 {} | head -200' --preview-window=right:50%"
fi
