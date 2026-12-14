"""Alerts in Sticky (github.com/mversion/sticky) when albums are filed.

Sticky pops up whatever `sticky.exe alert <text> --detail <text> --picture <file>` is
given. How long the pop-up stays and the sound it makes are Sticky's own settings. On a
PC without Sticky nothing happens here and the caller shows a Windows notification.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

from .planner import AlbumPlan
from .settings import Settings

log = logging.getLogger(__name__)

MAX_LISTED = 6  # albums named in the alert for a batch


def exe() -> Path | None:
    base = os.environ.get("LOCALAPPDATA")
    path = Path(base) / "Programs" / "Sticky" / "sticky.exe" if base else None
    return path if path and path.is_file() else None


def alert(text: str, detail: str = "", picture: Path | None = None) -> bool:
    """Pop up an alert. Returns False if Sticky isn't installed or didn't take it."""
    program = exe()
    if not program:
        return False
    args = [str(program), "alert", text, "--detail", detail]
    if picture and picture.is_file():
        args += ["--picture", str(picture)]
    try:
        # Never let it inherit our stdin/stdout: they carry the protocol to the app.
        done = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=15,
                              creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("Couldn't show the alert in Sticky: %s", exc)
        return False
    if done.returncode:
        log.warning("Sticky didn't take the alert (exit code %s).", done.returncode)
    return done.returncode == 0


def albums_filed(plans: list[AlbumPlan], settings: Settings) -> bool:
    """One alert for the albums just tagged and moved into the library."""
    if not plans or not settings.sticky_alerts:
        return False
    if len(plans) > 1:
        lines = [p.title for p in plans[:MAX_LISTED]]
        if len(plans) > MAX_LISTED:
            lines.append(f"and {len(plans) - MAX_LISTED} more")
        return alert(f"{len(plans)} albums added to your library", "\n".join(lines))
    p = plans[0]
    facts = ["1 track" if len(p.tracks) == 1 else f"{len(p.tracks)} tracks"]
    if p.candidate:
        facts.append(f"{p.candidate.similarity:.1f}% match")
    if p.replaces:
        facts.append(f"replaced '{p.replaces.name}'")
    return alert(f"Added to your library: {p.title}", "Tagged and moved. " + ", ".join(facts) + ".",
                 p.dest_dir / settings.cover_filename if p.dest_dir else None)
