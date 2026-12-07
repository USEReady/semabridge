#!/usr/bin/env sh
# Starts the SemaBridge demo: uvicorn (API, 127.0.0.1:8002) + nginx (UI and proxy, :8080).
# Everything the app writes goes to /data, so mounting one volume there keeps it across restarts.
set -eu

DATA=/data
mkdir -p "$DATA/output" "$DATA/runtime" "$DATA/projects" "$DATA/uploads" /tmp/nginx

# First start on an empty volume: seed the saved advisor assessments from the image.
if [ ! -f "$DATA/runtime/advisor_assessments.json" ] && [ -f /app/seed/advisor_assessments.json ]; then
  cp /app/seed/advisor_assessments.json "$DATA/runtime/advisor_assessments.json"
fi

# Paths the app resolves relative to its working directory -> the volume.
cd /app
for link in output:output .semabridge_runtime:runtime Config/projects:projects; do
  src="${link%%:*}"; dst="$DATA/${link##*:}"
  if [ -d "$src" ] && [ ! -L "$src" ]; then
    cp -rn "$src"/. "$dst"/ 2>/dev/null || true   # keep anything shipped in the image
    rm -rf "$src"
  fi
  [ -L "$src" ] || ln -s "$dst" "$src"
done

export SEMABRIDGE_COMPAT_STORE_PATH="${SEMABRIDGE_COMPAT_STORE_PATH:-$DATA/compat_store.json}"
export SEMABRIDGE_UPLOAD_DIR="${SEMABRIDGE_UPLOAD_DIR:-$DATA/uploads}"
export SEMABRIDGE_REPO_ROOT="${SEMABRIDGE_REPO_ROOT:-/app}"

# One API process only: the app keeps some state in memory (project cache, locks).
uvicorn semabridge.api.main:app --host 127.0.0.1 --port 8002 --workers 1 \
  --proxy-headers --forwarded-allow-ips='127.0.0.1' &
API_PID=$!

nginx -c /etc/nginx/semabridge.conf -g 'daemon off;' &
NGINX_PID=$!

# Stop the container if either process dies, so the platform restarts it.
term() { kill "$API_PID" "$NGINX_PID" 2>/dev/null || true; }
trap term TERM INT
while kill -0 "$API_PID" 2>/dev/null && kill -0 "$NGINX_PID" 2>/dev/null; do sleep 5; done
term
wait || true
exit 1
