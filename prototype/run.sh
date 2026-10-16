#!/usr/bin/env bash
# Start the prototype: FastAPI on :8765 (REST at /api, MCP at /mcp) and the web UI on :5190.
# Logs go to prototype/logs/. Stop everything with: ./run.sh stop
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p logs

if [[ "${1:-}" == "stop" ]]; then
  pkill -f "uvicorn server:app" || true
  pkill -f "kb-service/web/node_modules/.bin/vite" || true
  echo "stopped"; exit 0
fi

nohup caffeinate -i .venv/bin/uvicorn server:app --host 127.0.0.1 --port 8765 > logs/api.log 2>&1 &
curl -s --retry 30 --retry-connrefused --retry-delay 1 -o /dev/null http://127.0.0.1:8765/health
(cd ../web && nohup npx vite > ../prototype/logs/web.log 2>&1 &)
curl -s --retry 30 --retry-connrefused --retry-delay 1 -o /dev/null http://127.0.0.1:5190/

echo "API     http://127.0.0.1:8765   (docs: /docs)"
echo "MCP     http://127.0.0.1:8765/mcp"
echo "Web UI  http://127.0.0.1:5190  (or http://localhost:5190)"
