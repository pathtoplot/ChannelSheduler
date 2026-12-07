# ChannelScheduler

Plan a video pipeline and its publishing calendar. Every *plan* is a start
date plus an upload frequency (every N days, weeks or months); its videos sit
on the resulting slots. Moving a video can ripple every following video by the
same number of days, so the run slides along the timeline instead of leaving a
hole.

- **Timeline** (`/`) — plans, their rhythm, and each video's title, date,
  status (idea → scripted → filmed → edited → live), a description/notes box,
  and an information label (type or pick a suggestion).
- **Calendar** (`/calendar`) — one month grid across every plan. Drag a video
  onto another day to reschedule it; the "shift the following videos" box is
  ticked by default, so the rest of the run moves with it.
- **Export** (`/calendar.ics`) — every upload as an iCalendar feed, importable
  into any calendar app.

## Run

```bash
docker compose up -d --build          # http://127.0.0.1:8089
./deploy.sh                           # rebuild in place + health checks
```

The SQLite database lives in `./data/channelscheduler.db` (bind mount), so
rebuilding the image never loses the plans. Back up by copying that file.

The container publishes on dentdale's loopback only; the tailnet reaches it
through:

```bash
sudo tailscale serve --bg --https=8089 http://127.0.0.1:8089
```

which makes it https://dentdale.tuna-shaula.ts.net:8089/.

## Repository and backups

The source of truth is `/opt/channel-scheduler` on dentdale, pushed to
`git@github.com:pathtoplot/ChannelSheduler.git`.

```bash
git add -A && git commit -m "..."   # commit on dentdale
./scripts/push.sh                   # push to GitHub, then mirror to the cloud
./scripts/sync-cloud.sh             # mirror only
```

`scripts/sync-cloud.sh` copies the project to Nextcloud at
`Work/ChannelSheduler` (`/mnt/nextcloud/tomc/files/Work/ChannelSheduler` on
dentdale, then `occ files:scan`) and uploads the same mirror to OCIS
(`Work/ChannelSheduler` on cotterdale) over WebDAV. The SQLite database is
snapshotted with SQLite's backup API from inside the running container, so the
mirrored `data/channelscheduler.db` stays consistent while the app is in use.

Two database copies are kept in `data/`:

- `channelscheduler.db` — the latest snapshot, rewritten on every run.
- `backups/channelscheduler-YYYY-MM-DD.db` — one dated copy per day, with the
  last 7 kept (`KEEP_DAYS`, override with `KEEP_DAYS=14 ./scripts/sync-cloud.sh`).
  Older copies are pruned locally and deleted from OCIS to match.

`data/` is git-ignored, so none of these copies enter the public repository.

### Scheduled mirror

`systemd/channel-scheduler-sync.{service,timer}` run `scripts/sync-cloud.sh`
daily at 02:30 Europe/London, with `Persistent=true` so a run missed while the
machine was off happens after boot. Install or refresh with:

```bash
sudo ./scripts/install-timer.sh
systemctl start channel-scheduler-sync.service    # run it once now
journalctl -u channel-scheduler-sync.service -n 30
systemctl list-timers channel-scheduler-sync.timer
```

The timer only mirrors to Nextcloud and OCIS; it never commits or pushes to
git.

OCIS credentials live in `/opt/channel-scheduler/.ocis-webdav.env`, mode 0600
and git-ignored:

```
OCIS_WEBDAV_URL=https://<cotterdale-webdav-base>
OCIS_USER=<user>
OCIS_PASS=<password>
OCIS_DEST=Work/ChannelSheduler
```

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/state` | every plan with its videos, plus today's date |
| POST | `/api/plans` | create a plan and its first N videos |
| PATCH | `/api/plans/{id}` | rename, re-rhythm (`reflow`), recolour, re-time |
| DELETE | `/api/plans/{id}` | remove a plan and its videos |
| POST | `/api/plans/{id}/videos` | append videos on the plan's rhythm |
| POST | `/api/plans/{id}/normalise` | recompute every date from start + frequency |
| PATCH | `/api/videos/{id}` | title, info, status, notes, and `date` + `ripple` |
| DELETE | `/api/videos/{id}` | remove one video and reindex the rest |

`PATCH /api/videos/{id}` with `{"date": "YYYY-MM-DD", "ripple": true}` moves
that video and shifts every video after it in the same plan by the same number
of days. Moving a plan's first video also moves the plan's start date.
