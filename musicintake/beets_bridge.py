"""Use beets' autotagger and lastgenre plugin as a library.

beets normally runs as an interactive importer backed by its own database.
Here only the matching engine (MusicBrainz search, track assignment and
distance scoring) and the Last.fm genre logic are used; MusicIntake writes
the tags itself so the output follows the reference library exactly.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

_lock = threading.Lock()
_ready = False
_c14n_branches: list[list[str]] = []

# Downloads often name the shop or "WEB" in their MEDIA tag. MusicBrainz calls all of
# these "Digital Media", and beets would otherwise count the mismatch against the
# match as if a CD had been compared with a vinyl release.
_MEDIA_ALIASES = {
    **dict.fromkeys(
        ("bandcamp", "web", "digital", "digital media", "download", "digital download",
         "streaming", "itunes", "apple music", "qobuz", "tidal", "deezer", "amazon",
         "amazon music", "spotify", "beatport", "hdtracks", "7digital", "file", "files"),
        "Digital Media"),
    **dict.fromkeys(("cd", "cdda", "cd-da", "compact disc", "enhanced cd"), "CD"),
}


def normalise_media(media: str) -> str:
    return _MEDIA_ALIASES.get((media or "").strip().lower(), media)


MBID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def init_beets() -> None:
    global _ready
    with _lock:
        if _ready:
            return
        import yaml
        from beets import config, plugins
        from beetsplug.lastgenre import C14N_TREE, flatten_tree

        config.clear()
        config.read(user=False, defaults=True)
        config["plugins"] = ["musicbrainz", "lastgenre"]
        config["lastgenre"]["force"] = True
        config["lastgenre"]["count"] = 1
        plugins.load_plugins()

        with open(C14N_TREE, encoding="utf-8") as fh:
            flatten_tree(yaml.safe_load(fh), [], _c14n_branches)
        _ready = True


def quiet_library_logs() -> None:
    """Silence chatty third-party loggers.

    beets loggers must be created through beets.logging (its plugins call
    BeetsLogger-only methods), so this goes through that module rather than
    the standard logging.getLogger.
    """
    from beets import logging as beets_logging

    beets_logging.getLogger("beets").setLevel(logging.WARNING)
    for name in ("pylast", "urllib3", "requests", "httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)


def parse_release_id(text: str) -> str | None:
    """Accept a bare MBID or any musicbrainz.org release URL."""
    match = MBID_RE.search(text or "")
    return match.group(0).lower() if match else None


@dataclass
class Difference:
    """One reason a match isn't 100%, with the similarity points it cost."""

    key: str
    points: float
    text: str


@dataclass
class Candidate:
    """One possible release for an album, with files mapped to its tracks."""

    info: object  # beets AlbumInfo
    distance: float
    penalties: list[str]
    mapping: dict[Path, object]  # source file -> beets TrackInfo
    extra_files: list[Path] = field(default_factory=list)
    missing_tracks: list[object] = field(default_factory=list)
    differences: list[Difference] = field(default_factory=list)  # biggest first
    track_notes: list[str] = field(default_factory=list)  # per-track differences

    @property
    def similarity(self) -> float:
        return max(0.0, (1.0 - self.distance) * 100.0)

    @property
    def tracklist_matches(self) -> bool:
        return not self.track_notes and not self.missing_tracks and not self.extra_files

    def why(self, limit: int = 4) -> str:
        """Plain-English reason for the score, e.g. for an alert."""
        shown = [d for d in self.differences if d.points >= 0.1]
        parts = [f"{d.text} (−{d.points:.1f})" for d in shown[:limit]]
        if len(shown) > limit:
            parts.append(f"and {len(shown) - limit} smaller difference(s)")
        if self.tracklist_matches:
            parts.append(f"All {len(self.mapping)} tracks match by title and length")
        return ". ".join(parts) + "." if parts else "Perfect match."

    @property
    def label(self) -> str:
        i = self.info
        bits = [str(i.year or "?"), i.country or "", i.media or "", i.label or "",
                f"{len(i.tracks)} tracks"]
        if i.albumdisambig:
            bits.append(i.albumdisambig)
        extra = ", ".join(b for b in bits if b)
        return f"{i.artist} - {i.album} ({extra}) {self.similarity:.1f}%"


