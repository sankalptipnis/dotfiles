#!/usr/bin/env bash

# Delegate login shells cleanly to ~/.bashrc (avoids double-sourcing)
[[ -r "$HOME/.bashrc" ]] && source "$HOME/.bashrc"
