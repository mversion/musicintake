"""GUI entry point."""

from __future__ import annotations

import getpass
import logging
import sys
import time
from logging.handlers import RotatingFileHandler

from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from .. import APP_NAME
from ..beets_bridge import quiet_library_logs
from ..settings import app_data_dir
from .main_window import MainWindow
from .style import app_icon
from .workers import QtLogHandler

INSTANCE_NAME = f"{APP_NAME}-{getpass.getuser()}"


def _setup_logging() -> QtLogHandler:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    file_handler = RotatingFileHandler(app_data_dir() / "musicintake.log", maxBytes=2_000_000,
                                       backupCount=3, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(file_handler)
    qt_handler = QtLogHandler()
    root.addHandler(qt_handler)
    quiet_library_logs()
    return qt_handler


def _hand_over_to_running_copy(background: bool) -> bool:
    """If MusicIntake is already running, ask it to show itself and return True.

    Two copies must never watch the same folder, so a second launch (say, a
    double-click while the tray copy runs) just brings the first one forward.
    """
    socket = QLocalSocket()
    socket.connectToServer(INSTANCE_NAME)
    if not socket.waitForConnected(500):
        return False
    if not background:
        socket.write(b"show")
        socket.flush()
        socket.waitForBytesWritten(500)
    socket.disconnectFromServer()
    return True


def _listen_for_second_launches(window: MainWindow) -> QLocalServer:
    QLocalServer.removeServer(INSTANCE_NAME)  # clears a stale name left by a crash
    server = QLocalServer(window)
    server.listen(INSTANCE_NAME)

    def on_connection() -> None:
        conn = server.nextPendingConnection()
        if conn.waitForReadyRead(500) and bytes(conn.readAll()) == b"show":
            window.show_from_tray()
        conn.disconnectFromServer()

    server.newConnection.connect(on_connection)
    return server


def _wait_for_old_copy_to_exit(seconds: float = 15) -> None:
    """After an update the old copy may still be closing; don't hand over to it."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        probe = QLocalSocket()
        probe.connectToServer(INSTANCE_NAME)
        if not probe.waitForConnected(200):
            return
        probe.disconnectFromServer()
        time.sleep(0.5)


def main(background: bool = False, updated: bool = False) -> int:
    if sys.platform == "win32":
        import ctypes

        # Own taskbar icon instead of python.exe's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MusicIntake.App")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)  # the tray keeps running; MainWindow quits explicitly
    if updated:
        _wait_for_old_copy_to_exit()
        background = True  # come back quietly in the tray, with an "Updated" notification
    if _hand_over_to_running_copy(background):
        return 0
    handler = _setup_logging()
    window = MainWindow(handler, background=background, updated=updated)
    window.instance_server = _listen_for_second_launches(window)
    if not background:
        window.show()
    return app.exec()