@dataclass
class MatchResult:
    recommendation: str
    candidates: list[Candidate]

    @property
    def best(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None


def match_album(paths: list[Path], release_id: str | None = None) -> MatchResult:
    """Run beets' album matcher over the given files."""
    init_beets()
    from beets import library
    from beets.autotag.match import tag_album
    from beets.autotag.source import Source

    items = []
    item_paths: dict[int, Path] = {}
    for path in paths:
        item = library.Item.from_path(str(path))
        if item.media:
            item.media = normalise_media(item.media)
        items.append(item)
        item_paths[id(item)] = path

    source = Source.from_items(items)
    proposal = tag_album(source, search_ids=[release_id] if release_id else [])
    candidates = []
    for match in proposal.candidates:
        cand = Candidate(
            info=match.info,
            distance=float(match.distance),
            penalties=sorted(match.distance.keys()),
            mapping={item_paths[id(item)]: track for item, track in match.mapping.items()},
            extra_files=[item_paths[id(item)] for item in match.extra_items],
            missing_tracks=list(match.extra_tracks),
        )
        try:
            cand.differences, cand.track_notes = _explain(match, source.data)
        except Exception:  # an explanation must never break matching
            log.debug("Couldn't explain the match score", exc_info=True)
        candidates.append(cand)
    return MatchResult(proposal.recommendation.name, candidates)


# Explaining a score ------------------------------------------------------------

# beets penalty key -> (what it is, attribute in the files' common tags, attribute on the release)
_ALBUM_FIELDS = {
    "artist": ("Artist", "artist", "artist"),
    "album": ("Album title", "album", "album"),
    "year": ("Year", "year", "year"),
    "label": ("Record label", "label", "label"),
    "media": ("Media", "media", "media"),
    "country": ("Release country", "country", "country"),
    "catalognum": ("Catalogue number", "catalognum", "catalognum"),
    "albumdisambig": ("Edition", "albumdisambig", "albumdisambig"),
    "mediums": ("Number of discs", "disctotal", "mediums"),
}
_TRACK_FIELDS = {"track_title": "title", "track_length": "length", "track_index": "track number",
                 "track_artist": "artist", "track_id": "recording ID"}


def _points(dist) -> dict[str, float]:
    """Similarity points each penalty costs; they add up to 100 - similarity."""
    from beets import config

    weights = config["match"]["distance_weights"]
    max_d = dist.max_distance
    if not max_d:
        return {}
    return {key: weights[key].as_number() * sum(values) / max_d * 100
            for key, values in dist._penalties.items()}


def _show(value) -> str:
    return f"“{value}”" if value not in (None, "", 0) else "nothing"


def _mmss(seconds) -> str:
    s = int(round(seconds or 0))
    return f"{s // 60}:{s % 60:02d}"


def _explain(match, files) -> tuple[list[Difference], list[str]]:
    info = match.info
    differences = []
    for key, points in _points(match.distance).items():
        if points <= 0:
            continue
        if key in _ALBUM_FIELDS:
            name, ours, theirs = _ALBUM_FIELDS[key]
            text = (f"{name} differs: your files say {_show(getattr(files, ours, None))}, "
                    f"MusicBrainz says {_show(info.get(theirs))}")
        elif key == "missing_tracks":
            text = f"{len(match.extra_tracks)} of the release's {len(info.tracks)} tracks are missing"
        elif key == "unmatched_tracks":
            text = f"{len(match.extra_items)} file(s) don't fit any track on the release"
        elif key == "tracks":
            text = "Some tracks differ (details in the Match tab)"
        else:
            text = f"{key.replace('_', ' ').capitalize()} differs"
        differences.append(Difference(key, points, text))
    differences.sort(key=lambda d: -d.points)

    notes = []
    track_dists = getattr(match.distance, "tracks", {}) or {}
    for item, track in sorted(match.mapping.items(), key=lambda kv: kv[1].index):
        td = track_dists.get(track)
        if td is None or float(td) <= 0:
            continue
        bits = []
        for key in td.keys():
            if key == "track_title":
                bits.append(f"title {_show(item.title)} vs {_show(track.title)}")
            elif key == "track_length":
                bits.append(f"length {_mmss(item.length)} vs {_mmss(track.length)}")
            elif key == "track_index":
                bits.append(f"numbered {item.track} here, {track.medium_index or track.index} on the release")
            elif key == "track_artist":
                bits.append(f"artist {_show(item.artist)} vs {_show(track.artist)}")
            else:
                bits.append(_TRACK_FIELDS.get(key, key.replace("_", " ")) + " differs")
        notes.append(f"Track {track.index}: " + "; ".join(bits))
    return differences, notes


def _plugin():
    from beets import plugins

    return next(p for p in plugins.find_plugins() if p.name == "lastgenre")


def _broaden(genre: str) -> str:
    for branch in _c14n_branches:
        if genre.lower() in branch:
            return branch[0].title()
    return genre


def lookup_genre(albumartist: str, album: str, track_artists: list[str],
                 granularity: str) -> str | None:
    """Return a single Last.fm genre, filtered by beets' genre whitelist."""
    init_beets()
    from beets import library

    plugin = _plugin()
    try:
        if albumartist.lower() in ("various artists", "va"):
            genre = _various_artists_genre(plugin, track_artists)
        else:
            obj = library.Album(albumartist=albumartist, album=album, genres=[],
                                albumartists=[albumartist])
            genres, how = plugin._get_genre(obj)
            log.debug("Last.fm genre for %s - %s: %s (%s)", albumartist, album, genres, how)
            genre = genres[0] if genres else None
    except Exception as exc:
        log.warning("Last.fm genre lookup failed: %s", exc)
        return None
    if genre and granularity == "broad":
        genre = _broaden(genre)
    return genre


def _various_artists_genre(plugin, artists: list[str]) -> str | None:
    found: list[str] = []
    for artist in list(dict.fromkeys(artists))[:12]:
        found += plugin.client.fetch("album_artist", None, artist)[:3]
    resolved = plugin._resolve_genres([g for g, _ in Counter(found).most_common()])
    return resolved[0].title() if resolved else None
