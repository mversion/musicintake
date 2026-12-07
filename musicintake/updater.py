"""Updates from GitHub Releases (mversion/musicintake), the same way Kite Launcher does it.

Checks the latest release, and if it's newer than this build, downloads its installer,
verifies the size and the SHA-256 that GitHub publishes for every release asset, then runs
it silently over this installation. The installer closes MusicIntake, replaces the program
files (settings and history in %APPDATA% are untouched) and starts it again.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import requests

from . import __version__

log = logging.getLogger(__name__)

OWNER, REPO = "mversion", "musicintake"
RELEASES_PAGE = f"https://github.com/{OWNER}/{REPO}/releases"
LATEST_API = f"https://api.github.com/repos/{OWNER}/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{OWNER}/{REPO}/releases/download/"
SETUP_NAME = re.compile(r"^MusicIntake-Setup-[\d.]+\.exe$", re.IGNORECASE)
CHECK_EVERY_HOURS = 24


def parse_version(text: str) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"[vV]?(\d+)\.(\d+)(?:\.(\d+))?", (text or "").strip())
    return (int(m[1]), int(m[2]), int(m[3] or 0)) if m else None


CURRENT = parse_version(__version__) or (0, 0, 0)


@dataclass
class UpdateInfo:
    version: str
    notes: str
    page: str
    asset_name: str
    url: str
    size: int
    sha256: str | None


def parse_release(release: dict, current: tuple[int, int, int] = CURRENT) -> UpdateInfo | None:
    """The update, if this release is newer than ``current`` and carries an installer."""
    version = parse_version(release.get("tag_name", ""))
    if version is None or version <= current or release.get("draft") or release.get("prerelease"):
        return None
    for asset in release.get("assets", []):
        name = asset.get("name", "")
        if not SETUP_NAME.match(name):
            continue
        digest = asset.get("digest") or ""
        return UpdateInfo(
            version=".".join(map(str, version)),
            notes=release.get("body") or "",
            page=release.get("html_url") or RELEASES_PAGE,
            asset_name=name,
            url=asset.get("browser_download_url", ""),
            size=int(asset.get("size") or 0),
            sha256=digest[7:].lower() if digest.lower().startswith("sha256:") else None,
        )
    return None


def _session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = f"MusicIntake/{__version__}"
    s.headers["Accept"] = "application/vnd.github+json"
    return s


def check(current: tuple[int, int, int] = CURRENT) -> UpdateInfo | None:
    """Ask GitHub for the latest release. Raises requests.RequestException if GitHub can't be reached."""
    resp = _session().get(LATEST_API, timeout=20)
    if resp.status_code == 404:
        return None  # no releases published yet
    resp.raise_for_status()
    update = parse_release(resp.json(), current)
    log.info("Update check: %s", f"{update.version} is available" if update
             else f"{'.'.join(map(str, current))} is the latest")
    return update


def download(update: UpdateInfo, progress=None) -> Path:
    """Download the installer to %TEMP% and verify it; raises ValueError if it doesn't match."""
    if not update.url.lower().startswith(DOWNLOAD_PREFIX.lower()):
        raise ValueError("Unexpected download location; update cancelled.")
    folder = Path(tempfile.gettempdir()) / "MusicIntakeUpdate"
    folder.mkdir(exist_ok=True)
    target = folder / update.asset_name
    digest = hashlib.sha256()
    done = 0
    with _session().get(update.url, stream=True, timeout=60) as resp:
        resp.raise_for_status()
        with open(target, "wb") as fh:
            for chunk in resp.iter_content(1 << 16):
                fh.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress and update.size:
                    progress(min(1.0, done / update.size))
    if update.size and done != update.size:
        target.unlink(missing_ok=True)
        raise ValueError(f"The download is incomplete ({done:,} of {update.size:,} bytes).")
    if update.sha256 and digest.hexdigest() != update.sha256:
        target.unlink(missing_ok=True)
        raise ValueError("The download doesn't match the checksum GitHub published; update cancelled.")
    if not update.sha256:
        log.warning("Update has no published SHA-256; verified the size only.")
    return target


def shell_exe() -> Path | None:
    """The desktop app (Tauri shell) that started this engine; it passes its path in MUSICINTAKE_SHELL."""
    value = os.environ.get("MUSICINTAKE_SHELL")
    return Path(value) if value else None


def app_folder() -> Path:
    """The installation folder: the desktop app's folder, or this exe's for the classic app."""
    shell = shell_exe()
    return shell.parent if shell else Path(sys.executable).parent


def can_self_update() -> bool:
    """Only an installed copy updates itself (the installer's uninstaller sits in the app folder).

    A copy run from a build folder, such as package\\MusicIntake, is replaced by rebuilding instead.
    """
    return getattr(sys, "frozen", False) and any(app_folder().glob("unins*.exe"))


installed = can_self_update  # the same test: an installed copy


def run_installer(setup: Path) -> None:
    """Start the installer in silent update mode; the caller must then quit so files can be replaced."""
    args = [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/UPDATE=1",
            f"/DIR={app_folder()}"]
    log.info("Starting update: %s", " ".join(args[1:]))
    subprocess.Popen(args, cwd=tempfile.gettempdir(), close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
