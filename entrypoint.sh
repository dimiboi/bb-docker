#!/bin/sh
set -eu
# Configure access on container loopback before opening the bridge listener.
bb-server --server-bind-host 127.0.0.1 --server-port 38886 &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null || true' EXIT
for _ in $(seq 1 90); do
  kill -0 "$pid"
  if curl -fsS -o /dev/null http://127.0.0.1:38886/ 2>/dev/null; then break; fi
  sleep 1
done
bb settings experiment serverRoutes true >/dev/null
bb access require-sign-in on
