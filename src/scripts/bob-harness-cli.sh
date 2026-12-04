#!/usr/bin/env bash
# bob-harness terminal CLI: `docker exec bob-the-agent bob-harness sessions`.
# Runs as the hermes user so a root docker exec never writes root-owned files.
set -euo pipefail
cmd=(env HOME=/opt/data/hermes PYTHONPATH=/app/bob-harness /opt/bob-harness-venv/bin/python -m bob_harness.cli "$@")
if [ "$(id -u)" = "0" ]; then
  exec setpriv --reuid=hermes --regid=hermes --init-groups "${cmd[@]}"
fi
exec "${cmd[@]}"
