"""Find albums that are already in the library, and compare them with a new download.

The library is indexed from folder names only (parsed with the folder naming
pattern), which takes seconds even for thousands of albums. Tags and audio
quality are read only from folders that match by artist and album title.
"""

from __future__ import annotations

import logging
import os
import re
import string
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import mutagen

from .audio import SUPPORTED_EXTS, UNSUPPORTED_AUDIO_EXTS
from .settings import Settings

log = logging.getLogger(__name__)

INDEX_TTL = 600  # seconds; the index is also dropped whenever the app changes the library
LOSSLESS = {"FLAC", "WAV", "AIFF", "ALAC", "APE", "WavPack", "TAK", "TTA"}
AUDIO_EXTS = set(SUPPORTED_EXTS) | UNSUPPORTED_AUDIO_EXTS

_EDITION_WORDS = re.compile(
    r"deluxe|edition|remaster|expanded|anniversary|special|bonus|version|reissue|collector|"
    r"limited|super|mono|stereo|demos?|instrumentals?|acoustic|live", re.IGNORECASE)
_TRAILING_BRACKET = re.compile(r"\s*[\(\[]([^\(\)\[\]]*)[\)\]]\s*$")
_YEAR_TOKENS = {"year", "originalyear", "releaseyear"}
_NUMBER_TOKENS = {"track", "disctrack", "disc", "totaldiscs", "totaltracks"}


