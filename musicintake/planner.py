"""Build a before/after plan for one album without touching any files."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import library, naming
from .artwork import CoverDecision, choose_cover, existing_covers, search_online
from .audio import LOSSY_FORMATS, AudioInfo, is_junk, read_audio
from .beets_bridge import Candidate, MatchResult, lookup_genre, match_album
from .checks import decode_errors, find_ffmpeg
from .scanner import SourceAlbum
from .settings import Settings

log = logging.getLogger(__name__)

ERROR, WARNING, INFO = "error", "warning", "info"

# Album-level statuses.
CLEAN = "clean"        # no alerts: safe to apply automatically
REVIEW = "review"      # warnings: needs a look, can be applied anyway
BLOCKED = "blocked"    # errors: can't be applied until fixed or re-matched
DUPLICATE = "duplicate"  # already in the library and no better: the download gets recycled
DONE = "done"
RECYCLED = "recycled"    # a duplicate download that was sent to the Recycle Bin
DELETED = "deleted"      # you deleted the album (it went to the Recycle Bin)
FAILED = "failed"


@dataclass
class Alert:
    level: str
    message: str
    kind: str = ""  # machine-readable reason; see INCOMPLETE_KINDS


# Alert kinds that mean "probably still downloading" rather than "broken".
INCOMPLETE_KINDS = {"partial", "missing_tracks", "no_match"}


@dataclass
class TrackPlan:
    src: Path
    dest_name: str
    audio: AudioInfo
    core: dict[str, str]
    refresh: dict[str, str]
    index: int
    mb_length: float | None = None
    values: dict = field(default_factory=dict)  # naming values (before your edits)
    edits: dict[str, str] = field(default_factory=dict)  # your tag edits; "" removes the tag

    def write_args(self, remove: set[str]) -> tuple[dict[str, str], set[str]]:
        """(tags to set, tags to remove) for audio.write_audio, with your edits applied."""
        core = dict(self.core)
        removed = set(remove)
        for key, value in self.edits.items():
            if value:
                core[key] = value
                removed.discard(key)
            else:
                core.pop(key, None)
                removed.add(key)
        return core, removed

    def unedited_tags(self, remove: set[str]) -> dict[str, list[str]]:
        """What the app would write if you hadn't edited anything."""
        saved, self.edits = self.edits, {}
        try:
            return self.after_tags(remove)
        finally:
            self.edits = saved

    def after_tags(self, remove: set[str]) -> dict[str, list[str]]:
        """The tags the file will have after writing (mirrors audio.write_audio)."""
        core, removed = self.write_args(remove)
        tags = {k: list(v) for k, v in self.audio.tags.items()
                if k not in removed and not is_junk(k, v)}
        for key, value in self.refresh.items():
            if key in tags and value:
                tags[key] = [value]
        for key, value in core.items():
            if value:
                tags[key] = [value]
        return tags


@dataclass
class AlbumPlan:
    source: SourceAlbum
    audio: list[AudioInfo] = field(default_factory=list)
    alerts: list[Alert] = field(default_factory=list)
    match: MatchResult | None = None
    candidate: Candidate | None = None
    tracks: list[TrackPlan] = field(default_factory=list)
    dest_dir: Path | None = None
    genre: str | None = None
    cover: CoverDecision | None = None
    keep_files: list[Path] = field(default_factory=list)
    archive_files: list[Path] = field(default_factory=list)
    status: str = BLOCKED
    result: str = ""
    manual_release_id: str | None = None
    album_values: dict = field(default_factory=dict)
    replaces: Path | None = None       # library folder this download will replace
    duplicate_of: Path | None = None   # library folder that makes this download redundant

    def add(self, level: str, message: str, kind: str = "") -> None:
        self.alerts.append(Alert(level, message, kind))

    @property
    def looks_incomplete(self) -> bool:
        return any(a.kind in INCOMPLETE_KINDS for a in self.alerts)

    def update_status(self) -> None:
        levels = {a.level for a in self.alerts}
        self.status = BLOCKED if ERROR in levels else REVIEW if WARNING in levels else CLEAN
        if self.status == CLEAN and self.duplicate_of:
            self.status = DUPLICATE

    @property
    def title(self) -> str:
        if self.candidate:
            return f"{self.candidate.info.artist} - {self.candidate.info.album}"
        return self.source.name

    @property
    def can_apply(self) -> bool:
        return self.status in (CLEAN, REVIEW) and bool(self.tracks)

    @property
    def accept_blocker(self) -> str:
        """Why 'Accept changes' can't file this album even when you override its alerts ('' if it can)."""
        if self.status in (DONE, RECYCLED, DELETED):
            return "This album has already been dealt with."
        if not self.tracks or self.dest_dir is None:
            return "There's no match to file it under. Match it to a MusicBrainz release first."
        if self.dest_dir.exists() and self.dest_dir != self.replaces:
            return f"The library already has a folder called '{self.dest_dir.name}'."
        return ""


