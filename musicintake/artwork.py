"""Find the best cover art: existing art first, then online sources."""

from __future__ import annotations

import io
import logging
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import requests
from PIL import Image

from . import __version__
from .audio import PICTURE_FRONT, AudioInfo
from .scanner import IMAGE_EXTS

log = logging.getLogger(__name__)

USER_AGENT = f"MusicIntake/{__version__} ( https://musicbrainz.org/doc/MusicBrainz_API )"
TIMEOUT = 20
SAME_IMAGE_MAX_BITS = 12  # dHash hamming distance (out of 64) treated as same artwork
COVER_NAME_HINTS = ("cover", "folder", "front", "album")

SOURCE_LABELS = {"itunes": "iTunes", "coverartarchive": "Cover Art Archive", "deezer": "Deezer"}


@dataclass
class CoverCandidate:
    source: str
    data: bytes
    width: int
    height: int
    mime: str
    url: str = ""
    dhash: int | None = None

    @property
    def size_text(self) -> str:
        return f"{self.width}×{self.height}"

    @property
    def min_side(self) -> int:
        return min(self.width, self.height)

    @property
    def is_square(self) -> bool:
        return self.height > 0 and 0.95 <= self.width / self.height <= 1.05


def _session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


def _measure(source: str, data: bytes, url: str = "") -> CoverCandidate | None:
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            mime = Image.MIME.get(im.format or "", "image/jpeg")
            return CoverCandidate(source, data, im.width, im.height, mime, url, _dhash(im))
    except Exception:
        return None


def _dhash(im: Image.Image) -> int:
    small = im.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = list(small.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def same_artwork(a: CoverCandidate, b: CoverCandidate) -> bool:
    if a.dhash is None or b.dhash is None:
        return False
    return bin(a.dhash ^ b.dhash).count("1") <= SAME_IMAGE_MAX_BITS


def existing_covers(audio: list[AudioInfo], other_files: list[Path]) -> list[CoverCandidate]:
    found: list[CoverCandidate] = []
    seen: set[int] = set()
    for info in audio:
        pics = sorted(info.pictures, key=lambda p: p.type != PICTURE_FRONT)
        for pic in pics[:1]:
            key = hash(pic.data)
            if key in seen:
                continue
            seen.add(key)
            if c := _measure("embedded", pic.data):
                found.append(c)
    for path in other_files:
        if path.suffix.lower() not in IMAGE_EXTS:
            continue
        stem = path.stem.lower()
        if not any(h in stem for h in COVER_NAME_HINTS):
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if c := _measure(f"file: {path.name}", data):
            found.append(c)
    return found


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"\(.*?\)|\[.*?\]", "", text.lower())
    return re.sub(r"[^a-z0-9]+", "", text)


def _similar(a: str, b: str) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 1.0 if a.strip().lower() == b.strip().lower() else 0.0
    return SequenceMatcher(None, na, nb).ratio()


def _download(session, source: str, url: str) -> CoverCandidate | None:
    try:
        resp = session.get(url, timeout=TIMEOUT)
        if resp.ok:
            return _measure(source, resp.content, url)
        log.debug("%s cover %s -> HTTP %s", source, url, resp.status_code)
    except requests.RequestException as exc:
        log.debug("%s cover download failed: %s", source, exc)
    return None


def _itunes(session, artist: str, album: str, track_count: int) -> CoverCandidate | None:
    resp = session.get("https://itunes.apple.com/search", timeout=TIMEOUT,
                       params={"term": f"{artist} {album}", "entity": "album", "limit": 25})
    resp.raise_for_status()
    best, best_score = None, 0.0
    for r in resp.json().get("results", []):
        score = _similar(r.get("artistName", ""), artist) + _similar(r.get("collectionName", ""), album)
        if track_count and r.get("trackCount") == track_count:
            score += 0.2
        if score > best_score:
            best, best_score = r, score
    if not best or best_score < 1.6 or not best.get("artworkUrl100"):
        return None
    # The store serves the original upload when asked for more than it has.
    url = re.sub(r"/\d+x\d+bb\.\w+$", "/10000x10000bb.jpg", best["artworkUrl100"])
    return _download(session, "iTunes", url)


def _coverartarchive(session, release_id: str | None, group_id: str | None) -> CoverCandidate | None:
    for kind, mbid in (("release", release_id), ("release-group", group_id)):
        if not mbid:
            continue
        resp = session.get(f"https://coverartarchive.org/{kind}/{mbid}", timeout=TIMEOUT)
        if resp.status_code == 404:
            continue
        resp.raise_for_status()
        fronts = [i for i in resp.json().get("images", []) if i.get("front")]
        if fronts:
            return _download(session, "Cover Art Archive", fronts[0]["image"].replace("http://", "https://"))
    return None


