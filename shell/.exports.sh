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

# Pager & colored man pages via `bat` (Ubuntu symlinks ~/.local/bin/bat -> /usr/bin/batcat)
export LESS='-RFX'
if command -v bat >/dev/null 2>&1; then
	export MANPAGER="sh -c 'col -bx | bat -l man -p'"
	export MANROFFOPT='-c'
else
	export MANPAGER='less -X'
	export LESS_TERMCAP_md="${BOLD}${BRIGHTYELLOW}"
fi

# Silence macOS default-shell zsh warning
export BASH_SILENCE_DEPRECATION_WARNING=1

# Highlight grep matches in bold bright red
export GREP_COLORS='ms=01;91'

# Dimmed metadata in `eza` using ANSI slot 8 (follows active terminal palette)
export EZA_COLORS='uu=38;5;8:uR=38;5;8:un=38;5;8:gu=38;5;8:gR=38;5;8:gn=38;5;8:da=38;5;8:ur=38;5;8:uw=38;5;8:ux=38;5;8:ue=38;5;8:gr=38;5;8:gw=38;5;8:gx=38;5;8:tr=38;5;8:tw=38;5;8:tx=38;5;8:su=38;5;8:sf=38;5;8:xa=38;5;8:lc=38;5;8:lm=38;5;8:in=38;5;8:bl=38;5;8:hd=38;5;8:lp=38;5;8:cc=38;5;8:bO=38;5;8:xx=38;5;8'

# fzf: inline drawer + 16-slot ANSI palette inheritance + depth-ordered `fd` search
export FZF_COMPLETION_TRIGGER=','
export FZF_DEFAULT_OPTS='--height 40% --layout=reverse --border --color=16'

if command -v fd >/dev/null 2>&1; then
	_fzf_fd_opts='--hidden --follow --exclude .git --strip-cwd-prefix'
	export FZF_DEFAULT_COMMAND="fd --exact-depth 1 $_fzf_fd_opts; fd --exact-depth 2 $_fzf_fd_opts; fd --min-depth 3 $_fzf_fd_opts"
	export FZF_CTRL_T_COMMAND="$FZF_DEFAULT_COMMAND"
	export FZF_ALT_C_COMMAND="fd --type d --exact-depth 1 $_fzf_fd_opts; fd --type d --exact-depth 2 $_fzf_fd_opts; fd --type d --min-depth 3 $_fzf_fd_opts"
	unset _fzf_fd_opts
fi

_FZF_DIR_PREVIEW='if command -v eza >/dev/null 2>&1; then eza --tree --level=2 --color=always --group-directories-first {} | head -200; elif command -v tree >/dev/null 2>&1; then tree -C -L 2 {} | head -200; else ls -la {}; fi'
_FZF_FILE_PREVIEW='if [ -d {} ]; then if command -v eza >/dev/null 2>&1; then eza -la --color=always --group-directories-first {}; else ls -la {}; fi; elif command -v bat >/dev/null 2>&1; then bat --color=always --style=numbers --line-range :200 {}; else head -n 200 {}; fi'

export FZF_CTRL_T_OPTS="--preview '${_FZF_FILE_PREVIEW}' --preview-window=right:50%"
export FZF_ALT_C_OPTS="--preview '${_FZF_DIR_PREVIEW}' --preview-window=right:50%"
