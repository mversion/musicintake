"""Render the app's vinyl icon to musicintake.ico (used for the exe and installer)."""

import io
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image
from PySide6.QtCore import QBuffer, QIODevice, QSize
from PySide6.QtGui import QGuiApplication

from musicintake.gui.style import app_icon

app = QGuiApplication(sys.argv)
buf = QBuffer()
buf.open(QIODevice.WriteOnly)
app_icon().pixmap(QSize(256, 256)).save(buf, "PNG")
image = Image.open(io.BytesIO(bytes(buf.data())))
out = Path(__file__).resolve().parents[1] / "musicintake.ico"
image.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print(f"Wrote {out}")
