#!/usr/bin/env bash
# start-test-server.sh - bring up an ISOLATED OpenSandbox server for this copy.
#
# Differences from scripts/start-server.sh (which serves the production exam):
#   * config is generated into state-test/ from config/opensandbox-server.toml,
#     changing only: server.port, docker.port_range_*, store.path
#   * API key is generated into state-test/server.env (never the source one)
#   * sqlite store is state-test/opensandbox.db (never ~/.opensandbox/opensandbox.db)
#   * Docker publish ports are 42000-42600 (production uses 41000-41600)
set -euo pipefail
# shellcheck source=_env.sh
. "$(dirname "${BASH_SOURCE[0]}")/_env.sh"

mkdir -p "$STATE_TEST" "$LOG_DIR"
chmod 700 "$STATE_TEST" 2>/dev/null || true

if [[ ! -x "$PY" ]]; then
  echo "ERROR: $PY not found; run scripts/setup-wsl.sh first" >&2
  exit 1
fi
SERVER_BIN="$VENV/bin/opensandbox-server"
[[ -x "$SERVER_BIN" ]] || { echo "ERROR: $SERVER_BIN not found" >&2; exit 1; }

# --- key ---------------------------------------------------------------------
if [[ ! -f "$SRV_KEY_FILE" ]]; then
  KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  OLD_UMASK="$(umask)"; umask 077
  {
    echo "# generated $(date -Is) - TEST runtime for $PROJECT_DIR - do not commit"
    echo "export OPENSANDBOX_SERVER_API_KEY=$KEY"
  } > "$SRV_KEY_FILE"
  umask "$OLD_UMASK"
  echo "generated TEST server API key -> $SRV_KEY_FILE"
fi
# shellcheck disable=SC1090
. "$SRV_KEY_FILE"

# --- config ------------------------------------------------------------------
# Generated, not hand-edited: only the three keys that must differ are rewritten.
"$PY" - "$PROJECT_DIR/config/opensandbox-server.toml" "$SRV_CONFIG" "$SRV_PORT" "$STATE_TEST/opensandbox.db" <<'PYEOF'
import re, sys
src, dst, port, db = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
text = open(src, encoding="utf-8").read()
text, n1 = re.subn(r"(?m)^port\s*=\s*\d+", f"port = {port}", text, count=1)
text, n2 = re.subn(r"(?m)^port_range_min\s*=\s*\d+", "port_range_min = 42000", text, count=1)
text, n3 = re.subn(r"(?m)^port_range_max\s*=\s*\d+", "port_range_max = 42600", text, count=1)
text, n4 = re.subn(r'(?m)^path\s*=\s*"~/.opensandbox/opensandbox\.db"', f'path = "{db}"', text, count=1)
if (n1, n2, n3, n4) != (1, 1, 1, 1):
    sys.exit(f"generated config: expected 4 replacements, got {(n1,n2,n3,n4)}")
open(dst, "w", encoding="utf-8", newline="\n").write(text)
PYEOF
# No BOM may ever reach the server (tomllib does not strip it).
"$PY" - "$SRV_CONFIG" <<'PYEOF'
import sys
b = open(sys.argv[1], "rb").read()
assert not b.startswith(b"\xef\xbb\xbf"), "generated config has a BOM"
PYEOF

# --- already healthy? --------------------------------------------------------
healthy() {
  "$PY" - "$DOMAIN" <<'PYEOF'
import os, sys, urllib.request
req = urllib.request.Request(f"http://{sys.argv[1]}/health")
key = os.environ.get("OPEN_SANDBOX_API_KEY") or ""
if key:
    req.add_header("OPEN-SANDBOX-API-KEY", key)
try:
    with urllib.request.urlopen(req, timeout=3) as r:
        sys.exit(0 if 200 <= r.status < 300 else 1)
except Exception:
    sys.exit(1)
PYEOF
}

export OPEN_SANDBOX_API_KEY="$OPENSANDBOX_SERVER_API_KEY"
export SANDBOX_CONFIG_PATH="$SRV_CONFIG"
export EXAM_SANDBOX_DOMAIN="$DOMAIN"
export OPEN_SANDBOX_DOMAIN="$DOMAIN"

if healthy; then
  echo "TEST server already healthy on $DOMAIN (config: $SRV_CONFIG)"
  exit 0
fi

if [[ -f "$SRV_PID_FILE" ]] && kill -0 "$(cat "$SRV_PID_FILE")" 2>/dev/null; then
  echo "stale TEST server pid alive but not healthy; stop it first: $SRV_PID_FILE" >&2
  exit 1
fi

echo "starting TEST opensandbox-server on $DOMAIN (config: $SRV_CONFIG)"
echo "  key file: $SRV_KEY_FILE (not printed)  db: $STATE_TEST/opensandbox.db"
setsid nohup "$SERVER_BIN" --config "$SRV_CONFIG" > "$LOG_DIR/server.log" 2>&1 < /dev/null &
echo $! > "$SRV_PID_FILE"

for _ in $(seq 1 40); do
  sleep 1
  if healthy; then
    echo "TEST server is up: http://$DOMAIN/health (pid $(cat "$SRV_PID_FILE"))"
    exit 0
  fi
done
echo "ERROR: TEST server did not become healthy; last log lines:" >&2
tail -n 30 "$LOG_DIR/server.log" >&2 || true
exit 1
