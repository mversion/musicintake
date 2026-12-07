"""Main window: album list on the left, before/after preview on the right."""

from __future__ import annotations

import html
import logging
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QThread, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QSplitter, QSystemTrayIcon, QTabWidget, QToolBar, QVBoxLayout, QWidget,
)

from .. import APP_NAME, __version__, autostart, history, tray_visibility, updater, watcher
from ..planner import (BLOCKED, CLEAN, DELETED, DONE, DUPLICATE, FAILED, RECYCLED, REVIEW,
                       AlbumPlan, flag_shared_destinations)
from ..scanner import SourceAlbum, review_albums, scan_source
from ..settings import Settings, app_data_dir
from . import workers
from .detail import DetailPanel
from .history_view import HistoryView
from .settings_dialog import SettingsDialog
from .style import DOWNLOADING, QUEUED, STATUS_TEXT, WORKING, app_icon, status_icon

log = logging.getLogger(__name__)


@dataclass
class Entry:
    album: SourceAlbum
    item: QListWidgetItem
    plan: AlbumPlan | None = None
    state: str = QUEUED  # QUEUED/WORKING until a plan exists, then the plan's status

    @property
    def status(self) -> str:
        busy = (QUEUED, WORKING, DOWNLOADING)
        return self.plan.status if self.plan and self.state not in busy else self.state


