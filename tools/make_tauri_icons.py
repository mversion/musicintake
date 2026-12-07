"""Render the desktop app's icons from the same artwork as the Qt app.

Writes desktop/src-tauri/icons/{32x32.png,128x128.png,icon.ico} and the tray
icons tray/tray-0.png (no badge) to tray-9.png, plus tray-10.png ("9+").
"""

import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

from PySide6.QtCore import QSize
from PySide6.QtGui import QGuiApplication

from musicintake.gui.style import app_icon

app = QGuiApplication(sys.argv)
out = root / "desktop" / "src-tauri" / "icons"
(out / "tray").mkdir(parents=True, exist_ok=True)
for size in (32, 128):
    app_icon().pixmap(QSize(size, size)).save(str(out / f"{size}x{size}.png"), "PNG")
shutil.copyfile(root / "musicintake.ico", out / "icon.ico")
for count in range(11):
    app_icon(count).pixmap(QSize(32, 32)).save(str(out / "tray" / f"tray-{count}.png"), "PNG")
print(f"Wrote icons to {out}")
