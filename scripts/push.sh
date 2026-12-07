#!/usr/bin/env bash
# Push ChannelScheduler to GitHub, then mirror it to Nextcloud and OCIS.
#
#   ./scripts/push.sh
#
# Commit your changes first; this does not commit for you.
set -euo pipefail
cd "$(dirname "$0")/.."

branch="$(git rev-parse --abbrev-ref HEAD)"
if [ -n "$(git status --porcelain)" ]; then
  echo "note: uncommitted changes are not part of this push" >&2
fi

echo "==> Pushing $branch to GitHub..."
git push origin "$branch"

echo "==> Mirroring to Nextcloud and OCIS..."
./scripts/sync-cloud.sh
