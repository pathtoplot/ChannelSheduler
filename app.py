#!/usr/bin/env python3
"""ChannelScheduler — map out video creation and the publishing calendar.

A *plan* is a start date plus an upload frequency (every N days/weeks/months).
Its videos sit on regular slots. Moving one video can ripple every following
video by the same number of days, so the whole pipeline slides along the
timeline instead of leaving a hole.

Everything is stored in SQLite next to the app; the UI is a single static
page that keeps its state from /api/state.
"""

import calendar as month_calendar
import json
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8000"))
TZ_NAME = os.environ.get("TZ", "Europe/London")
DB_PATH = os.environ.get("DB_PATH") or os.path.join(BASE, "data", "channelscheduler.db")

STATUSES = ("idea", "scripted", "filmed", "edited", "live", "archived")
UNITS = ("days", "weeks", "months")
COLORS = (
    "#5b9dff",
    "#ff8a5c",
    "#a78bfa",
    "#3ddc97",
    "#f5c451",
    "#ff6fb1",
    "#38d0e8",
    "#b9d94b",
)
MAX_VIDEOS = 500
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

try:
    TZ = ZoneInfo(TZ_NAME)
except Exception:  # pragma: no cover - bad TZ env is a config error
    TZ = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    start_date  TEXT    NOT NULL,
    freq_value  INTEGER NOT NULL DEFAULT 1,
    freq_unit   TEXT    NOT NULL DEFAULT 'weeks',
    upload_time TEXT    NOT NULL DEFAULT '18:00',
    color       TEXT    NOT NULL DEFAULT '#5b9dff',
    prefix      TEXT    NOT NULL DEFAULT 'Video',
    notes       TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS videos (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id  INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    title    TEXT    NOT NULL,
    date     TEXT    NOT NULL,
    status   TEXT    NOT NULL DEFAULT 'idea',
    info     TEXT    NOT NULL DEFAULT '',
    notes    TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_videos_plan ON videos(plan_id, position);
CREATE INDEX IF NOT EXISTS idx_videos_date ON videos(date);
"""

_lock = threading.Lock()


# --------------------------------------------------------------------------
# storage


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def db():
    conn = connect()
    with _lock:
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db() -> None:
    directory = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(directory, exist_ok=True)
    with db() as conn:
        conn.executescript(SCHEMA)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(videos)")}
        if "info" not in columns:
            conn.execute(
                "ALTER TABLE videos ADD COLUMN info TEXT NOT NULL DEFAULT ''"
            )


def today() -> date:
    return datetime.now(TZ).date() if TZ else date.today()


# --------------------------------------------------------------------------
# date maths


def add_months(start: date, months: int) -> date:
    """Add whole months, clamping the day to the target month's length."""
    total = start.month - 1 + months
    year = start.year + total // 12
    month = total % 12 + 1
    day = min(start.day, month_calendar.monthrange(year, month)[1])
    return date(year, month, day)


def slot_date(start: date, value: int, unit: str, index: int) -> date:
    if unit == "months":
        return add_months(start, value * index)
    step = value * (7 if unit == "weeks" else 1)
    return start + timedelta(days=step * index)


# --------------------------------------------------------------------------
# validation


class BadRequest(Exception):
    pass


def as_text(value, field: str, max_length: int, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise BadRequest(f"{field} must be text")
    value = value.strip()
    if required and not value:
        raise BadRequest(f"{field} is required")
    if len(value) > max_length:
        raise BadRequest(f"{field} is too long (max {max_length})")
    return value


def as_int(value, field: str, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise BadRequest(f"{field} must be a whole number")
    if not low <= number <= high:
        raise BadRequest(f"{field} must be between {low} and {high}")
    return number


def as_date(value) -> date:
    if not isinstance(value, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", value):
        raise BadRequest("date must look like YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise BadRequest("that date does not exist")


def as_status(value: str) -> str:
    if value not in STATUSES:
        raise BadRequest("unknown status")
    return value


def as_time(value) -> str:
    if not isinstance(value, str) or not TIME_RE.match(value):
        raise BadRequest("upload_time must look like HH:MM")
    return value


def as_color(value) -> str:
    if not isinstance(value, str) or not COLOR_RE.match(value):
        raise BadRequest("color must be a hex value like #5b9dff")
    return value.lower()


# --------------------------------------------------------------------------
# serialisation


def video_json(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "plan_id": row["plan_id"],
        "position": row["position"],
        "title": row["title"],
        "date": row["date"],
        "status": row["status"],
        "info": row["info"],
        "notes": row["notes"],
    }


def plan_json(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "start_date": row["start_date"],
        "freq_value": row["freq_value"],
        "freq_unit": row["freq_unit"],
        "upload_time": row["upload_time"],
        "color": row["color"],
        "prefix": row["prefix"],
        "notes": row["notes"],
        "created_at": row["created_at"],
    }


def state() -> dict:
    with db() as conn:
        plans = conn.execute(
            "SELECT * FROM plans ORDER BY start_date, id"
        ).fetchall()
        videos = conn.execute(
            "SELECT * FROM videos ORDER BY plan_id, position, date"
        ).fetchall()
    grouped: dict[int, list] = {}
    for row in videos:
        grouped.setdefault(row["plan_id"], []).append(video_json(row))
    payload = []
    for row in plans:
        item = plan_json(row)
        item["videos"] = grouped.get(row["id"], [])
        payload.append(item)
    return {
        "today": today().isoformat(),
        "timezone": TZ_NAME,
        "statuses": list(STATUSES),
        "plans": payload,
    }


def get_plan(conn: sqlite3.Connection, plan_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
    if row is None:
        raise KeyError("plan not found")
    return row


def get_video(conn: sqlite3.Connection, video_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
    if row is None:
        raise KeyError("video not found")
    return row


# --------------------------------------------------------------------------
# operations


def next_color(conn: sqlite3.Connection) -> str:
    used = conn.execute("SELECT COUNT(*) FROM plans").fetchone()[0]
    return COLORS[used % len(COLORS)]


def reindex(conn: sqlite3.Connection, plan_id: int) -> None:
    rows = conn.execute(
        "SELECT id FROM videos WHERE plan_id = ? ORDER BY position, date, id",
        (plan_id,),
    ).fetchall()
    for index, row in enumerate(rows):
        conn.execute("UPDATE videos SET position = ? WHERE id = ?", (index, row["id"]))


def reflow(conn: sqlite3.Connection, plan: sqlite3.Row) -> None:
    """Recompute every video date from the plan's start date and frequency."""
    start = date.fromisoformat(plan["start_date"])
    rows = conn.execute(
        "SELECT id FROM videos WHERE plan_id = ? ORDER BY position, date, id",
        (plan["id"],),
    ).fetchall()
    for index, row in enumerate(rows):
        when = slot_date(start, plan["freq_value"], plan["freq_unit"], index)
        conn.execute(
            "UPDATE videos SET position = ?, date = ? WHERE id = ?",
            (index, when.isoformat(), row["id"]),
        )


def create_plan(data: dict) -> int:
    name = as_text(data.get("name"), "name", 80, required=True)
    start = as_date(data.get("start_date"))
    value = as_int(data.get("freq_value", 1), "freq_value", 1, 366)
    unit = data.get("freq_unit", "weeks")
    if unit not in UNITS:
        raise BadRequest("freq_unit must be days, weeks or months")
    upload_time = as_time(data.get("upload_time") or "18:00")
    prefix = as_text(data.get("prefix") or "Video", "prefix", 40)
    notes = as_text(data.get("notes") or "", "notes", 2000)
    count = as_int(data.get("count", 8), "count", 1, MAX_VIDEOS)

    with db() as conn:
        color = data.get("color")
        color = as_color(color) if color else next_color(conn)
        cursor = conn.execute(
            """INSERT INTO plans
               (name, start_date, freq_value, freq_unit, upload_time, color, prefix, notes, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                name,
                start.isoformat(),
                value,
                unit,
                upload_time,
                color,
                prefix,
                notes,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        plan_id = cursor.lastrowid
        for index in range(count):
            conn.execute(
                """INSERT INTO videos (plan_id, position, title, date, status, notes)
                   VALUES (?, ?, ?, ?, 'idea', '')""",
                (
                    plan_id,
                    index,
                    f"{prefix} {index + 1}".strip(),
                    slot_date(start, value, unit, index).isoformat(),
                ),
            )
    return plan_id


def update_plan(plan_id: int, data: dict) -> None:
    with db() as conn:
        plan = get_plan(conn, plan_id)
        name = plan["name"]
        start_text = plan["start_date"]
        value = plan["freq_value"]
        unit = plan["freq_unit"]
        upload_time = plan["upload_time"]
        color = plan["color"]
        prefix = plan["prefix"]
        notes = plan["notes"]

        if "name" in data:
            name = as_text(data["name"], "name", 80, required=True)
        if "start_date" in data:
            start_text = as_date(data["start_date"]).isoformat()
        if "freq_value" in data:
            value = as_int(data["freq_value"], "freq_value", 1, 366)
        if "freq_unit" in data:
            unit = data["freq_unit"]
            if unit not in UNITS:
                raise BadRequest("freq_unit must be days, weeks or months")
        if "upload_time" in data:
            upload_time = as_time(data["upload_time"])
        if "color" in data:
            color = as_color(data["color"])
        if "prefix" in data:
            prefix = as_text(data["prefix"], "prefix", 40)
        if "notes" in data:
            notes = as_text(data["notes"], "notes", 2000)

        conn.execute(
            """UPDATE plans
               SET name = ?, start_date = ?, freq_value = ?, freq_unit = ?,
                   upload_time = ?, color = ?, prefix = ?, notes = ?
               WHERE id = ?""",
            (name, start_text, value, unit, upload_time, color, prefix, notes, plan_id),
        )
        rhythm_changed = (start_text, value, unit) != (
            plan["start_date"],
            plan["freq_value"],
            plan["freq_unit"],
        )
        if rhythm_changed and data.get("reflow", True):
            reflow(conn, get_plan(conn, plan_id))


def append_videos(plan_id: int, data: dict) -> None:
    count = as_int(data.get("count", 1), "count", 1, 100)
    with db() as conn:
        plan = get_plan(conn, plan_id)
        prefix = as_text(data.get("prefix") or plan["prefix"], "prefix", 40)
        start_pos = conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM videos WHERE plan_id = ?",
            (plan_id,),
        ).fetchone()[0]
        start = date.fromisoformat(plan["start_date"])
        for offset in range(count):
            index = start_pos + offset
            conn.execute(
                """INSERT INTO videos (plan_id, position, title, date, status, notes)
                   VALUES (?, ?, ?, ?, 'idea', '')""",
                (
                    plan_id,
                    index,
                    f"{prefix} {index + 1}".strip(),
                    slot_date(start, plan["freq_value"], plan["freq_unit"], index).isoformat(),
                ),
            )


def normalise_plan(plan_id: int) -> None:
    with db() as conn:
        reflow(conn, get_plan(conn, plan_id))


def move_video(conn: sqlite3.Connection, row: sqlite3.Row, when: date, ripple: bool) -> None:
    old = date.fromisoformat(row["date"])
    delta = (when - old).days
    conn.execute(
        "UPDATE videos SET date = ? WHERE id = ?", (when.isoformat(), row["id"])
    )

    if ripple and delta:
        following = conn.execute(
            """SELECT id, date FROM videos
               WHERE plan_id = ? AND position > ?
               ORDER BY position, date, id""",
            (row["plan_id"], row["position"]),
        ).fetchall()
        for other in following:
            shifted = date.fromisoformat(other["date"]) + timedelta(days=delta)
            conn.execute(
                "UPDATE videos SET date = ? WHERE id = ?",
                (shifted.isoformat(), other["id"]),
            )

    first = conn.execute(
        "SELECT id FROM videos WHERE plan_id = ? ORDER BY position, id LIMIT 1",
        (row["plan_id"],),
    ).fetchone()
    if first is not None and first["id"] == row["id"]:
        conn.execute(
            "UPDATE plans SET start_date = ? WHERE id = ?",
            (when.isoformat(), row["plan_id"]),
        )


def update_video(video_id: int, data: dict) -> None:
    with db() as conn:
        row = get_video(conn, video_id)
        title = as_text(data["title"], "title", 200, required=True) if "title" in data else row["title"]
        status = as_status(data["status"]) if "status" in data else row["status"]
        info = as_text(data["info"], "info", 200) if "info" in data else row["info"]
        notes = as_text(data["notes"], "notes", 4000) if "notes" in data else row["notes"]
        conn.execute(
            "UPDATE videos SET title = ?, status = ?, info = ?, notes = ? WHERE id = ?",
            (title, status, info, notes, video_id),
        )
        if data.get("date") is not None and data.get("date") != "":
            move_video(conn, row, as_date(data["date"]), bool(data.get("ripple", False)))


def delete_video(video_id: int) -> None:
    with db() as conn:
        row = get_video(conn, video_id)
        conn.execute("DELETE FROM videos WHERE id = ?", (video_id,))
        reindex(conn, row["plan_id"])


def delete_plan(plan_id: int) -> None:
    with db() as conn:
        get_plan(conn, plan_id)
        conn.execute("DELETE FROM plans WHERE id = ?", (plan_id,))


# --------------------------------------------------------------------------
# calendar export


def ics_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def fold_line(line: str) -> str:
    """RFC 5545 wants content lines folded at 75 octets; ours are ASCII."""
    chunks = []
    while len(line.encode("utf-8")) > 75:
        chunks.append(line[:74])
        line = " " + line[74:]
    chunks.append(line)
    return "\r\n".join(chunks)


def build_ics() -> str:
    payload = state()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//ChannelScheduler//uploads//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:ChannelScheduler uploads",
        f"X-WR-TIMEZONE:{TZ_NAME}",
    ]
    for plan in payload["plans"]:
        hour, minute = plan["upload_time"].split(":")
        for video in plan["videos"]:
            start = datetime(
                *[int(part) for part in video["date"].split("-")],
                int(hour),
                int(minute),
            )
            end = start + timedelta(minutes=30)
            description = f"Status: {video['status']}"
            if video["info"]:
                description += f"\nInfo: {video['info']}"
            if video["notes"]:
                description += f"\n{video['notes']}"
            lines += [
                "BEGIN:VEVENT",
                f"UID:video-{video['id']}@channelscheduler",
                f"DTSTAMP:{stamp}",
                f"DTSTART;TZID={TZ_NAME}:{start.strftime('%Y%m%dT%H%M%S')}",
                f"DTEND;TZID={TZ_NAME}:{end.strftime('%Y%m%dT%H%M%S')}",
                f"SUMMARY:{ics_escape(plan['name'] + ': ' + video['title'])}",
                f"DESCRIPTION:{ics_escape(description)}",
                f"CATEGORIES:{video['status'].upper()}",
                "TRANSP:TRANSPARENT",
                "END:VEVENT",
            ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold_line(line) for line in lines) + "\r\n"


# --------------------------------------------------------------------------
# http


class Handler(BaseHTTPRequestHandler):
    server_version = "ChannelScheduler/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep container logs readable
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def _send(self, status: int, body: bytes, content_type: str, extra=None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj) -> None:
        self._send(
            status,
            json.dumps(obj).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"ok": False, "error": message})

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        if length > 1_000_000:
            raise BadRequest("request body too large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise BadRequest("body must be JSON")
        if not isinstance(data, dict):
            raise BadRequest("body must be a JSON object")
        return data

    # -- routing ---------------------------------------------------------

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html", "/calendar", "/calendar/", "/projected", "/projected/"):
                with open(os.path.join(BASE, "index.html"), "rb") as handle:
                    body = handle.read()
                self._send(200, body, "text/html; charset=utf-8")
            elif path == "/healthz":
                self._json(200, {"ok": True})
            elif path == "/api/state":
                self._json(200, {"ok": True, **state()})
            elif path == "/calendar.ics":
                body = build_ics().encode("utf-8")
                self._send(
                    200,
                    body,
                    "text/calendar; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="channelscheduler.ics"'},
                )
            else:
                self._error(404, "not found")
        except KeyError as exc:
            self._error(404, str(exc).strip("'"))
        except BadRequest as exc:
            self._error(400, str(exc))
        except Exception as exc:  # pragma: no cover
            print(f"GET {path} failed: {exc!r}", flush=True)
            self._error(500, "internal error")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._body()
            if path == "/api/plans":
                create_plan(body)
                self._json(200, {"ok": True, **state()})
                return
            match = re.match(r"^/api/plans/(\d+)/videos$", path)
            if match:
                append_videos(int(match.group(1)), body)
                self._json(200, {"ok": True, **state()})
                return
            match = re.match(r"^/api/plans/(\d+)/normalise$", path)
            if match:
                normalise_plan(int(match.group(1)))
                self._json(200, {"ok": True, **state()})
                return
            self._error(404, "not found")
        except KeyError as exc:
            self._error(404, str(exc).strip("'"))
        except BadRequest as exc:
            self._error(400, str(exc))
        except Exception as exc:  # pragma: no cover
            print(f"POST {path} failed: {exc!r}", flush=True)
            self._error(500, "internal error")

    def do_PATCH(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._body()
            match = re.match(r"^/api/plans/(\d+)$", path)
            if match:
                update_plan(int(match.group(1)), body)
                self._json(200, {"ok": True, **state()})
                return
            match = re.match(r"^/api/videos/(\d+)$", path)
            if match:
                update_video(int(match.group(1)), body)
                self._json(200, {"ok": True, **state()})
                return
            self._error(404, "not found")
        except KeyError as exc:
            self._error(404, str(exc).strip("'"))
        except BadRequest as exc:
            self._error(400, str(exc))
        except Exception as exc:  # pragma: no cover
            print(f"PATCH {path} failed: {exc!r}", flush=True)
            self._error(500, "internal error")

    def do_DELETE(self) -> None:
        path = urlparse(self.path).path
        try:
            match = re.match(r"^/api/plans/(\d+)$", path)
            if match:
                delete_plan(int(match.group(1)))
                self._json(200, {"ok": True, **state()})
                return
            match = re.match(r"^/api/videos/(\d+)$", path)
            if match:
                delete_video(int(match.group(1)))
                self._json(200, {"ok": True, **state()})
                return
            self._error(404, "not found")
        except KeyError as exc:
            self._error(404, str(exc).strip("'"))
        except BadRequest as exc:
            self._error(400, str(exc))
        except Exception as exc:  # pragma: no cover
            print(f"DELETE {path} failed: {exc!r}", flush=True)
            self._error(500, "internal error")


def main() -> None:
    init_db()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    print(f"ChannelScheduler on http://0.0.0.0:{PORT} (db {DB_PATH})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
