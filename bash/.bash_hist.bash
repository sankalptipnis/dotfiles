#!/usr/bin/env bash

# Increase Bash history size. Allow 32³ entries; the default is 500.
export HISTSIZE='32768'
export HISTFILESIZE="$HISTSIZE"

# Print the timestamp of each command in history
export HISTTIMEFORMAT='%F %T '

# Omit duplicates and commands that begin with a space from history.
export HISTCONTROL='ignoreboth'

# Incrementally sync history across sessions without clobbering $? (needed by Starship)
__hist_sync() {
	local rc=$?
	history -a
	history -n
	return "$rc"
}

case ";${PROMPT_COMMAND:-};" in
	*";__hist_sync;"*) ;;
	*) PROMPT_COMMAND="__hist_sync${PROMPT_COMMAND:+; $PROMPT_COMMAND}" ;;
esac
