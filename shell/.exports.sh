#!/usr/bin/env bash

# Dynamic default editor:
# - Local desktop session -> `zed --wait` (on Linux, also require DISPLAY or WAYLAND_DISPLAY)
# - Any SSH / Remote-SSH / headless session -> `nvim` (fallback `vi`)
_has_local_gui=0
if [[ -z "${SSH_CONNECTION:-}" ]]; then
	if [[ "$OSTYPE" == darwin* || -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then
		_has_local_gui=1
	fi
fi
if (( _has_local_gui )) && command -v zed >/dev/null 2>&1; then
	export EDITOR='zed --wait'
	export VISUAL='zed --wait'
elif command -v nvim >/dev/null 2>&1; then
	export EDITOR='nvim'
	export VISUAL='nvim'
else
	export EDITOR='vi'
	export VISUAL='vi'
fi
unset _has_local_gui

# Make Python use UTF-8 encoding for output to stdin, stdout, and stderr
export PYTHONIOENCODING='UTF-8'

# Pager & colored man pages via `bat` / `batcat` (fallback `less -X`)
export LESS='-RFX'
if command -v bat >/dev/null 2>&1; then
	export MANPAGER="sh -c 'col -bx | bat -l man -p'"
	export MANROFFOPT='-c'
elif command -v batcat >/dev/null 2>&1; then
	export MANPAGER="sh -c 'col -bx | batcat -l man -p'"
	export MANROFFOPT='-c'
else
	export MANPAGER='less -X'
	export LESS_TERMCAP_md="${BOLD}${BRIGHTYELLOW}"
fi

# Silence macOS "default interactive shell is now zsh" warning
export BASH_SILENCE_DEPRECATION_WARNING=1

# Highlight Grep matches in bold bright red
export GREP_COLORS='ms=01;91'

# Dimmed metadata in `eza` so only filenames ($LS_COLORS), file sizes, and git status pop
export EZA_COLORS='uu=38;5;245:uR=38;5;245:un=38;5;245:gu=38;5;245:gR=38;5;245:gn=38;5;245:da=38;5;245:ur=38;5;245:uw=38;5;245:ux=38;5;245:ue=38;5;245:gr=38;5;245:gw=38;5;245:gx=38;5;245:tr=38;5;245:tw=38;5;245:tx=38;5;245:su=38;5;245:sf=38;5;245:xa=38;5;245:lc=38;5;245:lm=38;5;245:in=38;5;245:bl=38;5;245:hd=38;5;245:lp=38;5;245:cc=38;5;245:bO=38;5;245:xx=38;5;245'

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

_fzf_dir_preview='if command -v eza >/dev/null 2>&1; then eza -la --color=always --group-directories-first {}; else ls -la {}; fi'
if command -v bat >/dev/null 2>&1; then
	export FZF_CTRL_T_OPTS="--preview 'if [ -d {} ]; then ${_fzf_dir_preview}; else bat --color=always --style=numbers --line-range :200 {}; fi' --preview-window=right:50%"
elif command -v batcat >/dev/null 2>&1; then
	export FZF_CTRL_T_OPTS="--preview 'if [ -d {} ]; then ${_fzf_dir_preview}; else batcat --color=always --style=numbers --line-range :200 {}; fi' --preview-window=right:50%"
fi
unset _fzf_dir_preview

if command -v eza >/dev/null 2>&1; then
	export FZF_ALT_C_OPTS="--preview 'eza --tree --level=2 --color=always --group-directories-first {} | head -200' --preview-window=right:50%"
elif command -v tree >/dev/null 2>&1; then
	export FZF_ALT_C_OPTS="--preview 'tree -C -L 2 {} | head -200' --preview-window=right:50%"
fi
