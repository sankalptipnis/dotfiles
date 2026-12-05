#!/usr/bin/env bash

_gitstatus_script="$HOMEBREW_PREFIX/opt/gitstatus/gitstatus.plugin.sh"
_USE_GITSTATUS=0

if [[ -r "$_gitstatus_script" ]]; then
	source "$_gitstatus_script"
	# Short-circuit after finding 1 staged/unstaged/conflicted/untracked file (huge speedup in large repos)
	if gitstatus_start -s 1 -u 1 -c 1 -d 1 2>/dev/null; then
		_USE_GITSTATUS=1
	fi
fi
unset _gitstatus_script

# Highlight the user name when logged in as root.
if [[ "$USER" == "root" ]]; then
	_PROMPT_USER_STYLE="${BOLD}${RED}"
else
	_PROMPT_USER_STYLE="${BRIGHTBLUE}"
fi

# Static prompt prefix (built once at shell startup)
_PROMPT_PREFIX="\[${BOLD}\]\[${_PROMPT_USER_STYLE}\]\u"
if [[ -n "${SSH_TTY:-}" ]]; then
	_PROMPT_PREFIX+="\[${BRIGHTWHITE}\] at \[${BRIGHTYELLOW}\]\h"
fi
_PROMPT_PREFIX+="\[${BRIGHTWHITE}\] in \[${BRIGHTGREEN}\]\w"
_PROMPT_SUFFIX="\n\[${BRIGHTWHITE}\]\$ \[${RESET}\]"

# Compute git segment directly in the current shell (no subshell fork, proper \[...\] wrapping)
__build_prompt() {
	local git_seg="" branch="" flags=""

	if (( _USE_GITSTATUS )); then
		if gitstatus_query && [[ "$VCS_STATUS_RESULT" == ok-sync ]]; then
			if [[ -n "$VCS_STATUS_LOCAL_BRANCH" ]]; then
				branch="$VCS_STATUS_LOCAL_BRANCH"
			elif [[ -n "$VCS_STATUS_TAG" ]]; then
				branch="$VCS_STATUS_TAG"
			else
				branch="${VCS_STATUS_COMMIT:0:8}"
			fi
			(( VCS_STATUS_HAS_STAGED ))    && flags+='+'
			(( VCS_STATUS_HAS_UNSTAGED ))  && flags+='!'
			(( VCS_STATUS_HAS_UNTRACKED )) && flags+='?'
		fi
	elif command -v git >/dev/null 2>&1 && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
		branch="$(git symbolic-ref --quiet --short HEAD 2>/dev/null || \
			git describe --all --exact-match HEAD 2>/dev/null || \
			git rev-parse --short HEAD 2>/dev/null || \
			echo '(unknown)')"
		git diff --quiet --ignore-submodules --cached 2>/dev/null || flags+='+'
		git diff-files --quiet --ignore-submodules -- 2>/dev/null || flags+='!'
		[[ -n "$(git ls-files --others --exclude-standard 2>/dev/null)" ]] && flags+='?'
	fi

	if [[ -n "$branch" ]]; then
		[[ -n "$flags" ]] && flags=" [${flags}]"
		git_seg="\[${BRIGHTWHITE}\] on \[${BRIGHTMAGENTA}\]${branch}\[${BRIGHTCYAN}\]${flags}"
	fi

	printf '\n'
	PS1="${_PROMPT_PREFIX}${git_seg}${_PROMPT_SUFFIX}"
}

case ";${PROMPT_COMMAND:-};" in
	*";__build_prompt;"*) ;;
	*) PROMPT_COMMAND="${PROMPT_COMMAND:+$PROMPT_COMMAND; }__build_prompt" ;;
esac

export PS2="\[${BRIGHTYELLOW}\]→ \[${RESET}\]"
