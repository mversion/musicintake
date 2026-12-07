"""Send files and folders to the Windows Recycle Bin (never delete outright)."""

from __future__ import annotations

import logging
from pathlib import Path

from send2trash import send2trash

log = logging.getLogger(__name__)


def to_recycle_bin(path: Path) -> None:
    """Raises OSError if Windows can't recycle it (e.g. a network drive without a Recycle Bin)."""
    send2trash(str(path))
    if path.exists():
        raise OSError(f"{path} is still there after sending it to the Recycle Bin")
    log.info("  sent to Recycle Bin: %s", path)
