"""Watch the source folder and file finished downloads automatically.

Each tick looks at every album folder in the source. A folder is only
analysed once it has stopped changing for ``watch_settle_minutes`` and none
of its audio files is still held open by another program. Then:

* clean match at or above ``watch_min_similarity`` -> applied (moved to library)
* looks incomplete (missing tracks, partial files, no match yet) -> left alone
  and re-analysed when the folder changes; after ``watch_incomplete_hours``
  without any change it goes to review
* anything else (warnings, errors, match below the auto threshold) -> review

A folder is only re-analysed when its contents change, so a finished but
flawed album costs one lookup, not one per tick.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .executor import ApplyError, apply_plan, move_to_review, recycle_duplicate
from .planner import CLEAN, DUPLICATE, ERROR, WARNING, AlbumPlan, plan_album
from .scanner import SourceAlbum, scan_source
from .settings import Settings

log = logging.getLogger(__name__)

# Event kinds passed to the callback.
ANALYSING = "analysing"
APPLIED = "applied"
RECYCLED = "recycled"
REVIEW = "review"
WAITING = "waiting"
FAILED = "failed"


@dataclass
class WatchEvent:
    kind: str
    album: SourceAlbum
    plan: AlbumPlan | None = None
    message: str = ""
    origin: Path | None = None  # where the album was when the watcher found it

    def __post_init__(self) -> None:
        if self.origin is None:
            self.origin = self.album.path


@dataclass
class _Tracked:
    snapshot: tuple
    changed_at: float
    analysed_snapshot: tuple | None = None
    plan: AlbumPlan | None = None
    waiting: bool = False
    failures: int = 0


MAX_APPLY_ATTEMPTS = 3


def _snapshot(album: SourceAlbum) -> tuple:
    entries = []
    for path in album.audio_files + album.other_files:
        try:
            st = path.stat()
        except OSError:
            continue
        entries.append((str(path.relative_to(album.path)).lower(), st.st_size, st.st_mtime_ns))
    return tuple(sorted(entries))


def _in_use(album: SourceAlbum) -> bool:
    """True if a download client still has one of the audio files open for writing."""
    for path in album.audio_files:
        if not os.access(path, os.W_OK):
            continue  # read-only file: can't test, and nothing is writing to it
        try:
            with open(path, "r+b"):
                pass
        except PermissionError:
            return True
        except OSError:
            continue
    return False


def _first_problem(plan: AlbumPlan) -> str:
    for level in (ERROR, WARNING):
        for alert in plan.alerts:
            if alert.level == level:
                return alert.message
    return ""


class Watcher:
    def __init__(self, settings: Settings, clock: Callable[[], float] = time.time) -> None:
        self.settings = settings
        self.clock = clock
        self.cancelled = False
        self._tracked: dict[str, _Tracked] = {}

    def tick(self, emit: Callable[[WatchEvent], None]) -> None:
        s = self.settings
        source = Path(s.source_dir)
        if not source.is_dir() or not s.dest_dir or not Path(s.dest_dir).is_dir():
            log.warning("Watch: source or destination folder is missing; skipping.")
            return
        now = self.clock()
        albums = [a for a in scan_source(source, s.review_folder_name, s.leftovers_folder_name)
                  if not a.in_review and not a.loose]

        present = set()
        for album in albums:
            if self.cancelled:
                return
            key = str(album.path).lower()
            present.add(key)
            snap = _snapshot(album)
            tracked = self._tracked.get(key)
            if tracked is None:
                # Start the settle clock on first sight: file times can't be
                # trusted, since some clients keep the uploader's timestamps.
                self._tracked[key] = _Tracked(snap, now)
                log.info("Watch: new folder %s", album.name)
                continue
            if tracked.snapshot != snap:
                tracked.snapshot, tracked.changed_at = snap, now
                continue
            self._consider(album, tracked, snap, now, emit)

        for key in list(self._tracked):
            if key not in present:
                del self._tracked[key]

    def _consider(self, album, tracked: _Tracked, snap, now, emit) -> None:
        s = self.settings
        quiet_for = now - tracked.changed_at
        if quiet_for < s.watch_settle_minutes * 60:
            return

        if tracked.analysed_snapshot == snap:
            # Already analysed this exact content; only a stuck download needs action.
            if tracked.waiting and quiet_for >= s.watch_incomplete_hours * 3600:
                tracked.waiting = False
                self._to_review(album, tracked.plan, emit,
                                f"Still incomplete after {s.watch_incomplete_hours:g} hours "
                                f"without changes: {_first_problem(tracked.plan)}")
            return

        if _in_use(album):
            log.info("Watch: %s is still being written; waiting.", album.name)
            return

        emit(WatchEvent(ANALYSING, album))
        plan = plan_album(album, s)
        tracked.analysed_snapshot, tracked.plan = snap, plan
        tracked.waiting = False

        similarity = plan.candidate.similarity if plan.candidate else 0.0
        sure = similarity >= s.watch_min_similarity
        if plan.status == DUPLICATE and sure:
            try:
                recycle_duplicate(plan, s, trigger="watch")
            except ApplyError as exc:
                self._to_review(album, plan, emit, str(exc))
                return
            emit(WatchEvent(RECYCLED, album, plan, plan.result))
        elif plan.status == CLEAN and sure:
            try:
                apply_plan(plan, s, trigger="watch")
            except ApplyError as exc:
                tracked.failures += 1
                if tracked.failures < MAX_APPLY_ATTEMPTS:
                    # Forget the analysis so the next tick tries again; the
                    # usual cause (a scanner holding new files) is temporary.
                    tracked.analysed_snapshot = None
                    emit(WatchEvent(FAILED, album, plan, f"{exc} Will try again "
                                    f"(attempt {tracked.failures} of {MAX_APPLY_ATTEMPTS})."))
                    return
                reason = f"Couldn't be moved after {MAX_APPLY_ATTEMPTS} attempts: {exc}"
                plan.add(ERROR, reason)
                plan.update_status()
                self._to_review(album, plan, emit, reason)
                return
            replaced = f", replacing '{plan.replaces.name}'" if plan.replaces else ""
            emit(WatchEvent(APPLIED, album, plan, f"{plan.title} ({similarity:.1f}%{replaced})"))
        elif plan.looks_incomplete:
            tracked.waiting = True
            log.info("Watch: %s looks incomplete (%s); waiting for more files.",
                     album.name, _first_problem(plan))
            emit(WatchEvent(WAITING, album, plan, _first_problem(plan)))
        elif plan.status in (CLEAN, DUPLICATE):
            why = f" {plan.candidate.why()}" if plan.candidate else ""
            reason = (f"Match is {similarity:.1f}%, below the {s.watch_min_similarity:g}% "
                      f"needed to file it automatically.{why}")
            plan.add(WARNING, reason)
            plan.update_status()
            self._to_review(album, plan, emit, reason)
        else:
            self._to_review(album, plan, emit, _first_problem(plan))

    def _to_review(self, album, plan: AlbumPlan, emit, reason: str) -> None:
        origin = album.path
        try:
            move_to_review(plan, self.settings, reason, trigger="watch")
        except OSError as exc:
            emit(WatchEvent(FAILED, album, plan, f"Couldn't move to review: {exc}"))
            return
        emit(WatchEvent(REVIEW, plan.source, plan, reason, origin))
