"""Folder and file naming from user patterns such as ``{artist} - {track:02} - {title}``."""

from __future__ import annotations

import re
import string

TOKENS = {
    "albumartist": "Album artist",
    "artist": "Track artist",
    "album": "Album title",
    "title": "Track title",
    "year": "Year (original or edition, per settings)",
    "originalyear": "Year of first release",
    "releaseyear": "Year of this edition",
    "track": "Track number, continuous across discs",
    "disctrack": "Track number within its disc",
    "disc": "Disc number",
    "totaldiscs": "Number of discs",
    "totaltracks": "Number of tracks on the album",
    "genre": "Genre",
    "label": "Record label",
    "media": "Media (CD, Digital Media, ...)",
}

ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                  *(f"LPT{i}" for i in range(1, 10))}
MAX_PATH = 250

SAMPLE_VALUES = {
    "albumartist": "Medium Build", "artist": "Medium Build", "album": "Country",
    "title": "Beach Chair", "year": 2024, "originalyear": 2024, "releaseyear": 2024,
    "track": 1, "disctrack": 1, "disc": 1, "totaldiscs": 1, "totaltracks": 12,
    "genre": "Indie", "label": "Island", "media": "Digital Media",
}


class _Formatter(string.Formatter):
    def get_value(self, key, args, kwargs):
        if isinstance(key, str):
            return kwargs.get(key, "")
        return super().get_value(key, args, kwargs)

    def format_field(self, value, format_spec):
        if value in ("", None):
            return ""
        try:
            return super().format_field(value, format_spec)
        except (ValueError, TypeError):
            return str(value)


_formatter = _Formatter()


def sanitize(text: str, replacement: str) -> str:
    """Make one path component safe for Windows."""
    text = ILLEGAL_CHARS.sub(replacement, str(text))
    return text


def _finish(name: str, replacement: str) -> str:
    name = re.sub(r"\s{2,}", " ", name).strip()
    name = name.rstrip(". ")
    if name.split(".")[0].upper() in RESERVED_NAMES:
        name = f"{replacement}{name}"
    return name or replacement


def render(pattern: str, values: dict, replacement: str) -> str:
    """Fill ``pattern`` with ``values``.

    Each value is sanitised before it is inserted, so a "/" in a title can't
    create a subfolder.
    """
    safe = {k: sanitize(v, replacement) if isinstance(v, str) else v for k, v in values.items()}
    rendered = _formatter.format(pattern, **safe)
    # Separators typed in the pattern itself create subfolders.
    parts = [_finish(p, replacement) for p in re.split(r"[\\/]", rendered) if p.strip()]
    return "\\".join(parts) or replacement


def validate_pattern(pattern: str) -> str | None:
    """Return an error message, or None if the pattern is usable."""
    try:
        fields = [f for _, f, _, _ in string.Formatter().parse(pattern) if f is not None]
    except ValueError as exc:
        return str(exc)
    unknown = [f for f in fields if f not in TOKENS]
    if unknown:
        return "Unknown token(s): " + ", ".join("{" + f + "}" for f in unknown)
    if not fields:
        return "Pattern has no tokens."
    return None