def _mmss(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _original_date(info) -> str:
    y, m, d = info.original_year, info.original_month, info.original_day
    if not y:
        return ""
    if m and d:
        return f"{y:04d}-{m:02d}-{d:02d}"
    if m:
        return f"{y:04d}-{m:02d}"
    return f"{y:04d}"


def plan_album(album: SourceAlbum, settings: Settings, release_id: str | None = None) -> AlbumPlan:
    plan = AlbumPlan(source=album, manual_release_id=release_id)
    log.info("Planning %s", album.name)

    if album.loose:
        plan.add(ERROR, "Audio files are sitting directly in the source folder. "
                        "Put each album in its own folder.")
        plan.update_status()
        return plan

    _check_files(plan)
    if not plan.audio:
        plan.update_status()
        return plan
    _check_audio_consistency(plan)
    if settings.verify_decode:
        _check_decode(plan, settings)

    _match(plan, settings, release_id)
    if plan.candidate:
        _build_tracks(plan, settings)
        _plan_cover(plan, settings)
    _plan_leftovers(plan, settings)
    plan.update_status()
    log.info("  -> %s (%d alerts)", plan.status, len(plan.alerts))
    return plan


def flag_shared_destinations(plans: list[AlbumPlan]) -> None:
    """Warn when two albums in one scan would land in the same library folder."""
    by_dest: dict[str, list[AlbumPlan]] = {}
    for plan in plans:
        if plan.dest_dir and plan.status not in (DONE, FAILED, DUPLICATE, RECYCLED):
            by_dest.setdefault(str(plan.dest_dir).lower(), []).append(plan)
    for group in by_dest.values():
        if len(group) < 2:
            continue
        for plan in group:
            others = ", ".join(p.source.name for p in group if p is not plan)
            message = f"Another download maps to the same library folder: {others}. Only one can be applied."
            if not any(a.message == message for a in plan.alerts):
                plan.add(WARNING, message)
                plan.update_status()


def _check_files(plan: AlbumPlan) -> None:
    album = plan.source
    if album.unsupported_files:
        exts = ", ".join(sorted({p.suffix.lower() for p in album.unsupported_files}))
        plan.add(ERROR, f"{len(album.unsupported_files)} file(s) in a format this app doesn't "
                        f"process ({exts}).")
    if album.partial_files:
        names = ", ".join(p.name for p in album.partial_files[:3])
        plan.add(ERROR, f"Download looks incomplete: {names}", "partial")
    for path in album.supported_files:
        try:
            size = path.stat().st_size
        except OSError as exc:
            plan.add(ERROR, f"{path.name}: {exc}")
            continue
        if size == 0:
            plan.add(ERROR, f"{path.name} is empty (0 bytes).")
            continue
        try:
            plan.audio.append(read_audio(path))
        except Exception as exc:
            plan.add(ERROR, f"{path.name} can't be read: {exc}")


def _check_audio_consistency(plan: AlbumPlan) -> None:
    formats = Counter(a.format for a in plan.audio)
    if len(formats) > 1:
        plan.add(WARNING, "Mixed formats in one album: " + ", ".join(f"{n}× {f}" for f, n in formats.items()))
    qualities = Counter((a.sample_rate, a.bits) for a in plan.audio)
    if len(qualities) > 1:
        plan.add(WARNING, "Mixed sample rates / bit depths: " + ", ".join(
            f"{n}× {sr / 1000:g} kHz{f'/{b}-bit' if b else ''}" for (sr, b), n in qualities.items()))
    if "WAV" in formats:
        plan.add(WARNING, "WAV files: many players ignore tags and embedded art in WAV, and any "
                          "old RIFF INFO tags in the file can't be updated.")
    for a in plan.audio:
        if a.format in LOSSY_FORMATS and 0 < a.bitrate < 128:
            plan.add(WARNING, f"{a.path.name}: low bitrate ({a.bitrate} kbps).")
        if a.length < 1:
            plan.add(ERROR, f"{a.path.name} has no playable length.")


def _check_decode(plan: AlbumPlan, settings: Settings) -> None:
    ffmpeg = find_ffmpeg(settings.ffmpeg_path)
    if not ffmpeg:
        plan.add(WARNING, "ffmpeg not found, so files weren't test-decoded. Set its path in Settings.")
        return
    log.info("  test-decoding %d files", len(plan.audio))
    for path, err in decode_errors(ffmpeg, [a.path for a in plan.audio]).items():
        plan.add(ERROR, f"{path.name} is damaged: {err}")


def _match(plan: AlbumPlan, settings: Settings, release_id: str | None) -> None:
    log.info("  matching on MusicBrainz%s", f" (release {release_id})" if release_id else "")
    try:
        plan.match = match_album([a.path for a in plan.audio], release_id)
    except Exception as exc:
        log.exception("MusicBrainz lookup failed")
        plan.add(ERROR, f"MusicBrainz lookup failed: {exc}")
        return
    cand = plan.match.best
    if cand is None:
        plan.add(ERROR, "No MusicBrainz match found. Paste the release URL in the Match tab "
                        "to match it manually.", "no_match")
        return
    plan.candidate = cand
    info = cand.info
    log.info("  best: %s - %s [%s] %.1f%%", info.artist, info.album, info.album_id, cand.similarity)

    if cand.similarity < settings.min_similarity:
        plan.add(WARNING, f"Match is {cand.similarity:.1f}%, below your "
                          f"{settings.min_similarity:g}% threshold. {cand.why()}")
    elif release_id:
        plan.add(INFO, "Matched manually to the release you picked.")
    if cand.extra_files:
        names = ", ".join(p.name for p in cand.extra_files[:4])
        plan.add(ERROR, f"{len(cand.extra_files)} file(s) don't belong to this release: {names}")
    if cand.missing_tracks:
        titles = ", ".join(f"{t.index}. {t.title}" for t in cand.missing_tracks[:5])
        plan.add(WARNING, f"Missing {len(cand.missing_tracks)} of {len(info.tracks)} tracks: {titles}", "missing_tracks")
    lengths = {a.path: a.length for a in plan.audio}
    for path, track in cand.mapping.items():
        if track.length and abs(lengths[path] - track.length) > settings.duration_tolerance:
            plan.add(WARNING, f"{path.name}: length {_mmss(lengths[path])} but MusicBrainz says "
                              f"{_mmss(track.length)}.")


def _build_tracks(plan: AlbumPlan, settings: Settings) -> None:
    cand = plan.candidate
    info = cand.info
    original_year = info.original_year or info.year
    release_year = info.year or info.original_year
    year = original_year if settings.year_source == "original" else release_year
    discs = info.mediums or max((t.medium or 1) for t in info.tracks)
    is_mb = info.data_source == "MusicBrainz"
    status = (info.albumstatus or "").lower()
    albumtype = (info.albumtype or "").lower()

    existing_genres = Counter(g for a in plan.audio for g in a.tags.get("GENRE", []))
    if settings.genre_enabled:
        log.info("  looking up genre on Last.fm")
        artists = [(t.artist or info.artist) for t in info.tracks]
        plan.genre = lookup_genre(info.artist, info.album, artists, settings.genre_granularity)
        if not plan.genre:
            if settings.genre_fallback:
                plan.genre = settings.genre_fallback
                plan.add(INFO, f"No Last.fm genre found; using fallback '{plan.genre}'.")
            elif existing_genres:
                plan.add(INFO, "No Last.fm genre found; keeping the existing genre.")
            else:
                plan.add(INFO, "No genre found.")

    album_values = {
        "albumartist": info.artist, "album": info.album, "year": year or "",
        "originalyear": original_year or "", "releaseyear": release_year or "",
        "totaldiscs": discs, "totaltracks": len(info.tracks), "genre": plan.genre or "",
        "label": info.label or "", "media": info.media or "",
    }

    duplicates: set[str] = set()
    junk: set[str] = set()
    remove = {t.upper() for t in settings.remove_tags}
    for path, track in sorted(cand.mapping.items(), key=lambda kv: kv[1].index):
        audio = next(a for a in plan.audio if a.path == path)
        disc = track.medium or 1
        disc_track = track.medium_index or track.index
        disc_total = track.medium_total or len(info.tracks)
        artist = track.artist or info.artist
        core = {
            "TITLE": track.title,
            "ARTIST": artist,
            "ALBUM": info.album,
            "ALBUMARTIST": info.artist,
            "ALBUM ARTIST": info.artist,
            "DATE": str(year or ""),
            "ORIGINALDATE": _original_date(info),
            "ORIGINALYEAR": str(info.original_year or ""),
            "GENRE": plan.genre or "",
            "TRACKNUMBER": f"{disc_track:02d}/{disc_total:02d}",
            "TOTALTRACKS": str(disc_total),
            "DISCNUMBER": f"{disc}/{discs}",
            "TOTALDISCS": str(discs),
            "LABEL": info.label or "",
            "MEDIA": info.media or "",
            "RELEASETYPE": albumtype,
            "RELEASESTATUS": status,
            "MUSICBRAINZ_ALBUMTYPE": albumtype,
            "MUSICBRAINZ_ALBUMSTATUS": status,
        }
        if is_mb:
            core |= {
                "MUSICBRAINZ_ALBUMID": info.album_id or "",
                "MUSICBRAINZ_ALBUMARTISTID": info.artist_id or "",
                "MUSICBRAINZ_ARTISTID": track.artist_id or info.artist_id or "",
                "MUSICBRAINZ_RELEASEGROUPID": info.releasegroup_id or "",
                "MUSICBRAINZ_TRACKID": track.track_id or "",
                "MUSICBRAINZ_RELEASETRACKID": track.release_track_id or "",
            }
        refresh = {
            "BARCODE": info.barcode or "",
            "CATALOGNUMBER": info.catalognum or "",
            "PUBLISHER": info.label or "",
            "RELEASECOUNTRY": info.country or "",
            "ASIN": info.asin or "",
            "SCRIPT": info.script or "",
            "ARTISTSORT": track.artist_sort or "",
            "ALBUMARTISTSORT": info.artist_sort or "",
        }
        values = album_values | {"artist": artist, "title": track.title, "track": track.index,
                                 "disctrack": disc_track, "disc": disc}
        name = naming.render(settings.file_pattern, values, settings.illegal_char_replacement)
        plan.tracks.append(TrackPlan(path, name + path.suffix.lower(), audio, core, refresh,
                                     track.index, track.length, values))
        for key, vals in audio.tags.items():
            if key in remove:
                duplicates.add(key)
            elif is_junk(key, vals):
                junk.add(f"{key}={vals[0]}" if vals[0].strip() else key)

    if duplicates:
        plan.add(INFO, "Removes duplicate tags: " + ", ".join(sorted(duplicates)))
    if junk:
        plan.add(INFO, "Removes empty/meaningless tags: " + ", ".join(sorted(junk)))

    names = Counter(t.dest_name.lower() for t in plan.tracks)
    dupes = [n for n, c in names.items() if c > 1]
    if dupes:
        plan.add(ERROR, f"Naming pattern gives several files the same name: {dupes[0]}", "dup_names")

    if not settings.dest_dir:
        plan.add(ERROR, "Destination folder isn't set (Settings).")
        return
    plan.album_values = album_values
    _set_destination(plan, settings)
    _check_library(plan, settings)
    longest = max((len(str(plan.dest_dir / t.dest_name)) for t in plan.tracks), default=0)
    if longest > naming.MAX_PATH:
        plan.add(ERROR, f"Resulting paths are too long for Windows ({longest} characters).")


def _set_destination(plan: AlbumPlan, settings: Settings) -> None:
    folder = naming.render(settings.folder_pattern, plan.album_values, settings.illegal_char_replacement)
    plan.dest_dir = Path(settings.dest_dir) / folder


def _check_library(plan: AlbumPlan, settings: Settings) -> None:
    """Decide what to do if this album (or another edition of it) is already in the library."""
    info = plan.candidate.info
    try:
        matches = library.find(settings, info.artist, info.album)
    except OSError as exc:
        plan.add(WARNING, f"Couldn't check the library for existing copies: {exc}")
        return
    new_label = library.edition_label(info)
    same, other = [], []
    for match in matches:
        copy = library.inspect(match.path)
        same_release = bool(copy and copy.release_id and copy.release_id == info.album_id)
        same_edition = library.norm(match.label) == library.norm(new_label)
        if same_release or same_edition or settings.duplicate_edition == "same":
            same.append((match, copy))
        else:
            other.append(match)

    if same:
        match, copy = same[0]
        if copy is None:
            plan.add(WARNING, f"The library already has '{match.path.name}', but no audio could "
                              "be read from it to compare.")
            return
        new_quality = library.download_quality(plan.audio)
        better, why = library.compare(len(plan.tracks), new_quality, copy)
        old_text = f"{copy.quality.text if copy.quality else '?'}, {copy.tracks} tracks"
        if better and settings.duplicate_better == "replace":
            plan.replaces = match.path
            plan.add(INFO, f"Replaces the library copy '{match.path.name}' ({old_text}): this one is "
                           f"{why}. The old copy goes to the Recycle Bin.", "replace")
        elif better:
            plan.add(WARNING, f"The library already has '{match.path.name}' ({old_text}); this one is "
                              f"{why}. Apply to add it anyway.", "library_better")
        elif settings.duplicate_same == "recycle":
            plan.duplicate_of = match.path
            plan.add(INFO, f"Already in the library as '{match.path.name}' ({old_text}), and this "
                           f"download is no better: {why}. It will go to the Recycle Bin.", "duplicate")
        else:
            plan.add(WARNING, f"Already in the library as '{match.path.name}' ({old_text}); this "
                              f"download is no better: {why}.", "duplicate")
        replacing_it = plan.replaces is not None and plan.dest_dir == plan.replaces
        if plan.dest_dir.exists() and not plan.duplicate_of and not replacing_it:
            plan.add(ERROR, f"Destination already has a folder called '{plan.dest_dir.name}'.", "dest_exists")
        return

    if other:
        names = ", ".join(f"'{m.path.name}'" for m in other[:3])
        if settings.duplicate_edition == "review":
            plan.add(WARNING, f"Another edition is already in the library: {names}.", "edition")
        else:
            if new_label and library.norm(new_label) not in library.norm(info.album):
                plan.album_values = plan.album_values | {"album": f"{info.album} ({new_label})"}
                _set_destination(plan, settings)
            if plan.dest_dir.exists():
                plan.add(WARNING, f"Another edition is already in the library ({names}) and MusicBrainz "
                                  "gives no edition name to tell them apart.", "edition")
            else:
                plan.add(INFO, f"Another edition is already in the library ({names}); this one is "
                               f"filed separately as '{plan.dest_dir.name}'.", "edition")
        return

    if plan.dest_dir.exists():
        plan.add(ERROR, f"Destination already has a folder called '{plan.dest_dir.name}'.", "dest_exists")


def _plan_cover(plan: AlbumPlan, settings: Settings) -> None:
    info = plan.candidate.info
    existing = existing_covers(plan.audio, plan.source.other_files)

    def search():
        log.info("  searching cover art online")
        return search_online(settings.cover_sources, info.artist, info.album, len(info.tracks),
                             info.album_id if info.data_source == "MusicBrainz" else None,
                             info.releasegroup_id)

    plan.cover = choose_cover(existing, settings.min_cover_size, search)
    for level, message in plan.cover.notes:
        plan.add(level, message)


def _plan_leftovers(plan: AlbumPlan, settings: Settings) -> None:
    keep_exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in settings.keep_with_album_exts}
    partial = set(plan.source.partial_files)
    for path in plan.source.other_files:
        if path in partial:
            continue
        (plan.keep_files if path.suffix.lower() in keep_exts else plan.archive_files).append(path)
    if plan.archive_files:
        plan.add(INFO, f"{len(plan.archive_files)} other file(s) will go to "
                       f"{settings.leftovers_folder_name}\\{plan.source.path.name}.")


