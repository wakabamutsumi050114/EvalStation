#!/usr/bin/env bash
# run-console-e2e.sh - run the frozen HTTP contract test against the TEST console.
#
#   bash run-console-e2e.sh --skip-docker
#   bash run-console-e2e.sh --only lifecycle
#   bash run-console-e2e.sh            # everything (needs Docker)
#
# Extra args are passed straight to tests/console_e2e.py.
set -euo pipefail
# shellcheck source=_env.sh
. "$(dirname "${BASH_SOURCE[0]}")/_env.sh"

cd "$PROJECT_DIR"
exec "$PY" tests/console_e2e.py --base-url "http://127.0.0.1:$CON_PORT" "$@"