def _deezer(session, artist: str, album: str, track_count: int) -> CoverCandidate | None:
    resp = session.get("https://api.deezer.com/search/album", timeout=TIMEOUT,
                       params={"q": f'artist:"{artist}" album:"{album}"'})
    resp.raise_for_status()
    best, best_score = None, 0.0
    for r in resp.json().get("data", []):
        score = _similar(r.get("artist", {}).get("name", ""), artist) + _similar(r.get("title", ""), album)
        if track_count and r.get("nb_tracks") == track_count:
            score += 0.2
        if score > best_score:
            best, best_score = r, score
    if not best or best_score < 1.6 or not best.get("cover_xl"):
        return None
    # Asking for 1800px returns the stored original when it is smaller;
    # intermediate sizes such as 1400px can come back upscaled.
    big = best["cover_xl"].replace("1000x1000", "1800x1800")
    return _download(session, "Deezer", big) or _download(session, "Deezer", best["cover_xl"])


def search_online(sources: list[str], artist: str, album: str, track_count: int,
                  release_id: str | None, group_id: str | None) -> list[CoverCandidate]:
    session = _session()
    found = []
    for source in sources:
        try:
            if source == "itunes":
                c = _itunes(session, artist, album, track_count)
            elif source == "coverartarchive":
                c = _coverartarchive(session, release_id, group_id)
            elif source == "deezer":
                c = _deezer(session, artist, album, track_count)
            else:
                continue
        except (requests.RequestException, ValueError) as exc:
            log.warning("%s lookup failed: %s", SOURCE_LABELS.get(source, source), exc)
            continue
        if c:
            log.info("  %s: %s", c.source, c.size_text)
            found.append(c)
    return found


@dataclass
class CoverDecision:
    chosen: CoverCandidate | None
    current: CoverCandidate | None
    searched: bool
    online: list[CoverCandidate]
    notes: list[tuple[str, str]]  # (level, message)


def choose_cover(existing: list[CoverCandidate], min_size: int, search) -> CoverDecision:
    """Pick the cover to use.

    Existing art that meets ``min_size`` is kept. Otherwise ``search()`` is
    called and the largest online image wins, preferring images that look like
    the existing art so a different edition's cover is not swapped in.
    """
    notes: list[tuple[str, str]] = []
    current = max(existing, key=lambda c: c.width * c.height, default=None)
    if current and current.min_side >= min_size:
        return CoverDecision(current, current, False, [], notes)

    online = search()
    pool = list(online)
    if current:
        matching = [c for c in online if same_artwork(c, current)]
        if online and not matching:
            notes.append(("warning", "Online covers don't look like the existing cover; "
                                     "check the release is right before applying."))
        pool = matching or online

    chosen = max(pool, key=lambda c: c.width * c.height, default=None)
    if current and (chosen is None or chosen.width * chosen.height <= current.width * current.height):
        chosen = current

    if chosen is None:
        notes.append(("warning", "No cover art found."))
    else:
        if chosen.min_side < min_size:
            notes.append(("warning", f"Best cover found is only {chosen.size_text} "
                                     f"(minimum {min_size}px)."))
        if not chosen.is_square:
            notes.append(("info", f"Cover isn't square ({chosen.size_text})."))
        if current and chosen is not current:
            notes.append(("info", f"Cover replaced: {current.size_text} {current.source} → "
                                  f"{chosen.size_text} from {chosen.source}."))
        elif not current:
            notes.append(("info", f"Cover added: {chosen.size_text} from {chosen.source}."))
    return CoverDecision(chosen, current, True, online, notes)


def to_jpeg(cover: CoverCandidate, max_side: int | None) -> tuple[bytes, int, int]:
    """Return (jpeg bytes, width, height), resized to ``max_side`` if needed.

    A JPEG that is already small enough is returned untouched, so the
    full-size folder image is never recompressed.
    """
    fits = max_side is None or max(cover.width, cover.height) <= max_side
    if cover.mime == "image/jpeg" and fits:
        return cover.data, cover.width, cover.height
    with Image.open(io.BytesIO(cover.data)) as im:
        im = im.convert("RGB")
        if not fits:
            im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92, optimize=True)
        return buf.getvalue(), im.width, im.height
