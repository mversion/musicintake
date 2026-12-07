"""Find album folders inside the source folder."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .audio import SUPPORTED_EXTS, UNSUPPORTED_AUDIO_EXTS

PARTIAL_EXTS = {".part", ".!qb", ".crdownload", ".tmp", ".partial", ".download", ".!ut", ".bc!"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
DISC_DIR_RE = re.compile(r"^(cd|disc|disk|dvd|part|side)[\s._-]*\d+\b", re.IGNORECASE)


def _is_audio(path: Path) -> bool:
    ext = path.suffix.lower()
    return ext in SUPPORTED_EXTS or ext in UNSUPPORTED_AUDIO_EXTS


def _natural_key(path: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(path))]


@dataclass
class SourceAlbum:
    path: Path
    audio_files: list[Path] = field(default_factory=list)
    other_files: list[Path] = field(default_factory=list)
    in_review: bool = False
    loose: bool = False

    @property
    def name(self) -> str:
        return "(loose files in source folder)" if self.loose else self.path.name

    @property
    def supported_files(self) -> list[Path]:
        return [p for p in self.audio_files if p.suffix.lower() in SUPPORTED_EXTS]

    @property
    def unsupported_files(self) -> list[Path]:
        return [p for p in self.audio_files if p.suffix.lower() in UNSUPPORTED_AUDIO_EXTS]

    @property
    def partial_files(self) -> list[Path]:
        return [p for p in self.other_files if p.suffix.lower() in PARTIAL_EXTS]


def _collect(album_dir: Path) -> SourceAlbum:
    """Gather every file under an album folder (including disc subfolders)."""
    album = SourceAlbum(path=album_dir)
    for path in sorted(album_dir.rglob("*"), key=_natural_key):
        if not path.is_file():
            continue
        (album.audio_files if _is_audio(path) else album.other_files).append(path)
    return album


def _has_audio(directory: Path) -> bool:
    return any(p.is_file() and _is_audio(p) for p in directory.iterdir())


def _is_album_dir(directory: Path) -> bool:
    if _has_audio(directory):
        return True
    subdirs = [d for d in directory.iterdir() if d.is_dir()]
    disc_dirs = [d for d in subdirs if DISC_DIR_RE.match(d.name)]
    return bool(disc_dirs) and all(_has_audio(d) for d in disc_dirs)


def _find(directory: Path, in_review: bool, out: list[SourceAlbum]) -> None:
    for child in sorted(directory.iterdir(), key=_natural_key):
        if not child.is_dir():
            continue
        if _is_album_dir(child):
            album = _collect(child)
            album.in_review = in_review
            out.append(album)
        else:
            _find(child, in_review, out)


def review_albums(source: Path, review_name: str) -> list[SourceAlbum]:
    """Album folders waiting in the review folder (cheap: folder listing only)."""
    review = source / review_name
    albums: list[SourceAlbum] = []
    if review.is_dir():
        try:
            _find(review, True, albums)
        except OSError:
            pass
    return albums


def scan_source(source: Path, review_name: str, leftovers_name: str) -> list[SourceAlbum]:
    """Return one SourceAlbum per album folder found under ``source``.

    A folder is an album if it holds audio files directly, or only through
    disc subfolders (CD1, Disc 2, ...). Other folders are searched deeper, so
    batch folders containing several albums work. The review folder is
    scanned too; the leftovers folder is skipped.
    """
    albums: list[SourceAlbum] = []
    if not source.is_dir():
        return albums

    loose = [p for p in source.iterdir() if p.is_file() and _is_audio(p)]
    if loose:
        albums.append(SourceAlbum(path=source, audio_files=sorted(loose, key=_natural_key), loose=True))

    for child in sorted(source.iterdir(), key=_natural_key):
        if not child.is_dir() or child.name == leftovers_name:
            continue
        if child.name == review_name:
            _find(child, True, albums)
        elif _is_album_dir(child):
            albums.append(_collect(child))
        else:
            _find(child, False, albums)
    return albums
