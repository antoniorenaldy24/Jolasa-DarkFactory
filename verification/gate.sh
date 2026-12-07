#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export DF_RUN_ID="${DF_RUN_ID:-gate-$(date +%s)-$$}"

cleanup() {
  local cids nets
  cids=$(docker ps -aq --filter "label=darkfactory.run=${DF_RUN_ID}" 2>/dev/null || true)
  if [ -n "$cids" ]; then
    docker rm -f $cids >/dev/null 2>&1 || true
  fi
  nets=$(docker network ls -q --filter "label=darkfactory.run=${DF_RUN_ID}" 2>/dev/null || true)
  if [ -n "$nets" ]; then
    docker network rm $nets >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

exec python3 "${HERE}/lib/gate_core.py" "$@"
