"""What the window says back: a button was pressed, work is running, the
internet went away or came back.

Nothing here contacts anything. Whether there is a connection comes from the
operating system, and from calls to the model that the review was making anyway.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QLabel, QPushButton, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from ..ai import connection
from .workers import activity

__all__ = ["ButtonGlow", "ConnectionWatch", "Feedback", "GlowBar", "Notice"]

#: How long a pressed button stays lit when its work is instant.
_GLOW_MS = 350


class GlowBar(QWidget):
    """A light running along a thin bar: working, with no end known."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(6)
        self._at = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._move)

    def showEvent(self, event) -> None:  # noqa: N802
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def _move(self) -> None:
        self._at = (self._at + 0.022) % 1.0
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        from .theme import COLOURS

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        box = QRectF(self.rect())
        painter.setBrush(QColor(COLOURS["accent_wash"]))
        painter.drawRoundedRect(box, 3, 3)
        width = box.width() * 0.45
        left = -width + self._at * (box.width() + width)
        light, clear = QColor(COLOURS["accent"]), QColor(COLOURS["accent"])
        clear.setAlpha(0)
        glow = QLinearGradient(left, 0, left + width, 0)
        glow.setColorAt(0.0, clear)
        glow.setColorAt(0.5, light)
        glow.setColorAt(1.0, clear)
        painter.setBrush(glow)
        painter.drawRoundedRect(box, 3, 3)


class Notice(QFrame):
    """A small card over the top of a window. It never takes the keyboard."""

    def __init__(self, host: QWidget, kind: str = "working") -> None:
        super().__init__(host)
        self.setObjectName("notice")
        self.setProperty("kind", kind)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)
        self.label = QLabel()
        self.label.setObjectName("noticeText")
        layout.addWidget(self.label)
        self.bar = GlowBar() if kind == "working" else None
        if self.bar is not None:
            layout.addWidget(self.bar)
        host.installEventFilter(self)

    def say(self, text: str) -> None:
        self.label.setText(text)
        self._place()
        self.show()
        self.raise_()

    def _place(self) -> None:
        self.adjustSize()
        width = max(self.width(), 260)
        self.resize(width, self.height())
        self.move(max(0, (self.parentWidget().width() - width) // 2), 14)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize and self.isVisible():
            self._place()
        return False


class ButtonGlow(QObject):
    """Lights a button the moment it is pressed, before its work begins."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        #: The last page button pressed, to say what is being worked on.
        self.last = ""

    def watch(self, window: QWidget) -> None:
        for button in window.findChildren(QPushButton):
            if not button.property("watched"):
                button.setProperty("watched", True)
                button.pressed.connect(self._pressed)

    def _pressed(self) -> None:
        button = self.sender()
        if not isinstance(button, QPushButton):
            return
        if not isinstance(button.window(), QDialog):
            self.last = button.text().replace("&", "").rstrip("…. ")
        self._light(button, True)
        button.repaint()  # now, in case the work holds up the window
        QTimer.singleShot(_GLOW_MS, self, lambda: self._light(button, False))

    @staticmethod
    def _light(button: QPushButton, on: bool) -> None:
        if not isValid(button):
            return
        button.setProperty("lit", on)
        button.style().unpolish(button)
        button.style().polish(button)


class ConnectionWatch(QObject):
    """Says when the internet is lost and when it is back, once each."""

    changed = Signal(str)  # "", "offline" or "unreachable"
    _call = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.state = ""
        self._system_online = True
        self._calls_ok = True
        self._system = None
        self._call.connect(self._on_call)
        self._listener = self._call.emit  # called on a worker thread
        connection.listeners.append(self._listener)

    def watch_system(self) -> bool:
        """Ask the operating system to report changes. It sends nothing."""
        try:
            from PySide6.QtNetwork import QNetworkInformation as Info

            if not Info.loadBackendByFeatures(Info.Feature.Reachability):
                return False
            self._system = Info.instance()
            self._system.reachabilityChanged.connect(self._on_system)
            self._on_system(self._system.reachability())
            return True
        except Exception:  # a missing plug-in must not stop the app opening
            return False

    def stop(self) -> None:
        if self._listener in connection.listeners:
            connection.listeners.remove(self._listener)

    def _on_system(self, value) -> None:
        name = getattr(value, "name", str(value))
        self._system_online = name in ("Online", "Unknown")
        if self._system_online:
            self._calls_ok = True
        self._settle()

    def _on_call(self, reached) -> None:
        self._calls_ok = bool(reached)
        self._settle()

    def _settle(self) -> None:
        state = ("offline" if not self._system_online
                 else "" if self._calls_ok else "unreachable")
        if state != self.state:
            self.state = state
            self.changed.emit(state)


class Feedback(QObject):
    """Puts the three together for one main window."""

    LOST = {
        "offline": "No internet connection. Steps that use the AI will wait.",
        "unreachable": "The AI service cannot be reached. Trying again…",
    }

    def __init__(self, window) -> None:
        super().__init__(window)
        self.window = window
        self.glow = ButtonGlow(self)
        self.glow.watch(window)
        QApplication.instance().focusChanged.connect(self._focus)
        self.connection = ConnectionWatch(self)
        self.connection.changed.connect(self._connection)
        self._tasks: dict[int, str] = {}
        self._working: Notice | None = None
        self._news: Notice | None = None
        self.offline_label = QLabel()
        self.offline_label.setObjectName("offlineLabel")
        self.offline_label.hide()
        window.statusBar().addPermanentWidget(self.offline_label)
        activity.began.connect(self._began)
        activity.moved.connect(self._moved)
        activity.ended.connect(self._ended)

    def _focus(self, _old, now) -> None:
        if now is not None and isinstance(now.window(), QDialog):
            self.glow.watch(now.window())

    def _host(self) -> QWidget:
        front = QApplication.activeWindow()
        return front if isinstance(front, QDialog) and front.isVisible() else self.window

    # -- work ---------------------------------------------------------------

    def _began(self, key: int, label: str) -> None:
        name = label or self.glow.last
        self.glow.last = ""
        self._tasks[key] = f"Working… {name}".strip()
        self._show_work(self._tasks[key])

    def _moved(self, key: int, done: int, total: int) -> None:
        if key in self._tasks and total > 0:
            self._show_work(f"{self._tasks[key]} ({done} of {total})")

    def _ended(self, key: int) -> None:
        self._tasks.pop(key, None)
        if self._tasks:
            self._show_work(list(self._tasks.values())[-1])
        elif self._working is not None and isValid(self._working):
            self._working.hide()

    def _show_work(self, text: str) -> None:
        if self._working is None or not isValid(self._working) or (
                not self._working.parentWidget().isVisible()):
            self._drop(self._working)
            self._working = Notice(self._host(), "working")
        self._working.say(text)

    # -- the internet ---------------------------------------------------------

    def _connection(self, state: str) -> None:
        self._drop(self._news)
        self._news = Notice(self._host(), "lost" if state else "back")
        self._news.say(self.LOST.get(state) or "Back online.")
        news = self._news
        QTimer.singleShot(10_000 if state else 5_000, self, lambda: self._drop(news))
        self.offline_label.setText(
            {"offline": "No internet", "unreachable": "AI service not reached"}.get(state, ""))
        self.offline_label.setVisible(bool(state))

    @staticmethod
    def _drop(notice: Notice | None) -> None:
        if notice is not None and isValid(notice):
            notice.hide()
            notice.deleteLater()
