#!/usr/bin/env bash
# run-acceptance-real.sh - host-side isolation acceptance (tests/acceptance.py)
# against the ISOLATED TEST server and the project copy.
#
#   bash run-acceptance-real.sh            # --all: create + destroy every sandbox
#
# Writes: <project>/answers/ (D: only), state-test/reports/acceptance-real/
# Does NOT touch the production server (18123) or the source project.
set -euo pipefail
# shellcheck source=_env.sh
. "$(dirname "${BASH_SOURCE[0]}")/_env.sh"

[[ -f "$SRV_KEY_FILE" ]] || { echo "ERROR: run start-test-server.sh first" >&2; exit 1; }
# shellcheck disable=SC1090
. "$SRV_KEY_FILE"
export OPEN_SANDBOX_API_KEY="$OPENSANDBOX_SERVER_API_KEY"
export EXAM_SANDBOX_DOMAIN="$DOMAIN"
export OPEN_SANDBOX_DOMAIN="$DOMAIN"
# acceptance.py resolves answers as <project-root>/answers; do NOT redirect it here,
# otherwise its manifest checks look in the wrong directory. Target answers/ is
# still D:-local and never the production one.
export PYTHONPATH="$PROJECT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p "$EXAM_ANSWERS" "$STATE_TEST/reports/acceptance-real"

cd "$PROJECT_DIR"
exec "$PY" tests/acceptance.py --all \
    --server-port "$SRV_PORT" \
    --project-root "$PROJECT_DIR" \
    --reports-dir "$STATE_TEST/reports/acceptance-real" \
    --python "$PY" "$@"
