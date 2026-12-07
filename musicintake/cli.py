"""Command-line front end: ``python -m musicintake preview|process``."""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

from .beets_bridge import quiet_library_logs
from .executor import ApplyError, apply_plan, move_to_review, recycle_duplicate
from .planner import CLEAN, DUPLICATE, AlbumPlan, flag_shared_destinations, plan_album
from .scanner import scan_source
from .settings import Settings

SYMBOL = {"error": "✗", "warning": "⚠", "info": "ℹ"}


def print_plan(plan: AlbumPlan, settings: Settings) -> None:
    print("=" * 78)
    print(f"[{plan.status.upper()}] {plan.source.path}")
    if plan.candidate:
        i = plan.candidate.info
        print(f"  Match : {i.artist} - {i.album} ({i.year}, {i.country}, {i.media}, {i.label}) "
              f"{plan.candidate.similarity:.1f}%  mbid={i.album_id}")
    if plan.genre:
        print(f"  Genre : {plan.genre}")
    if plan.cover:
        cur, new = plan.cover.current, plan.cover.chosen
        print(f"  Cover : {cur.size_text + ' ' + cur.source if cur else 'none'} -> "
              f"{new.size_text + ' ' + new.source if new else 'none'}"
              f"{'  (searched online)' if plan.cover.searched else ''}")
    if plan.dest_dir:
        print(f"  After : {plan.dest_dir}")
        for t in plan.tracks:
            print(f"     {t.src.name:<50} -> {t.dest_name}")
    remove = {x.upper() for x in settings.remove_tags}
    if plan.tracks:
        t = plan.tracks[0]
        after = t.after_tags(remove)
        print(f"  Tags ({t.dest_name}):")
        for key in sorted(set(t.audio.tags) | set(after)):
            b = "; ".join(t.audio.tags.get(key, []))
            a = "; ".join(after.get(key, []))
            if a != b:
                print(f"     {key:<28} {b[:30]!r:<34} -> {a[:40]!r}")
    for alert in plan.alerts:
        print(f"  {SYMBOL[alert.level]} {alert.message}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="musicintake")
    parser.add_argument("command", choices=["preview", "process", "watch"])
    parser.add_argument("--source")
    parser.add_argument("--dest")
    parser.add_argument("--interval", type=float, help="watch: seconds between checks")
    parser.add_argument("--settle", type=float, help="watch: minutes a folder must be unchanged")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    quiet_library_logs()

    settings = Settings.load()
    if args.source:
        settings.source_dir = args.source
    if args.dest:
        settings.dest_dir = args.dest
    if args.command == "watch":
        return _watch(settings, args.interval, args.settle)

    albums = scan_source(Path(settings.source_dir), settings.review_folder_name,
                         settings.leftovers_folder_name)
    print(f"Found {len(albums)} album folder(s) in {settings.source_dir}")
    plans = [plan_album(album, settings) for album in albums]
    flag_shared_destinations(plans)
    for plan in plans:
        print_plan(plan, settings)
        if args.command != "process":
            continue
        if plan.status in (CLEAN, DUPLICATE):
            try:
                if plan.status == CLEAN:
                    apply_plan(plan, settings)
                else:
                    recycle_duplicate(plan, settings)
            except ApplyError as exc:
                print(f"  ✗ {exc}")
        else:
            move_to_review(plan, settings)
        print(f"  => {plan.status}: {plan.result or plan.source.path}")
    return 0


def _watch(settings: Settings, interval: float | None, settle: float | None) -> int:
    from .watcher import Watcher

    if settle is not None:
        settings.watch_settle_minutes = settle
    interval = interval or settings.watch_interval_seconds
    watcher = Watcher(settings)
    print(f"Watching {settings.source_dir} every {interval:g}s (Ctrl+C to stop)")

    def emit(event) -> None:
        print(f"[{event.kind.upper()}] {event.album.name}: {event.message}", flush=True)

    try:
        while True:
            watcher.tick(emit)
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0
