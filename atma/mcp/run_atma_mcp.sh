#!/bin/sh
set -eu
dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
root=$(dirname "$(dirname "$dir")")
if [ "${ATMA_TRANSPORT:-stdio}" = stdio ] && [ -z "${ATMA_CONNECTION_FILE:-}" ] && { [ -n "${ATMA_BASE_URL:-}" ] || [ -f "$dir/.env" ]; }; then
    python="$root/.omni-local/api/bin/python"
    [ -x "$python" ] || python="$dir/.venv/bin/python"
    exec "$python" "$dir/atma_remote_server.py"
fi
exec "$root/.omni-local/api/bin/python" "$root/scripts/atma_agent.py" serve --transport "${ATMA_TRANSPORT:-stdio}"
