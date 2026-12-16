#!/usr/bin/env bash
# _env.sh - shared locations for the project copy's isolated TEST runtime.
#
# This runtime never touches the production exam: it has its own OpenSandbox
# server port, its own API key, its own sqlite store, its own Docker publish
# port range, its own console port, its own state/answers/log dirs.
#
# Override with env vars if a port is taken:
#   EXAM_TEST_SERVER_PORT (default 19123)
#   EXAM_TEST_CONSOLE_PORT (default 19124)
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# Default test state lives in the project. For host-side acceptance runs the log
# file must be outside the scanned tree, so the dir can be overridden:
#   EXAM_TEST_STATE_DIR=/mnt/c/Temp/exam-test-state
STATE_TEST="${EXAM_TEST_STATE_DIR:-$PROJECT_DIR/state-test}"

SRV_PORT="${EXAM_TEST_SERVER_PORT:-19123}"
CON_PORT="${EXAM_TEST_CONSOLE_PORT:-19124}"
DOMAIN="127.0.0.1:$SRV_PORT"

# shellcheck disable=SC1091
source "$PROJECT_DIR/scripts/_runtime.sh"
VENV="$(resolve_examctl_venv "$PROJECT_DIR")"
PY="$VENV/bin/python"

LOG_DIR="$STATE_TEST/logs"
SRV_KEY_FILE="$STATE_TEST/server.env"
SRV_CONFIG="$STATE_TEST/opensandbox-server.toml"
SRV_PID_FILE="$STATE_TEST/server.pid"
CON_PID_FILE="$STATE_TEST/console.pid"
CON_LOG="$LOG_DIR/console.log"

# Everything the examctl side writes for this test run lives here, not in the
# production-shaped state/ or answers/ directories.
EXAM_STATE="$STATE_TEST/state"
EXAM_ANSWERS="$STATE_TEST/answers"
