#!/usr/bin/env bash
# stop-server.sh - stop only the project OpenSandbox server recorded in state/server.pid.
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PID_FILE="$PROJECT_DIR/state/server.pid"
if [[ ! -f "$PID_FILE" ]]; then
  echo '{"ok":true,"server":"not running","reason":"no pid file"}'
  exit 0
fi
pid="$(cat "$PID_FILE" 2>/dev/null || true)"
if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
  rm -f "$PID_FILE"
  echo '{"ok":true,"server":"not running","reason":"stale pid file removed"}'
  exit 0
fi
kill "$pid" 2>/dev/null || true
for _ in $(seq 1 40); do
  kill -0 "$pid" 2>/dev/null || break
  sleep 0.25
done
if kill -0 "$pid" 2>/dev/null; then
  kill -9 "$pid" 2>/dev/null || true
fi
rm -f "$PID_FILE"
echo '{"ok":true,"server":"stopped","pid":'"$pid"'}'
