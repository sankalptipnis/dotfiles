#!/usr/bin/env bash

# Lazy-initialized gitstatusd state: 0 = not started yet, 1 = running, -1 = unavailable
_GITSTATUS_SCRIPT="$HOMEBREW_PREFIX/opt/gitstatus/gitstatus.plugin.sh"
_GITSTATUS_STATE=0
_PROMPT_LAST_PWD=""
_PROMPT_REAL_PWD=""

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

# Fast pure-Bash check (~0.01ms) for whether PWD is inside a git worktree
_prompt_in_git_repo() {
	[[ -n "${GIT_DIR:-}" ]] && return 0
	local d="$PWD"
	while [[ -n "$d" ]]; do
		[[ -e "$d/.git" ]] && return 0
		d="${d%/*}"
	done
	[[ -e "/.git" ]]
}

# Start gitstatusd on demand (only once a git repo is actually entered)
_prompt_init_gitstatus() {
	if [[ -r "$_GITSTATUS_SCRIPT" ]]; then
		source "$_GITSTATUS_SCRIPT"
		# Short-circuit after finding 1 staged/unstaged/conflicted/untracked file
		if gitstatus_start -s 1 -u 1 -c 1 -d 1 2>/dev/null; then
			_GITSTATUS_STATE=1
			return 0
		fi
	fi
	_GITSTATUS_STATE=-1
	return 1
}

# Compute git segment directly in the current shell (no subshell fork, proper \[...\] wrapping)
__build_prompt() {
	local git_seg="" branch="" flags=""

	if _prompt_in_git_repo; then
		if (( _GITSTATUS_STATE == 0 )); then
			_prompt_init_gitstatus
		fi

		if (( _GITSTATUS_STATE == 1 )); then
			# Resolve physical path only when PWD changes (avoids $(pwd -P) fork inside gitstatus_query)
			if [[ "$PWD" != "$_PROMPT_LAST_PWD" ]]; then
				_PROMPT_LAST_PWD="$PWD"
				_PROMPT_REAL_PWD="$(builtin pwd -P)"
			fi
			if gitstatus_query -d "$_PROMPT_REAL_PWD" && [[ "$VCS_STATUS_RESULT" == ok-sync ]]; then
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
