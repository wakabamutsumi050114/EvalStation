#!/usr/bin/env bash
# start-server.sh - start the OpenSandbox lifecycle server for the exam environment.
#
# Secrets: the API key is generated once into state/server.env (mode 600) and read
# from there. It is never written into config/*.toml and never enters a sandbox.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="$PROJECT_DIR/state"
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR" 2>/dev/null || true

KEY_FILE="$STATE_DIR/server.env"
if [[ ! -f "$KEY_FILE" ]]; then
  KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  OLD_UMASK="$(umask)"
  umask 077
  {
    echo "# generated $(date -Is) - do not commit"
    echo "export OPENSANDBOX_SERVER_API_KEY=$KEY"
  } > "$KEY_FILE"
  umask "$OLD_UMASK"
  echo "generated server API key -> $KEY_FILE (mode 600)"
fi
# shellcheck disable=SC1090
. "$PROJECT_DIR/scripts/read-server-key.sh"

export SANDBOX_CONFIG_PATH="$PROJECT_DIR/config/opensandbox-server.toml"
export EXAM_SANDBOX_DOMAIN="${EXAM_SANDBOX_DOMAIN:-127.0.0.1:18123}"
# examctl/SDK read these
export OPEN_SANDBOX_API_KEY="$OPENSANDBOX_SERVER_API_KEY"
export OPEN_SANDBOX_DOMAIN="$EXAM_SANDBOX_DOMAIN"

# shellcheck disable=SC1091
source "$PROJECT_DIR/scripts/_runtime.sh"
VENV="$(resolve_examctl_venv "$PROJECT_DIR")"
SERVER_BIN="$VENV/bin/opensandbox-server"
[[ -x "$SERVER_BIN" ]] || { echo "ERROR: $SERVER_BIN not found; run scripts/setup-wsl.sh first" >&2; exit 1; }

echo "starting opensandbox-server (config: $SANDBOX_CONFIG_PATH, domain: $EXAM_SANDBOX_DOMAIN)"
echo "API key: loaded from $KEY_FILE (not printed)"
echo "$$" > "$STATE_DIR/server.pid"
exec "$SERVER_BIN" --config "$SANDBOX_CONFIG_PATH"