#!/usr/bin/env bash
# Mirror ChannelScheduler to Nextcloud and ownCloud Infinite Scale (OCIS).
#
#   ./scripts/sync-cloud.sh
#
# Nextcloud: rsync into the Work/ChannelSheduler folder Nextcloud serves from
# /mnt/nextcloud on dentdale, then ask Nextcloud to scan the folder.
# OCIS: upload the same mirror over WebDAV using the credentials in
# .ocis-webdav.env (mode 0600, git-ignored).
#
# The SQLite database is snapshotted with SQLite's backup API from inside the
# running container, so the copy stays consistent while the app is writing.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONTAINER="${CONTAINER:-channel-scheduler-app}"
NEXTCLOUD_DEST="${NEXTCLOUD_DEST:-/mnt/nextcloud/tomc/files/Work/ChannelSheduler}"
NEXTCLOUD_DEST="${NEXTCLOUD_DEST%/}/"
NEXTCLOUD_OCC_PATH="${NEXTCLOUD_OCC_PATH:-tomc/files/Work/ChannelSheduler}"
OCIS_ENV="${OCIS_ENV:-$ROOT/.ocis-webdav.env}"

log() { printf '==> %s\n' "$*"; }

log "Syncing source to Nextcloud ($NEXTCLOUD_DEST)"
mkdir -p "$NEXTCLOUD_DEST/data"
rsync -a --delete \
  --exclude '.git/' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude 'data/' \
  --exclude '.ocis-webdav.env' \
  "$ROOT/" "$NEXTCLOUD_DEST"

snapshot_db() {
  local dest="$1"
  mkdir -p "$(dirname "$dest")"
  if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx "$CONTAINER"; then
    docker exec -i "$CONTAINER" python - <<'PY'
import sqlite3

src = sqlite3.connect("/app/data/channelscheduler.db", timeout=10)
dst = sqlite3.connect("/tmp/channelscheduler-snapshot.db")
with dst:
    src.backup(dst)
dst.close()
src.close()
PY
    docker cp "$CONTAINER:/tmp/channelscheduler-snapshot.db" "$dest"
    docker exec "$CONTAINER" rm -f /tmp/channelscheduler-snapshot.db
  elif [ -f "$ROOT/data/channelscheduler.db" ]; then
    python3 - "$ROOT/data/channelscheduler.db" "$dest" <<'PY'
import sqlite3
import sys

src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=10)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
dst.close()
src.close()
PY
  else
    log "No database yet; skipping the DB snapshot."
    return 0
  fi
  log "Database snapshot written to $dest"
}

snapshot_db "$NEXTCLOUD_DEST/data/channelscheduler.db"
rm -f "$NEXTCLOUD_DEST/data/channelscheduler.db-wal" \
      "$NEXTCLOUD_DEST/data/channelscheduler.db-shm"

if docker ps --format '{{.Names}}' | grep -qx nextcloud-app; then
  log "Asking Nextcloud to scan $NEXTCLOUD_OCC_PATH"
  docker exec -u www-data nextcloud-app php occ files:scan --path="$NEXTCLOUD_OCC_PATH" >/dev/null 2>&1 \
    || log "Nextcloud scan failed (files were still copied)."
fi

if [ ! -f "$OCIS_ENV" ]; then
  log "No OCIS config at $OCIS_ENV; skipping the OCIS upload."
  log "Done."
  exit 0
fi

set -a
# shellcheck disable=SC1090
. "$OCIS_ENV"
set +a

OCIS_WEBDAV_URL="${OCIS_WEBDAV_URL%/}"
OCIS_DEST="${OCIS_DEST:-Work/ChannelSheduler}"
OCIS_HOST="$(printf '%s' "$OCIS_WEBDAV_URL" | sed -E 's#^https?://([^/]+).*$#\1#')"
OCIS_IP="${OCIS_IP:-$(tailscale status 2>/dev/null | awk '/[[:space:]]cotterdale[[:space:]]/{print $1; exit}')}"

CURL_RESOLVE=()
if [ -n "$OCIS_IP" ] && [ -n "$OCIS_HOST" ]; then
  CURL_RESOLVE=(--resolve "$OCIS_HOST:443:$OCIS_IP")
fi

mkcol() {
  curl -sS -o /dev/null -u "$OCIS_USER:$OCIS_PASS" "${CURL_RESOLVE[@]}" \
    -X MKCOL "$OCIS_WEBDAV_URL/$1" || true
}

mkcol_path() {
  local accum="" part
  local -a parts
  IFS='/' read -r -a parts <<< "$1"
  for part in "${parts[@]}"; do
    [ -z "$part" ] && continue
    accum="${accum:+$accum/}$part"
    mkcol "$accum"
  done
}

log "Uploading mirror to OCIS ($OCIS_DEST)"
mkcol_path "$OCIS_DEST"
uploaded=0
failed=0
while IFS= read -r -d '' file; do
  rel="${file#"$NEXTCLOUD_DEST"}"
  dir="$(dirname "$rel")"
  if [ "$dir" != "." ]; then
    mkcol_path "$OCIS_DEST/$dir"
  fi
  code=$(curl -sS -o /dev/null -w '%{http_code}' -u "$OCIS_USER:$OCIS_PASS" "${CURL_RESOLVE[@]}" \
    -T "$file" "$OCIS_WEBDAV_URL/$OCIS_DEST/$rel")
  case "$code" in
    200|201|204) uploaded=$((uploaded + 1)) ;;
    *) log "WARNING: upload $rel returned HTTP $code"; failed=$((failed + 1)) ;;
  esac
done < <(find "$NEXTCLOUD_DEST" -type f -print0)

verify=$(curl -sS -o /dev/null -w '%{http_code}' -u "$OCIS_USER:$OCIS_PASS" "${CURL_RESOLVE[@]}" \
  -X PROPFIND -H 'Depth: 0' "$OCIS_WEBDAV_URL/$OCIS_DEST/" || true)

log "OCIS: $uploaded file(s) uploaded, $failed failed, verify HTTP $verify"
[ "$failed" -eq 0 ] || exit 1
log "Done."
