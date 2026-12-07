"""Shared colours, labels and icons."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPen, QPixmap

from ..planner import (BLOCKED, CLEAN, DELETED, DONE, DUPLICATE, ERROR, FAILED, INFO, RECYCLED,
                       REVIEW, WARNING)

QUEUED, WORKING, DOWNLOADING = "queued", "working", "downloading"

STATUS_COLOR = {
    CLEAN: "#2e9e5b",
    REVIEW: "#e0a800",
    BLOCKED: "#d9534f",
    DONE: "#4a90d9",
    DUPLICATE: "#9b7bd4",
    RECYCLED: "#9b7bd4",
    DELETED: "#8a8a8a",
    FAILED: "#d9534f",
    QUEUED: "#8a8a8a",
    WORKING: "#8a8a8a",
    DOWNLOADING: "#8a8a8a",
}
STATUS_TEXT = {
    CLEAN: "Ready – nothing looks amiss",
    REVIEW: "Needs review",
    BLOCKED: "Blocked – has errors",
    DONE: "Done",
    DUPLICATE: "Already in library – will be recycled",
    RECYCLED: "Duplicate – sent to Recycle Bin",
    DELETED: "Deleted – in the Recycle Bin",
    FAILED: "Failed",
    QUEUED: "Waiting…",
    WORKING: "Working…",
    DOWNLOADING: "Still downloading – waiting for the rest",
}
LEVEL_COLOR = {ERROR: "#d9534f", WARNING: "#c58a00", INFO: "#8a8a8a"}
ALERT_ICON = {ERROR: "✗", WARNING: "⚠", INFO: "ℹ"}


def status_icon(status: str) -> QIcon:
    pix = QPixmap(14, 14)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(STATUS_COLOR[status]))
    if status in (QUEUED, WORKING, DOWNLOADING):
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(STATUS_COLOR[status]), 2))
    p.drawEllipse(QRectF(2, 2, 10, 10))
    p.end()
    return QIcon(pix)


def app_icon(badge: int = 0) -> QIcon:
    """A small vinyl record, with a red count badge when albums are waiting for review."""
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        s = float(size)
        # A light rim keeps the dark record visible on a dark taskbar.
        rim = max(1.0, s / 14)
        p.setPen(QPen(QColor("#c9ccd1"), rim))
        p.setBrush(QBrush(QColor("#1f1f24")))
        p.drawEllipse(QRectF(rim / 2, rim / 2, s - rim, s - rim))
        p.setPen(QPen(QColor(255, 255, 255, 40), max(1.0, s / 64)))
        p.setBrush(Qt.NoBrush)
        for r in (0.38, 0.31, 0.24):
            p.drawEllipse(QRectF(s * (0.5 - r), s * (0.5 - r), s * 2 * r, s * 2 * r))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor("#2e9e5b")))
        p.drawEllipse(QRectF(s * 0.33, s * 0.33, s * 0.34, s * 0.34))
        p.setBrush(QBrush(QColor("#1f1f24")))
        p.drawEllipse(QRectF(s * 0.46, s * 0.46, s * 0.08, s * 0.08))
        if badge:
            _draw_badge(p, s, badge)
        p.end()
        icon.addPixmap(pix)
    return icon


def _draw_badge(p: QPainter, s: float, count: int) -> None:
    """Red dot in the top-right corner; big enough at 16px to read as 'something's waiting'."""
    d = s * 0.62
    rect = QRectF(s - d, 0, d, d)
    p.setPen(QPen(QColor("#ffffff"), max(1.0, s / 24)))
    p.setBrush(QBrush(QColor("#e5352b")))
    p.drawEllipse(rect)
    if s >= 20:
        font = p.font()
        font.setBold(True)
        font.setPixelSize(int(d * (0.62 if count < 10 else 0.46)))
        p.setFont(font)
        p.setPen(QColor("#ffffff"))
        p.drawText(rect, Qt.AlignCenter, str(count) if count < 10 else "9+")
