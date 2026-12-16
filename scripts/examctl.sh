#!/usr/bin/env bash
# examctl.sh - thin wrapper so callers do not have to remember PYTHONPATH/venv.
#
# Usage: examctl.sh <command> [args...]      (run inside WSL2 Ubuntu)
#        examctl.sh demo --json              (works without a venv or server)
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$PROJECT_DIR/scripts/_runtime.sh"
VENV="$(resolve_examctl_venv "$PROJECT_DIR")"
PY="$VENV/bin/python"
if [[ ! -x "$PY" ]]; then
  case "${1:-}" in
    doctor|setup|demo|plan|run|status|recover|grade|report|stop|watch|--help|-h|--version)
      PY="$(command -v python3 || true)"
      ;;
    *)
      echo '{"ok":false,"error":{"code":"DEPENDENCY_MISSING","message":"project venv not found","detail":{"venv":"'"$VENV"'"},"remedy":["Run examctl setup --install-deps or set EXAMCTL_VENV."],"exit_code":15}}'
      exit 15
      ;;
  esac
fi
if [[ -z "$PY" ]]; then
  echo '{"ok":false,"error":{"code":"DEPENDENCY_MISSING","message":"python3 not found","remedy":["Install Python 3.11+ and rerun examctl doctor."],"exit_code":15}}'
  exit 15
fi

KEY_FILE="$PROJECT_DIR/state/server.env"
if [[ -f "$KEY_FILE" ]]; then
  . "$PROJECT_DIR/scripts/read-server-key.sh"
  if [[ -d "$PROJECT_DIR/state/rc6" ]]; then
    unset EXAMCTL_SERVER_URL OPENSANDBOX_SERVER_URL EXAM_ANSWERS_DIR
    export EXAM_SANDBOX_DOMAIN=127.0.0.1:18123 OPEN_SANDBOX_DOMAIN=127.0.0.1:18123 EXAM_SANDBOX_PROTOCOL=http
    export NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
  fi
fi
export EXAM_SANDBOX_DOMAIN="${EXAM_SANDBOX_DOMAIN:-127.0.0.1:18123}"
export OPEN_SANDBOX_DOMAIN="${OPEN_SANDBOX_DOMAIN:-$EXAM_SANDBOX_DOMAIN}"
export PYTHONPATH="$PROJECT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONUNBUFFERED=1

exec "$PY" -m examctl "$@"
