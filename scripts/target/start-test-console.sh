#!/usr/bin/env bash
# start-test-console.sh - start the operator console against the ISOLATED
# TEST server, with test-only state / answers / logs.
#
#   bash start-test-console.sh              # detached, log in state-test/logs/
#   bash start-test-console.sh --foreground # attached, logs on stdout
#
# Ports: console 19124 (production console is 18124); server 19123.
set -euo pipefail
# shellcheck source=_env.sh
. "$(dirname "${BASH_SOURCE[0]}")/_env.sh"

FOREGROUND=0
[[ "${1:-}" == "--foreground" ]] && FOREGROUND=1

[[ -x "$PY" ]] || { echo "ERROR: $PY not found; run scripts/setup-wsl.sh first" >&2; exit 1; }
[[ -f "$SRV_KEY_FILE" ]] || { echo "ERROR: missing $SRV_KEY_FILE; run start-test-server.sh first" >&2; exit 1; }
# shellcheck disable=SC1090
. "$SRV_KEY_FILE"

mkdir -p "$LOG_DIR" "$EXAM_STATE" "$EXAM_ANSWERS"

export OPEN_SANDBOX_API_KEY="$OPENSANDBOX_SERVER_API_KEY"
export EXAM_SANDBOX_DOMAIN="$DOMAIN"
export PYTHONPATH="$PROJECT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONUNBUFFERED=1
# Answers of this test runtime go to state-test/answers, never to answers/.
export EXAM_ANSWERS_DIR="$EXAM_ANSWERS"

port_open() {
  "$PY" - "$CON_PORT" <<'PYEOF'
import socket, sys
s = socket.socket(); s.settimeout(0.5)
try:
    s.connect(("127.0.0.1", int(sys.argv[1]))); sys.exit(0)
except Exception:
    sys.exit(1)
finally:
    s.close()
PYEOF
}

if port_open; then
  echo "TEST console already listening on 127.0.0.1:$CON_PORT"
  exit 0
fi

CMD=("$PY" -m exam_console.server --port "$CON_PORT" --domain "$DOMAIN" --state-dir "$EXAM_STATE")

if [[ "$FOREGROUND" == "1" ]]; then
  echo "TEST console foreground on http://127.0.0.1:$CON_PORT (state: $EXAM_STATE)"
  exec "${CMD[@]}"
fi

echo "starting TEST console on 127.0.0.1:$CON_PORT (log: $CON_LOG)"
setsid nohup "${CMD[@]}" >> "$CON_LOG" 2>&1 < /dev/null &
echo $! > "$CON_PID_FILE"
for _ in $(seq 1 40); do
  sleep 0.5
  if port_open; then
    echo "TEST console is up: http://127.0.0.1:$CON_PORT (pid $(cat "$CON_PID_FILE"))"
    exit 0
  fi
done
echo "ERROR: TEST console did not start; last log lines:" >&2
tail -n 40 "$CON_LOG" >&2 || true
exit 1
