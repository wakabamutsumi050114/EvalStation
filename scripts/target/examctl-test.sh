#!/usr/bin/env bash
# examctl-test.sh - examctl pinned to the TEST server + TEST state/answers.
#
#   bash examctl-test.sh create --session migsub-1
#   bash examctl-test.sh import --session migsub-1 --package packages/demo-task-2026
#   bash examctl-test.sh verify-answers --session migsub-1
#   bash examctl-test.sh destroy --session migsub-1
set -euo pipefail
# shellcheck source=_env.sh
. "$(dirname "${BASH_SOURCE[0]}")/_env.sh"

[[ -f "$SRV_KEY_FILE" ]] || { echo "ERROR: run start-test-server.sh first" >&2; exit 1; }
# shellcheck disable=SC1090
. "$SRV_KEY_FILE"
export OPEN_SANDBOX_API_KEY="$OPENSANDBOX_SERVER_API_KEY"
export EXAM_SANDBOX_DOMAIN="$DOMAIN"
export OPEN_SANDBOX_DOMAIN="$DOMAIN"
export EXAM_ANSWERS_DIR="$EXAM_ANSWERS"
export PYTHONPATH="$PROJECT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p "$EXAM_STATE" "$EXAM_ANSWERS"

# Relative paths in --package / --src / --dest resolve against the project root.
cd "$PROJECT_DIR"

exec "$PY" -m examctl \
    --state-dir "$EXAM_STATE" \
    --domain "$DOMAIN" \
    --answers-dir "$EXAM_ANSWERS" \
    "$@"
