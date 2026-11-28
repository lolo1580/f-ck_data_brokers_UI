#!/bin/sh
set -eu

DATA="${FDB_HOME:-/app/data}"
PUBLIC="${FDB_UI_PUBLIC_URL:-http://127.0.0.1:${FDB_UI_PORT:-8080}/}"
export FDB_UI_PUBLIC_URL="$PUBLIC"

mkdir -p "$DATA/logs" "$DATA/outbox"
if [ ! -f "$DATA/learned.json" ]; then
  cp /app/defaults/learned.json "$DATA/learned.json"
fi
chmod 700 "$DATA" "$DATA/logs" "$DATA/outbox" 2>/dev/null || true
chmod 600 "$DATA/learned.json" 2>/dev/null || true

if [ "$#" -gt 0 ]; then
  case "$1" in
    fdb_ui.py|./fdb_ui.py)
      shift
      exec python -m fdb_web --host 0.0.0.0 --port 8080 --public-url "$PUBLIC" "$@"
      ;;
    -*)
      exec python -m fdb_web --host 0.0.0.0 --port 8080 --public-url "$PUBLIC" "$@"
      ;;
    python|python3)
      exec "$@"
      ;;
    *)
      exec python "$@"
      ;;
  esac
fi

exec python -m fdb_web --host 0.0.0.0 --port 8080 --public-url "$PUBLIC"
