#!/usr/bin/env bash

# Static ANSI escape codes (shell-local; avoids 18 `tput` forks and avoids
# leaking generic variable names like RED/RESET into child processes).
BOLD=$'\033[1m'
RESET=$'\033[0m'

BLACK=$'\033[30m'
RED=$'\033[31m'
GREEN=$'\033[32m'
YELLOW=$'\033[33m'
BLUE=$'\033[34m'
MAGENTA=$'\033[35m'
CYAN=$'\033[36m'
WHITE=$'\033[37m'

BRIGHTBLACK=$'\033[90m'
BRIGHTRED=$'\033[91m'
BRIGHTGREEN=$'\033[92m'
BRIGHTYELLOW=$'\033[93m'
BRIGHTBLUE=$'\033[94m'
BRIGHTMAGENTA=$'\033[95m'
BRIGHTCYAN=$'\033[96m'
BRIGHTWHITE=$'\033[97m'
