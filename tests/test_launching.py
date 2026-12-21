"""Starting the application: one copy, a relaunchable window, shortcuts."""

from __future__ import annotations

import sys
import uuid

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from slr_studio.ui import winshell  # noqa: E402
from slr_studio.ui.single_instance import SingleInstance  # noqa: E402


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_a_second_start_finds_the_first_and_brings_it_forward(app):
    name = "slr-test-" + uuid.uuid4().hex[:8]
    first = SingleInstance(name)
    assert first.another_is_running() is False
    window = QWidget()
    first.bring_forward_on_request(window)

    second = SingleInstance(name)
    assert second.another_is_running() is True
    for _ in range(50):
        app.processEvents()
        if window.isVisible():
            break
    assert window.isVisible()
    first.server.close()


def test_a_socket_left_by_a_crashed_copy_does_not_block_starting(app):
    name = "slr-test-" + uuid.uuid4().hex[:8]
    stale = SingleInstance(name)
    stale.another_is_running()
    stale.server.close()  # the copy is gone
    assert SingleInstance(name).another_is_running() is False


def test_the_launch_command_starts_this_copy_without_a_console(monkeypatch, tmp_path):
    python = tmp_path / "python.exe"
    pythonw = tmp_path / "pythonw.exe"
    python.write_text("")
    pythonw.write_text("")
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.delattr(sys, "frozen", raising=False)
    program, arguments = winshell.launch_command()
    assert program == str(pythonw) and arguments == "-m slr_studio.app"

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "SLRFrameworkStudio.exe"))
    assert winshell.launch_command() == (str(tmp_path / "SLRFrameworkStudio.exe"), "")


def test_the_icon_for_windows_is_bundled():
    assert winshell.icon_file().endswith("app.ico")


@pytest.mark.skipif(sys.platform == "win32", reason="checks the non-Windows path")
def test_off_windows_nothing_is_attempted():
    assert winshell.set_window_relaunch(0) is False
    with pytest.raises(winshell.ShortcutError):
        winshell.create_shortcuts()
