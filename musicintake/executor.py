"""Apply a plan: tag, rename and move an album into the destination.

The work happens on copies in a staging folder inside the destination, so a
failure part-way leaves the source untouched. Only once every file is
written and re-read successfully is the staging folder renamed into place and
the source cleaned up.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import history, library
from .artwork import to_jpeg
from .audio import read_audio, write_audio
from .planner import DELETED, DONE, DUPLICATE, FAILED, RECYCLED, AlbumPlan
from .recycle import to_recycle_bin
from .settings import Settings

log = logging.getLogger(__name__)

STAGING_DIR = ".musicintake-staging"


class ApplyError(Exception):
    pass


def apply_plan(plan: AlbumPlan, settings: Settings, trigger: str = "manual",
               accept: bool = False) -> None:
    """File the album. ``accept`` means you looked at its alerts and chose to file it anyway."""
    if accept:
        if blocker := plan.accept_blocker:
            raise ApplyError(blocker)
    elif not plan.can_apply or plan.dest_dir is None:
        raise ApplyError(f"{plan.title} can't be applied ({plan.status}).")
    replaces = plan.replaces if plan.replaces and plan.replaces.exists() else None
    if plan.dest_dir.exists() and plan.dest_dir != replaces:
        raise ApplyError(f"{plan.dest_dir} already exists.")

    staging = Path(settings.dest_dir) / STAGING_DIR / uuid.uuid4().hex
    log.info("Applying %s -> %s", plan.source.name, plan.dest_dir)
    aside = None
    try:
        staging.mkdir(parents=True)
        _build_in_staging(plan, settings, staging)
        plan.dest_dir.parent.mkdir(parents=True, exist_ok=True)
        if replaces:
            # Park the old copy under a temporary name so it can be put back if the
            # new one can't be moved in; it's only recycled once the new one is in place.
            aside = replaces.with_name(f"{replaces.name}.replaced-{uuid.uuid4().hex[:6]}")
            _with_retries(lambda: os.replace(replaces, aside), "the old library copy")
        _move_into_place(staging, plan.dest_dir)
    except Exception as exc:
        if aside and aside.exists() and not replaces.exists():
            try:
                _with_retries(lambda: os.replace(aside, replaces), "the old library copy")
            except OSError:
                log.error("  The old copy is still at %s; rename it back by hand.", aside)
        shutil.rmtree(staging, ignore_errors=True)
        _remove_if_empty(staging.parent)
        plan.status = FAILED
        plan.result = f"Source left untouched: {exc}"
        log.exception("Apply failed for %s", plan.source.name)
        history.record(plan, history.FAILED, plan.result, trigger)
        raise ApplyError(plan.result) from exc
    _remove_if_empty(staging.parent)
    library.invalidate()

    warnings = _clean_source(plan, settings)
    note = ""
    if aside:
        try:
            to_recycle_bin(aside)
            note = f"Replaced {replaces.name}; the old copy is in the Recycle Bin."
        except OSError as exc:
            warnings.append(f"old copy left at {aside.name}: {exc}")
            note = f"Replaced {replaces.name}; the old copy couldn't be recycled and is at {aside}."
    overridden = [a.message for a in plan.alerts if a.level in ("error", "warning")]
    if accept and overridden:
        note = "; ".join(filter(None, [note, "Accepted by you despite: " + " | ".join(overridden)]))
    edited = sum(1 for t in plan.tracks if t.edits)
    if edited:
        note = "; ".join(filter(None, [note, f"with your tag edits on {edited} track(s)"]))
    plan.status = DONE
    plan.result = f"Moved to {plan.dest_dir}" + (f" ({'; '.join(warnings)})" if warnings else "")
    log.info("  done: %s", plan.result)
    history.record(plan, history.REPLACED if aside else history.FILED,
                   "; ".join(filter(None, [note, *warnings])), trigger)


def delete_album(plan: AlbumPlan, settings: Settings, trigger: str = "manual") -> None:
    """Send the whole album folder (music and everything else in it) to the Recycle Bin."""
    album_dir = plan.source.path
    if plan.source.loose or not album_dir.exists():
        raise ApplyError(f"There's no album folder to delete for {plan.title}.")
    try:
        to_recycle_bin(album_dir)
    except OSError as exc:
        plan.result = f"Couldn't send it to the Recycle Bin: {exc}"
        raise ApplyError(plan.result) from exc
    _prune_parents(album_dir, settings)
    plan.status = DELETED
    plan.result = f"Deleted: '{album_dir.name}' is in the Recycle Bin."
    log.info("  %s", plan.result)
    history.record(plan, history.DELETED, plan.result, trigger, location=album_dir)


def recycle_duplicate(plan: AlbumPlan, settings: Settings, trigger: str = "manual") -> None:
    """Send a download that's already in the library (no better) to the Recycle Bin."""
    if plan.status != DUPLICATE or plan.duplicate_of is None:
        raise ApplyError(f"{plan.title} isn't a duplicate ({plan.status}).")
    album_dir = plan.source.path
    try:
        to_recycle_bin(album_dir)
    except OSError as exc:
        plan.status = FAILED
        plan.result = f"Couldn't send it to the Recycle Bin: {exc}"
        history.record(plan, history.FAILED, plan.result, trigger)
        raise ApplyError(plan.result) from exc
    _prune_parents(album_dir, settings)
    plan.status = RECYCLED
    plan.result = f"Already in the library as '{plan.duplicate_of.name}'; download sent to the Recycle Bin."
    log.info("  %s", plan.result)
    history.record(plan, history.RECYCLED, plan.result, trigger, location=plan.duplicate_of)