# Your tag edits ---------------------------------------------------------------

# Tags that describe the album rather than one track: an edit to these changes every track.
ALBUM_TAGS = {
    "ALBUM", "ALBUMARTIST", "ALBUM ARTIST", "DATE", "ORIGINALDATE", "ORIGINALYEAR", "GENRE",
    "LABEL", "MEDIA", "RELEASETYPE", "RELEASESTATUS", "TOTALDISCS", "MUSICBRAINZ_ALBUMID",
    "MUSICBRAINZ_ALBUMARTISTID", "MUSICBRAINZ_RELEASEGROUPID", "MUSICBRAINZ_ALBUMTYPE",
    "MUSICBRAINZ_ALBUMSTATUS", "BARCODE", "CATALOGNUMBER", "RELEASECOUNTRY", "PUBLISHER",
    "COMPILATION", "ALBUMARTISTSORT",
}
# Tags that feed the folder and file names.
_NAMING_TAGS = {"TITLE": "title", "ARTIST": "artist", "ALBUM": "album", "ALBUMARTIST": "albumartist",
                "GENRE": "genre", "LABEL": "label", "MEDIA": "media", "ORIGINALYEAR": "originalyear"}
EDIT_KIND = "edited"


def edit_tag(plan: AlbumPlan, settings: Settings, track_index: int, key: str, value: str) -> list[int]:
    """Record your edit of one tag; returns the indexes of the tracks it changed.

    Album-wide tags change on every track. ALBUMARTIST and 'ALBUM ARTIST' are kept
    in step. An empty value removes the tag.
    """
    key = key.strip().upper()
    value = value.strip()
    keys = [key]
    if key == "ALBUMARTIST":
        keys.append("ALBUM ARTIST")
    elif key == "ALBUM ARTIST":
        keys.append("ALBUMARTIST")
    targets = range(len(plan.tracks)) if key in ALBUM_TAGS else [track_index]
    remove = {t.upper() for t in settings.remove_tags}
    for i in targets:
        track = plan.tracks[i]
        for k in keys:
            original = "; ".join(track.unedited_tags(remove).get(k, []))
            if value == original:
                track.edits.pop(k, None)  # edited back to what it was
            else:
                track.edits[k] = value
    _after_edits(plan, settings)
    return list(targets)


