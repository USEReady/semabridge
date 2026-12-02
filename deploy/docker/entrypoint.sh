#!/usr/bin/env sh
set -eu

MODE="${1:-api}"
if [ "$MODE" = "worker" ]; then
  exec semabridge worker
fi
exec semabridge serve --host 0.0.0.0 --port "${API_PORT:-8002}"

