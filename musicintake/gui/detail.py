"""Right-hand panel: before/after preview for the selected album."""

from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QScrollArea, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..beets_bridge import parse_release_id
from .. import planner
from ..planner import (BLOCKED, DELETED, DONE, DUPLICATE, ERROR, FAILED, INFO, RECYCLED, REVIEW,
                       WARNING, AlbumPlan)
from ..settings import Settings
from .style import ALERT_ICON, LEVEL_COLOR, STATUS_COLOR, STATUS_TEXT

COVER_PX = 220

# Tag display order: the reference library's tags first, everything else after.
TAG_ORDER = [
    "TITLE", "ARTIST", "ALBUM", "ALBUMARTIST", "ALBUM ARTIST", "DATE", "ORIGINALDATE",
    "ORIGINALYEAR", "GENRE", "TRACKNUMBER", "TOTALTRACKS", "DISCNUMBER", "TOTALDISCS", "LABEL",
    "MEDIA", "RELEASETYPE", "RELEASESTATUS", "MUSICBRAINZ_ALBUMTYPE", "MUSICBRAINZ_ALBUMSTATUS",
    "MUSICBRAINZ_ALBUMID", "MUSICBRAINZ_ALBUMARTISTID", "MUSICBRAINZ_ARTISTID",
    "MUSICBRAINZ_RELEASEGROUPID", "MUSICBRAINZ_TRACKID", "MUSICBRAINZ_RELEASETRACKID",
]
ADDED = QColor(46, 158, 91, 60)
CHANGED = QColor(224, 168, 0, 60)
REMOVED = QColor(217, 83, 79, 60)


def _mmss(seconds: float | None) -> str:
    if not seconds:
        return ""
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


def breakdown_html(cand, max_tracks: int) -> str:
    """Where the points went, biggest first, then how the tracklist compares."""
    lines = []
    for d in cand.differences:
        if d.points >= 0.1:
            lines.append(f"<span style='color:{LEVEL_COLOR[WARNING]}'>−{d.points:.1f}</span>&nbsp; "
                         f"{html.escape(d.text)}")
    if cand.tracklist_matches:
        lines.append(f"<span style='color:#2e9e5b'>✓</span>&nbsp; All {len(cand.mapping)} tracks match "
                     "by title and length")
    else:
        for note in cand.track_notes[:max_tracks]:
            lines.append(f"<span style='color:{LEVEL_COLOR[WARNING]}'>•</span>&nbsp; {html.escape(note)}")
        if len(cand.track_notes) > max_tracks:
            lines.append(f"…and {len(cand.track_notes) - max_tracks} more track(s) differ")
        for track in cand.missing_tracks[:max_tracks]:
            lines.append(f"<span style='color:{LEVEL_COLOR[WARNING]}'>•</span>&nbsp; Missing: track "
                         f"{track.index} “{html.escape(track.title or '')}”")
        for path in cand.extra_files[:max_tracks]:
            lines.append(f"<span style='color:{LEVEL_COLOR[WARNING]}'>•</span>&nbsp; Doesn't fit the "
                         f"release: {html.escape(path.name)}")
    if not lines:
        return "Perfect match."
    return "<br>".join(lines)


