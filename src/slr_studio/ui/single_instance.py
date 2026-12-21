"""One running copy per user: a second start brings the first one forward.

Clicking an icon that seems to do nothing makes people click again, and two
copies open on the same review would both write to its database. The first
copy listens on a local socket; a later one connects, asks it to come
forward, and exits.
"""

from __future__ import annotations

import getpass
import re

from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket

__all__ = ["SingleInstance", "server_name"]


def server_name() -> str:
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    return "SLRFrameworkStudio-" + re.sub(r"[^A-Za-z0-9_-]", "_", user)


class SingleInstance(QObject):
    def __init__(self, name: str | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = name or server_name()
        self.server: QLocalServer | None = None
        self._window = None

    def another_is_running(self) -> bool:
        """True if a copy already runs (it has been asked to come forward)."""
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        if socket.waitForConnected(300):
            socket.write(b"show")
            socket.flush()
            socket.waitForBytesWritten(300)
            socket.disconnectFromServer()
            return True
        # Nobody answered: become the copy that listens. A socket left behind
        # by a copy that crashed is cleared first.
        QLocalServer.removeServer(self.name)
        self.server = QLocalServer(self)
        self.server.listen(self.name)
        self.server.newConnection.connect(self._on_connection)
        return False

    def bring_forward_on_request(self, window) -> None:
        self._window = window

    def _on_connection(self) -> None:
        if self.server is None:
            return
        socket = self.server.nextPendingConnection()
        if socket is not None:
            socket.readyRead.connect(lambda s=socket: s.readAll())
            socket.disconnected.connect(socket.deleteLater)
        window = self._window
        if window is None:
            return
        if window.isMinimized():
            window.showNormal()
        window.show()
        window.raise_()
        window.activateWindow()
