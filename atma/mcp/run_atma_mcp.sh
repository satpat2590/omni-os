#!/bin/sh
set -eu
dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
root=$(dirname "$(dirname "$dir")")

python=""
for candidate in \
    "$root/.omni-local/api/bin/python" \
    "$root/atma/api/.venv/bin/python" \
    "$dir/.venv/bin/python"
do
    if [ -x "$candidate" ]; then
        python=$candidate
        break
    fi
done
if [ -z "$python" ]; then
    if command -v python3 >/dev/null 2>&1; then
        python=$(command -v python3)
    else
        echo "atma mcp: no Python interpreter found; install Omni or put python3 on PATH" >&2
        exit 127
    fi
fi

# The legacy REST stdio server is opt-in. A leftover .env or ATMA_BASE_URL must not
# divert a documented client away from the installed bridge.
if [ "${ATMA_LEGACY_REMOTE_MCP:-}" = "1" ]; then
    exec "$python" "$dir/atma_remote_server.py"
fi

transport=${ATMA_TRANSPORT:-stdio}
case $transport in
    stdio|streamable-http) ;;
    *)
        echo "atma mcp: unsupported ATMA_TRANSPORT=$transport; use stdio or streamable-http" >&2
        exit 2
        ;;
esac

exec "$python" "$root/scripts/atma_agent.py" serve --transport "$transport"