# Freshly written files are often opened for a few seconds by antivirus or the
# search indexer, and Windows refuses to rename a folder while that happens.
# These waits add up to about a minute.
RETRY_DELAYS = (0.5, 1, 2, 3, 5, 8, 10, 15, 15)


def _with_retries(action, what: str, delays=RETRY_DELAYS) -> None:
    for delay in (*delays, None):
        try:
            action()
            return
        except PermissionError as exc:
            if delay is None:
                raise
            log.info("  %s is in use by another program (%s); retrying in %gs",
                     what, exc.strerror or exc, delay)
            time.sleep(delay)


def _move_into_place(staging: Path, dest: Path) -> None:
    """Rename the finished staging folder to its library name.

    If the folder rename keeps being refused, fall back to creating the
    library folder and moving the files across one at a time; if that fails
    too, put them back so the caller's clean-up sees the original state.
    """
    try:
        _with_retries(lambda: os.replace(staging, dest), "the new album folder")
        return
    except PermissionError:
        log.info("  folder rename still refused; moving the files one at a time instead")
    dest.mkdir()
    moved: list[Path] = []
    try:
        for item in sorted(staging.iterdir()):
            target = dest / item.name
            _with_retries(lambda: os.replace(item, target), item.name, delays=(1, 2, 3, 5, 5, 10))
            moved.append(target)
    except Exception:
        for target in moved:
            try:
                os.replace(target, staging / target.name)
            except OSError:
                log.warning("  couldn't move %s back to staging", target)
        _remove_if_empty(dest)
        raise
    _remove_if_empty(staging)


def _build_in_staging(plan: AlbumPlan, settings: Settings, staging: Path) -> None:
    embed = None
    folder_jpeg = None
    if plan.cover and plan.cover.chosen:
        embed = to_jpeg(plan.cover.chosen, settings.embed_cover_max)
        folder_jpeg = to_jpeg(plan.cover.chosen, None)[0]

    remove = {t.upper() for t in settings.remove_tags}
    for track in plan.tracks:
        target = staging / track.dest_name
        shutil.copy2(track.src, target)
        core, removed = track.write_args(remove)
        write_audio(target, core, removed, track.refresh, embed)
        check = read_audio(target)
        expected = core.get("TITLE")
        if expected and check.tags.get("TITLE", [None])[0] != expected:
            raise ApplyError(f"tag verification failed for {track.dest_name}")
        if embed and not check.pictures:
            raise ApplyError(f"cover verification failed for {track.dest_name}")

    if folder_jpeg:
        (staging / settings.cover_filename).write_bytes(folder_jpeg)

    renames = {t.src.name: t.dest_name for t in plan.tracks}
    for path in plan.keep_files:
        target = staging / path.name
        if path.suffix.lower() == ".cue":
            _copy_cue(path, target, renames)
        else:
            shutil.copy2(path, target)


