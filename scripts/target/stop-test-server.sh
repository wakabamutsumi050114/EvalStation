#!/usr/bin/env bash
# stop-test-server.sh - stop the isolated TEST server started by start-test-server.sh.
set -euo pipefail
# shellcheck source=_env.sh
. "$(dirname "${BASH_SOURCE[0]}")/_env.sh"

if [[ -f "$SRV_PID_FILE" ]]; then
  pid="$(cat "$SRV_PID_FILE")"
  if kill -0 "$pid" 2>/dev/null; then
    echo "stopping TEST opensandbox-server (pid $pid)"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$SRV_PID_FILE"
  echo "TEST server stopped"
else
  echo "no TEST server pid file ($SRV_PID_FILE)"
fi