def norm(text: str) -> str:
    """Comparison key: case, accents, punctuation, '&' vs 'and' and a leading 'The' don't matter."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().casefold()
    text = text.replace("&", " and ")
    text = re.sub(r"^the\s+", "", text.strip())
    return re.sub(r"[^a-z0-9]+", "", text)


def split_edition(title: str) -> tuple[str, str]:
    """'Album (Deluxe Edition) [Remastered]' -> ('Album', 'Deluxe Edition Remastered')."""
    labels = []
    while (m := _TRAILING_BRACKET.search(title)) and _EDITION_WORDS.search(m.group(1)):
        labels.insert(0, m.group(1).strip())
        title = title[:m.start()]
    return title.strip(), " ".join(labels)


def edition_label(info) -> str:
    """The edition name MusicBrainz gives a release (disambiguation, or a bracket in the title)."""
    disambig = (info.albumdisambig or "").strip()
    if disambig:
        return disambig[:1].upper() + disambig[1:] if disambig.islower() else disambig
    return split_edition(info.album or "")[1]


@dataclass
class LibraryAlbum:
    path: Path
    artist: str
    album: str

    @property
    def key(self) -> tuple[str, str]:
        return norm(self.artist), norm(split_edition(self.album)[0])

    @property
    def label(self) -> str:
        return split_edition(self.album)[1]


def _pattern_regex(pattern: str) -> re.Pattern | None:
    out, seen = "", set()
    try:
        parsed = list(string.Formatter().parse(pattern))
    except ValueError:
        return None
    for literal, field, _, _ in parsed:
        out += re.escape(literal).replace(r"\\", r"[\\/]")
        if field is None:
            continue
        sub = r"\d{4}" if field in _YEAR_TOKENS else r"\d+" if field in _NUMBER_TOKENS else r".+?"
        out += f"(?:{sub})" if field in seen else f"(?P<{field}>{sub})"
        seen.add(field)
    if "albumartist" not in seen or "album" not in seen:
        return None
    return re.compile(f"^{out}$", re.IGNORECASE)


_cache: dict[tuple[str, str], tuple[float, list[LibraryAlbum]]] = {}


def invalidate() -> None:
    _cache.clear()


def index(settings: Settings) -> list[LibraryAlbum]:
    """Every library folder whose name fits the folder pattern."""
    key = (settings.dest_dir.lower(), settings.folder_pattern)
    cached = _cache.get(key)
    if cached and time.time() - cached[0] < INDEX_TTL:
        return cached[1]
    root = Path(settings.dest_dir)
    regex = _pattern_regex(settings.folder_pattern)
    albums: list[LibraryAlbum] = []
    if regex and root.is_dir():
        depth = settings.folder_pattern.replace("/", "\\").count("\\") + 1
        for rel in _folders(root, depth):
            if m := regex.match(rel):
                albums.append(LibraryAlbum(root / rel, m.group("albumartist"), m.group("album")))
    _cache[key] = (time.time(), albums)
    log.info("  library index: %d albums", len(albums))
    return albums


def _folders(root: Path, depth: int, prefix: str = ""):
    try:
        entries = [e for e in os.scandir(root) if e.is_dir() and not e.name.startswith(".")]
    except OSError:
        return
    for entry in entries:
        rel = f"{prefix}{entry.name}"
        if depth == 1:
            yield rel
        else:
            yield from _folders(Path(entry.path), depth - 1, rel + "\\")


def find(settings: Settings, artist: str, album: str) -> list[LibraryAlbum]:
    wanted = (norm(artist), norm(split_edition(album)[0]))
    return [a for a in index(settings) if a.key == wanted]


@dataclass
class Quality:
    lossless: bool
    bits: int
    sample_rate: int
    bitrate: int
    format: str

    @property
    def rank(self) -> tuple:
        return (self.lossless, self.bits if self.lossless else 0, self.sample_rate,
                0 if self.lossless else self.bitrate)

    @property
    def text(self) -> str:
        rate = f"{self.sample_rate / 1000:g} kHz" if self.sample_rate else ""
        if self.lossless:
            return f"{self.format} {self.bits}-bit/{rate}" if self.bits else f"{self.format} {rate}"
        return f"{self.format} {self.bitrate} kbps"


@dataclass
class LibraryCopy:
    path: Path
    tracks: int
    quality: Quality | None
    release_id: str


def _file_quality(path: Path) -> tuple[Quality | None, str]:
    try:
        f = mutagen.File(path)
    except Exception:
        return None, ""
    if f is None:
        return None, ""
    info = f.info
    kind = type(f).__name__
    fmt = {"FLAC": "FLAC", "WAVE": "WAV", "AIFF": "AIFF", "MP3": "MP3", "OggVorbis": "Ogg Vorbis",
           "OggOpus": "Opus", "MonkeysAudio": "APE", "WavPack": "WavPack"}.get(kind, kind)
    if kind == "MP4":
        fmt = "ALAC" if getattr(info, "codec", "") == "alac" else "AAC"
    release_id = ""
    for key in ("musicbrainz_albumid", "MUSICBRAINZ_ALBUMID", "TXXX:MusicBrainz Album Id",
                "----:com.apple.iTunes:MusicBrainz Album Id"):
        try:
            value = f.tags.get(key) if f.tags else None
        except Exception:
            value = None
        if value:
            value = value[0] if isinstance(value, list) else value
            release_id = (value.decode() if isinstance(value, bytes) else str(value)).strip()
            break
    quality = Quality(fmt in LOSSLESS, int(getattr(info, "bits_per_sample", 0) or 0),
                      int(getattr(info, "sample_rate", 0) or 0),
                      int((getattr(info, "bitrate", 0) or 0) / 1000), fmt)
    return quality, release_id


def inspect(folder: Path) -> LibraryCopy | None:
    """Track count, audio quality and release ID of a library folder (disc subfolders included)."""
    files = sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTS)
    if not files:
        return None
    quality, release_id = _file_quality(files[0])
    return LibraryCopy(folder, len(files), quality, release_id)


def download_quality(audio) -> Quality:
    """The lowest quality among a download's tracks (a mixed album is as good as its worst track)."""
    def q(a) -> Quality:
        return Quality(a.format not in ("Ogg Vorbis", "Opus"), a.bits or 0, a.sample_rate,
                       a.bitrate, a.format)
    return min((q(a) for a in audio), key=lambda x: x.rank)


def compare(new_tracks: int, new_quality: Quality, old: LibraryCopy) -> tuple[bool, str]:
    """(is the download better?, short reason)."""
    if new_tracks != old.tracks:
        if new_tracks > old.tracks:
            return True, f"more complete ({new_tracks} tracks vs {old.tracks})"
        return False, f"less complete ({new_tracks} tracks vs {old.tracks})"
    if old.quality is None:
        return False, "the library copy's quality couldn't be read"
    if new_quality.rank > old.quality.rank:
        return True, f"better quality ({new_quality.text} vs {old.quality.text})"
    same = new_quality.rank == old.quality.rank
    return False, (f"same quality ({new_quality.text})" if same else
                   f"lower quality ({new_quality.text} vs {old.quality.text})")
