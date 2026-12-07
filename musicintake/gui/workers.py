"""Background work for the GUI: planning and applying albums off the UI thread."""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QThread, Signal

from ..executor import ApplyError, apply_plan, delete_album, move_to_review, recycle_duplicate
from ..planner import AlbumPlan, plan_album

log = logging.getLogger(__name__)


class LogBridge(QObject):
    """Forwards log records to the GUI thread."""

    message = Signal(str, int)


class QtLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.bridge = LogBridge()
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.bridge.message.emit(self.format(record), record.levelno)
        except RuntimeError:
            pass


class PlanWorker(QObject):
    """Plans albums one at a time (MusicBrainz is rate limited anyway)."""

    started_album = Signal(object)  # key
    plan_ready = Signal(object, object)  # key, AlbumPlan
    finished = Signal()

    def __init__(self, jobs, settings) -> None:
        super().__init__()
        self.jobs = jobs  # list of (key, SourceAlbum, release_id | None)
        self.settings = settings
        self.cancelled = False

    def run(self) -> None:
        for key, album, release_id in self.jobs:
            if self.cancelled:
                break
            self.started_album.emit(key)
            try:
                plan = plan_album(album, self.settings, release_id)
            except Exception as exc:
                log.exception("Planning failed for %s", album.name)
                plan = AlbumPlan(source=album)
                plan.add("error", f"Unexpected error while planning: {exc}")
                plan.update_status()
            self.plan_ready.emit(key, plan)
        self.finished.emit()


class ApplyWorker(QObject):
    """Applies plans or moves them to the review folder."""

    started_album = Signal(object)
    album_done = Signal(object, object)  # key, AlbumPlan
    finished = Signal()

    def __init__(self, jobs, settings) -> None:
        super().__init__()
        self.jobs = jobs  # list of (key, AlbumPlan, "apply" | "accept" | "delete" | "recycle" | "review")
        self.settings = settings
        self.cancelled = False

    def run(self) -> None:
        for key, plan, action in self.jobs:
            if self.cancelled:
                break
            self.started_album.emit(key)
            try:
                if action == "apply":
                    apply_plan(plan, self.settings)
                elif action == "accept":
                    apply_plan(plan, self.settings, accept=True)
                elif action == "delete":
                    delete_album(plan, self.settings)
                elif action == "recycle":
                    recycle_duplicate(plan, self.settings)
                else:
                    move_to_review(plan, self.settings)
            except ApplyError as exc:
                log.error("%s", exc)
            except Exception as exc:
                log.exception("Unexpected error for %s", plan.source.name)
                plan.result = f"Error: {exc}"
            self.album_done.emit(key, plan)
        self.finished.emit()


class WatchWorker(QObject):
    """Runs one watcher pass in the background."""

    event = Signal(object)  # watcher.WatchEvent
    finished = Signal()

    def __init__(self, watcher) -> None:
        super().__init__()
        self.watcher = watcher

    @property
    def cancelled(self) -> bool:
        return self.watcher.cancelled

    @cancelled.setter
    def cancelled(self, value: bool) -> None:
        self.watcher.cancelled = value

    def run(self) -> None:
        self.watcher.cancelled = False
        try:
            self.watcher.tick(self.event.emit)
        except Exception:
            log.exception("Watch pass failed")
        self.finished.emit()


class UpdateCheckWorker(QObject):
    """Asks GitHub for the latest release."""

    found = Signal(object)  # updater.UpdateInfo or None
    failed = Signal(str)
    finished = Signal()

    def run(self) -> None:
        from .. import updater

        try:
            self.found.emit(updater.check())
        except Exception as exc:
            log.info("Update check failed: %s", exc)
            self.failed.emit(str(exc))
        self.finished.emit()


class UpdateDownloadWorker(QObject):
    """Downloads and verifies the installer for an update."""

    progress = Signal(float)
    downloaded = Signal(str)  # path of the verified installer
    failed = Signal(str)
    finished = Signal()

    def __init__(self, update) -> None:
        super().__init__()
        self.update = update
        self.cancelled = False

    def run(self) -> None:
        from .. import updater

        try:
            path = updater.download(self.update, self.progress.emit)
            self.downloaded.emit(str(path))
        except Exception as exc:
            log.warning("Update download failed: %s", exc)
            self.failed.emit(str(exc))
        self.finished.emit()


def start(worker: QObject, parent: QObject) -> QThread:
    thread = QThread(parent)
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    worker.finished.connect(thread.quit)
    thread.finished.connect(thread.deleteLater)
    thread.start()
    return thread
