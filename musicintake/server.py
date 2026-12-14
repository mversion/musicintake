"""Engine server for the Tauri app: JSON lines over stdin/stdout.

Requests:  {"id": 1, "method": "scan", "params": {}}
Replies:   {"id": 1, "result": ...}   or   {"id": 1, "error": "..."}
Events:    {"event": "album", "data": {...}}   (any time, unasked)

Quick requests (reading state, editing a tag) are answered at once. Work that
takes a while (scanning, filing, deleting, re-matching) runs one job at a time
on a worker thread, replies {"queued": true} and reports through events. The
watcher runs on its own thread but takes the same lock, so it never works on
an album at the same time as you.

stdout carries only this protocol; logging goes to the log file and is also
forwarded as "log" events.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import queue
import sys
import threading
import time
from collections import Counter
from dataclasses import asdict, fields
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__, autostart, history, planner, sticky, tray_visibility, updater
from .planner import (BLOCKED, CLEAN, DELETED, DONE, DUPLICATE, FAILED, RECYCLED, REVIEW,
                      AlbumPlan, flag_shared_destinations, plan_album)
from .scanner import SourceAlbum, review_albums, scan_source
from .settings import Settings, app_data_dir

log = logging.getLogger("musicintake.server")

QUEUED, WORKING, DOWNLOADING = "queued", "working", "downloading"
STATUS_TEXT = {
    CLEAN: "Ready", REVIEW: "Needs review", BLOCKED: "Blocked", DUPLICATE: "Already in library",
    DONE: "Filed", RECYCLED: "Duplicate, recycled", DELETED: "Deleted", FAILED: "Failed",
    QUEUED: "Waiting", WORKING: "Working", DOWNLOADING: "Downloading",
}
TAG_ORDER = [
    "TITLE", "ARTIST", "ALBUM", "ALBUMARTIST", "ALBUM ARTIST", "DATE", "ORIGINALDATE",
    "ORIGINALYEAR", "GENRE", "TRACKNUMBER", "TOTALTRACKS", "DISCNUMBER", "TOTALDISCS", "LABEL",
    "MEDIA", "RELEASETYPE", "RELEASESTATUS", "MUSICBRAINZ_ALBUMTYPE", "MUSICBRAINZ_ALBUMSTATUS",
    "MUSICBRAINZ_ALBUMID", "MUSICBRAINZ_ALBUMARTISTID", "MUSICBRAINZ_ARTISTID",
    "MUSICBRAINZ_RELEASEGROUPID", "MUSICBRAINZ_TRACKID", "MUSICBRAINZ_RELEASETRACKID",
]
FINISHED = (DONE, RECYCLED, DELETED)


def _mmss(seconds) -> str:
    s = int(round(seconds or 0))
    return f"{s // 60}:{s % 60:02d}"


def _thumb(data: bytes | None, size: int) -> str | None:
    """A small JPEG data URL for the interface (full covers can be several MB)."""
    if not data:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            im = im.convert("RGB")
            im.thumbnail((size, size))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None


def classic_app_running() -> bool:
    """True while the Qt version of MusicIntake runs: its single-instance pipe exists."""
    import getpass

    try:
        return f"MusicIntake-{getpass.getuser()}" in os.listdir("\\\\.\\pipe\\")
    except OSError:
        return False


class Entry:
    def __init__(self, album: SourceAlbum) -> None:
        self.album = album
        self.plan: AlbumPlan | None = None
        self.state = QUEUED
        self.thumbs: dict[int, str | None] = {}

    @property
    def status(self) -> str:
        return self.plan.status if self.plan and self.state not in (QUEUED, WORKING, DOWNLOADING) else self.state


class Engine:
    def __init__(self, out) -> None:
        self.out = out  # the real stdout; sys.stdout itself points at stderr
        self.settings = Settings.load()
        self.entries: dict[int, Entry] = {}
        self.next_id = 1
        self.lock = threading.RLock()        # held while an album is being worked on
        self.out_lock = threading.Lock()
        self.jobs: queue.Queue = queue.Queue()
        self.busy = False
        self.paused = False
        self.stopping = False
        from .watcher import Watcher

        self.watcher = Watcher(self.settings)
        self._review_count = -1
        self.classic_running = False
        self.update: updater.UpdateInfo | None = None
        self.update_notified: str | None = None
        self.updating = False
        threading.Thread(target=self._job_loop, daemon=True, name="jobs").start()
        threading.Thread(target=self._watch_loop, daemon=True, name="watch").start()
        threading.Thread(target=self._maintenance_loop, daemon=True, name="maintenance").start()

    # Output ------------------------------------------------------------------

    def send(self, obj: dict) -> None:
        line = json.dumps(obj, default=str, ensure_ascii=False)
        with self.out_lock:
            self.out.write(line + "\n")
            self.out.flush()

    def event(self, name: str, data) -> None:
        self.send({"event": name, "data": data})

    # Albums --------------------------------------------------------------------

    def _upsert(self, album: SourceAlbum, origin: Path | None = None) -> int:
        paths = {str(album.path).lower()}
        if origin:
            paths.add(str(origin).lower())
        for key, e in self.entries.items():
            if str(e.album.path).lower() in paths:
                e.album = album
                return key
        key = self.next_id
        self.next_id += 1
        self.entries[key] = Entry(album)
        return key

    def _thumb_for(self, e: Entry, size: int) -> str | None:
        if size not in e.thumbs:
            cover = e.plan.cover if e.plan else None
            pick = cover.chosen or cover.current if cover else None
            e.thumbs[size] = _thumb(pick.data if pick else None, size)
        return e.thumbs[size]

    def summary(self, key: int) -> dict:
        e = self.entries[key]
        p = e.plan
        info = p.candidate.info if p and p.candidate else None
        edits = p.tracks[0].edits if p and p.tracks else {}
        return {
            "id": key,
            "folder": e.album.name,
            "album": edits.get("ALBUM") or (info.album if info else e.album.name),
            "artist": edits.get("ALBUMARTIST") or (info.artist if info else ""),
            "status": e.status,
            "statusText": STATUS_TEXT.get(e.status, e.status),
            "similarity": round(p.candidate.similarity, 1) if p and p.candidate else None,
            "inReview": e.album.in_review,
            "thumb": self._thumb_for(e, 96) if p else None,
            "result": p.result if p else "",
        }

    def _emit_album(self, key: int) -> None:
        self.event("album", self.summary(key))
        self._emit_review_count()

    def _emit_review_count(self) -> None:
        s = self.settings
        count = 0
        if s.source_dir and Path(s.source_dir).is_dir():
            count = len(review_albums(Path(s.source_dir), s.review_folder_name))
        if count != self._review_count:
            self._review_count = count
            self.event("reviewCount", count)

    def detail(self, key: int) -> dict:
        e = self.entries[key]
        p = e.plan
        out = self.summary(key)
        out["sourcePath"] = str(e.album.path)
        if p is None:
            return out
        remove = {t.upper() for t in self.settings.remove_tags}
        cand = p.candidate
        out.update({
            "destPath": str(p.dest_dir) if p.dest_dir else None,
            "thumbLarge": self._thumb_for(e, 480),
            "alerts": [{"level": a.level, "message": a.message, "kind": a.kind} for a in p.alerts],
            "acceptBlocker": p.accept_blocker,
            "canDelete": p.status not in FINISHED and not p.source.loose and p.source.path.exists(),
            "audio": self._audio(p),
            "genre": {"before": sorted({g for a in p.audio for g in a.tags.get("GENRE", [])}),
                      "after": p.genre},
            "cover": self._cover(e, p),
            "files": [{"index": t.index, "src": t.src.name, "dest": t.dest_name,
                       "length": _mmss(t.audio.length), "mbLength": _mmss(t.mb_length),
                       "quality": t.audio.quality} for t in p.tracks],
            "tags": [self._tag_rows(t, remove) for t in p.tracks],
            "edited": sum(1 for t in p.tracks if t.edits),
            "library": next((a.message for a in p.alerts
                             if a.kind in ("replace", "duplicate", "edition", "library_better")), None),
        })
        if cand:
            info = cand.info
            out["match"] = {
                "artist": info.artist, "album": info.album, "year": info.year, "country": info.country,
                "media": info.media, "label": info.label, "tracks": len(info.tracks),
                "albumId": info.album_id, "link": f"https://musicbrainz.org/release/{info.album_id}",
                "similarity": round(cand.similarity, 1),
            }
            out["comparison"] = self._comparison(p)
            out["tracklist"] = self._tracklist(p)
        if p.match:
            out["candidates"] = [{
                "albumId": c.info.album_id, "label": c.label, "similarity": round(c.similarity, 1),
                "chosen": bool(cand and c.info.album_id == cand.info.album_id),
                "differences": [{"key": d.key, "points": round(d.points, 1), "text": d.text}
                                for d in c.differences if d.points >= 0.1],
                "trackNotes": c.track_notes, "tracklistMatches": c.tracklist_matches,
            } for c in p.match.candidates]
        return out

    def _audio(self, p: AlbumPlan) -> dict:
        return {"tracks": len(p.audio), "length": _mmss(sum(a.length for a in p.audio)),
                "sizeMB": round(sum(a.size for a in p.audio) / 1024 ** 2),
                "qualities": sorted({a.quality for a in p.audio})}

    def _cover(self, e: Entry, p: AlbumPlan) -> dict | None:
        c = p.cover
        if not c:
            return None
        def describe(x):
            return {"size": x.size_text, "source": x.source} if x else None
        return {"current": describe(c.current), "chosen": describe(c.chosen),
                "kept": c.chosen is not None and c.chosen is c.current,
                "online": [f"{x.source} {x.size_text}" for x in c.online],
                "embedMax": self.settings.embed_cover_max}

    def _tag_rows(self, t, remove) -> dict:
        before, after = t.audio.tags, t.after_tags(remove)
        present = set(before) | set(after) | set(t.edits)
        keys = [k for k in TAG_ORDER if k in present] + sorted(k for k in present if k not in TAG_ORDER)
        return {"name": t.dest_name, "rows": [
            {"key": k, "before": "; ".join(before.get(k, [])), "after": "; ".join(after.get(k, [])),
             "edited": k in t.edits} for k in keys]}

    def _comparison(self, p: AlbumPlan) -> list[dict]:
        """Your files vs MusicBrainz, field by field, with what each difference cost."""
        info = p.candidate.info
        costs = {d.key: round(d.points, 1) for d in p.candidate.differences if d.points >= 0.1}

        def common(*tags):
            values = Counter(v for a in p.audio for tag in tags for v in a.tags.get(tag, [])[:1])
            return values.most_common(1)[0][0] if values else ""

        files_year = common("DATE", "YEAR")[:4]
        rows = [
            ("artist", "Artist", common("ALBUMARTIST", "ALBUM ARTIST", "ARTIST"), info.artist, "ALBUMARTIST"),
            ("album", "Album", common("ALBUM"), info.album, "ALBUM"),
            ("year", "Year", files_year, str(info.year or ""), None),
            ("label", "Record label", common("LABEL", "PUBLISHER"), info.label or "", "LABEL"),
            ("media", "Media", common("MEDIA"), info.media or "", "MEDIA"),
            ("tracks", "Tracks", str(len(p.audio)), str(len(info.tracks)), None),
        ]
        out = []
        for key, name, ours, theirs, tag in rows:
            cost = costs.get(key) if key != "tracks" else costs.get("missing_tracks") or costs.get("unmatched_tracks")
            out.append({"key": key, "name": name, "ours": ours, "theirs": theirs, "cost": cost,
                        "differs": bool(cost) or (ours and theirs and ours != theirs and key != "year"),
                        "keepTag": tag if ours and ours != theirs else None})
        return out

    def _tracklist(self, p: AlbumPlan) -> dict:
        cand = p.candidate
        notes = {}
        for note in cand.track_notes:
            head, _, rest = note.partition(": ")
            notes[head.replace("Track ", "")] = rest
        rows = [{"n": t.index, "title": t.core.get("TITLE", ""), "length": _mmss(t.audio.length),
                 "note": notes.get(str(t.index), "")} for t in p.tracks]
        return {"matches": cand.tracklist_matches, "rows": rows,
                "missing": [f"{t.index}. {t.title}" for t in cand.missing_tracks],
                "extra": [x.name for x in cand.extra_files]}

    # Jobs ----------------------------------------------------------------------

    def _job_loop(self) -> None:
        while True:
            fn, args = self.jobs.get()
            with self.lock:
                self.busy = True
                self.event("busy", True)
                try:
                    fn(*args)
                except Exception as exc:
                    log.exception("Job failed")
                    self.event("error", str(exc))
                finally:
                    self.busy = False
                    self.event("busy", False)

    def _job_scan(self) -> None:
        s = self.settings
        albums = scan_source(Path(s.source_dir), s.review_folder_name, s.leftovers_folder_name) \
            if s.source_dir and Path(s.source_dir).is_dir() else []
        self.entries.clear()
        keys = [self._upsert(a) for a in albums]
        self.event("albums", [self.summary(k) for k in keys])
        for key in keys:
            self._plan(key, None)
        flag_shared_destinations([self.entries[k].plan for k in keys if self.entries[k].plan])
        self.event("albums", [self.summary(k) for k in keys])
        self.event("scanFinished", len(keys))

    def _plan(self, key: int, release_id: str | None) -> None:
        e = self.entries[key]
        e.state = WORKING
        e.thumbs.clear()
        self._emit_album(key)
        try:
            e.plan = plan_album(e.album, self.settings, release_id)
            e.album = e.plan.source
        except Exception as exc:
            log.exception("Planning failed for %s", e.album.name)
            e.plan = AlbumPlan(source=e.album)
            e.plan.add("error", f"Unexpected error while planning: {exc}")
            e.plan.update_status()
        e.state = e.plan.status
        self._emit_album(key)

    def _job_file(self, key: int) -> None:
        """You accepted an album: file it and say when it's done."""
        self._job_action(key, "accept")
        self._tell_sticky([key])

    def _tell_sticky(self, keys: list[int]) -> None:
        sticky.albums_filed([p for k in keys if (p := self.entries[k].plan) and p.status == DONE],
                            self.settings)

    def _job_action(self, key: int, action: str) -> None:
        from .executor import ApplyError, apply_plan, delete_album, move_to_review, recycle_duplicate

        e = self.entries[key]
        p = e.plan
        e.state = WORKING
        self._emit_album(key)
        try:
            if action == "accept":
                apply_plan(p, self.settings, accept=True)
            elif action == "apply":
                apply_plan(p, self.settings)
            elif action == "delete":
                delete_album(p, self.settings)
            elif action == "recycle":
                recycle_duplicate(p, self.settings)
            elif action == "review":
                move_to_review(p, self.settings)
            e.album = p.source
        except ApplyError as exc:
            self.event("notify", {"title": f"Couldn't finish {p.title}", "body": str(exc), "level": "error"})
        e.state = p.status
        self._emit_album(key)
        self.event("historyChanged", True)

    def _job_process(self) -> None:
        applied = []
        for key, e in list(self.entries.items()):
            p = e.plan
            if p is None or p.status in FINISHED + (FAILED,):
                continue
            if p.status == CLEAN:
                self._job_action(key, "apply")
                applied.append(key)
            elif p.status == DUPLICATE:
                self._job_action(key, "recycle")
            elif not p.source.in_review and not p.source.loose:
                self._job_action(key, "review")
        self._tell_sticky(applied)

    # Watching ------------------------------------------------------------------

    def _watch_loop(self) -> None:
        from . import watcher as w

        def on_event(ev) -> None:
            key = self._upsert(ev.album, ev.origin)
            e = self.entries[key]
            if ev.kind == w.ANALYSING:
                e.state = WORKING
            elif ev.kind == w.WAITING:
                e.plan, e.state = ev.plan, DOWNLOADING
            else:
                e.plan = ev.plan
                e.state = ev.plan.status if ev.plan else FAILED
            e.thumbs.clear()
            self._emit_album(key)
            title = ev.plan.title if ev.plan else ev.album.name
            notes = {
                w.APPLIED: ("Added to your library", ev.message, "info"),
                w.RECYCLED: (f"Already in your library: {title}", ev.message, "info"),
                w.REVIEW: (f"Needs review: {title}", ev.message, "warning"),
                w.FAILED: (f"Couldn't process {title}", ev.message, "error"),
            }
            if ev.kind in notes:
                t, body, level = notes[ev.kind]
                # Sticky shows filed albums; a Windows notification as well would be a double-up.
                shown = ev.kind == w.APPLIED and sticky.albums_filed([ev.plan], self.settings)
                self.event("notify", {"title": t, "body": body, "level": level, "inAppOnly": shown})
                self.event("historyChanged", True)

        next_tick = 0.0
        while not self.stopping:
            time.sleep(1)
            s = self.settings
            if not s.watch_enabled or self.paused or time.time() < next_tick:
                continue
            next_tick = time.time() + max(10, int(s.watch_interval_seconds))
            classic = classic_app_running()
            if classic != self.classic_running:
                self.classic_running = classic
                self.event("classicRunning", classic)
                if classic:
                    log.info("The classic MusicIntake is running and watching; this app won't "
                             "watch until it's closed.")
            if classic:
                continue
            if self.busy or not self.lock.acquire(blocking=False):
                continue
            try:
                self.watcher.settings = s
                self.watcher.tick(on_event)
            except Exception:
                log.exception("Watch pass failed")
            finally:
                self.lock.release()
            self._emit_review_count()

    # Installed copies: start with Windows, tray icon, updates ------------------

    def _maintenance_loop(self) -> None:
        """Only an installed copy touches the Run key, the tray setting and GitHub.

        A copy run from a build folder (or from source) leaves them alone, so it can't
        take over the installed app's start-with-Windows entry.
        """
        if not updater.installed():
            return
        autostart.sync(self.settings.start_with_windows)
        if self.settings.tray_always_visible:
            self._show_tray_icon(only_if_undecided=True, wait=True)
        while not self.stopping:
            self._check_update(force=False)
            time.sleep(3600)

    def _show_tray_icon(self, only_if_undecided: bool, wait: bool = False) -> None:
        shell = updater.shell_exe()
        if not shell:
            return
        # Windows registers the icon a moment after it first appears.
        for delay in ((3, 5, 10, 20) if wait else (0,)):
            time.sleep(delay)
            if tray_visibility.set_visible(str(shell), self.settings.tray_always_visible, only_if_undecided):
                return

    def _update_info(self) -> dict | None:
        u = self.update
        if not u:
            return None
        return {"version": u.version, "notes": u.notes, "page": u.page,
                "canInstall": updater.can_self_update()}

    def _check_update(self, force: bool) -> None:
        s = self.settings
        if not force and (not s.check_updates
                          or time.time() - s.last_update_check < updater.CHECK_EVERY_HOURS * 3600):
            return
        s.last_update_check = time.time()
        s.save()
        try:
            self.update = updater.check()
        except Exception as exc:
            log.warning("Couldn't check for updates: %s", exc)
            if force:
                self.event("updateChecked", {"update": self._update_info(), "error": str(exc)})
            return
        info = self._update_info()
        if force:
            self.event("updateChecked", {"update": info, "error": None})
        if info and self.update_notified != info["version"]:
            self.update_notified = info["version"]
            self.event("updateAvailable", info)
            self.event("notify", {"title": f"MusicIntake {info['version']} is available",
                                  "body": "Open MusicIntake and choose Update, or use the tray menu.",
                                  "level": "info"})

    def _install_update(self) -> None:
        u = self.update
        try:
            setup = updater.download(u, lambda f: self.event("updateProgress", round(f, 3)))
            # Wait for any album being worked on, then hand over to the installer. It closes
            # this app, replaces the program files (settings and history stay) and starts it again.
            with self.lock:
                updater.run_installer(setup)
                self.stopping = True
                self.event("updateInstalling", u.version)
        except Exception as exc:
            log.warning("The update failed: %s", exc)
            self.event("updateFailed", str(exc))
        finally:
            self.updating = False

    # Requests ------------------------------------------------------------------

    def _key(self, params) -> int:
        key = int(params["id"])
        if key not in self.entries:
            raise KeyError(f"No album with id {key}")
        return key

    def handle(self, method: str, params: dict):
        s = self.settings
        if method == "hello":
            self._review_count = -1
            self._emit_review_count()
            self.classic_running = classic_app_running()
            return {"version": __version__, "settings": asdict(s), "paused": self.paused,
                    "busy": self.busy, "reviewCount": max(0, self._review_count),
                    "classicRunning": self.classic_running, "installed": updater.installed(),
                    "update": self._update_info(), "updating": self.updating}
        if method == "getSettings":
            return asdict(s)
        if method == "saveSettings":
            known = {f.name: f for f in fields(Settings)}
            tray_before = s.tray_always_visible
            for k, v in params.get("values", {}).items():
                if k in known:
                    setattr(s, k, v)
            s.save()
            self.watcher.settings = s
            if updater.installed():
                autostart.sync(s.start_with_windows)
                if s.tray_always_visible != tray_before:
                    self._show_tray_icon(only_if_undecided=False)
            self._review_count = -1
            self._emit_review_count()
            return asdict(s)
        if method == "listAlbums":
            return [self.summary(k) for k in self.entries]
        if method == "getAlbum":
            return self.detail(self._key(params))
        if method == "scan":
            self.jobs.put((self._job_scan, ()))
            return {"queued": True}
        if method == "process":
            self.jobs.put((self._job_process, ()))
            return {"queued": True}
        if method in ("accept", "delete"):
            key = self._key(params)
            if method == "accept" and (blocker := self.entries[key].plan.accept_blocker):
                raise ValueError(blocker)
            self.jobs.put((self._job_file, (key,)) if method == "accept"
                          else (self._job_action, (key, method)))
            return {"queued": True}
        if method == "rematch":
            key = self._key(params)
            self.jobs.put((self._plan, (key, params.get("releaseId") or None)))
            return {"queued": True}
        if method == "editTag":
            key = self._key(params)
            with self.lock:
                planner.edit_tag(self.entries[key].plan, s, int(params.get("track", 0)),
                                 params["key"], params.get("value", ""))
            self._emit_album(key)
            return self.detail(key)
        if method == "keepMine":
            # Keep the files' value for one compared detail (Review screen).
            key = self._key(params)
            p = self.entries[key].plan
            row = next((r for r in self._comparison(p) if r["key"] == params["field"]), None)
            if not row or not row["keepTag"]:
                raise ValueError("Nothing to keep for that detail.")
            with self.lock:
                planner.edit_tag(p, s, 0, row["keepTag"], row["ours"])
                if row["key"] == "artist":
                    # Track artists that were the album artist follow it.
                    for i, t in enumerate(p.tracks):
                        if t.core.get("ARTIST") == p.candidate.info.artist:
                            planner.edit_tag(p, s, i, "ARTIST", row["ours"])
            self._emit_album(key)
            return self.detail(key)
        if method == "openUrl":
            url = params.get("url", "")
            if url.startswith("https://"):
                import webbrowser

                webbrowser.open(url)
            return {"ok": True}
        if method == "clearEdits":
            key = self._key(params)
            with self.lock:
                planner.clear_edits(self.entries[key].plan, s)
            self._emit_album(key)
            return self.detail(key)
        if method == "history":
            rows = history.search(params.get("text", ""), params.get("action") or None,
                                  int(params.get("limit", 2000)))
            return [dict(r) for r in rows]
        if method == "setPaused":
            self.paused = bool(params.get("paused"))
            log.info("Watching %s.", "paused" if self.paused else "resumed")
            return {"paused": self.paused}
        if method == "watchNow":
            self.watcher.settings = s
            return {"ok": True}
        if method == "openPath":
            path = params.get("path", "")
            if path and Path(path).exists():
                os.startfile(path)
            return {"ok": True}
        if method == "checkUpdate":
            threading.Thread(target=self._check_update, args=(True,), daemon=True).start()
            return {"queued": True}
        if method == "installUpdate":
            if not self.update:
                raise ValueError("No update is waiting. Check for updates first.")
            if not updater.can_self_update():
                raise ValueError("This copy runs from a build folder, not an installation, so it can't "
                                 "update itself. Download the installer from the release page instead.")
            if not self.updating:
                self.updating = True
                threading.Thread(target=self._install_update, daemon=True, name="update").start()
            return {"queued": True}
        if method == "shutdown":
            self.stopping = True
            return {"ok": True}
        raise ValueError(f"Unknown method {method}")


