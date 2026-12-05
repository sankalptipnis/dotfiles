#!/usr/bin/env bash

# Increase Bash history size. Allow 32³ entries; the default is 500.
export HISTSIZE='32768'
export HISTFILESIZE="$HISTSIZE"

# Print the timestamp of each command in history
export HISTTIMEFORMAT='%F %T '

# Omit duplicates and commands that begin with a space from history.
export HISTCONTROL='ignoreboth'

# Incrementally sync history across sessions (avoids wiping & re-parsing 32k lines on every Enter)
__hist_sync() {
	history -a
	history -n
}

case ";${PROMPT_COMMAND:-};" in
	*";__hist_sync;"*) ;;
	*) PROMPT_COMMAND="__hist_sync${PROMPT_COMMAND:+; $PROMPT_COMMAND}" ;;
esac
