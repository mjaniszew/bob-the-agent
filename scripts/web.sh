#!/usr/bin/env bash
# web.sh — build/test the React web dashboard (src/bob-harness/web) without
# Node on the host. Runs node:24.23.0-alpine in Docker (keep in sync with the
# web stage pin in dockerfiles/Dockerfile.hermes); node_modules lives in the
# named volume bob-web-node-modules so the bind mount stays clean.
#
# Usage:
#   scripts/web.sh install        npm ci (npm install when no lockfile)
#   scripts/web.sh build          npm ci && npm run build
#                                 -> src/bob-harness/bob_harness/gateway/static/app/
#   scripts/web.sh test [args]    npm ci && npx vitest run [args]
#   scripts/web.sh shell          interactive sh in the container
#
# Every command is non-interactive except `shell` (only `shell` gets -it).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${BOB_WEB_NODE_IMAGE:-node:24.23.0-alpine}"
NM_VOLUME="${BOB_WEB_NODE_MODULES_VOLUME:-bob-web-node-modules}"

run_node() {
  local tty_flags=()
  if [ "${1:-}" = "--tty" ]; then
    tty_flags=(-it)
    shift
  fi
  docker run --rm ${tty_flags[@]+"${tty_flags[@]}"} \
    -e CI=1 -e npm_config_update_notifier=false -e npm_config_fund=false \
    -e npm_config_audit=false \
    -v "$REPO/src/bob-harness:/w" \
    -v "$NM_VOLUME:/w/web/node_modules" \
    -w /w/web \
    "$IMAGE" sh -c "$1"
}

# npm ci when a lockfile exists, otherwise npm install (first scaffold).
INSTALL='if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi'

quote_args() {
  local out="" a
  for a in "$@"; do
    out+=" '${a//\'/\'\\\'\'}'"
  done
  printf '%s' "$out"
}

cmd="${1:-}"
[ $# -gt 0 ] && shift
case "$cmd" in
  install) run_node "$INSTALL" ;;
  build) run_node "$INSTALL && npm run build" ;;
  test) run_node "$INSTALL && npx vitest run$(quote_args "$@")" ;;
  shell) run_node --tty "$INSTALL; exec sh" ;;
  *)
    echo "Usage: $0 {install|build|test [vitest args]|shell}" >&2
    exit 2
    ;;
esac