class _EventLog(logging.Handler):
    def __init__(self, engine: Engine) -> None:
        super().__init__(logging.INFO)
        self.engine = engine
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record) -> None:
        try:
            self.engine.event("log", {"line": self.format(record), "level": record.levelname.lower()})
        except Exception:
            pass


def main() -> int:
    # Keep stdout for the protocol only: anything printed by a library goes to stderr.
    protocol_out = sys.stdout
    sys.stdout = sys.stderr
    sys.stdin.reconfigure(encoding="utf-8")
    protocol_out.reconfigure(encoding="utf-8")

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(app_data_dir() / "musicintake.log", maxBytes=2_000_000, backupCount=3,
                             encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    from .beets_bridge import init_beets, quiet_library_logs

    # Load beets (and numpy, which it pulls in) on the main thread. Importing numpy's
    # extension for the first time on a worker thread hangs on Windows while the main
    # thread sits in a blocking read of stdin.
    init_beets()
    import beets.autotag.match  # noqa: F401
    import lap  # noqa: F401
    import numpy  # noqa: F401
    import PIL.Image  # noqa: F401
    quiet_library_logs()
    history.backfill_from_log(app_data_dir())

    if os.environ.get("MUSICINTAKE_TRACE"):
        import faulthandler

        faulthandler.dump_traceback_later(float(os.environ["MUSICINTAKE_TRACE"]), repeat=False, file=sys.stderr)
    engine = Engine(protocol_out)
    root.addHandler(_EventLog(engine))
    log.info("MusicIntake engine %s started.", __version__)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        rid = req.get("id")
        try:
            result = engine.handle(req.get("method", ""), req.get("params") or {})
            engine.send({"id": rid, "result": result})
        except Exception as exc:
            log.debug("Request %s failed", req.get("method"), exc_info=True)
            engine.send({"id": rid, "error": str(exc)})
        if engine.stopping:
            break
    return 0
