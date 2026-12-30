#!/usr/bin/env bash
# Finder starts with a smaller PATH than interactive terminals.
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
exec ./start.sh
