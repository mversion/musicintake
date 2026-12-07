"""A permanent record of everything the app did, stored in %APPDATA%\\MusicIntake\\history.sqlite."""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from .settings import app_data_dir

log = logging.getLogger(__name__)

DB_FILE = app_data_dir() / "history.sqlite"

FILED = "filed"
REPLACED = "replaced"
RECYCLED = "recycled"
REVIEW = "review"
DELETED = "deleted"
FAILED = "failed"

ACTION_TEXT = {
    FILED: "Filed",
    REPLACED: "Replaced older copy",
    RECYCLED: "Duplicate – recycled",
    REVIEW: "Sent to review",
    DELETED: "Deleted by you",
    FAILED: "Failed",
}
COLUMNS = ("ts", "action", "trigger", "artist", "album", "year", "release_id", "similarity",
           "quality", "tracks", "source", "location", "note")


def _connect(db: Path = DB_FILE) -> sqlite3.Connection:
    conn = sqlite3.connect(db, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY, ts TEXT, action TEXT, trigger TEXT, artist TEXT, album TEXT,
        year TEXT, release_id TEXT, similarity REAL, quality TEXT, tracks INTEGER,
        source TEXT, location TEXT, note TEXT)""")
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    return conn


def record(plan, action: str, note: str = "", trigger: str = "manual",
           location: Path | None = None, db: Path = DB_FILE) -> None:
    """Add one entry. Never raises: a history problem must not stop the real work."""
    try:
        info = plan.candidate.info if plan.candidate else None
        qualities = sorted({a.quality for a in plan.audio})
        row = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "action": action,
            "trigger": trigger,
            "artist": info.artist if info else "",
            "album": info.album if info else plan.source.name,
            "year": str(plan.album_values.get("year", "") or (info.year if info else "") or ""),
            "release_id": (info.album_id or "") if info else "",
            "similarity": round(plan.candidate.similarity, 1) if plan.candidate else None,
            "quality": ", ".join(qualities),
            "tracks": len(plan.audio),
            "source": str(plan.source.path),
            "location": str(location or plan.dest_dir or plan.source.path),
            "note": note,
        }
        with _connect(db) as conn:
            conn.execute(f"INSERT INTO events ({', '.join(COLUMNS)}) VALUES "
                         f"({', '.join('?' * len(COLUMNS))})", [row[c] for c in COLUMNS])
    except Exception:
        log.exception("Couldn't write to the history")


def search(text: str = "", action: str | None = None, limit: int = 5000,
           db: Path = DB_FILE) -> list[sqlite3.Row]:
    sql = "SELECT * FROM events WHERE 1=1"
    args: list = []
    for word in text.split():
        like = f"%{word}%"
        sql += (" AND (artist LIKE ? OR album LIKE ? OR year LIKE ? OR source LIKE ? "
                "OR location LIKE ? OR note LIKE ? OR quality LIKE ?)")
        args += [like] * 7
    if action:
        sql += " AND action = ?"
        args.append(action)
    sql += " ORDER BY ts DESC, id DESC LIMIT ?"
    args.append(limit)
    with _connect(db) as conn:
        return conn.execute(sql, args).fetchall()


# One-time import of runs made before the history existed -------------------

_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ (\S+): (.*)$")
_BEST = re.compile(r"^\s*best: (.+?) \[([0-9a-f-]{36})\] ([\d.]+)%$")


def backfill_from_log(log_dir: Path, db: Path = DB_FILE) -> int:
    """Rebuild history entries from musicintake.log (and its rotated copies), once."""
    with _connect(db) as conn:
        if conn.execute("SELECT value FROM meta WHERE key='backfilled'").fetchone():
            return 0
        conn.execute("INSERT OR REPLACE INTO meta VALUES ('backfilled', ?)",
                     (datetime.now().isoformat(timespec="seconds"),))
    logs = sorted(log_dir.glob("musicintake.log*"), key=lambda p: p.stat().st_mtime)
    best: dict[str, tuple[str, str, str, float]] = {}  # source name -> artist, album, mbid, similarity
    current = ""
    applying: dict[str, tuple[str, str]] = {}  # source name -> (destination, timestamp)
    rows = []

    def add(ts, action, name, location, note):
        artist, album, mbid, sim = best.get(name, ("", name, "", None))
        year = m.group(1) if (m := re.search(r" - (\d{4}) - ", Path(location).name)) else ""
        rows.append((ts.replace(" ", "T"), action, "imported", artist, album, year, mbid, sim, "",
                     None, name, location, note))

    for path in logs:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            m = _LINE.match(line)
            if not m:
                continue
            ts, logger, msg = m.groups()
            if msg.startswith("Planning "):
                current = msg[len("Planning "):]
            elif (b := _BEST.match(msg)) and current:
                artist, _, album = b.group(1).partition(" - ")
                best[current] = (artist, album or b.group(1), b.group(2), float(b.group(3)))
            elif msg.startswith("Applying ") and " -> " in msg:
                name, _, dest = msg[len("Applying "):].partition(" -> ")
                applying["last"] = (name, dest)
            elif msg.strip().startswith("done: Moved to ") and "last" in applying:
                name, dest = applying.pop("last")
                add(ts, FILED, name, dest, "Imported from the log")
            elif msg.startswith("Apply failed for "):
                name = msg[len("Apply failed for "):]
                applying.pop("last", None)
                add(ts, FAILED, name, "", "Imported from the log")
            elif logger.endswith("executor") and msg.startswith("Moved ") and " to " in msg:
                name, _, where = msg[len("Moved "):].rpartition(" to ")
                add(ts, REVIEW, name, where, "Imported from the log")
    if rows:
        with _connect(db) as conn:
            conn.executemany(f"INSERT INTO events ({', '.join(COLUMNS)}) VALUES "
                             f"({', '.join('?' * len(COLUMNS))})", rows)
    log.info("History: imported %d earlier action(s) from the log.", len(rows))
    return len(rows)
