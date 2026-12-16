#!/bin/sh
# run-acceptance.sh - run the host-side acceptance suite from anywhere.
# The project path and venv are derived from this script/environment, not a user home.
set -e
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(dirname "$SCRIPT_DIR")
VENV="${EXAMCTL_VENV:-$PROJECT_DIR/.venv}"
PY="$VENV/bin/python"
if [ ! -x "$PY" ]; then
  echo '{"ok":false,"error":{"code":"DEPENDENCY_MISSING","message":"project venv not found","remedy":["Run examctl setup --install-deps or set EXAMCTL_VENV."],"exit_code":15}}'
  exit 15
fi
if [ -f "$PROJECT_DIR/state/server.env" ]; then
  # shellcheck disable=SC1091
  . "$PROJECT_DIR/state/server.env"
  export OPEN_SANDBOX_API_KEY="${OPENSANDBOX_SERVER_API_KEY:-}"
fi
export PYTHONPATH="$PROJECT_DIR/src"
cd "$PROJECT_DIR"
exec "$PY" tests/acceptance.py --all \
  --python "$PY" \
  --server-port 18123 \
  --disk-cap-max-mb 256 \
  --verbose
