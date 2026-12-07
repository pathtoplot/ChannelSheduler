#!/usr/bin/env bash
# Install (or refresh) the daily ChannelScheduler cloud-mirror timer.
#
#   sudo ./scripts/install-timer.sh
#
# The timer runs scripts/sync-cloud.sh as tomc. It never commits or pushes to
# git; that stays a manual step.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SUDO="${SUDO:-sudo}"
UNIT_DIR="/etc/systemd/system"

$SUDO install -m 0644 "$ROOT/systemd/channel-scheduler-sync.service" \
  "$UNIT_DIR/channel-scheduler-sync.service"
$SUDO install -m 0644 "$ROOT/systemd/channel-scheduler-sync.timer" \
  "$UNIT_DIR/channel-scheduler-sync.timer"
$SUDO systemctl daemon-reload
$SUDO systemctl enable --now channel-scheduler-sync.timer

systemctl list-timers --no-pager channel-scheduler-sync.timer
