"""Keep MusicIntake's tray icon on the taskbar instead of under the '^' overflow.

Windows 11 hides every new tray icon by default and keeps the per-icon choice
under HKCU\\Control Panel\\NotifyIconSettings\\<id>, keyed by the program's
path. That's the same switch as Settings > Personalization > Taskbar >
Other system tray icons, and only this app's own entry is touched.
"""

from __future__ import annotations

import logging
import os
import winreg

log = logging.getLogger(__name__)

KEY = r"Control Panel\NotifyIconSettings"


def _entries_for(exe: str):
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY)
    except OSError:
        return
    with root:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(root, i)
            except OSError:
                return
            i += 1
            try:
                with winreg.OpenKey(root, name) as sub:
                    path = winreg.QueryValueEx(sub, "ExecutablePath")[0]
            except OSError:
                continue
            if os.path.normcase(os.path.normpath(path)) == os.path.normcase(os.path.normpath(exe)):
                yield f"{KEY}\\{name}"


def set_visible(exe: str, visible: bool, only_if_undecided: bool) -> bool:
    """Show (or hide) the icon. With only_if_undecided, a choice already made in Windows is left alone.

    Returns False when Windows hasn't registered the icon yet (it does so the
    first time the icon appears), so the caller can try again a bit later.
    """
    found = False
    for path in _entries_for(exe):
        found = True
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0,
                                winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
                try:
                    current = winreg.QueryValueEx(key, "IsPromoted")[0]
                except FileNotFoundError:
                    current = None
                if only_if_undecided and current is not None:
                    continue
                if current != int(visible):
                    winreg.SetValueEx(key, "IsPromoted", 0, winreg.REG_DWORD, int(visible))
                    log.info("Tray icon set to %s on the taskbar.", "show" if visible else "hide under ^")
        except OSError as exc:
            log.warning("Couldn't change tray icon visibility: %s", exc)
    return found
