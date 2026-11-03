#!/usr/bin/env bash
# Checks the deployment settings without Docker (plan 13.9): runs kb serve with the container's environment against
# a scratch folder and walks the README steps — ready, a user, a token, a request, metrics with an operator token,
# a backup with a copy elsewhere, a clean stop. Usage: deployment/check.sh [path/to/kb]
set -euo pipefail
KB=${1:-.venv/bin/kb}
D=$(mktemp -d)
PORT=${PORT:-18765}
export KB__SERVER__HOST=127.0.0.1 KB__SERVER__PORT=$PORT KB__AUTH__MODE=token KB__SERVER__SHUTDOWN_SECONDS=5 \
       KB_USERS_ROOT=$D/data/users KB_BACKUPS_ROOT=$D/backups KB_TOKENS_FILE=$D/data/tokens.json \
       KB__BACKUPS__COPY_COMMAND="mkdir -p $D/offsite/{user} && cp -R {dir} $D/offsite/{user}/"
fail() { echo "FAIL: $*"; exit 1; }
"$KB" init-user alice --embedder fake >/dev/null
T=$("$KB" tokens create alice --label phone 2>/dev/null)
OP=$("$KB" tokens create ops --label monitoring --operator 2>/dev/null)
"$KB" serve --embedder fake > "$D/serve.log" 2>&1 & PID=$!
for _ in $(seq 60); do curl -fsS "http://127.0.0.1:$PORT/ready" >/dev/null 2>&1 && break; sleep 0.5; done
curl -fsS "http://127.0.0.1:$PORT/ready" | grep -q '"status":"ready"' || fail "/ready"
echo "ok  /ready"
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/api/overview")" = 401 ] || fail "no token not refused"
curl -fsS -H "Authorization: Bearer $T" "http://127.0.0.1:$PORT/api/overview" | grep -q '"user":"alice"' || fail "token"
echo "ok  a user's token reads that user's memory; no token is refused"
curl -fsS -H "Authorization: Bearer $OP" "http://127.0.0.1:$PORT/metrics" | grep -q '^kb_requests_total' || fail "metrics"
[ "$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $T" "http://127.0.0.1:$PORT/metrics")" = 403 ] \
  || fail "user token read metrics"
echo "ok  /metrics with the operator token only"
"$KB" jobs run alice backup >/dev/null || fail "backup"
ls "$D"/offsite/alice/*/knowledge.bundle >/dev/null 2>&1 || fail "backup copy elsewhere"
echo "ok  backup and its copy elsewhere"
kill -TERM $PID
for _ in $(seq 20); do kill -0 $PID 2>/dev/null || break; sleep 0.5; done
kill -0 $PID 2>/dev/null && fail "did not stop on SIGTERM"
grep -q "Application shutdown complete" "$D/serve.log" || fail "no clean shutdown"
echo "ok  stops cleanly on SIGTERM"
rm -rf "$D"
echo "deployment check passed"
