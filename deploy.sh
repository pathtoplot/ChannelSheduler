#!/usr/bin/env bash
# Rebuild and restart ChannelScheduler in place on dentdale.
#
#   ./deploy.sh
#
# The source of truth for this app is /opt/channel-scheduler on dentdale, so
# this only rebuilds the image, restarts the container and checks both the
# loopback port and the tailnet route. Run it from dentdale itself or from any
# machine with ssh access to HOST.
set -euo pipefail

HOST="${HOST:-dentdale}"
REMOTE_DIR="${REMOTE_DIR:-/opt/channel-scheduler}"
PORT="${PORT:-8089}"
TAILNET="https://${HOST}.tuna-shaula.ts.net:${PORT}"

# Run a command on HOST: directly when already on it, over ssh otherwise.
on_host() {
  if [ "$(hostname -s)" = "${HOST}" ]; then
    bash -c "$1"
  else
    ssh "${HOST}" "$1"
  fi
}

echo "==> rebuilding container in ${REMOTE_DIR} on ${HOST}"
on_host "cd ${REMOTE_DIR} && docker compose up -d --build"

echo "==> waiting for health"
for _ in $(seq 1 40); do
  if on_host "curl -fsS http://127.0.0.1:${PORT}/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

echo "==> loopback health"
on_host "curl -fsS http://127.0.0.1:${PORT}/healthz"
echo

echo "==> tailnet health"
curl -fsS "${TAILNET}/healthz" || echo "tailnet check failed (is tailscale serve configured?)"
echo

echo "OK: ${TAILNET}/"
