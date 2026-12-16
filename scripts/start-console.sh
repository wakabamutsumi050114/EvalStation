#!/usr/bin/env bash
# start-console.sh - start the local operator console (WSL2 side).
#
#   bash start-console.sh                 # foreground, logs on stdout
#   bash start-console.sh --daemon        # detached, logs to state/logs/console.log
#   bash start-console.sh --stop          # stop a detached console
#   bash start-console.sh --port 18124
#   bash start-console.sh --no-server-start   # do not auto-start OpenSandbox server
#
# The console binds 127.0.0.1 only. Windows reaches it through WSL2's
# localhostForwarding; the sandbox cannot reach it (different netns + egress deny).
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$PROJECT_DIR/scripts/_runtime.sh"
VENV="$(resolve_examctl_venv "$PROJECT_DIR")"
PY="$VENV/bin/python"
PORT="${EXAM_CONSOLE_PORT:-18124}"
DOMAIN="${EXAM_SANDBOX_DOMAIN:-127.0.0.1:18123}"
DAEMON=0
STOP=0
START_SERVER=1
LOG_DIR="$PROJECT_DIR/state/logs"
PID_FILE="$PROJECT_DIR/state/console.pid"
LOG_FILE="$LOG_DIR/console.log"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --daemon) DAEMON=1; shift ;;
    --stop) STOP=1; shift ;;
    --no-server-start) START_SERVER=0; shift ;;
    --port) PORT="${2:?--port needs a value}"; shift 2 ;;
    -h|--help) sed -n '2,14p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

[[ -x "$PY" ]] || { echo "ERROR: $PY not found; run scripts/setup-wsl.sh first" >&2; exit 1; }
[[ -x "$VENV/bin/opensandbox-server" ]] || echo "WARN: opensandbox-server not in $VENV" >&2

mkdir -p "$LOG_DIR"

console_pid() {
  if [[ -f "$PID_FILE" ]]; then
    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then echo "$pid"; return 0; fi
  fi
  pgrep -f "python.*-m exam_console.server" | head -n1 || true
}

port_open() {
  "$PY" - "$PORT" <<'PYEOF'
import socket, sys
s = socket.socket()
s.settimeout(0.5)
try:
    s.connect(("127.0.0.1", int(sys.argv[1])))
    sys.exit(0)
except Exception:
    sys.exit(1)
finally:
    s.close()
PYEOF
}

server_healthy() {
  "$PY" - "$DOMAIN" <<'PYEOF'
import os, sys, urllib.request
domain = sys.argv[1]
req = urllib.request.Request(f"http://{domain}/health")
key = os.environ.get("OPEN_SANDBOX_API_KEY") or ""
if key:
    req.add_header("OPEN-SANDBOX-API-KEY", key)
try:
    with urllib.request.urlopen(req, timeout=3) as resp:
        sys.exit(0 if 200 <= resp.status < 300 else 1)
except Exception:
    sys.exit(1)
PYEOF
}

if [[ "$STOP" == "1" ]]; then
  pid="$(console_pid)"
  if [[ -n "$pid" ]]; then
    echo "stopping exam-console (pid $pid)"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
    kill -9 "$pid" 2>/dev/null || true
    rm -f "$PID_FILE"
  else
    echo "exam-console is not running"
  fi
  exit 0
fi

# Secrets: the API key lives in state/server.env (trusted side only). It is
# exported into this process and never printed.
if [[ -f "$PROJECT_DIR/state/server.env" ]]; then
  # shellcheck disable=SC1091
  source "$PROJECT_DIR/state/server.env"
  export OPEN_SANDBOX_API_KEY="${OPENSANDBOX_SERVER_API_KEY:-}"
fi
export EXAM_SANDBOX_DOMAIN="$DOMAIN"
export PYTHONPATH="$PROJECT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONUNBUFFERED=1

if [[ "$START_SERVER" == "1" ]] && ! server_healthy; then
  echo "OpenSandbox server is not healthy on $DOMAIN - starting it (log: state/logs/server.log)"
  setsid nohup bash "$PROJECT_DIR/scripts/start-server.sh" \
      > "$LOG_DIR/server.log" 2>&1 < /dev/null &
  for _ in $(seq 1 40); do
    sleep 1
    server_healthy && break
  done
  if ! server_healthy; then
    echo "ERROR: OpenSandbox server did not become healthy; see $LOG_DIR/server.log" >&2
    exit 1
  fi
  echo "OpenSandbox server is up"
fi

if port_open; then
  echo "exam-console already listening on 127.0.0.1:$PORT (pid $(console_pid || echo '?'))"
  [[ "$DAEMON" == "1" ]] && exit 0
fi

if [[ "$DAEMON" == "1" ]]; then
  echo "starting exam-console in the background (log: $LOG_FILE)"
  setsid nohup "$PY" -m exam_console.server --port "$PORT" \
      >> "$LOG_FILE" 2>&1 < /dev/null &
  echo $! > "$PID_FILE"
  for _ in $(seq 1 40); do
    sleep 0.5
    if port_open; then
      echo "exam-console is up: http://127.0.0.1:$PORT"
      exit 0
    fi
  done
  echo "ERROR: exam-console did not start; last log lines:" >&2
  tail -n 40 "$LOG_FILE" >&2 || true
  exit 1
fi

exec "$PY" -m exam_console.server --port "$PORT"