def _copy_cue(src: Path, target: Path, renames: dict[str, str]) -> None:
    """Copy a cue sheet, pointing its FILE lines at the renamed tracks."""
    raw = src.read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        shutil.copy2(src, target)
        return

    def fix(match: re.Match) -> str:
        name = match.group(2)
        return f'{match.group(1)}"{renames.get(name, name)}"'

    target.write_text(re.sub(r'^(\s*FILE\s+)"([^"]+)"', fix, text, flags=re.MULTILINE),
                      encoding="utf-8")


def _clean_source(plan: AlbumPlan, settings: Settings) -> list[str]:
    """Remove the originals and archive whatever else was in the folder."""
    warnings = []
    album_dir = plan.source.path
    for track in plan.tracks:
        try:
            track.src.unlink()
        except OSError as exc:
            warnings.append(f"couldn't remove {track.src.name}: {exc}")
    for path in plan.keep_files:
        try:
            path.unlink()
        except OSError as exc:
            warnings.append(f"couldn't remove {path.name}: {exc}")

    archive_root = Path(settings.source_dir) / settings.leftovers_folder_name / album_dir.name
    for path in plan.archive_files:
        if not path.exists():
            continue
        target = archive_root / path.relative_to(album_dir)
        target = _unique(target)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(path, target)
        except OSError as exc:
            warnings.append(f"couldn't archive {path.name}: {exc}")

    for directory in sorted((d for d in album_dir.rglob("*") if d.is_dir()),
                            key=lambda d: len(d.parts), reverse=True):
        _remove_if_empty(directory)
    _remove_if_empty(album_dir)
    if album_dir.exists():
        warnings.append(f"{album_dir.name} still has files in the source folder")
    else:
        _prune_parents(album_dir, settings)
    return warnings


def _prune_parents(old_album_dir: Path, settings: Settings) -> None:
    """Remove batch folders left empty, stopping at the source/review roots."""
    source = Path(settings.source_dir).resolve()
    stops = {source, source / settings.review_folder_name}
    parent = old_album_dir.parent.resolve()
    while parent not in stops and source in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            return
        parent = parent.parent


def _unique(path: Path) -> Path:
    candidate, n = path, 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return candidate


def _remove_if_empty(directory: Path) -> None:
    try:
        directory.rmdir()
    except OSError:
        pass


def move_to_review(plan: AlbumPlan, settings: Settings, reason: str = "",
                   trigger: str = "manual") -> None:
    """Move a flagged album into the review folder (if it isn't there already)."""
    album = plan.source
    if album.in_review or album.loose:
        return
    if not reason:
        problems = [a.message for a in plan.alerts if a.level in ("error", "warning")]
        reason = problems[0] if problems else ""
    review_root = Path(settings.source_dir) / settings.review_folder_name
    target = _unique(review_root / album.path.name)
    review_root.mkdir(parents=True, exist_ok=True)
    old = album.path
    shutil.move(old, target)
    _rebase(plan, old, target)
    _prune_parents(old, settings)
    album.in_review = True
    log.info("Moved %s to %s", album.name, target)
    history.record(plan, history.REVIEW, reason, trigger, location=target)


def _rebase(plan: AlbumPlan, old: Path, new: Path) -> None:
    def move(p: Path) -> Path:
        return new / p.relative_to(old)

    album = plan.source
    album.audio_files = [move(p) for p in album.audio_files]
    album.other_files = [move(p) for p in album.other_files]
    album.path = new
    for a in plan.audio:
        a.path = move(a.path)
    for t in plan.tracks:
        t.src = move(t.src)
    plan.keep_files = [move(p) for p in plan.keep_files]
    plan.archive_files = [move(p) for p in plan.archive_files]
    if plan.candidate:
        plan.candidate.mapping = {move(p): t for p, t in plan.candidate.mapping.items()}
        plan.candidate.extra_files = [move(p) for p in plan.candidate.extra_files]
