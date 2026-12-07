"""Read and write tags for the supported formats.

FLAC, Ogg Vorbis and Opus use Vorbis comments, so their tag names are written
exactly as in the reference library (TRACKNUMBER=01/12, ALBUMARTIST, ...).
AIFF and WAV carry ID3 frames; core tags are mapped to the frames Picard and
most players read.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from pathlib import Path

import mutagen
from mutagen import id3
from mutagen.aiff import AIFF
from mutagen.flac import FLAC, Picture
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE

SUPPORTED_EXTS = {
    ".flac": "FLAC",
    ".ogg": "Ogg Vorbis",
    ".oga": "Ogg Vorbis",
    ".opus": "Opus",
    ".aif": "AIFF",
    ".aiff": "AIFF",
    ".wav": "WAV",
}
UNSUPPORTED_AUDIO_EXTS = {
    ".mp3", ".m4a", ".mp4", ".aac", ".alac", ".wma", ".ape", ".wv",
    ".dsf", ".dff", ".mpc", ".tak", ".tta", ".mka",
}
LOSSY_FORMATS = {"Ogg Vorbis", "Opus"}

PICTURE_FRONT = 3
COVER_DESC = "cover.jpg"

# Display names for ID3 frames, so before/after tables use one vocabulary.
ID3_FRAME_NAMES = {
    "TIT2": "TITLE",
    "TPE1": "ARTIST",
    "TALB": "ALBUM",
    "TPE2": "ALBUMARTIST",
    "TDRC": "DATE",
    "TYER": "DATE",
    "TDOR": "ORIGINALDATE",
    "TORY": "ORIGINALDATE",
    "TCON": "GENRE",
    "TRCK": "TRACKNUMBER",
    "TPOS": "DISCNUMBER",
    "TPUB": "LABEL",
    "TMED": "MEDIA",
    "TCOM": "COMPOSER",
    "TBPM": "BPM",
    "TSRC": "ISRC",
    "TSOP": "ARTISTSORT",
    "TSO2": "ALBUMARTISTSORT",
    "TENC": "ENCODEDBY",
    "TSSE": "ENCODER",
    "TLAN": "LANGUAGE",
    "TIT1": "CONTENTGROUP",
}
# Core Vorbis tag -> ID3 text frame.
ID3_TEXT_FRAMES = {
    "TITLE": "TIT2",
    "ARTIST": "TPE1",
    "ALBUM": "TALB",
    "ALBUMARTIST": "TPE2",
    "DATE": "TDRC",
    "ORIGINALDATE": "TDOR",
    "GENRE": "TCON",
    "TRACKNUMBER": "TRCK",
    "DISCNUMBER": "TPOS",
    "LABEL": "TPUB",
    "MEDIA": "TMED",
}
# Core Vorbis tag -> ID3 TXXX description (Picard's naming).
ID3_TXXX = {
    "ORIGINALYEAR": "originalyear",
    "RELEASETYPE": "MusicBrainz Album Type",
    "RELEASESTATUS": "MusicBrainz Album Status",
    "MUSICBRAINZ_ALBUMID": "MusicBrainz Album Id",
    "MUSICBRAINZ_ARTISTID": "MusicBrainz Artist Id",
    "MUSICBRAINZ_ALBUMARTISTID": "MusicBrainz Album Artist Id",
    "MUSICBRAINZ_RELEASEGROUPID": "MusicBrainz Release Group Id",
    "MUSICBRAINZ_RELEASETRACKID": "MusicBrainz Release Track Id",
}
ID3_TXXX_NAMES = {desc.upper(): key for key, desc in ID3_TXXX.items()}
# Totals live inside TRCK/TPOS, and these duplicate RELEASETYPE/STATUS.
ID3_SKIP = {"TOTALTRACKS", "TOTALDISCS", "ALBUM ARTIST",
            "MUSICBRAINZ_ALBUMTYPE", "MUSICBRAINZ_ALBUMSTATUS"}
MB_UFID_OWNER = "http://musicbrainz.org"


@dataclass
class EmbeddedPicture:
    data: bytes
    mime: str
    type: int


@dataclass
class AudioInfo:
    path: Path
    format: str
    length: float
    sample_rate: int
    bits: int | None
    channels: int
    bitrate: int
    size: int = 0
    tags: dict[str, list[str]] = field(default_factory=dict)
    pictures: list[EmbeddedPicture] = field(default_factory=list)

    @property
    def quality(self) -> str:
        rate = f" / {self.sample_rate / 1000:g} kHz" if self.sample_rate else ""
        if self.bits:
            return f"{self.format} {self.bits}-bit{rate}"
        return f"{self.format} {self.bitrate} kbps{rate}"


def is_junk(key: str, values: list[str]) -> bool:
    """Values that carry no information and only confuse players."""
    if all(not v.strip() for v in values):
        return True
    return key == "BPM" and all(v.strip() in ("0", "0.0") for v in values)


def _open(path: Path):
    ext = path.suffix.lower()
    kind = SUPPORTED_EXTS.get(ext)
    if kind == "FLAC":
        return FLAC(path)
    if kind == "Ogg Vorbis":
        return OggVorbis(path)
    if kind == "Opus":
        return OggOpus(path)
    if kind == "AIFF":
        return AIFF(path)
    if kind == "WAV":
        return WAVE(path)
    raise ValueError(f"Unsupported format: {ext}")


def _is_vorbis(f) -> bool:
    return isinstance(f, (FLAC, OggVorbis, OggOpus))


def read_audio(path: Path) -> AudioInfo:
    f = _open(path)
    info = f.info
    audio = AudioInfo(
        path=path,
        format=SUPPORTED_EXTS[path.suffix.lower()],
        length=float(getattr(info, "length", 0.0) or 0.0),
        sample_rate=int(getattr(info, "sample_rate", 0) or 0),
        bits=getattr(info, "bits_per_sample", None),
        channels=int(getattr(info, "channels", 0) or 0),
        bitrate=int((getattr(info, "bitrate", 0) or 0) / 1000),
        size=path.stat().st_size,
    )
    if _is_vorbis(f):
        _read_vorbis(f, audio)
    else:
        _read_id3(f, audio)
    return audio


def _read_vorbis(f, audio: AudioInfo) -> None:
    tags: dict[str, list[str]] = {}
    for key, value in f.tags or []:
        tags.setdefault(key.upper(), []).append(value)
    for key in ("METADATA_BLOCK_PICTURE", "COVERART", "COVERARTMIME"):
        encoded = tags.pop(key, [])
        if key == "METADATA_BLOCK_PICTURE":
            for item in encoded:
                try:
                    pic = Picture(base64.b64decode(item))
                    audio.pictures.append(EmbeddedPicture(pic.data, pic.mime, pic.type))
                except Exception:
                    pass
    audio.tags = tags
    if isinstance(f, FLAC):
        for pic in f.pictures:
            audio.pictures.append(EmbeddedPicture(pic.data, pic.mime, pic.type))


def _txxx_name(frame) -> str:
    desc = frame.desc.upper()
    return ID3_TXXX_NAMES.get(desc, desc)


def _read_id3(f, audio: AudioInfo) -> None:
    tags: dict[str, list[str]] = {}
    for frame in (f.tags.values() if f.tags else []):
        if isinstance(frame, id3.APIC):
            audio.pictures.append(EmbeddedPicture(frame.data, frame.mime, int(frame.type)))
            continue
        if isinstance(frame, id3.TXXX):
            name = _txxx_name(frame)
            values = [str(t) for t in frame.text]
        elif isinstance(frame, id3.UFID):
            if frame.owner != MB_UFID_OWNER:
                continue
            name = "MUSICBRAINZ_TRACKID"
            values = [frame.data.decode("ascii", "replace")]
        elif hasattr(frame, "text"):
            name = ID3_FRAME_NAMES.get(frame.FrameID, frame.FrameID)
            values = [str(t) for t in frame.text]
        else:
            continue
        tags.setdefault(name, []).extend(values)
    audio.tags = tags


def write_audio(
    path: Path,
    core: dict[str, str],
    remove: set[str],
    refresh: dict[str, str],
    cover: tuple[bytes, int, int] | None,
) -> None:
    """Write tags to ``path``.

    ``core`` tags are always set. Tags named in ``remove`` and junk values are
    deleted. ``refresh`` tags are only updated if the file already has them.
    Every other tag is left alone. ``cover`` is (jpeg bytes, width, height)
    and replaces all embedded pictures.
    """
    f = _open(path)
    if _is_vorbis(f):
        _write_vorbis(f, core, remove, refresh, cover)
        f.save()
    else:
        _write_id3(f, core, remove, refresh, cover)
        f.tags.update_to_v23()
        f.save(v2_version=3)


def _write_vorbis(f, core, remove, refresh, cover) -> None:
    if f.tags is None:
        f.add_tags()
    tags = f.tags
    existing: dict[str, list[str]] = {}
    for key, value in tags:
        existing.setdefault(key.upper(), []).append(value)

    for key, values in existing.items():
        if key in remove or is_junk(key, values):
            del tags[key]
    for key, value in refresh.items():
        if key in existing and value:
            tags[key] = [value]
    for key, value in core.items():
        if value:
            tags[key] = [value]

    if cover is None:
        return
    data, width, height = cover
    pic = Picture()
    pic.type = PICTURE_FRONT
    pic.mime = "image/jpeg"
    pic.desc = COVER_DESC
    pic.width, pic.height, pic.depth = width, height, 24
    pic.data = data
    if isinstance(f, FLAC):
        f.clear_pictures()
        f.add_picture(pic)
    else:
        for key in ("METADATA_BLOCK_PICTURE", "COVERART", "COVERARTMIME"):
            if key in tags:
                del tags[key]
        tags["METADATA_BLOCK_PICTURE"] = [base64.b64encode(pic.write()).decode("ascii")]


def _write_id3(f, core, remove, refresh, cover) -> None:
    if f.tags is None:
        f.add_tags()
    tags = f.tags

    for frame_key in list(tags.keys()):
        frame = tags[frame_key]
        if isinstance(frame, id3.TXXX):
            name, values = _txxx_name(frame), [str(t) for t in frame.text]
        elif hasattr(frame, "text") and not isinstance(frame, id3.APIC):
            name = ID3_FRAME_NAMES.get(frame.FrameID, frame.FrameID)
            values = [str(t) for t in frame.text]
        else:
            continue
        if name in remove or is_junk(name, values):
            del tags[frame_key]
            continue
        if name in refresh and refresh[name]:
            frame.text = [refresh[name]]

    for key, value in core.items():
        if not value or key in ID3_SKIP:
            continue
        if key in ID3_TEXT_FRAMES:
            frame_id = ID3_TEXT_FRAMES[key]
            tags.setall(frame_id, [getattr(id3, frame_id)(encoding=3, text=[value])])
        elif key in ID3_TXXX:
            desc = ID3_TXXX[key]
            tags.setall(f"TXXX:{desc}", [id3.TXXX(encoding=3, desc=desc, text=[value])])
        elif key == "MUSICBRAINZ_TRACKID":
            tags.setall(f"UFID:{MB_UFID_OWNER}",
                        [id3.UFID(owner=MB_UFID_OWNER, data=value.encode("ascii"))])
        else:
            tags.setall(f"TXXX:{key}", [id3.TXXX(encoding=3, desc=key, text=[value])])

    if cover is not None:
        tags.delall("APIC")
        tags.add(id3.APIC(encoding=3, mime="image/jpeg", type=PICTURE_FRONT,
                          desc=COVER_DESC, data=cover[0]))


def can_read(path: Path) -> str | None:
    """Return an error message if mutagen cannot parse the file."""
    try:
        f = mutagen.File(path)
    except Exception as exc:
        return str(exc) or exc.__class__.__name__
    if f is None:
        return "not recognised as an audio file"
    return None
