#!/usr/bin/env bash
# r — run and manage the memory server (one server: MCP /mcp, web pages /, REST /api, live updates /ws).
#
#   ./r            start it in the background (same as ./r start)
#   ./r start      start in the background; output goes to logs/server.log
#   ./r stop       stop it
#   ./r restart    stop, then start (do this after code changes)
#   ./r status     running or not, and whether it answers
#   ./r log        follow the log (Ctrl-C to stop following; the server keeps running)
#   ./r fg         run in this terminal instead (Ctrl-C stops it)
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KB="$DIR/.venv/bin/kb"
PORT="${KB_PORT:-8765}"
URL="http://127.0.0.1:$PORT"
PIDFILE="$DIR/logs/server.pid"
LOG="$DIR/logs/server.log"
mkdir -p "$DIR/logs"
cd "$DIR"

pid() {   # the server's process id: from the pid file if it is still alive, else whoever listens on the port
  if [[ -f "$PIDFILE" ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then cat "$PIDFILE"; return; fi
  lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null | head -1 || true
}

answers() { curl -s -m 2 -o /dev/null "$URL/docs"; }

start() {
  local p; p="$(pid)"
  if [[ -n "$p" ]]; then echo "already running (pid $p) at $URL"; return; fi
  [[ -x "$KB" ]] || { echo "not found: $KB (create the .venv first)"; exit 1; }
  echo "--- started $(date '+%Y-%m-%d %H:%M:%S') ---" >> "$LOG"
  nohup "$KB" serve --port "$PORT" "$@" >> "$LOG" 2>&1 &
  echo $! > "$PIDFILE"
  for _ in $(seq 1 60); do
    if answers; then echo "running (pid $(cat "$PIDFILE")) at $URL — MCP $URL/mcp — log: logs/server.log"; return; fi
    kill -0 "$(cat "$PIDFILE")" 2>/dev/null || { echo "it stopped while starting; last lines of the log:"; tail -20 "$LOG"; rm -f "$PIDFILE"; exit 1; }
    sleep 0.5
  done
  echo "started (pid $(cat "$PIDFILE")) but not answering yet — see ./r log"
}

stop() {
  local p; p="$(pid)"
  if [[ -z "$p" ]]; then echo "not running"; rm -f "$PIDFILE"; return; fi
  kill "$p"
  for _ in $(seq 1 20); do kill -0 "$p" 2>/dev/null || break; sleep 0.5; done
  if kill -0 "$p" 2>/dev/null; then kill -9 "$p"; fi
  rm -f "$PIDFILE"
  echo "stopped (pid $p)"
}

status() {
  local p; p="$(pid)"
  if [[ -z "$p" ]]; then echo "not running"; exit 1; fi
  if answers; then echo "running (pid $p) at $URL — answering"; else echo "running (pid $p) but not answering at $URL"; fi
}

cmd="${1:-start}"; shift || true
case "$cmd" in
  start)   start "$@" ;;
  stop)    stop ;;
  restart) stop; start "$@" ;;
  status)  status ;;
  log)     tail -n 40 -f "$LOG" ;;
  fg)      [[ -z "$(pid)" ]] || { echo "already running in the background (pid $(pid)); ./r stop first"; exit 1; }
           exec "$KB" serve --port "$PORT" "$@" ;;
  *)       sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
