"""The assistant's chat panel, docked on the right of the main window."""

from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDockWidget,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

__all__ = ["AssistantPanel"]

STARTERS = [
    "What do I do next?",
    "Why did my last run stop?",
    "How do I get the full texts?",
]


class AssistantPanel(QDockWidget):
    """Ask questions; click the actions the assistant offers."""

    #: An action id the reviewer clicked under an answer.
    action_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Assistant", parent)
        self.setObjectName("assistantDock")
        self.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        self.setMinimumWidth(340)
        self.project = None
        self.session = None
        self._task = None
        self._page = ""

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(10, 8, 10, 10)
        self.privacy = QLabel()
        self.privacy.setWordWrap(True)
        self.privacy.setStyleSheet("color: #445564;")
        layout.addWidget(self.privacy)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.transcript = QWidget()
        self.transcript.setObjectName("assistantTranscript")
        # Its own plain background: without one, the blank space under the
        # messages took the colour of the last answer box.
        self.transcript.setStyleSheet("QWidget#assistantTranscript { background: #ffffff; }")
        self.scroll.viewport().setObjectName("assistantViewport")
        self.scroll.viewport().setStyleSheet(
            "QWidget#assistantViewport { background: #ffffff; }")
        self.transcript_layout = QVBoxLayout(self.transcript)
        self.transcript_layout.setContentsMargins(0, 0, 0, 0)
        self.transcript_layout.addStretch(1)
        self.scroll.setWidget(self.transcript)
        layout.addWidget(self.scroll, 1)

        self.starters = QWidget()
        starter_layout = QVBoxLayout(self.starters)
        starter_layout.setContentsMargins(0, 0, 0, 0)
        for text in STARTERS:
            button = QPushButton(text)
            button.setStyleSheet("text-align: left;")
            button.clicked.connect(lambda _=False, t=text: self.ask(t))
            starter_layout.addWidget(button)
        layout.addWidget(self.starters)

        row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText("Ask how to do something, or what went wrong…")
        self.input.returnPressed.connect(self._send)
        row.addWidget(self.input, 1)
        self.send_button = QPushButton("Ask")
        self.send_button.clicked.connect(self._send)
        row.addWidget(self.send_button)
        layout.addLayout(row)
        self.setWidget(body)
        self._describe_privacy()

    # -- review and page -----------------------------------------------------

    def set_project(self, project) -> None:
        if project is not self.project:
            self.session = None
            self._clear()
        self.project = project
        self._describe_privacy()
        enabled = project is not None
        self.input.setEnabled(enabled)
        self.send_button.setEnabled(enabled)
        self.starters.setEnabled(enabled)
        if not enabled:
            self._bubble("assistant", "Open a review (File → Open review…) to ask about it.")

    def set_page(self, title: str) -> None:
        self._page = title

    def _describe_privacy(self) -> None:
        if self.project is None:
            self.privacy.setText("The assistant answers questions about the open review.")
            return
        from ..ai.settings import load_settings

        try:
            settings = load_settings(self.project)
            where = (
                "runs on this computer; nothing leaves it"
                if settings.provider == "ollama" or settings.offline
                else f"uses {settings.resolved_model() or settings.provider}; your question "
                     "and a summary of this review's progress are sent, never your "
                     "records or abstracts"
            )
        except Exception:
            where = "uses the model chosen in Model settings"
        self.privacy.setText(
            f"The assistant {where}. Each message is one logged AI call. It "
            "offers actions; nothing runs until you click."
        )

    # -- conversation --------------------------------------------------------

    def _clear(self) -> None:
        while self.transcript_layout.count() > 1:
            item = self.transcript_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()

    def _bubble(self, who: str, text: str, actions: list[str] | None = None,
                error: bool = False) -> QFrame:
        from ..assistant import ACTIONS

        frame = QFrame()
        frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        frame.setObjectName("assistantBubble" if who == "assistant" else "reviewerBubble")
        colour = "#fbe7ea" if error else ("#e3f0ff" if who == "assistant" else "#f3f6f7")
        frame.setStyleSheet(
            f"QFrame#{frame.objectName()} {{ background: {colour}; border-radius: 8px; }}"
        )
        inner = QVBoxLayout(frame)
        inner.setContentsMargins(10, 8, 10, 8)
        label = QLabel()
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        speaker = "You" if who == "reviewer" else "Assistant"
        label.setText(f"<b>{speaker}</b><br>" + escape(text).replace("\n", "<br>"))
        inner.addWidget(label)
        for action_id in actions or []:
            action = ACTIONS.get(action_id)
            if action is None:
                continue
            button = QPushButton(action.label)
            button.setProperty("actionId", action_id)
            button.clicked.connect(lambda _=False, a=action_id: self.action_requested.emit(a))
            inner.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        self.transcript_layout.insertWidget(self.transcript_layout.count() - 1, frame)
        self.scroll.verticalScrollBar().rangeChanged.connect(self._to_bottom)
        return frame

    def _remove(self, frame: QFrame) -> None:
        """Take a message box away now, not whenever Qt next deletes things."""
        frame.hide()
        self.transcript_layout.removeWidget(frame)
        frame.deleteLater()

    def _to_bottom(self, *_args) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        try:
            bar.rangeChanged.disconnect(self._to_bottom)
        except (RuntimeError, TypeError):
            pass

    def _send(self) -> None:
        self.ask(self.input.text())

    def ask(self, question: str) -> None:
        question = question.strip()
        if not question or self.project is None:
            return
        if self._task is not None and self._task.isRunning():
            return
        self.input.clear()
        self.starters.setVisible(False)
        self._bubble("reviewer", question)
        thinking = self._bubble("assistant", "Thinking…")
        try:
            session = self._session()
        except Exception as exc:
            self._remove(thinking)
            self._bubble("assistant", f"The assistant cannot start: {exc}",
                         ["model_settings"], error=True)
            return
        from .workers import Task

        self.send_button.setEnabled(False)
        task = Task(session.ask, question, current_page=self._page)
        task.label = "Asking the assistant"

        def done(answer) -> None:
            self._remove(thinking)
            self.send_button.setEnabled(True)
            self._bubble("assistant", answer.reply, answer.actions)

        def failed(message: str) -> None:
            self._remove(thinking)
            self.send_button.setEnabled(True)
            self._bubble(
                "assistant",
                f"The model could not answer: {message}\n\nCheck Tools → Model "
                "settings, or try again in a moment.",
                ["model_settings"], error=True,
            )

        task.succeeded.connect(done)
        task.failed.connect(failed)
        self._task = task
        task.start()

    def _session(self):
        if self.session is None:
            from ..ai.client import AIClient
            from ..ai.settings import load_settings, provider_from_settings
            from ..assistant import AssistantSession

            settings = load_settings(self.project)
            client = AIClient(self.project, provider_from_settings(settings),
                              stage="assistant", use_cache=False)
            self.session = AssistantSession(self.project, client)
        return self.session

    def model_changed(self) -> None:
        """Model settings changed: the next message uses the new model."""
        self.session = None
        self._describe_privacy()

    def wait(self) -> None:
        if self._task is not None and self._task.isRunning():
            self._task.wait(5000)
