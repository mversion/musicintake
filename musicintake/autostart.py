"""Start MusicIntake (hidden, in the tray) when you sign in to Windows."""

from __future__ import annotations

import logging
import os
import sys
import winreg
from pathlib import Path

log = logging.getLogger(__name__)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "MusicIntake"


def launch_command() -> str:
    """How to start this copy of the app in the background."""
    shell = os.environ.get("MUSICINTAKE_SHELL")  # the desktop app, which runs this engine
    if shell:
        return f'"{shell}" --background'
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --background'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    script = Path(__file__).resolve().parents[1] / "run_musicintake.py"
    return f'"{pythonw}" "{script}" --background'


def sync(enabled: bool) -> None:
    """Add, update or remove the sign-in entry.

    Called at every launch too, so the entry follows the app if it moves
    (e.g. from the package folder to an installed copy).
    """
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
            try:
                current = winreg.QueryValueEx(key, VALUE_NAME)[0]
            except FileNotFoundError:
                current = None
            if enabled:
                command = launch_command()
                if current != command:
                    winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command)
                    log.info("Will start with Windows: %s", command)
            elif current is not None:
                winreg.DeleteValue(key, VALUE_NAME)
                log.info("Removed start-with-Windows entry.")
    except OSError as exc:
        log.warning("Couldn't update start-with-Windows setting: %s", exc)