def clear_edits(plan: AlbumPlan, settings: Settings) -> None:
    for track in plan.tracks:
        track.edits.clear()
    _after_edits(plan, settings)


def _after_edits(plan: AlbumPlan, settings: Settings) -> None:
    """Re-derive folder and file names from the edited tags and re-check for clashes."""
    if not plan.tracks:
        return
    plan.alerts = [a for a in plan.alerts if a.kind not in ("dest_exists", "dup_names", EDIT_KIND)]
    album_values = dict(plan.album_values)
    first = plan.tracks[0]
    for tag, token in _NAMING_TAGS.items():
        if token in ("title", "artist"):
            continue
        if tag in first.edits:
            album_values[token] = first.edits[tag]
    if "DATE" in first.edits:
        year = first.edits["DATE"][:4]
        album_values["year"] = int(year) if year.isdigit() else first.edits["DATE"]
    for track in plan.tracks:
        values = track.values | {k: v for k, v in album_values.items() if k in track.values}
        for tag in ("TITLE", "ARTIST"):
            if tag in track.edits:
                values[_NAMING_TAGS[tag]] = track.edits[tag]
        name = naming.render(settings.file_pattern, values, settings.illegal_char_replacement)
        track.dest_name = name + track.src.suffix.lower()
    plan.dest_dir = Path(settings.dest_dir) / naming.render(
        settings.folder_pattern, album_values, settings.illegal_char_replacement)

    edited = sum(1 for t in plan.tracks if t.edits)
    if edited:
        plan.add(INFO, f"You edited tags on {edited} track(s).", EDIT_KIND)
    names = Counter(t.dest_name.lower() for t in plan.tracks)
    if dupes := [n for n, c in names.items() if c > 1]:
        plan.add(ERROR, f"Naming pattern gives several files the same name: {dupes[0]}", "dup_names")
    if plan.dest_dir.exists() and plan.dest_dir != plan.replaces and not plan.duplicate_of:
        plan.add(ERROR, f"Destination already has a folder called '{plan.dest_dir.name}'.", "dest_exists")
    if plan.status not in (DONE, RECYCLED, DELETED, FAILED):
        plan.update_status()
