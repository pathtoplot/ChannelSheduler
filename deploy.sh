#!/usr/bin/env bash
# Rebuild and restart ChannelScheduler in place on dentdale.
#
#   ./deploy.sh
#
# The source of truth for this app is /opt/channel-scheduler on dentdale, so
# this only rebuilds the image, restarts the container and checks both the
# loopback port and the tailnet route.
set -euo pipefail

HOST="${HOST:-dentdale}"
REMOTE_DIR="${REMOTE_DIR:-/opt/channel-scheduler}"
PORT="${PORT:-8089}"
TAILNET="https://${HOST}.tuna-shaula.ts.net:${PORT}"

echo "==> rebuilding container in ${REMOTE_DIR} on ${HOST}"
ssh "${HOST}" "cd ${REMOTE_DIR} && docker compose up -d --build"

echo "==> waiting for health"
for _ in $(seq 1 40); do
  if ssh "${HOST}" "curl -fsS http://127.0.0.1:${PORT}/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

echo "==> loopback health"
ssh "${HOST}" "curl -fsS http://127.0.0.1:${PORT}/healthz"
echo

echo "==> tailnet health"
curl -fsS "${TAILNET}/healthz" || echo "tailnet check failed (is tailscale serve configured?)"
echo

echo "OK: ${TAILNET}/"
