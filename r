#!/usr/bin/env bash
# r — run the memory server in the foreground (MCP /mcp, web pages /, REST /api, live updates /ws).
# It runs while this runs; Ctrl-C (or killing this process) stops it. Extra options go to `kb serve`.
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
exec "$DIR/.venv/bin/kb" serve "$@"
