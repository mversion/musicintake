"""User settings, stored as JSON in %APPDATA%\\MusicIntake\\settings.json."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import APP_NAME


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


SETTINGS_FILE = app_data_dir() / "settings.json"
SETTINGS_VERSION = 2

# Tags that duplicate a core tag under another name. They are removed so the
# file never carries two disagreeing values for the same thing.
DEFAULT_REMOVE_TAGS = [
    "ALBUM_ARTIST",
    "TRACKTOTAL",
    "DISCTOTAL",
    "TRACKC",
    "DISCC",
    "TRACK",
    "DISC",
    "YEAR",
]


@dataclass
class Settings:
    # Folders
    source_dir: str = ""
    dest_dir: str = ""
    review_folder_name: str = "_review"
    leftovers_folder_name: str = "_leftovers"

    # Naming
    folder_pattern: str = "{albumartist} - {year} - {album}"
    # Album artist, so "feat." guests on single tracks stay out of file names.
    file_pattern: str = "{albumartist} - {track:02} - {title}"
    illegal_char_replacement: str = "_"
    # "original" = year of first release, "release" = year of this edition.
    year_source: str = "original"

    # Cover art
    min_cover_size: int = 1000
    embed_cover_max: int = 1200
    cover_filename: str = "folder.jpg"
    cover_sources: list[str] = field(
        default_factory=lambda: ["itunes", "coverartarchive", "deezer"]
    )

    # Matching / processing
    # Run a full Process pass when the app opens (clean albums are moved,
    # flagged ones go to review). Off by default so the first run is a preview.
    process_on_startup: bool = False
    min_similarity: float = 96.0
    duration_tolerance: int = 5
    verify_decode: bool = True
    ffmpeg_path: str = ""

    # Watch mode: process finished downloads in the background
    watch_enabled: bool = False
    watch_interval_seconds: int = 60
    # A folder must be unchanged this long before it's analysed, so tracks
    # still arriving from the download client aren't caught half-way.
    watch_settle_minutes: float = 5.0
    # Only matches at least this good are filed without asking.
    watch_min_similarity: float = 98.0
    # Incomplete albums that haven't changed for this long go to review.
    watch_incomplete_hours: float = 24.0
    start_with_windows: bool = False
    # Keep the tray icon on the taskbar rather than under Windows' "^" overflow.
    tray_always_visible: bool = True
    # Pop up an alert in Sticky when an album has been filed (if Sticky is installed).
    sticky_alerts: bool = True

    # Updates from GitHub Releases (installed copies only)
    check_updates: bool = True
    last_update_check: float = 0.0  # time.time() of the last automatic check

    # Albums already in the library
    duplicate_better: str = "replace"     # "replace" (old copy to Recycle Bin) or "review"
    duplicate_same: str = "recycle"       # "recycle" (download to Recycle Bin) or "review"
    duplicate_edition: str = "keep_both"  # "keep_both", "review" or "same" (treat as same album)

    # Genre
    genre_enabled: bool = True
    genre_granularity: str = "specific"  # "specific" or "broad"
    genre_fallback: str = ""

    # Files and tags
    keep_with_album_exts: list[str] = field(default_factory=lambda: [".log", ".cue"])
    remove_tags: list[str] = field(default_factory=lambda: list(DEFAULT_REMOVE_TAGS))

    settings_version: int = SETTINGS_VERSION

    @classmethod
    def load(cls, path: Path = SETTINGS_FILE) -> Settings:
        settings = cls()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return settings
            known = {f.name for f in fields(cls)}
            for key, value in data.items():
                if key in known:
                    setattr(settings, key, value)
            if "settings_version" not in data:
                settings.settings_version = 1
            if settings._migrate():
                settings.save(path)
        return settings

    def _migrate(self) -> bool:
        """Upgrade settings saved by older versions. Returns True if anything changed."""
        if self.settings_version >= SETTINGS_VERSION:
            return False
        if self.settings_version < 2 and self.file_pattern == "{artist} - {track:02} - {title}":
            self.file_pattern = "{albumartist} - {track:02} - {title}"
        self.settings_version = SETTINGS_VERSION
        return True

    def save(self, path: Path = SETTINGS_FILE) -> None:
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @property
    def max_distance(self) -> float:
        """beets distance that corresponds to the minimum similarity."""
        return 1.0 - self.min_similarity / 100.0
