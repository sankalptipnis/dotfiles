#!/usr/bin/env bash

# Static ANSI escape codes (avoids 18 `tput` subprocess forks on every shell start)
export BOLD=$'\033[1m'
export RESET=$'\033[0m'

export BLACK=$'\033[30m'
export RED=$'\033[31m'
export GREEN=$'\033[32m'
export YELLOW=$'\033[33m'
export BLUE=$'\033[34m'
export MAGENTA=$'\033[35m'
export CYAN=$'\033[36m'
export WHITE=$'\033[37m'

export BRIGHTBLACK=$'\033[90m'
export BRIGHTRED=$'\033[91m'
export BRIGHTGREEN=$'\033[92m'
export BRIGHTYELLOW=$'\033[93m'
export BRIGHTBLUE=$'\033[94m'
export BRIGHTMAGENTA=$'\033[95m'
export BRIGHTCYAN=$'\033[96m'
export BRIGHTWHITE=$'\033[97m'
