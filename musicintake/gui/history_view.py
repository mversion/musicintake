"""History tab: a searchable list of everything the app has done."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QColor, QDesktopServices, QGuiApplication
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import history

COLUMNS = ["When", "What happened", "Artist", "Album", "Year", "Match", "Audio", "Where it is now", "Details"]
ACTION_COLOR = {
    history.FILED: "#2e9e5b",
    history.REPLACED: "#2e9e5b",
    history.RECYCLED: "#9b7bd4",
    history.REVIEW: "#c58a00",
    history.DELETED: "#8a8a8a",
    history.FAILED: "#d9534f",
}
TRIGGER_TEXT = {"watch": "watcher", "manual": "you", "imported": "earlier run"}


def _when(ts: str) -> str:
    try:
        moment = datetime.fromisoformat(ts)
    except ValueError:
        return ts
    today = datetime.now().date()
    if moment.date() == today:
        return f"Today {moment:%H:%M}"
    return f"{moment:%d %b %Y %H:%M}"


class HistoryView(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search artist, album, year, folder or details…")
        self.search.setClearButtonEnabled(True)
        self.action = QComboBox()
        self.action.addItem("Everything", None)
        for action, text in history.ACTION_TEXT.items():
            self.action.addItem(text, action)
        self.count = QLabel()
        self.count.setMinimumWidth(110)

        top = QHBoxLayout()
        top.addWidget(self.search, 1)
        top.addWidget(self.action)
        top.addWidget(self.count)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setWordWrap(False)
        self.table.setSortingEnabled(False)
        header = self.table.horizontalHeader()
        for col in range(len(COLUMNS)):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
        header.setStretchLastSection(True)
        for col, width in enumerate((120, 150, 170, 220, 50, 60, 160, 300)):
            self.table.setColumnWidth(col, width)
        self.table.doubleClicked.connect(lambda _: self._open_location())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table)

        # Search as you type, without querying on every keystroke.
        self._debounce = QTimer(self, singleShot=True, interval=200)
        self._debounce.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda _: self._debounce.start())
        self.action.currentIndexChanged.connect(self.refresh)
        self.rows = []

    def refresh(self) -> None:
        self.rows = history.search(self.search.text(), self.action.currentData())
        self.table.setRowCount(len(self.rows))
        for r, row in enumerate(self.rows):
            sim = f"{row['similarity']:.1f}%" if row["similarity"] is not None else ""
            what = history.ACTION_TEXT.get(row["action"], row["action"])
            who = TRIGGER_TEXT.get(row["trigger"], row["trigger"])
            values = [_when(row["ts"]), f"{what} ({who})", row["artist"], row["album"], row["year"],
                      sim, row["quality"], row["location"], row["note"]]
            for c, value in enumerate(values):
                item = QTableWidgetItem(value or "")
                item.setToolTip(value or "")
                if c == 1:
                    item.setForeground(QColor(ACTION_COLOR.get(row["action"], "#8a8a8a")))
                self.table.setItem(r, c, item)
        total = len(self.rows)
        self.count.setText(f"{total} entr{'y' if total == 1 else 'ies'}"
                           + (" (showing the latest 5000)" if total >= 5000 else ""))

    def _selected(self):
        r = self.table.currentRow()
        return self.rows[r] if 0 <= r < len(self.rows) else None

    def _open_location(self) -> None:
        row = self._selected()
        if not row:
            return
        for candidate in (row["location"], row["source"]):
            if candidate and Path(candidate).exists():
                os.startfile(candidate)
                return

    def _menu(self, pos) -> None:
        row = self._selected()
        if not row:
            return
        menu = QMenu(self)
        open_action = QAction("Open folder", menu)
        open_action.setEnabled(bool(row["location"]) and Path(row["location"]).exists())
        open_action.triggered.connect(self._open_location)
        menu.addAction(open_action)
        if row["release_id"]:
            mb = QAction("View release on MusicBrainz", menu)
            mb.triggered.connect(lambda: QDesktopServices.openUrl(
                QUrl(f"https://musicbrainz.org/release/{row['release_id']}")))
            menu.addAction(mb)
        copy = QAction("Copy path", menu)
        copy.triggered.connect(lambda: QGuiApplication.clipboard().setText(row["location"] or ""))
        menu.addAction(copy)
        menu.exec(self.table.viewport().mapToGlobal(pos))
