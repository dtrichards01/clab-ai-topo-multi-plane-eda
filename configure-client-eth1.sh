#!/usr/bin/env bash
# Wrapper for configure-client-eth1.py — run on the clab host or with --ssh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${SCRIPT_DIR}/configure-client-eth1.py"

if [[ ! -f "$PY" ]]; then
  echo "Missing $PY" >&2
  exit 1
fi

# Default: query/configure via SSH on the HP lab server where clab runs.
LAB_HOST="${LAB_SSH_HOST:-100.124.186.50}"

exec python3 "$PY" --ssh "$LAB_HOST" "$@"
