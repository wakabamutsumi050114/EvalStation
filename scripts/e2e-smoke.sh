#!/usr/bin/env bash
# e2e-smoke.sh - full lifecycle on one session:
#   create -> import -> exec -> export -> submit -> verify -> destroy -> residue
# Run inside WSL2 Ubuntu with the server already running. No model is called.
set -uo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$PROJECT_DIR/scripts/_runtime.sh"
VENV="$(resolve_examctl_venv "$PROJECT_DIR")"
PY="$VENV/bin/python"
EXAMCTL="$PROJECT_DIR/scripts/examctl.sh"
SESSION="${1:-smoke-$(date +%s)}"
TMP_PKG="$PROJECT_DIR/packages/.smoke-$SESSION"
ANSWERS_LOG="$PROJECT_DIR/reports/e2e-$SESSION.log"
mkdir -p "$PROJECT_DIR/reports" "$TMP_PKG"
trap 'rm -rf "$TMP_PKG"' EXIT

PASS=0; FAIL=0
step() { echo "--- $* ---" | tee -a "$ANSWERS_LOG"; }
check() {
  local name="$1"; local json="$2"; local ok
  ok="$(printf '%s' "$json" | "$PY" -c 'import json,sys
try:
    d=json.load(sys.stdin)
except Exception:
    print("no"); raise SystemExit
print("yes" if d.get("ok") is True else "no")' 2>/dev/null)"
  if [[ "$ok" == "yes" ]]; then
    echo "PASS $name" | tee -a "$ANSWERS_LOG"; PASS=$((PASS+1))
  else
    echo "FAIL $name :: $json" | tee -a "$ANSWERS_LOG"; FAIL=$((FAIL+1))
  fi
}

echo "=== e2e smoke $(date -Is) session=$SESSION ===" | tee -a "$ANSWERS_LOG"
printf 'Task 1: write the answer to /workspace/answer.txt\n' > "$TMP_PKG/README.txt"
printf 'public task package, no secrets\n' > "$TMP_PKG/data.txt"

step "server-health"
OUT="$("$EXAMCTL" server-health)"; check server-health "$OUT"
step "create $SESSION"
OUT="$("$EXAMCTL" create --session "$SESSION")"; check create "$OUT"
step "verify-isolation"
OUT="$("$EXAMCTL" verify-isolation --session "$SESSION")"; check verify-isolation "$OUT"
step "import task package"
OUT="$("$EXAMCTL" import --session "$SESSION" --package "$TMP_PKG")"; check import "$OUT"
step "exec: inspect task dir"
OUT="$("$EXAMCTL" exec --session "$SESSION" -- ls -la /workspace/task)"; check exec-ls "$OUT"
step "exec: candidate writes an answer"
OUT="$("$EXAMCTL" exec --session "$SESSION" --shell -- 'printf "my answer 42\n" > /workspace/answer.txt && cat /workspace/answer.txt')"; check exec-write "$OUT"
step "exec: sandbox cannot reach the internet"
OUT="$("$EXAMCTL" exec --session "$SESSION" --timeout 20 -- python3 -c 'import socket,sys
try:
    socket.create_connection(("8.8.8.8",53),timeout=3); print("REACHED"); sys.exit(9)
except Exception as e:
    print("BLOCKED", type(e).__name__); sys.exit(0)')"; check exec-net-blocked "$OUT"
step "export answers"
OUT="$("$EXAMCTL" export --session "$SESSION")"; check export "$OUT"
step "submit and freeze"
OUT="$("$EXAMCTL" submit --session "$SESSION")"; check submit "$OUT"
step "verify sealed answers"
OUT="$("$EXAMCTL" verify-answers --session "$SESSION")"; check verify-answers "$OUT"
step "destroy"
OUT="$("$EXAMCTL" destroy --session "$SESSION")"; check destroy "$OUT"
step "verify-residue"
OUT="$("$EXAMCTL" verify-residue --session "$SESSION")"; check verify-residue "$OUT"

step "new sandbox must not contain the previous marker"
SESSION2="${SESSION}-b"
OUT="$("$EXAMCTL" create --session "$SESSION2")"; check create-second "$OUT"
OUT="$("$EXAMCTL" exec --session "$SESSION2" -- sh -c 'ls /workspace; test -f /workspace/answer.txt && echo LEAK || echo CLEAN')"; check no-carryover "$OUT"
OUT="$("$EXAMCTL" destroy --session "$SESSION2" --force-reason "e2e smoke: second sandbox has no answer by design")"; check destroy-second "$OUT"
OUT="$("$EXAMCTL" verify-residue --session "$SESSION2")"; check verify-residue-second "$OUT"

echo "=== e2e summary: PASS=$PASS FAIL=$FAIL (log: $ANSWERS_LOG) ===" | tee -a "$ANSWERS_LOG"
[[ "$FAIL" -eq 0 ]] || exit 1
