#!/usr/bin/env bash
# Shared runtime resolution for examctl scripts. No user-specific absolute paths.
resolve_examctl_venv() {
  local project_dir="$1"
  local venv="${EXAMCTL_VENV:-$project_dir/.venv}"
  if [[ ! -x "$venv/bin/python" && -x "$HOME/.examctl-venv/bin/python" ]]; then
    # Backward-compatible fallback for installations created before RC4.
    venv="$HOME/.examctl-venv"
  fi
  printf '%s\n' "$venv"
}
