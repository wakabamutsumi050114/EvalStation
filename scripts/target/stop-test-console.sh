#!/usr/bin/env bash
# stop-test-console.sh - stop the TEST console started by start-test-console.sh.
set -euo pipefail
# shellcheck source=_env.sh
. "$(dirname "${BASH_SOURCE[0]}")/_env.sh"

if [[ -f "$CON_PID_FILE" ]]; then
  pid="$(cat "$CON_PID_FILE")"
  if kill -0 "$pid" 2>/dev/null; then
    echo "stopping TEST console (pid $pid)"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$CON_PID_FILE"
  echo "TEST console stopped"
else
  echo "no TEST console pid file ($CON_PID_FILE)"
fi
