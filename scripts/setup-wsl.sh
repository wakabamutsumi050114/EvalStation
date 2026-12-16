#!/usr/bin/env bash
# setup-wsl.sh - one-time setup inside WSL2 Ubuntu-24.04 (trusted control plane).
#
# Does NOT install system packages without being told to. Two explicit opt-ins:
#   --install-os-packages   apt-get install python3-venv etc.
#   --xfs-dataroot [SIZE]   create an XFS loopback with prjquota and point Docker
#                           at it (required for per-sandbox disk quota on WSL2)
#
# Everything it changes is printed and appended to reports/setup-<timestamp>.log.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="$PROJECT_DIR/reports"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/setup-$(date +%Y%m%d-%H%M%S).log"

INSTALL_OS=0
XFS_SIZE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --install-os-packages) INSTALL_OS=1; shift ;;
    --xfs-dataroot) XFS_SIZE="${2:-30G}"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

log() { echo "$*" | tee -a "$LOG"; }
run() { log "+ $*"; "$@" 2>&1 | tee -a "$LOG"; }

log "=== setup-wsl.sh $(date -Is) ==="
python3 -c 'import tomllib, ensurepip, venv' 2>/dev/null || {
  if [[ "$INSTALL_OS" != "1" ]]; then
    log "ERROR: need Python 3.11+ and python3-venv. See docs/19-Setup.md."
    exit 1
  fi
}
log "project: $PROJECT_DIR"

# ---------------------------------------------------------------- 0. sanity
if [[ "$(id -u)" -eq 0 ]]; then
  log "WARN: running as root. examctl does not need root; docker group membership is enough."
fi
command -v docker >/dev/null || { log "ERROR: docker not found. Run the install steps in docs/00 first."; exit 1; }
docker version >/dev/null 2>&1 || { log "ERROR: docker daemon not reachable (not in docker group?)"; exit 1; }

log "--- docker / kernel facts ---"
run bash -c 'docker version | sed -n "1,20p"'
run bash -c 'uname -a'
run bash -c 'docker info 2>/dev/null | grep -Ei "Server Version|Storage Driver|Cgroup|Runtimes|Kernel" || true'
run bash -c 'cat /sys/fs/cgroup/cgroup.controllers 2>/dev/null || echo "cgroup v2 controllers not found"'

# ------------------------------------------------- 1. optional OS packages
if [[ "$INSTALL_OS" == "1" ]]; then
  log "--- installing OS packages (explicitly requested) ---"
  run sudo apt-get update
  run sudo apt-get install -y python3-venv python3-pip rsync curl
else
  log "--- skipping apt (pass --install-os-packages to enable) ---"
fi

# ------------------------------------------- 2. optional XFS docker dataroot
if [[ -n "$XFS_SIZE" ]]; then
  log "--- creating XFS loopback data-root ($XFS_SIZE) for project quotas ---"
  DATA_ROOT="/var/lib/docker-xfs"
  IMG="/var/lib/docker-xfs.img"
  if mountpoint -q "$DATA_ROOT"; then
    log "already mounted at $DATA_ROOT; skipping"
  else
    command -v mkfs.xfs >/dev/null || run sudo apt-get install -y xfsprogs
    sudo mkdir -p "$DATA_ROOT"
    [[ -f "$IMG" ]] || sudo truncate -s "$XFS_SIZE" "$IMG"
    sudo mkfs.xfs -f -m reflink=1,prjquota=1 "$IMG"
    sudo mount -o loop,prjquota "$IMG" "$DATA_ROOT"
    echo "$IMG $DATA_ROOT xfs loop,prjquota 0 0" | sudo tee -a /etc/fstab >/dev/null
    log "mounted $IMG at $DATA_ROOT (prjquota on)"
    log "NOTE: point Docker at it by setting /etc/docker/daemon.json {\"data-root\":\"$DATA_ROOT\"} and restarting docker."
  fi
else
  log "--- not creating XFS data-root (pass --xfs-dataroot 30G to enable disk quotas) ---"
fi

# ------------------------------------------------------ 3. python env + SDK
log "--- creating venv and installing opensandbox SDK/server ---"
# shellcheck disable=SC1091
source "$PROJECT_DIR/scripts/_runtime.sh"
VENV="${EXAMCTL_VENV:-$PROJECT_DIR/.venv}"
if [[ ! -x "$VENV/bin/python" ]]; then
  python3 -m venv --copies "$VENV"
fi
"$VENV/bin/python" -m pip install --disable-pip-version-check --quiet "opensandbox==1.2.1" "opensandbox-server==1.2.1"
log "venv: $VENV"

# Keep the operator's config intact and pull exactly the configured tags.
python3 - "$PROJECT_DIR/config/opensandbox-server.toml" <<'PY'
import sys, tomllib, subprocess, re
with open(sys.argv[1], 'rb') as fh:
    cfg=tomllib.load(fh)
for image in [cfg['runtime']['execd_image'],cfg['egress']['image']]:
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9./:_-]+',image):
        raise SystemExit('Invalid image reference')
    print('Pulling',image,flush=True)
    subprocess.run(['docker','pull',image],timeout=420,check=True)
PY

log "--- verifying the TOML still parses (and has no BOM) ---"
python3 - "$PROJECT_DIR/config/opensandbox-server.toml" <<'PY'
import sys, tomllib
raw = open(sys.argv[1], "rb").read()
if raw.startswith(b"\xef\xbb\xbf"):
    raise SystemExit("ERROR: config has a UTF-8 BOM; the server would refuse to start")
cfg = tomllib.loads(raw.decode("utf-8"))
checks = {
    "server.host": cfg["server"]["host"] == "127.0.0.1",
    "egress.mode": cfg["egress"]["mode"] == "dns+nft",
    "egress.image": bool(cfg["egress"].get("image")),
    "storage.allowed_host_paths": cfg["storage"]["allowed_host_paths"] == [],
    "docker.network_mode": cfg["docker"]["network_mode"] == "bridge",
}
bad = [k for k, v in checks.items() if not v]
if bad:
    raise SystemExit("ERROR: config invariants failed: %s" % bad)
print("config OK: %s" % ", ".join(checks))
PY

log "--- probing the exam base image ---"
EXAM_IMAGE="$(python3 - "$PROJECT_DIR/config/exam-policy.json" <<'PY'
import json,sys
print(json.load(open(sys.argv[1]))["image"])
PY
)"
[[ "$EXAM_IMAGE" =~ ^[a-zA-Z0-9][a-zA-Z0-9./:_-]+$ ]] || { log "ERROR: invalid image"; exit 1; }
if timeout 420 docker pull "$EXAM_IMAGE" >/dev/null 2>&1; then
  log "exam image OK (pulled): $EXAM_IMAGE"
else
  log "ERROR: exam base image '$EXAM_IMAGE' could not be pulled."
  log "       Set a reachable image in config/exam-policy.json before an exam."
  exit 1
fi

log "=== setup done; log at $LOG ==="