class MainWindow(QMainWindow):
    def __init__(self, log_handler: workers.QtLogHandler, background: bool = False,
                 updated: bool = False) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(1320, 860)
        self.settings = Settings.load()
        self.entries: dict[int, Entry] = {}
        self._next_key = 0
        self._worker = None
        self._process_after_scan = False
        self._background = background
        self._quitting = False
        self._told_about_tray = False

        self.watcher = watcher.Watcher(self.settings)
        self._watch_worker = None
        self._watch_paused = False
        self._review_count = 0
        self._select_review_after_scan = False
        self.review_timer = QTimer(self, interval=30_000)
        self.review_timer.timeout.connect(self._update_review_badge)
        self._just_updated = updated
        self._update = None            # updater.UpdateInfo once a newer release is known
        self._update_worker = None
        self._update_notified = ""     # version we've already told you about
        self.update_timer = QTimer(self, interval=3_600_000)  # hourly; checks GitHub at most daily
        self.update_timer.timeout.connect(self._maybe_check_updates)
        self.watch_timer = QTimer(self)
        self.watch_timer.timeout.connect(self._watch_tick)
        self._build_tray()

        self._build_toolbar()
        self.album_list = QListWidget()
        self.album_list.setIconSize(QSize(14, 14))
        self.album_list.setUniformItemSizes(False)
        self.album_list.currentItemChanged.connect(self._show_current)
        self.album_list.itemDoubleClicked.connect(lambda _: self._open_folder())

        self.detail = DetailPanel()
        self.detail.apply_requested.connect(self._apply_current)
        self.detail.rematch_requested.connect(self._rematch_current)
        self.detail.open_folder_requested.connect(self._open_folder)
        self.detail.delete_requested.connect(self._delete_current)
        self.detail.tags_edited.connect(self._tags_edited)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.list_heading = QLabel()
        lv.addWidget(self.list_heading)
        lv.addWidget(self.album_list)

        top = QSplitter(Qt.Horizontal)
        top.addWidget(left)
        top.addWidget(self.detail)
        top.setStretchFactor(1, 1)
        top.setSizes([380, 940])

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        log_handler.bridge.message.connect(self._append_log)

        outer = QSplitter(Qt.Vertical)
        outer.addWidget(top)
        outer.addWidget(self.log_view)
        outer.setStretchFactor(0, 1)
        outer.setSizes([680, 160])

        self.history_view = HistoryView()
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(outer, "Albums")
        self.tabs.addTab(self.history_view, "History")
        self.tabs.currentChanged.connect(self._tab_changed)
        self.setCentralWidget(self.tabs)
        self.statusBar()
        self._update_heading()
        self._set_busy(False)

        QTimer.singleShot(0, self._startup)

    # Setup -----------------------------------------------------------------

    def _build_toolbar(self) -> None:
        bar = QToolBar("Main")
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.addToolBar(bar)
        self.scan_action = QAction("Scan (preview)", self, shortcut=QKeySequence("F5"),
                                   toolTip="Analyse the source folder. Changes nothing.")
        self.scan_action.triggered.connect(self.scan)
        self.process_action = QAction("Process", self, shortcut=QKeySequence("Ctrl+P"),
                                      toolTip="Move clean albums to the library and flagged albums to review.")
        self.process_action.triggered.connect(self.process)
        self.stop_action = QAction("Stop", self, toolTip="Stop after the current album.")
        self.stop_action.triggered.connect(self._stop)
        settings_action = QAction("Settings", self, shortcut=QKeySequence("Ctrl+,"))
        settings_action.triggered.connect(self._open_settings)
        library_action = QAction("Open library", self)
        library_action.triggered.connect(lambda: self._open_path(self.settings.dest_dir))
        source_action = QAction("Open source", self)
        source_action.triggered.connect(lambda: self._open_path(self.settings.source_dir))
        for action in (self.scan_action, self.process_action, self.stop_action):
            bar.addAction(action)
        bar.addSeparator()
        for action in (source_action, library_action, settings_action):
            bar.addAction(action)

    def _tab_changed(self, index: int) -> None:
        if self.tabs.widget(index) is self.history_view:
            self.history_view.refresh()

    def _history_changed(self) -> None:
        if self.tabs.currentWidget() is self.history_view:
            self.history_view.refresh()

    def _startup(self) -> None:
        history.backfill_from_log(app_data_dir())
        autostart.sync(self.settings.start_with_windows)
        self._apply_watch_settings()
        self._update_review_badge()
        self.review_timer.start()
        self._keep_tray_icon_visible()
        self.update_timer.start()
        QTimer.singleShot(30_000, self._maybe_check_updates)
        if self._just_updated:
            self.tray.showMessage(APP_NAME, f"Updated to version {__version__}.",
                                  QSystemTrayIcon.Information, 6000)
            log.info("Updated to version %s.", __version__)
        if not self._folders_ok(quiet=True):
            if not self._background:
                self._open_settings()
            return
        if self._background:
            return  # the watcher does the work; the list fills in when the window is opened
        if self.settings.process_on_startup:
            self.process()
        else:
            self.scan()

    # Tray and watching -----------------------------------------------------

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(app_icon(), self)
        menu = QMenu()
        self.review_action = menu.addAction("")
        font = self.review_action.font()
        font.setBold(True)
        self.review_action.setFont(font)
        self.review_action.setVisible(False)
        self.review_action.triggered.connect(self.show_review)
        self.update_action = menu.addAction("")
        self.update_action.setVisible(False)
        self.update_action.triggered.connect(lambda: self.start_update(self._update))
        open_action = menu.addAction("Open MusicIntake")
        open_action.triggered.connect(self.show_from_tray)
        self.pause_action = menu.addAction("Pause watching")
        self.pause_action.triggered.connect(self._toggle_pause)
        check_action = menu.addAction("Check the source folder now")
        check_action.triggered.connect(self._watch_tick)
        menu.addSeparator()
        quit_action = menu.addAction("Quit")
        quit_action.triggered.connect(self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self._tray_menu = menu
        self.tray.show()

    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_from_tray()

    def show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if not self.entries and not self._worker and not self._watch_worker and self._folders_ok(quiet=True):
            self.scan()

    def quit_app(self) -> None:
        self._quitting = True
        self.close()

    def _watching(self) -> bool:
        return self.settings.watch_enabled and not self._watch_paused

    def _apply_watch_settings(self) -> None:
        self.watcher.settings = self.settings
        self.watch_timer.setInterval(max(10, int(self.settings.watch_interval_seconds)) * 1000)
        if self._watching():
            self.watch_timer.start()
        else:
            self.watch_timer.stop()
        self.pause_action.setEnabled(self.settings.watch_enabled)
        self.pause_action.setText("Resume watching" if self._watch_paused else "Pause watching")
        self._update_tray_tooltip()
        self._update_heading()

    def _update_tray_tooltip(self) -> None:
        if not self.settings.watch_enabled:
            state = "not watching (turn it on in Settings › Watch)"
        elif self._watch_paused:
            state = "watching paused"
        else:
            state = f"watching {self.settings.source_dir}"
        waiting = (f"\n{self._review_count} album{'s' if self._review_count != 1 else ''} "
                   "waiting for your review" if self._review_count else "")
        self.tray.setToolTip(f"{APP_NAME} – {state}{waiting}")

    # Review badge ------------------------------------------------------------

    def _update_review_badge(self) -> None:
        """Red count on the tray icon and taskbar button while albums sit in the review folder."""
        s = self.settings
        count = 0
        if s.source_dir and Path(s.source_dir).is_dir():
            count = len(review_albums(Path(s.source_dir), s.review_folder_name))
        if count == self._review_count:
            return
        self._review_count = count
        icon = app_icon(count)
        self.tray.setIcon(icon)
        self.setWindowIcon(icon)
        self.review_action.setVisible(count > 0)
        self.review_action.setText(f"{count} album{'s' if count != 1 else ''} need{'' if count != 1 else 's'} "
                                   "review…")
        self._update_tray_tooltip()

    # Updates -------------------------------------------------------------------

    def _maybe_check_updates(self, force: bool = False) -> None:
        """Ask GitHub for a newer release, at most once a day unless forced."""
        s = self.settings
        if self._update_worker or (not force and not s.check_updates):
            return
        if not force and time.time() - s.last_update_check < updater.CHECK_EVERY_HOURS * 3600:
            return
        s.last_update_check = time.time()
        s.save()
        worker = workers.UpdateCheckWorker()
        worker.found.connect(self._on_update_found)
        worker.finished.connect(lambda: setattr(self, "_update_worker", None))
        self._update_worker = worker
        workers.start(worker, self)

    def _on_update_found(self, update) -> None:
        self._update = update
        self.update_action.setVisible(update is not None)
        if update is None:
            return
        self.update_action.setText(f"Update to version {update.version}…")
        if self._update_notified != update.version:
            self._update_notified = update.version
            self._notify(f"MusicIntake {update.version} is available",
                         "Right-click the tray icon and choose Update, or use Settings › About.")

    def start_update(self, update) -> None:
        if update is None:
            return
        if not updater.can_self_update():
            QMessageBox.information(
                self, "Update", f"Version {update.version} is available, but this copy runs from a "
                "build folder rather than an installation, so it can't update itself. The release "
                "page will open; run its installer, or rebuild this copy.")
            QDesktopServices.openUrl(QUrl(update.page))
            return
        if self._worker or self._watch_worker:
            QMessageBox.information(self, "Update", "MusicIntake is busy with an album. "
                                                    "Try again when it has finished.")
            return
        notes = update.notes.strip()
        notes = (notes[:1500] + "…") if len(notes) > 1500 else notes
        answer = QMessageBox.question(
            self, f"Update to {update.version}?",
            f"You have {__version__}. Version {update.version} is available."
            + (f"\n\n{notes}" if notes else "")
            + "\n\nMusicIntake will download it, close, update and start again. "
              "Your settings and history are kept.")
        if answer != QMessageBox.Yes:
            return
        worker = workers.UpdateDownloadWorker(update)
        worker.progress.connect(lambda f: self.statusBar().showMessage(
            f"Downloading MusicIntake {update.version}… {f:.0%}"))
        worker.downloaded.connect(self._install_update)
        worker.failed.connect(lambda msg: QMessageBox.warning(self, "Update", f"The update failed: {msg}"))
        worker.finished.connect(lambda: (setattr(self, "_worker", None), self._set_busy(False)))
        self._worker = worker
        self._set_busy(True)
        workers.start(worker, self)

    def _install_update(self, setup_path: str) -> None:
        log.info("Update downloaded and verified; installing.")
        updater.run_installer(Path(setup_path))
        self._quitting = True
        self._worker = None
        QTimer.singleShot(0, self.close)

    def show_review(self) -> None:
        """Open the window on the first album waiting for review."""
        self.tabs.setCurrentIndex(0)
        if not self.entries:
            self._select_review_after_scan = True
        self.show_from_tray()
        self._select_first_review()

    def _select_first_review(self) -> None:
        for i in range(self.album_list.count()):
            e = self.entries[self.album_list.item(i).data(Qt.UserRole)]
            if e.album.in_review and e.status not in (DONE, RECYCLED, DELETED):
                self.album_list.setCurrentRow(i)
                return

    def _keep_tray_icon_visible(self, attempt: int = 0) -> None:
        """Ask Windows to show the icon on the taskbar, unless you've already chosen otherwise there."""
        if not self.settings.tray_always_visible or not getattr(sys, "frozen", False):
            return
        if not tray_visibility.set_visible(sys.executable, True, only_if_undecided=True) and attempt < 3:
            # Windows registers the icon a moment after it first appears.
            QTimer.singleShot(5000 * (attempt + 1), lambda: self._keep_tray_icon_visible(attempt + 1))

    def _toggle_pause(self) -> None:
        self._watch_paused = not self._watch_paused
        log.info("Watching %s.", "paused" if self._watch_paused else "resumed")
        self._apply_watch_settings()

    def _watch_tick(self) -> None:
        if self._watch_worker or self._worker or not self.settings.watch_enabled:
            return
        worker = workers.WatchWorker(self.watcher)
        worker.event.connect(self._on_watch_event)
        worker.finished.connect(self._watch_finished)
        self._watch_worker = worker
        workers.start(worker, self)

    def _watch_finished(self) -> None:
        self._watch_worker = None
        self._set_busy(False)
        self._update_review_badge()

    def _on_watch_event(self, event: watcher.WatchEvent) -> None:
        key = self._upsert(event)
        e = self.entries[key]
        if event.kind == watcher.ANALYSING:
            e.state = WORKING
            self._set_busy(True)
        elif event.kind == watcher.WAITING:
            e.plan, e.state = event.plan, DOWNLOADING
        else:
            e.plan = event.plan
            e.state = event.plan.status if event.plan else FAILED
        self._refresh_item(key)

        if event.kind not in (watcher.ANALYSING, watcher.WAITING):
            self._history_changed()
        title = event.plan.title if event.plan else event.album.name
        if event.kind == watcher.APPLIED:
            self._notify("Added to your library", event.message)
        elif event.kind == watcher.RECYCLED:
            self._notify(f"Already in your library: {title}", event.message)
        elif event.kind == watcher.REVIEW:
            self._notify(f"Needs review: {title}", event.message, QSystemTrayIcon.Warning)
        elif event.kind == watcher.FAILED:
            self._notify(f"Couldn't process {title}", event.message, QSystemTrayIcon.Critical)

    def _upsert(self, event: watcher.WatchEvent) -> int:
        """Find the list entry for this album (by its original or current path), or add one."""
        paths = {str(event.origin).lower(), str(event.album.path).lower()}
        for key, e in self.entries.items():
            if str(e.album.path).lower() in paths:
                e.album = event.album
                return key
        key = self._next_key
        self._next_key += 1
        item = QListWidgetItem()
        item.setData(Qt.UserRole, key)
        item.setSizeHint(QSize(0, 44))
        self.album_list.addItem(item)
        self.entries[key] = Entry(event.album, item)
        return key

    def _notify(self, title: str, message: str, icon=QSystemTrayIcon.Information) -> None:
        log.info("%s: %s", title, message)
        self.tray.showMessage(title, message, icon, 8000)

    # Helpers ---------------------------------------------------------------

    def _append_log(self, text: str, level: int) -> None:
        if level >= logging.ERROR:
            text = f"<span style='color:#d9534f'>{html.escape(text)}</span>"
        elif level >= logging.WARNING:
            text = f"<span style='color:#c58a00'>{html.escape(text)}</span>"
        else:
            text = html.escape(text)
        self.log_view.appendHtml(text)

    def _folders_ok(self, quiet: bool = False) -> bool:
        s = self.settings
        problem = None
        if not s.source_dir or not Path(s.source_dir).is_dir():
            problem = "Choose an existing source folder in Settings."
        elif not s.dest_dir or not Path(s.dest_dir).is_dir():
            problem = "Choose an existing destination folder in Settings."
        if problem and not quiet:
            QMessageBox.warning(self, APP_NAME, problem)
        return problem is None

    def _is_busy(self) -> bool:
        if self._watch_worker:
            self.statusBar().showMessage("The watcher is checking the source folder; try again in a moment.", 5000)
            return True
        return self._worker is not None

    def _set_busy(self, busy: bool) -> None:
        self.scan_action.setEnabled(not busy)
        self.process_action.setEnabled(not busy)
        self.stop_action.setEnabled(busy)
        self.detail.set_busy(busy)

    def _update_heading(self) -> None:
        counts: dict[str, int] = {}
        for e in self.entries.values():
            counts[e.status] = counts.get(e.status, 0) + 1
        parts = [f"{n} {label}" for status, label in
                 ((CLEAN, "ready"), (DUPLICATE, "already in library"), (REVIEW, "to review"),
                  (BLOCKED, "blocked"), (DONE, "done"), (RECYCLED, "recycled"), (DELETED, "deleted"),
                  (FAILED, "failed"))
                 if (n := counts.get(status))]
        pending = counts.get(QUEUED, 0) + counts.get(WORKING, 0)
        if pending:
            parts.append(f"{pending} analysing")
        downloading = counts.get(DOWNLOADING, 0)
        if downloading:
            parts.append(f"{downloading} downloading")
        self.list_heading.setText(f"<b>{len(self.entries)} album(s)</b>  " + " · ".join(parts))
        watch = ("Watching" if self._watching() else
                 "Watching paused" if self.settings.watch_enabled else "Not watching")
        self.statusBar().showMessage(f"{watch}    Source: {self.settings.source_dir or '—'}    →    "
                                     f"Library: {self.settings.dest_dir or '—'}")

    def _refresh_item(self, key: int, redraw_detail: bool = True) -> None:
        e = self.entries[key]
        title = e.plan.title if e.plan else e.album.name
        sub = e.album.name if e.plan and e.plan.title != e.album.name else ""
        status = e.status
        e.item.setText(f"{title}\n    {STATUS_TEXT[status]}" + (f" · {sub}" if sub else ""))
        e.item.setIcon(status_icon(status))
        e.item.setToolTip(str(e.album.path))
        if redraw_detail and self.album_list.currentItem() is e.item:
            self._show_current()
        self._update_heading()

    def _current(self) -> tuple[int, Entry] | None:
        item = self.album_list.currentItem()
        if item is None:
            return None
        key = item.data(Qt.UserRole)
        return key, self.entries[key]

    def _show_current(self, *_) -> None:
        current = self._current()
        if current is None:
            self.detail.show_plan(None, self.settings)
            return
        _, e = current
        if e.plan is None or e.state in (QUEUED, WORKING):
            self.detail.show_plan(None, self.settings,
                                  busy_text=f"{e.album.name} – {STATUS_TEXT[e.state]}")
        else:
            self.detail.show_plan(e.plan, self.settings)

    # Scan ------------------------------------------------------------------

    def scan(self) -> None:
        if self._is_busy() or not self._folders_ok():
            return
        s = self.settings
        albums = scan_source(Path(s.source_dir), s.review_folder_name, s.leftovers_folder_name)
        log.info("Found %d album folder(s) in %s", len(albums), s.source_dir)
        self.album_list.clear()
        self.entries.clear()
        for album in albums:
            key = self._next_key
            self._next_key += 1
            item = QListWidgetItem()
            item.setData(Qt.UserRole, key)
            item.setSizeHint(QSize(0, 44))
            self.album_list.addItem(item)
            self.entries[key] = Entry(album, item)
            self._refresh_item(key)
        if albums:
            self.album_list.setCurrentRow(0)
        else:
            self.detail.show_plan(None, self.settings, busy_text="No albums in the source folder")
        self._run_planning([(k, e.album, None) for k, e in self.entries.items()])

    def _run_planning(self, jobs) -> None:
        if not jobs:
            self._planning_finished()
            return
        worker = workers.PlanWorker(jobs, self.settings)
        worker.started_album.connect(self._on_plan_started)
        worker.plan_ready.connect(self._on_plan_ready)
        worker.finished.connect(self._planning_finished)
        self._start_worker(worker)

    def _start_worker(self, worker) -> None:
        self._worker = worker
        self._set_busy(True)
        workers.start(worker, self)

    def _on_plan_started(self, key: int) -> None:
        self.entries[key].state = WORKING
        self._refresh_item(key)

    def _on_plan_ready(self, key: int, plan: AlbumPlan) -> None:
        e = self.entries[key]
        e.plan, e.album, e.state = plan, plan.source, plan.status
        self._refresh_item(key)

    def _planning_finished(self) -> None:
        self._worker = None
        self._set_busy(False)
        flag_shared_destinations([e.plan for e in self.entries.values() if e.plan])
        for key, e in self.entries.items():
            if e.plan and e.state not in (WORKING,):
                e.state = e.plan.status
            self._refresh_item(key)
        self._update_review_badge()
        if self._select_review_after_scan:
            self._select_review_after_scan = False
            self._select_first_review()
        if self._process_after_scan:
            self._process_after_scan = False
            self._run_process(confirm=False)

    # Process ---------------------------------------------------------------

    def process(self) -> None:
        if self._is_busy() or not self._folders_ok():
            return
        needs_scan = not self.entries or any(e.plan is None for e in self.entries.values())
        if needs_scan:
            self._process_after_scan = True
            self.scan()
            return
        self._run_process(confirm=True)

    def _run_process(self, confirm: bool) -> None:
        jobs = []
        for key, e in self.entries.items():
            p = e.plan
            if p is None or p.status in (DONE, FAILED, RECYCLED, DELETED):
                continue
            if p.status == CLEAN:
                jobs.append((key, p, "apply"))
            elif p.status == DUPLICATE:
                jobs.append((key, p, "recycle"))
            elif not p.source.in_review and not p.source.loose:
                jobs.append((key, p, "review"))
        n_apply = sum(1 for j in jobs if j[2] == "apply")
        n_recycle = sum(1 for j in jobs if j[2] == "recycle")
        n_review = len(jobs) - n_apply - n_recycle
        if not jobs:
            log.info("Nothing to process.")
            return
        if confirm:
            text = []
            if n_apply:
                n_replace = sum(1 for j in jobs if j[2] == "apply" and j[1].replaces)
                text.append(f"{n_apply} clean album(s) will be tagged, renamed and moved to the library"
                            + (f", {n_replace} of them replacing an older copy (which goes to the "
                               "Recycle Bin)." if n_replace else "."))
            if n_recycle:
                text.append(f"{n_recycle} download(s) already in your library, and no better, will go "
                            "to the Recycle Bin.")
            if n_review:
                text.append(f"{n_review} flagged album(s) will be moved to "
                            f"{self.settings.review_folder_name} for you to look at.")
            if QMessageBox.question(self, "Process", "\n\n".join(text)) != QMessageBox.Yes:
                return
        self._run_apply(jobs)

    def _run_apply(self, jobs) -> None:
        for key, _, _ in jobs:
            self.entries[key].state = QUEUED
            self._refresh_item(key)
        worker = workers.ApplyWorker(jobs, self.settings)
        worker.started_album.connect(self._on_plan_started)
        worker.album_done.connect(self._on_plan_ready)
        worker.finished.connect(self._apply_finished)
        self._start_worker(worker)

    def _apply_finished(self) -> None:
        self._worker = None
        self._set_busy(False)
        for key, e in self.entries.items():
            if e.state in (QUEUED, WORKING) and e.plan:
                e.state = e.plan.status
                self._refresh_item(key)
        done = sum(1 for e in self.entries.values() if e.status == DONE)
        log.info("Finished. %d album(s) in the library so far this session.", done)
        self._history_changed()
        self._update_review_badge()

    def _stop(self) -> None:
        for worker in (self._worker, self._watch_worker):
            if worker:
                worker.cancelled = True
                self._process_after_scan = False
                log.info("Stopping after the current album…")

    # Single album ----------------------------------------------------------

    def _apply_current(self) -> None:
        current = self._current()
        if not current or self._is_busy():
            return
        key, e = current
        plan = e.plan
        if not plan:
            return
        if blocker := plan.accept_blocker:
            QMessageBox.information(self, "Accept changes", blocker)
            return
        problems = [a for a in plan.alerts if a.level in ("error", "warning")]
        if problems:
            listed = "\n".join(f"• {a.message}" for a in problems[:12])
            more = f"\n…and {len(problems) - 12} more" if len(problems) > 12 else ""
            extra = ""
            if any(a.kind == "partial" for a in problems):
                extra += "\n\nUnfinished download files (.part etc.) stay behind in the source folder."
            if plan.candidate and plan.candidate.extra_files:
                extra += (f"\n\n{len(plan.candidate.extra_files)} file(s) that don't belong to the release "
                          "stay behind in the source folder.")
            answer = QMessageBox.question(
                self, "Accept changes?",
                f"{plan.title} has these alerts:\n\n{listed}{more}{extra}\n\n"
                f"File it in the library anyway, as\n{plan.dest_dir}?")
            if answer != QMessageBox.Yes:
                return
        self._run_apply([(key, plan, "accept")])

    def _delete_current(self) -> None:
        current = self._current()
        if not current or self._is_busy():
            return
        key, e = current
        plan = e.plan
        if not plan or plan.source.loose or not plan.source.path.exists():
            return
        files = [p for p in plan.source.path.rglob("*") if p.is_file()]
        size = sum(p.stat().st_size for p in files) / 1024 ** 2
        answer = QMessageBox.warning(
            self, "Delete album?",
            f"Send the whole folder\n\n{plan.source.path}\n\n({len(files)} files, {size:,.0f} MB) "
            "to the Recycle Bin?", QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer == QMessageBox.Yes:
            self._run_apply([(key, plan, "delete")])

    def _tags_edited(self) -> None:
        current = self._current()
        if current:
            # The panel already redrew itself; don't redraw it again (that would reset the track picker).
            self._refresh_item(current[0], redraw_detail=False)

    def _rematch_current(self, release_id: str) -> None:
        current = self._current()
        if not current or self._is_busy():
            return
        key, e = current
        e.state = QUEUED
        self._refresh_item(key)
        self._run_planning([(key, e.album, release_id or None)])

    def _open_folder(self) -> None:
        current = self._current()
        if not current:
            return
        _, e = current
        if e.plan and e.plan.status == DONE and e.plan.dest_dir:
            self._open_path(e.plan.dest_dir)
        else:
            self._open_path(e.album.path)

    def _open_path(self, path) -> None:
        if path and Path(path).exists():
            os.startfile(str(path))

    # Settings --------------------------------------------------------------

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.settings, self)
        if dialog.exec():
            was_visible = self.settings.tray_always_visible
            self.settings = dialog.settings
            log.info("Settings saved.")
            autostart.sync(self.settings.start_with_windows)
            if self.settings.tray_always_visible != was_visible and getattr(sys, "frozen", False):
                tray_visibility.set_visible(sys.executable, self.settings.tray_always_visible,
                                            only_if_undecided=False)
            self._review_count = -1  # force a redraw in case the review folder name changed
            self._update_review_badge()
            self._apply_watch_settings()
            if dialog.update_requested:
                self._on_update_found(dialog.update_requested)
                self.start_update(dialog.update_requested)
                return
            if not self._worker and not self._watch_worker and self._folders_ok(quiet=True):
                self.scan()

    def closeEvent(self, event) -> None:
        if not self._quitting and self.settings.watch_enabled:
            # Keep watching from the tray; Quit is in the tray menu.
            event.ignore()
            self.hide()
            if not self._told_about_tray:
                self._told_about_tray = True
                self.tray.showMessage(APP_NAME, "Still watching the source folder. "
                                      "Right-click the tray icon to quit.",
                                      QSystemTrayIcon.Information, 5000)
            return
        if self._worker:
            answer = QMessageBox.question(self, APP_NAME, "Work is in progress. Stop after the current "
                                                          "album and quit?")
            if answer != QMessageBox.Yes:
                self._quitting = False
                event.ignore()
                return
        self.watch_timer.stop()
        for worker in (self._worker, self._watch_worker):
            if worker:
                worker.cancelled = True
        for thread in self.findChildren(QThread):
            thread.quit()
            thread.wait(120000)
        self.tray.hide()
        event.accept()
        QApplication.quit()
