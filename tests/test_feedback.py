"""The window says when a button works and when the internet goes."""

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtNetwork import QNetworkInformation  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMainWindow, QPushButton  # noqa: E402

from slr_studio.ai import connection  # noqa: E402
from slr_studio.ai.base import ConnectionLostError  # noqa: E402
from slr_studio.ai.client import AIClient  # noqa: E402
from slr_studio.ui.feedback import Feedback  # noqa: E402
from slr_studio.ui.workers import Task  # noqa: E402


@pytest.fixture
def shell():
    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    window.button = QPushButton("Map labels…")
    window.setCentralWidget(window.button)
    window.resize(700, 300)
    feedback = Feedback(window)
    window.show()
    yield app, window, feedback
    feedback.connection.stop()
    connection.reached = True
    window.close()


def test_a_pressed_button_lights_up_and_goes_out(shell):
    _app, window, _feedback = shell
    QTest.mouseClick(window.button, Qt.MouseButton.LeftButton)
    assert window.button.property("lit") is True
    QTest.qWait(500)
    assert window.button.property("lit") is False


def test_running_work_is_shown_until_it_ends(shell):
    _app, window, feedback = shell
    import threading

    gate = threading.Event()
    task = Task(lambda on_progress: (on_progress(3, 9, ""), gate.wait(5)),
                on_progress=lambda *a: None)
    window.button.clicked.connect(lambda: task.start())
    QTest.mouseClick(window.button, Qt.MouseButton.LeftButton)
    QTest.qWait(100)
    assert feedback._working.isVisible()
    assert feedback._working.label.text() == "Working… Map labels (3 of 9)"
    gate.set()
    task.wait()
    QTest.qWait(100)
    assert not feedback._working.isVisible()


def test_work_that_fails_also_clears_the_notice(shell):
    _app, _window, feedback = shell

    def broken():
        raise ValueError("no")

    task = Task(broken)
    task.start()
    task.wait()
    QTest.qWait(100)
    assert not feedback._working.isVisible()


def test_a_lost_and_a_restored_connection_are_each_said_once(shell):
    _app, _window, feedback = shell
    said = []
    feedback.connection.changed.connect(said.append)
    reach = QNetworkInformation.Reachability
    for value in (reach.Online, reach.Disconnected, reach.Local, reach.Online, reach.Online):
        feedback.connection._on_system(value)
    assert said == ["offline", ""]
    assert "Back online" in feedback._news.label.text()
    assert feedback.offline_label.isHidden()


def test_calls_that_stop_getting_through_are_said(shell):
    _app, _window, feedback = shell
    said = []
    feedback.connection.changed.connect(said.append)

    class Flaky:
        n = 0

        def complete(self, **_kw):
            self.n += 1
            if self.n < 3:
                raise ConnectionLostError("gone")
            return "answer"

    client = AIClient.__new__(AIClient)
    client.provider, client.temperature, client._sleep = Flaky(), 0.0, lambda _s: None
    assert client._complete_when_online("s", "p", 10) == "answer"
    QTest.qWait(50)
    assert said == ["unreachable", ""]
