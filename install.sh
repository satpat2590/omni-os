#!/bin/sh
# Usage:
#   ./install.sh [--profile atma|omni] [--static-only]
#   ./install.sh install [--profile atma|omni] [--static-only]
#   ./install.sh upgrade [--static-only]
#   ./install.sh update [--force]
#   ./install.sh check | test | build | uninstall
set -eu
command -v python3 >/dev/null || { echo "Install Python 3 and rerun ./install.sh" >&2; exit 1; }
exec python3 "$(dirname "$0")/scripts/local.py" "$@"