def _item(text: str, tooltip: str | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setToolTip(tooltip if tooltip is not None else text)
    return item


class CoverView(QWidget):
    def __init__(self, heading: str) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.heading = QLabel(f"<b>{heading}</b>")
        self.image = QLabel()
        self.image.setFixedSize(COVER_PX, COVER_PX)
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setFrameShape(QFrame.StyledPanel)
        self.caption = QLabel()
        self.caption.setTextFormat(Qt.RichText)
        self.caption.setWordWrap(True)
        self.caption.setMaximumWidth(COVER_PX)
        layout.addWidget(self.heading)
        layout.addWidget(self.image)
        layout.addWidget(self.caption)

    def show_cover(self, cover, caption: str) -> None:
        if cover is None:
            self.image.setPixmap(QPixmap())
            self.image.setText("No cover")
        else:
            pix = QPixmap()
            pix.loadFromData(cover.data)
            self.image.setPixmap(pix.scaled(COVER_PX, COVER_PX, Qt.KeepAspectRatio,
                                            Qt.SmoothTransformation))
        self.caption.setText(caption)


class DetailPanel(QWidget):
    apply_requested = Signal()
    rematch_requested = Signal(str)  # release id, "" = automatic
    open_folder_requested = Signal()
    delete_requested = Signal()
    tags_edited = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.plan: AlbumPlan | None = None
        self.settings: Settings | None = None

        self.tabs = QTabWidget()
        self.tabs.addTab(self._overview_tab(), "Overview")
        self.tabs.addTab(self._files_tab(), "Files")
        self.tabs.addTab(self._tags_tab(), "Tags")
        self.tabs.addTab(self._match_tab(), "Match")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabs)
        self.show_plan(None, None)

    # Construction ----------------------------------------------------------

    def _overview_tab(self) -> QWidget:
        body = QWidget()
        v = QVBoxLayout(body)
        self.title = QLabel()
        font = QFont()
        font.setPointSize(15)
        font.setBold(True)
        self.title.setFont(font)
        self.title.setWordWrap(True)
        # These labels always get escaped HTML; without RichText, Qt guesses
        # "plain text" when there are no tags and shows &#x27; and &amp; literally.
        self.title.setTextFormat(Qt.RichText)
        self.status = QLabel()
        self.status.setTextFormat(Qt.RichText)
        self.status.setWordWrap(True)
        v.addWidget(self.title)
        v.addWidget(self.status)

        buttons = QHBoxLayout()
        self.apply_button = QPushButton("Accept changes")
        self.apply_button.clicked.connect(self.apply_requested)
        self.delete_button = QPushButton("Delete album")
        self.delete_button.clicked.connect(self.delete_requested)
        self.reanalyse_button = QPushButton("Re-analyse")
        self.reanalyse_button.setToolTip("Look the album up again from scratch (discards your tag edits).")
        self.reanalyse_button.clicked.connect(lambda: self.rematch_requested.emit(""))
        open_button = QPushButton("Open folder")
        open_button.clicked.connect(self.open_folder_requested)
        for button in (self.apply_button, self.delete_button, self.reanalyse_button, open_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        v.addLayout(buttons)

        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        self.fields: dict[str, QLabel] = {}
        for row, name in enumerate(("Before", "After", "Match", "Genre", "Audio")):
            label = QLabel(f"<b>{name}</b>")
            label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            value = QLabel()
            value.setTextFormat(Qt.RichText)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextBrowserInteraction)
            value.setOpenExternalLinks(True)
            grid.addWidget(label, row, 0)
            grid.addWidget(value, row, 1)
            self.fields[name] = value
        v.addLayout(grid)

        covers = QHBoxLayout()
        self.cover_before = CoverView("Current cover")
        self.cover_after = CoverView("New cover")
        arrow = QLabel("→")
        arrow.setStyleSheet("font-size: 28px;")
        covers.addWidget(self.cover_before, 0, Qt.AlignTop)
        covers.addWidget(arrow, 0, Qt.AlignVCenter)
        covers.addWidget(self.cover_after, 0, Qt.AlignTop)
        covers.addStretch(1)
        v.addLayout(covers)

        v.addWidget(QLabel("<b>Alerts</b>"))
        # A label (not a list) so long alerts wrap instead of running off to the right.
        self.alerts = QLabel()
        self.alerts.setTextFormat(Qt.RichText)
        self.alerts.setWordWrap(True)
        self.alerts.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.alerts.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.alerts.setFrameShape(QFrame.StyledPanel)
        self.alerts.setMargin(6)
        self.alerts.setMinimumHeight(80)
        v.addWidget(self.alerts)
        v.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(body)
        return scroll

    def _files_tab(self) -> QWidget:
        self.files = QTableWidget(0, 6)
        self.files.setHorizontalHeaderLabels(["#", "Current file", "New file", "Length",
                                              "MusicBrainz", "Audio"])
        self._setup_table(self.files, stretch=(1, 2))
        return self.files

    def _tags_tab(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        top = QHBoxLayout()
        self.track_picker = QComboBox()
        self.track_picker.currentIndexChanged.connect(self._show_tags)
        self.show_unchanged = QCheckBox("Show unchanged tags")
        self.show_unchanged.setChecked(True)
        self.show_unchanged.toggled.connect(self._show_tags)
        top.addWidget(QLabel("Track"))
        top.addWidget(self.track_picker, 1)
        top.addWidget(self.show_unchanged)
        v.addLayout(top)
        legend = QLabel("<span style='background:rgba(46,158,91,.35)'>&nbsp;added&nbsp;</span> "
                        "<span style='background:rgba(224,168,0,.35)'>&nbsp;changed&nbsp;</span> "
                        "<span style='background:rgba(217,83,79,.35)'>&nbsp;removed&nbsp;</span>")
        v.addWidget(legend)
        self.tags = QTableWidget(0, 3)
        self.tags.setHorizontalHeaderLabels(["Tag", "Before", "After"])
        self._setup_table(self.tags, stretch=(1, 2))
        self.tags.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.tags.itemChanged.connect(self._tag_cell_edited)
        v.addWidget(self.tags)

        edit_row = QHBoxLayout()
        self.add_tag_button = QPushButton("Add tag…")
        self.add_tag_button.clicked.connect(self._add_tag)
        self.undo_edits_button = QPushButton("Undo my edits")
        self.undo_edits_button.clicked.connect(self._undo_edits)
        hint = QLabel("Double-click a value in <b>After</b> to change it. Album-wide tags (album, "
                      "album artist, date, genre, label…) change on every track. Clear a value to "
                      "remove the tag. Your edits show in <i>italics</i>.")
        hint.setWordWrap(True)
        edit_row.addWidget(self.add_tag_button)
        edit_row.addWidget(self.undo_edits_button)
        edit_row.addWidget(hint, 1)
        v.addLayout(edit_row)
        self._filling = False
        return page

    def _match_tab(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.addWidget(QLabel("<b>Releases found on MusicBrainz</b> (best first)"))
        self.candidates = QListWidget()
        self.candidates.currentRowChanged.connect(self._show_breakdown)
        v.addWidget(self.candidates, 1)
        self.breakdown = QLabel()
        self.breakdown.setTextFormat(Qt.RichText)
        self.breakdown.setWordWrap(True)
        self.breakdown.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.breakdown)
        use = QPushButton("Use selected release")
        use.clicked.connect(self._use_candidate)
        row = QHBoxLayout()
        row.addWidget(use)
        row.addStretch(1)
        v.addLayout(row)
        v.addSpacing(12)
        v.addWidget(QLabel("<b>Or match to a specific release</b>"))
        manual = QHBoxLayout()
        self.release_input = QLineEdit()
        self.release_input.setPlaceholderText("https://musicbrainz.org/release/…  or release ID")
        go = QPushButton("Match to this release")
        go.clicked.connect(self._use_manual)
        manual.addWidget(self.release_input, 1)
        manual.addWidget(go)
        v.addLayout(manual)
        self.match_error = QLabel()
        self.match_error.setStyleSheet(f"color: {LEVEL_COLOR[ERROR]};")
        v.addWidget(self.match_error)
        hint = QLabel("Tip: search <a href='https://musicbrainz.org/search'>musicbrainz.org</a>, "
                      "open the exact release (right country, edition, track count) and paste its URL.")
        hint.setOpenExternalLinks(True)
        hint.setWordWrap(True)
        v.addWidget(hint)
        return page

    @staticmethod
    def _setup_table(table: QTableWidget, stretch: tuple[int, ...]) -> None:
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setWordWrap(False)
        header = table.horizontalHeader()
        for col in range(table.columnCount()):
            mode = QHeaderView.Stretch if col in stretch else QHeaderView.ResizeToContents
            header.setSectionResizeMode(col, mode)

    # Display ---------------------------------------------------------------

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_buttons()

    def _update_buttons(self) -> None:
        plan = self.plan
        busy = getattr(self, "_busy", False)
        finished = (DONE, RECYCLED, DELETED)
        blocker = plan.accept_blocker if plan else ""
        self.apply_button.setEnabled(bool(plan) and not busy and not blocker)
        if blocker:
            self.apply_button.setToolTip(blocker)
        elif plan and plan.status in (BLOCKED, REVIEW, DUPLICATE, FAILED):
            self.apply_button.setToolTip("Tag, rename and move it to the library with everything shown "
                                         "here, ignoring the alerts. You'll be asked to confirm.")
        else:
            self.apply_button.setToolTip("Tag, rename and move it to the library.")
        can_delete = bool(plan and not busy and plan.status not in finished and not plan.source.loose)
        self.delete_button.setEnabled(can_delete)
        self.delete_button.setToolTip("Send the whole album folder to the Recycle Bin." if can_delete else "")
        self.reanalyse_button.setEnabled(bool(plan) and not busy and plan.status not in finished)
        editable = bool(plan and plan.tracks and not busy and plan.status not in finished)
        self.tags.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                  if editable else QAbstractItemView.NoEditTriggers)
        self.add_tag_button.setEnabled(editable)
        self.undo_edits_button.setEnabled(editable and any(t.edits for t in plan.tracks))

    def show_plan(self, plan: AlbumPlan | None, settings: Settings | None, busy_text: str = "") -> None:
        self.plan, self.settings = plan, settings
        self.tabs.setEnabled(plan is not None)
        self._update_buttons()
        if plan is None:
            self.title.setText(html.escape(busy_text or "Select an album"))
            self.status.setText("")
            for value in self.fields.values():
                value.setText("")
            self.cover_before.show_cover(None, "")
            self.cover_after.show_cover(None, "")
            self.alerts.setText("")
            self.files.setRowCount(0)
            self.tags.setRowCount(0)
            self.track_picker.clear()
            self.candidates.clear()
            return

        self.title.setText(html.escape(plan.title))
        color = STATUS_COLOR[plan.status]
        text = STATUS_TEXT[plan.status]
        if plan.result:
            text += f" · {html.escape(plan.result)}"
        if plan.source.in_review and plan.status not in (DONE, RECYCLED, DELETED):
            text += f" · in {settings.review_folder_name}"
        self.status.setText(f"<span style='color:{color}; font-weight:600'>●</span> {text}")
        self._fill_overview(plan, settings)
        self._fill_files(plan)
        self._fill_track_picker(plan)
        self._fill_candidates(plan)

    def _fill_overview(self, plan: AlbumPlan, settings: Settings) -> None:
        f = self.fields
        f["Before"].setText(html.escape(str(plan.source.path)))
        if plan.status == DONE:
            f["After"].setText(html.escape(str(plan.dest_dir)))
        elif plan.dest_dir:
            f["After"].setText(html.escape(str(plan.dest_dir)))
        else:
            f["After"].setText("<i>can't be worked out yet</i>")

        cand = plan.candidate
        if cand:
            i = cand.info
            bits = [str(i.year or "?"), i.country, i.media, i.label, f"{len(i.tracks)} tracks"]
            detail = ", ".join(html.escape(str(b)) for b in bits if b)
            link = f"https://musicbrainz.org/release/{i.album_id}"
            f["Match"].setText(f"{html.escape(i.artist)} – {html.escape(i.album)} ({detail})<br>"
                               f"Similarity <b>{cand.similarity:.1f}%</b> · <a href='{link}'>view on MusicBrainz</a>"
                               f"<br>{breakdown_html(cand, max_tracks=3)}")
        else:
            f["Match"].setText("<i>no match</i>")

        existing = sorted({g for a in plan.audio for g in a.tags.get("GENRE", [])})
        before = html.escape("; ".join(existing)) or "<i>none</i>"
        after = html.escape(plan.genre) if plan.genre else "<i>unchanged</i>"
        f["Genre"].setText(f"{before} → {after}")

        if plan.audio:
            qualities = sorted({a.quality for a in plan.audio})
            total = sum(a.length for a in plan.audio)
            size = sum(a.size for a in plan.audio) / 1024 ** 2
            f["Audio"].setText(f"{len(plan.audio)} tracks · {_mmss(total)} · {size:,.0f} MB · "
                               + html.escape(", ".join(qualities)))
        else:
            f["Audio"].setText("")

        cover = plan.cover
        if cover:
            cur = cover.current
            self.cover_before.show_cover(
                cur, f"{cur.size_text} · {html.escape(cur.source)}" if cur else "")
            new = cover.chosen
            if new is None:
                self.cover_after.show_cover(None, "")
            else:
                caption = f"{new.size_text} · {html.escape(new.source)}"
                if new is cur:
                    caption += " (kept)"
                embed = min(max(new.width, new.height), settings.embed_cover_max)
                caption += (f"<br>{html.escape(settings.cover_filename)} at full size, "
                            f"embedded at {embed}px")
                if cover.online:
                    found = ", ".join(f"{c.source} {c.size_text}" for c in cover.online)
                    caption += f"<br><small>Found online: {html.escape(found)}</small>"
                self.cover_after.show_cover(new, caption)
        else:
            self.cover_before.show_cover(None, "")
            self.cover_after.show_cover(None, "")

        order = {ERROR: 0, WARNING: 1, INFO: 2}
        rows = []
        for alert in sorted(plan.alerts, key=lambda a: order[a.level]):
            color = f" style='color:{LEVEL_COLOR[alert.level]}'" if alert.level != INFO else ""
            rows.append(f"<tr><td valign='top'{color}>{ALERT_ICON[alert.level]}&nbsp;</td>"
                        f"<td{color}>{html.escape(alert.message)}</td></tr>")
        self.alerts.setText(f"<table cellspacing='3'>{''.join(rows)}</table>" if rows
                            else "✓&nbsp; Nothing looks amiss.")

    def _fill_files(self, plan: AlbumPlan) -> None:
        mapped = {t.src for t in plan.tracks}
        rows = [(str(t.index), t.src.name, t.dest_name, _mmss(t.audio.length), _mmss(t.mb_length),
                 t.audio.quality) for t in plan.tracks]
        rows += [("", a.path.name, "(not matched – stays in source)", _mmss(a.length), "", a.quality)
                 for a in plan.audio if a.path not in mapped]
        self.files.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                self.files.setItem(r, c, _item(value))

    def _fill_track_picker(self, plan: AlbumPlan) -> None:
        self.track_picker.blockSignals(True)
        self.track_picker.clear()
        for t in plan.tracks:
            self.track_picker.addItem(t.dest_name)
        if not plan.tracks:
            for a in plan.audio:
                self.track_picker.addItem(a.path.name)
        self.track_picker.blockSignals(False)
        self._show_tags()

    def _show_tags(self) -> None:
        plan = self.plan
        self.tags.setRowCount(0)
        if not plan:
            return
        idx = self.track_picker.currentIndex()
        edits: dict[str, str] = {}
        if plan.tracks and 0 <= idx < len(plan.tracks):
            track = plan.tracks[idx]
            before = track.audio.tags
            after = track.after_tags({t.upper() for t in self.settings.remove_tags})
            edits = track.edits
        elif plan.audio and 0 <= idx < len(plan.audio):
            before = after = plan.audio[idx].tags
        else:
            return
        present = set(before) | set(after) | set(edits)
        keys = [k for k in TAG_ORDER if k in present]
        keys += sorted(k for k in present if k not in TAG_ORDER)
        rows = []
        for key in keys:
            b, a = "; ".join(before.get(key, [])), "; ".join(after.get(key, []))
            if b == a and key not in edits and not self.show_unchanged.isChecked():
                continue
            rows.append((key, b, a))
        self._filling = True
        try:
            self.tags.setRowCount(len(rows))
            for r, (key, b, a) in enumerate(rows):
                items = [_item(key), _item(b), _item(a)]
                color = None
                if b != a:
                    color = ADDED if not b else REMOVED if not a else CHANGED
                if not a and b:
                    font = items[1].font()
                    font.setStrikeOut(True)
                    items[1].setFont(font)
                if key in edits:
                    font = items[2].font()
                    font.setItalic(True)
                    items[2].setFont(font)
                    items[2].setToolTip(f"Edited by you{' (removes the tag)' if not a else ''}: {a}")
                for c, item in enumerate(items):
                    if c != 2:
                        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                    if color is not None:
                        item.setBackground(QBrush(color))
                    self.tags.setItem(r, c, item)
        finally:
            self._filling = False

    # Tag editing -------------------------------------------------------------

    def _tag_cell_edited(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != 2 or not self.plan or not self.plan.tracks:
            return
        key = self.tags.item(item.row(), 0).text()
        self._edit(key, item.text())

    def _edit(self, key: str, value: str) -> None:
        idx = max(0, self.track_picker.currentIndex())
        changed = planner.edit_tag(self.plan, self.settings, idx, key, value)
        if len(changed) > 1:
            self.window().statusBar().showMessage(
                f"{key.strip().upper()} is an album-wide tag, so it changed on all {len(changed)} tracks.", 6000)
        self._after_edit()

    def _add_tag(self) -> None:
        if not self.plan or not self.plan.tracks:
            return
        key, ok = QInputDialog.getText(self, "Add tag", "Tag name (e.g. COMMENT, COMPOSER, MOOD):")
        key = key.strip().upper()
        if not ok or not key:
            return
        if not all(0x20 <= ord(ch) <= 0x7D and ch != "=" for ch in key):
            QMessageBox.warning(self, "Add tag", "Tag names can only use plain letters, digits, "
                                                 "spaces and simple punctuation (no '=').")
            return
        value, ok = QInputDialog.getText(self, "Add tag", f"Value for {key}:")
        if ok and value.strip():
            self._edit(key, value)

    def _undo_edits(self) -> None:
        if self.plan:
            planner.clear_edits(self.plan, self.settings)
            self._after_edit()

    def _after_edit(self) -> None:
        """Redraw everything an edit can change (names, destination, alerts) and keep the track selected."""
        idx = self.track_picker.currentIndex()
        tab = self.tabs.currentIndex()
        self.show_plan(self.plan, self.settings)
        if 0 <= idx < self.track_picker.count():
            self.track_picker.setCurrentIndex(idx)
        self.tabs.setCurrentIndex(tab)
        self.tags_edited.emit()

    def _fill_candidates(self, plan: AlbumPlan) -> None:
        self.candidates.blockSignals(True)
        self.candidates.clear()
        self.match_error.setText("")
        self.breakdown.setText("")
        if not plan.match:
            self.candidates.blockSignals(False)
            return
        chosen = 0
        for row, cand in enumerate(plan.match.candidates):
            item = QListWidgetItem(cand.label)
            item.setData(Qt.UserRole, cand.info.album_id)
            if plan.candidate and cand.info.album_id == plan.candidate.info.album_id:
                item.setText("✓ " + cand.label)
                chosen = row
            self.candidates.addItem(item)
        self.candidates.blockSignals(False)
        self.candidates.setCurrentRow(chosen)

    def _show_breakdown(self, row: int) -> None:
        plan = self.plan
        if not plan or not plan.match or not 0 <= row < len(plan.match.candidates):
            self.breakdown.setText("")
            return
        cand = plan.match.candidates[row]
        self.breakdown.setText(f"<b>Why {cand.similarity:.1f}%</b> for {html.escape(cand.info.album)}:"
                               f"<br>{breakdown_html(cand, max_tracks=20)}")

    def _use_candidate(self) -> None:
        item = self.candidates.currentItem()
        if item and item.data(Qt.UserRole):
            self.rematch_requested.emit(item.data(Qt.UserRole))

    def _use_manual(self) -> None:
        release_id = parse_release_id(self.release_input.text())
        if not release_id:
            self.match_error.setText("That doesn't contain a MusicBrainz release ID.")
            return
        self.match_error.setText("")
        self.rematch_requested.emit(release_id)
