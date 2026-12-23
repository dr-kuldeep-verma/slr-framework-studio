"""The in-application assistant, and the button rows that wrap."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from slr_studio.ai import AIClient, MockProvider
from slr_studio.assistant import (
    ACTIONS,
    AssistantAnswer,
    AssistantSession,
    build_context,
)
from slr_studio.core.project import Project


@pytest.fixture
def project(tmp_path, fixtures):
    from slr_studio.importers.service import ImportService

    project = Project.create(
        tmp_path / "review", "Assistant test", actor="human:test",
        objectives="Map resident participation in tourism planning.",
    )
    ImportService(project).import_file(fixtures / "scopus_sample.ris")
    yield project
    project.close()


class FakeClient:
    """Answers with whatever it is given, and remembers what it was sent."""

    def __init__(self, reply: str = "Use the button.", actions=None):
        self.reply = reply
        self.actions = actions or []
        self.calls = []

    def ask(self, task, **kwargs):
        self.calls.append((task, kwargs))
        return SimpleNamespace(value=AssistantAnswer(reply=self.reply, actions=list(self.actions)))


class TestContext:
    def test_no_record_text_is_sent(self, project):
        context = build_context(project, current_page="Retrieve")
        titles = [r["title"] for r in project.db.query("SELECT title FROM record LIMIT 20")]
        assert titles
        for title in titles:
            if title and len(title) > 25:
                assert title not in context
        assert "Retrieve page" in context
        assert "Next step:" in context

    def test_no_project(self):
        assert "No review is open." in build_context(None)


class TestSession:
    def test_unknown_actions_are_dropped(self, project):
        client = FakeClient(actions=["next_step", "delete_everything", "go:Retrieve",
                                     "model_settings", "run_dedup"])
        answer = AssistantSession(project, client).ask("help")
        assert answer.actions == ["next_step", "go:Retrieve", "model_settings"]
        assert all(a in ACTIONS for a in answer.actions)

    def test_history_is_carried(self, project):
        client = FakeClient(reply="First answer.")
        session = AssistantSession(project, client)
        session.ask("first question")
        session.ask("second question")
        user = client.calls[-1][1]["user"]
        assert "first question" in user and "First answer." in user
        assert client.calls[-1][0] == "assistant:chat"

    def test_empty_question_refused(self, project):
        with pytest.raises(ValueError):
            AssistantSession(project, FakeClient()).ask("   ")

    def test_mock_model_answers_and_is_logged(self, project):
        client = AIClient(project, MockProvider(), stage="assistant", use_cache=False)
        answer = AssistantSession(project, client).ask("What next?")
        assert "next step" in answer.reply.lower()
        assert answer.actions and set(answer.actions) <= set(ACTIONS)
        row = project.db.query_one(
            "SELECT stage FROM ai_call ORDER BY id DESC LIMIT 1")
        assert row["stage"] == "assistant"

    def test_reported_in_the_ai_use_statement(self):
        from slr_studio.exports import methods

        source = open(methods.__file__, encoding="utf-8").read()
        assert '"assistant:chat": "an in-application help assistant' in source


qt = pytest.importorskip("PySide6", reason="the desktop interface is optional")


@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication

    yield QApplication.instance() or QApplication([])


def test_flow_layout_wraps(qt_app):
    from PySide6.QtWidgets import QPushButton, QWidget

    from slr_studio.ui.widgets import FlowLayout

    holder = QWidget()
    layout = FlowLayout(holder)
    buttons = [QPushButton(f"A rather long button label {i}") for i in range(4)]
    for b in buttons:
        layout.addWidget(b)
    holder.resize(300, layout.heightForWidth(300))
    holder.show()
    qt_app.processEvents()
    tops = {b.geometry().top() for b in buttons}
    assert len(tops) > 1  # more than one row
    assert all(b.geometry().right() <= 300 for b in buttons)
    assert layout.heightForWidth(300) > layout.heightForWidth(2000)


def test_panel_buttons_run_the_apps_own_actions(qt_app, project, monkeypatch):
    from slr_studio.ui.main_window import MainWindow

    window = MainWindow()
    window._set_project(project)
    try:
        calls = []
        retrieve = window._go_to_page("Retrieve")
        monkeypatch.setattr(retrieve, "_download_list", lambda: calls.append("list"))
        monkeypatch.setattr(window, "show_next_step", lambda: calls.append("next"))
        window.assistant.action_requested.emit("retrieval_list")
        window.assistant.action_requested.emit("next_step")
        window.assistant.action_requested.emit("go:Screen")
        assert calls == ["list", "next"]
        assert window.pages[window.nav.currentRow()].title == "Screen"
        window.toggle_assistant()
        assert not window.assistant.isHidden()
    finally:
        window.assistant.wait()
        window.close()


def test_the_section_bar_says_when_to_move_on(qt_app, tmp_path):
    from slr_studio.demo import build_demo_project
    from slr_studio.ui.main_window import MainWindow

    project = build_demo_project(tmp_path / "demo", screen=True)
    window = MainWindow()
    window._set_project(project)
    try:
        target = window._page_index(window._next.page)
        assert target > 0
        # A finished section: green, and the button goes on to the work.
        window.nav.setCurrentRow(target - 1)
        assert window.section_bar.property("state") == "done"
        assert "is complete" in window.section_label.text()
        assert window.section_next.text().startswith("Continue to")
        window._section_next_clicked()
        assert window.nav.currentRow() == target
        # The section with work left in it.
        assert window.section_bar.property("state") == "here"
        # A later section sends the reviewer back.
        window.nav.setCurrentRow(target + 1)
        assert window.section_bar.property("state") == "back"
        window._section_next_clicked()
        assert window.nav.currentRow() == target
        # Ticks beside the finished sections, plain labels unchanged.
        assert not window.nav.item(0).icon().isNull()
        assert window.nav.item(0).toolTip() == "Finished"
        assert window.nav.item(target).toolTip() == "The next step is here"
        assert window.nav.item(0).text() == "Project"
    finally:
        window.close()
        project.close()
