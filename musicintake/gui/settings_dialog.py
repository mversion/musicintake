"""Settings screen."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from .. import naming
from ..settings import Settings

COVER_SOURCES = [("itunes", "iTunes (up to 3000px+)"),
                 ("coverartarchive", "Cover Art Archive (MusicBrainz)"),
                 ("deezer", "Deezer (up to ~1800px)")]


def _list_text(values: list[str]) -> str:
    return ", ".join(values)


def _parse_list(text: str) -> list[str]:
    return [v.strip() for v in text.split(",") if v.strip()]


class PathField(QWidget):
    def __init__(self, value: str, pick_dir: bool = True, file_filter: str = "") -> None:
        super().__init__()
        self.pick_dir, self.file_filter = pick_dir, file_filter
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit(value)
        button = QPushButton("Browse…")
        button.clicked.connect(self._browse)
        layout.addWidget(self.edit, 1)
        layout.addWidget(button)

    def _browse(self) -> None:
        start = self.edit.text() or str(Path.home())
        if self.pick_dir:
            chosen = QFileDialog.getExistingDirectory(self, "Choose folder", start)
        else:
            chosen, _ = QFileDialog.getOpenFileName(self, "Choose file", start, self.file_filter)
        if chosen:
            self.edit.setText(str(Path(chosen)))

    def text(self) -> str:
        return self.edit.text().strip()


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(640)
        self.settings = deepcopy(settings)
        s = self.settings

        tabs = QTabWidget()
        tabs.addTab(self._folders_tab(s), "Folders && naming")
        tabs.addTab(self._cover_tab(s), "Cover art")
        tabs.addTab(self._matching_tab(s), "Matching && checks")
        tabs.addTab(self._tags_tab(s), "Tags && files")
        tabs.addTab(self._duplicates_tab(s), "Duplicates")
        tabs.addTab(self._watch_tab(s), "Watch")
        tabs.addTab(self._about_tab(s), "About")
        self.update_requested = None  # set when you click Update now

        self.error = QLabel()
        self.error.setStyleSheet("color: #d9534f;")
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(self.error)
        layout.addWidget(buttons)
        self._update_preview()

    # Tabs ------------------------------------------------------------------

    def _folders_tab(self, s: Settings) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.source = PathField(s.source_dir)
        self.dest = PathField(s.dest_dir)
        form.addRow("Source folder (downloads)", self.source)
        form.addRow("Destination folder (library)", self.dest)

        self.folder_pattern = QLineEdit(s.folder_pattern)
        self.file_pattern = QLineEdit(s.file_pattern)
        self.replacement = QLineEdit(s.illegal_char_replacement)
        self.replacement.setMaximumWidth(60)
        self.year_source = QComboBox()
        self.year_source.addItem("Original release year", "original")
        self.year_source.addItem("This edition's year", "release")
        self.year_source.setCurrentIndex(max(0, self.year_source.findData(s.year_source)))
        for w in (self.folder_pattern, self.file_pattern, self.replacement):
            w.textChanged.connect(self._update_preview)
        self.year_source.currentIndexChanged.connect(self._update_preview)

        form.addRow("Album folder name", self.folder_pattern)
        form.addRow("Track file name", self.file_pattern)
        form.addRow("Replace  < > : \" / \\ | ? *  with", self.replacement)
        form.addRow("{year} and DATE tag use", self.year_source)
        self.preview = QLabel()
        self.preview.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.preview.setStyleSheet("font-family: Consolas, monospace;")
        form.addRow("Preview", self.preview)
        tokens = "  ".join("{" + t + "}" for t in naming.TOKENS)
        help_label = QLabel(f"Tokens: {tokens}<br>Number formatting: <code>{{track:02}}</code> "
                            "pads to two digits. A <code>\\</code> in the folder pattern makes subfolders.")
        help_label.setWordWrap(True)
        help_label.setToolTip("\n".join(f"{{{k}}}  {v}" for k, v in naming.TOKENS.items()))
        form.addRow("", help_label)
        return page

    def _cover_tab(self, s: Settings) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.min_cover = QSpinBox(minimum=100, maximum=10000, singleStep=100, suffix=" px")
        self.min_cover.setValue(s.min_cover_size)
        self.embed_max = QSpinBox(minimum=300, maximum=10000, singleStep=100, suffix=" px")
        self.embed_max.setValue(s.embed_cover_max)
        self.cover_name = QLineEdit(s.cover_filename)
        form.addRow("Search online when existing cover is smaller than", self.min_cover)
        form.addRow("Resize embedded cover to at most", self.embed_max)
        form.addRow("Cover image file name", self.cover_name)
        form.addRow("", QLabel("The cover file keeps the full resolution found."))
        self.cover_checks = {}
        for key, label in COVER_SOURCES:
            box = QCheckBox(label)
            box.setChecked(key in s.cover_sources)
            self.cover_checks[key] = box
            form.addRow("Online source" if key == COVER_SOURCES[0][0] else "", box)
        return page

    def _matching_tab(self, s: Settings) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.auto_apply = QCheckBox("Process automatically when the app opens "
                                    "(clean albums are moved, flagged ones go to review)")
        self.auto_apply.setChecked(s.process_on_startup)
        self.min_similarity = QDoubleSpinBox(minimum=50, maximum=100, decimals=1, singleStep=0.5, suffix=" %")
        self.min_similarity.setValue(s.min_similarity)
        self.duration_tol = QSpinBox(minimum=1, maximum=60, suffix=" s")
        self.duration_tol.setValue(s.duration_tolerance)
        self.verify_decode = QCheckBox("Fully decode every file to catch corrupt downloads (needs ffmpeg)")
        self.verify_decode.setChecked(s.verify_decode)
        self.ffmpeg = PathField(s.ffmpeg_path, pick_dir=False, file_filter="ffmpeg (ffmpeg.exe)")
        self.ffmpeg.edit.setPlaceholderText("Uses the bundled copy, or finds it on PATH")
        self.genre_enabled = QCheckBox("Look up genre on Last.fm")
        self.genre_enabled.setChecked(s.genre_enabled)
        self.genre_granularity = QComboBox()
        self.genre_granularity.addItem("Specific (e.g. Indie Pop)", "specific")
        self.genre_granularity.addItem("Broad (e.g. Pop)", "broad")
        self.genre_granularity.setCurrentIndex(max(0, self.genre_granularity.findData(s.genre_granularity)))
        self.genre_fallback = QLineEdit(s.genre_fallback)
        self.genre_fallback.setPlaceholderText("Leave empty to keep the existing genre")

        form.addRow("", self.auto_apply)
        form.addRow("Minimum match similarity", self.min_similarity)
        form.addRow("Allowed track length difference", self.duration_tol)
        form.addRow("", self.verify_decode)
        form.addRow("ffmpeg.exe", self.ffmpeg)
        form.addRow("", self.genre_enabled)
        form.addRow("Genre detail", self.genre_granularity)
        form.addRow("Genre when none is found", self.genre_fallback)
        return page

    def _tags_tab(self, s: Settings) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.keep_exts = QLineEdit(_list_text(s.keep_with_album_exts))
        self.remove_tags = QLineEdit(_list_text(s.remove_tags))
        self.review_name = QLineEdit(s.review_folder_name)
        self.leftovers_name = QLineEdit(s.leftovers_folder_name)
        form.addRow("Move these files with the album", self.keep_exts)
        form.addRow("Always remove these tags", self.remove_tags)
        note = QLabel("Core tags are always rewritten to match your library. Other tags already "
                      "in the files are kept, apart from the ones listed above and empty values.")
        note.setWordWrap(True)
        form.addRow("", note)
        form.addRow("Flagged albums folder (inside source)", self.review_name)
        form.addRow("Leftover files folder (inside source)", self.leftovers_name)
        return page

    def _duplicates_tab(self, s: Settings) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        intro = QLabel("Before filing an album, MusicIntake looks for the same artist and album "
                       "title in the library (ignoring year, case and punctuation). Copies are "
                       "compared on completeness first, then quality: lossless beats lossy, then bit "
                       "depth, then sample rate. Nothing is ever deleted outright: removed copies go "
                       "to the Recycle Bin.")
        intro.setWordWrap(True)
        form.addRow(intro)

        def combo(options, current):
            box = QComboBox()
            for value, text in options:
                box.addItem(text, value)
            box.setCurrentIndex(max(0, box.findData(current)))
            return box

        self.dup_better = combo([("replace", "Replace it; old copy to the Recycle Bin"),
                                 ("review", "Send to review")], s.duplicate_better)
        self.dup_same = combo([("recycle", "Send the download to the Recycle Bin"),
                               ("review", "Send to review")], s.duplicate_same)
        self.dup_edition = combo([("keep_both", "Keep both; add the edition to the folder name"),
                                  ("review", "Send to review"),
                                  ("same", "Treat it as the same album")], s.duplicate_edition)
        form.addRow("Download is better than the library copy", self.dup_better)
        form.addRow("Download is the same or worse", self.dup_same)
        form.addRow("A different edition is in the library", self.dup_edition)
        return page

    def _about_tab(self, s: Settings) -> QWidget:
        from .. import __version__, updater

        page = QWidget()
        form = QFormLayout(page)
        title = QLabel(f"<b>MusicIntake {__version__}</b><br>"
                       f"<a href='https://github.com/{updater.OWNER}/{updater.REPO}'>"
                       f"github.com/{updater.OWNER}/{updater.REPO}</a>")
        title.setOpenExternalLinks(True)
        form.addRow(title)
        self.check_updates = QCheckBox("Check for updates automatically (once a day)")
        self.check_updates.setChecked(s.check_updates)
        form.addRow("", self.check_updates)
        row = QHBoxLayout()
        check_now = QPushButton("Check for updates")
        self.update_now = QPushButton("Update now")
        self.update_now.setEnabled(False)
        check_now.clicked.connect(self._check_updates_now)
        self.update_now.clicked.connect(self._update_now)
        row.addWidget(check_now)
        row.addWidget(self.update_now)
        row.addStretch(1)
        form.addRow("", row)
        self.update_status = QLabel()
        self.update_status.setWordWrap(True)
        self.update_status.setOpenExternalLinks(True)
        form.addRow("", self.update_status)
        if not updater.can_self_update():
            note = QLabel("This copy runs from a build folder, not an installation, so it can't "
                          "update itself. Installed copies update in place.")
            note.setWordWrap(True)
            form.addRow("", note)
        self._found_update = None
        return page

    def _check_updates_now(self) -> None:
        from PySide6.QtWidgets import QApplication

        from .. import updater

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            update = updater.check()
        except Exception as exc:
            self.update_status.setText(f"Couldn't reach GitHub: {exc}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._found_update = update
        if update is None:
            self.update_status.setText("You have the latest version.")
            self.update_now.setEnabled(False)
        else:
            self.update_status.setText(f"Version {update.version} is available. "
                                       f"<a href='{update.page}'>What's new</a>")
            self.update_now.setEnabled(True)

    def _update_now(self) -> None:
        self.update_requested = self._found_update
        self._save()

    def _watch_tab(self, s: Settings) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        intro = QLabel("MusicIntake can keep an eye on the source folder from the system tray "
                       "and file finished downloads by itself. An album is only touched once its "
                       "folder has stopped changing and every track is there. Anything it isn't "
                       "sure about goes to the review folder, with a notification.")
        intro.setWordWrap(True)
        form.addRow(intro)
        self.watch_enabled = QCheckBox("Watch the source folder and process finished albums automatically")
        self.watch_enabled.setChecked(s.watch_enabled)
        self.start_with_windows = QCheckBox("Start with Windows (hidden in the tray)")
        self.start_with_windows.setChecked(s.start_with_windows)
        self.tray_visible = QCheckBox("Keep the tray icon on the taskbar (not hidden under ^), "
                                      "with a red badge when albums need review")
        self.tray_visible.setChecked(s.tray_always_visible)
        self.watch_interval = QSpinBox(minimum=10, maximum=3600, singleStep=10, suffix=" s")
        self.watch_interval.setValue(s.watch_interval_seconds)
        self.watch_settle = QDoubleSpinBox(minimum=0.5, maximum=240, decimals=1, singleStep=1, suffix=" min")
        self.watch_settle.setValue(s.watch_settle_minutes)
        self.watch_similarity = QDoubleSpinBox(minimum=90, maximum=100, decimals=1, singleStep=0.5, suffix=" %")
        self.watch_similarity.setValue(s.watch_min_similarity)
        self.watch_incomplete = QDoubleSpinBox(minimum=1, maximum=720, decimals=0, singleStep=6, suffix=" h")
        self.watch_incomplete.setValue(s.watch_incomplete_hours)
        form.addRow("", self.watch_enabled)
        form.addRow("", self.start_with_windows)
        form.addRow("", self.tray_visible)
        form.addRow("Check every", self.watch_interval)
        form.addRow("Wait until a folder has been unchanged for", self.watch_settle)
        form.addRow("File automatically only at match similarity of", self.watch_similarity)
        form.addRow("Send incomplete downloads to review after", self.watch_incomplete)
        note = QLabel("Closing the window keeps watching in the tray while this is on. "
                      "Quit from the tray icon's menu.")
        note.setWordWrap(True)
        form.addRow("", note)
        return page

    # Behaviour -------------------------------------------------------------

    def _update_preview(self) -> None:
        values = dict(naming.SAMPLE_VALUES)
        replacement = self.replacement.text() or "_"
        folder = naming.render(self.folder_pattern.text(), values, replacement)
        file = naming.render(self.file_pattern.text(), values, replacement)
        self.preview.setText(f"{folder}\\{file}.flac")

    def _save(self) -> None:
        for label, pattern in (("Album folder name", self.folder_pattern.text()),
                               ("Track file name", self.file_pattern.text())):
            if problem := naming.validate_pattern(pattern):
                self.error.setText(f"{label}: {problem}")
                return
        if not self.replacement.text() or naming.ILLEGAL_CHARS.search(self.replacement.text()):
            self.error.setText("The replacement for illegal characters must itself be legal.")
            return
        source, dest = self.source.text(), self.dest.text()
        if source and dest and Path(source).resolve() == Path(dest).resolve():
            self.error.setText("Source and destination must be different folders.")
            return

        s = self.settings
        s.source_dir, s.dest_dir = source, dest
        s.folder_pattern = self.folder_pattern.text().strip()
        s.file_pattern = self.file_pattern.text().strip()
        s.illegal_char_replacement = self.replacement.text()
        s.year_source = self.year_source.currentData()
        s.min_cover_size = self.min_cover.value()
        s.embed_cover_max = self.embed_max.value()
        s.cover_filename = self.cover_name.text().strip() or "folder.jpg"
        s.cover_sources = [k for k, _ in COVER_SOURCES if self.cover_checks[k].isChecked()]
        s.process_on_startup = self.auto_apply.isChecked()
        s.min_similarity = self.min_similarity.value()
        s.duration_tolerance = self.duration_tol.value()
        s.verify_decode = self.verify_decode.isChecked()
        s.ffmpeg_path = self.ffmpeg.text()
        s.genre_enabled = self.genre_enabled.isChecked()
        s.genre_granularity = self.genre_granularity.currentData()
        s.genre_fallback = self.genre_fallback.text().strip()
        s.keep_with_album_exts = _parse_list(self.keep_exts.text())
        s.remove_tags = [t.upper() for t in _parse_list(self.remove_tags.text())]
        s.duplicate_better = self.dup_better.currentData()
        s.duplicate_same = self.dup_same.currentData()
        s.duplicate_edition = self.dup_edition.currentData()
        s.check_updates = self.check_updates.isChecked()
        s.watch_enabled = self.watch_enabled.isChecked()
        s.start_with_windows = self.start_with_windows.isChecked()
        s.tray_always_visible = self.tray_visible.isChecked()
        s.watch_interval_seconds = self.watch_interval.value()
        s.watch_settle_minutes = self.watch_settle.value()
        s.watch_min_similarity = self.watch_similarity.value()
        s.watch_incomplete_hours = self.watch_incomplete.value()
        s.review_folder_name = self.review_name.text().strip() or "_review"
        s.leftovers_folder_name = self.leftovers_name.text().strip() or "_leftovers"
        s.save()
        self.accept()
