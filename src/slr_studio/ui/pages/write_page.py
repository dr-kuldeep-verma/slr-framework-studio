"""Writing the paper: a draft of each section, for the reviewer to make theirs."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import Qt

from ...ai.client import AIClient
from ...ai.settings import load_settings, provider_from_settings
from ...writing import SECTIONS, ManuscriptEngine, WritingError, render_citations, write_manuscript
from ..dialogs import confirm_cost
from ..widgets import FlowLayout, StopButton, n_of, set_empty_text
from ..workers import Task
from .base import StagePage

__all__ = ["WritePage"]

_BY = {"ai": "drafted by the AI", "human": "edited by you", "record": "from the records"}


class WritePage(StagePage):
    title = "Write"
    subtitle = (
        "A draft of the paper from this review's own evidence, for you "
        "to rewrite"
    )

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._task: Task | None = None
        self._stop = False
        self._sections: dict[str, dict] = {}
        self._shown = ""
        self._loading = False

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self._layout.addWidget(self.status_label)

        controls = FlowLayout()
        self.all_button = QPushButton("Write the sections still missing")
        self.all_button.clicked.connect(lambda: self._write(None))
        controls.addWidget(self.all_button)
        self.one_button = QPushButton("Write this section again")
        self.one_button.clicked.connect(self._write_one)
        controls.addWidget(self.one_button)
        self.stop_button = StopButton()
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._request_stop)
        controls.addWidget(self.stop_button)
        self.save_button = QPushButton("Save my changes")
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self._save)
        controls.addWidget(self.save_button)
        self.export_button = QPushButton("Save the paper as a Word file")
        self.export_button.clicked.connect(self._export)
        controls.addWidget(self.export_button)
        self._layout.addLayout(controls)

        self.progress = QProgressBar()
        self.progress.hide()
        self._layout.addWidget(self.progress)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.section_list = QListWidget()
        self.section_list.setMaximumWidth(250)
        self.section_list.setWordWrap(True)
        self.section_list.setHorizontalScrollBarPolicy(  # its text wraps
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for section in SECTIONS:
            self.section_list.addItem(QListWidgetItem(section.title))
        self.section_list.currentRowChanged.connect(self._show)
        splitter.addWidget(self.section_list)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 0, 0, 0)
        self.problems = QLabel()
        self.problems.setWordWrap(True)
        self.problems.setObjectName("blockerLabel")
        self.problems.hide()
        right_layout.addWidget(self.problems)
        self.tabs = QTabWidget()
        self.editor = QPlainTextEdit()
        self.editor.setMinimumHeight(420)
        self.editor.setPlaceholderText("This section has not been written yet.")
        self.editor.textChanged.connect(self._edited)
        self.preview = QTextBrowser()
        set_empty_text(self.preview, "This section has not been written yet")
        self.tabs.addTab(self.editor, "Edit")
        self.tabs.addTab(self.preview, "Read")
        self.tabs.currentChanged.connect(lambda _: self._render())
        right_layout.addWidget(self.tabs, 1)
        hint = QLabel(
            "[#12] cites record 12, and becomes the author and year in the Word file. "
            "[ADD REFERENCE: …] marks a place where you need literature from outside "
            "this review.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #445564;")
        right_layout.addWidget(hint)
        splitter.addWidget(right)
        splitter.setSizes([230, 800])
        self._layout.addWidget(splitter, 1)
        self.section_list.setCurrentRow(0)

    # -- engine -----------------------------------------------------------------

    def _engine(self) -> ManuscriptEngine:
        settings = load_settings(self.project)
        client = AIClient(self.project, provider_from_settings(settings), stage="write",
                          use_cache=settings.use_cache)
        if settings.budget_usd is not None:
            client.set_budget(settings.budget_usd)
        return ManuscriptEngine(self.project, client)

    def _running(self) -> bool:
        return self._task is not None and self._task.isRunning()

    def _request_stop(self) -> None:
        self._stop = True

    def _progress(self, done: int, total: int, message: str) -> None:
        self.progress.setMaximum(max(total, 1))
        self.progress.setValue(done)
        self.progress.setFormat(f"{message}  (%p%)")

    def _write_one(self) -> None:
        row = self.section_list.currentRow()
        if row >= 0:
            self._write([SECTIONS[row].key])

    def _write(self, keys: list[str] | None) -> None:
        if self.project is None or self._running() or not self._keep_changes():
            return
        if keys and self._sections.get(keys[0], {}).get("source") == "human":
            answer = QMessageBox.question(
                self, "Replace your version?",
                "You have edited this section. Writing it again replaces your text.")
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            engine = self._engine()
            todo = engine.to_write(keys)
            if not todo:
                QMessageBox.information(
                    self, "Every section is written",
                    "Pick a section and press Write this section again to redo it.")
                return
            estimate = engine.estimate(keys)
        except WritingError as exc:
            QMessageBox.information(self, "Not yet", str(exc))
            return
        except Exception as exc:
            QMessageBox.critical(self, "Cannot write yet", str(exc))
            return
        # A section made only from the records costs nothing, so nothing to confirm.
        if (estimate.n_calls or estimate.n_cached) and not confirm_cost(
                estimate, "Draft the paper", self):
            return
        self._stop = False
        self._busy(True)
        task = Task(engine.write, keys, on_progress=self._progress,
                    should_stop=lambda: self._stop)
        task.succeeded.connect(self._done)
        task.failed.connect(lambda m: QMessageBox.critical(self, "Writing stopped", m))
        task.finished.connect(lambda: self._busy(False))
        self._task = task
        task.start()

    def _busy(self, busy: bool) -> None:
        for button in (self.all_button, self.one_button, self.export_button):
            button.setEnabled(not busy)
        self.editor.setReadOnly(busy)
        self.stop_button.setEnabled(busy)
        self.progress.setVisible(busy)
        if not busy:
            self.refresh()

    def _done(self, outcome) -> None:
        self.status_message.emit(
            f"{n_of(len(outcome.written), 'section')} written; "
            f"{n_of(outcome.n_problems, 'thing')} to check.")
        for message in outcome.messages:
            QMessageBox.warning(self, "Writing", message)
        self.refresh()
        self.data_changed.emit()

    # -- editing ------------------------------------------------------------------

    def _edited(self) -> None:
        if not self._loading:
            self.save_button.setEnabled(True)

    def _save(self) -> None:
        if self.project is None or not self._shown:
            return
        ManuscriptEngine(self.project, None).save(self._shown, self.editor.toPlainText().strip())
        self.save_button.setEnabled(False)
        self.status_message.emit("Your version is saved.")
        self.refresh()
        self.data_changed.emit()

    def _keep_changes(self) -> bool:
        """Offer to save what is typed before it would be replaced on screen."""
        if not self.save_button.isEnabled():
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self, "Save your changes?", "This section has changes that are not saved.",
            buttons.Save | buttons.Discard | buttons.Cancel)
        if answer == buttons.Cancel:
            return False
        if answer == buttons.Save:
            self._save()
        self.save_button.setEnabled(False)
        return True

    def _show(self, row: int) -> None:
        if row < 0:
            return
        key = SECTIONS[row].key
        if key != self._shown and not self._keep_changes():
            back = [s.key for s in SECTIONS].index(self._shown)
            self.section_list.blockSignals(True)
            self.section_list.setCurrentRow(back)
            self.section_list.blockSignals(False)
            return
        self._shown = key
        data = self._sections.get(key) or {}
        self._loading = True
        self.editor.setPlainText(data.get("text", ""))
        self._loading = False
        self.save_button.setEnabled(False)
        problems = data.get("problems") or []
        self.problems.setVisible(bool(problems))
        self.problems.setText("Check before you use this section:\n" + "\n".join(
            f"• {p}" for p in problems))
        self.one_button.setText(
            "Write this section again" if data else "Write this section")
        self._render()

    def _render(self) -> None:
        if self.project is None or self.tabs.currentIndex() != 1:
            return
        (text,), _ = render_citations(self.project, [self.editor.toPlainText()])
        self.preview.setMarkdown(text)

    def _export(self) -> None:
        if self.project is None or not self._keep_changes():
            return
        try:
            path = write_manuscript(self.project, self.project.exports_dir / "manuscript.docx")
        except PermissionError:
            QMessageBox.warning(self, "The file is open",
                                "Close manuscript.docx in Word, then try again.")
            return
        except Exception as exc:
            QMessageBox.critical(self, "Could not write the file", str(exc))
            return
        n = sum(len(s["problems"]) for s in self._sections.values())
        QMessageBox.information(
            self, "Paper saved",
            f"Saved in the review's exports folder as {path.name}."
            + (f"\n\n{n_of(n, 'thing')} are still marked to check in the draft." if n else ""))
        self.status_message.emit(f"Paper written to {path.name}.")

    # -- display ---------------------------------------------------------------------

    def refresh(self) -> None:
        if self.project is None:
            self._sections = {}
            self.status_label.setText("")
            return
        if self._running() or self.save_button.isEnabled():
            return  # never pull the text from under someone typing
        engine = ManuscriptEngine(self.project, None)
        self._sections = engine.sections()
        ready = engine.ready()
        for row, section in enumerate(SECTIONS):
            data = self._sections.get(section.key)
            if data is None:
                state = "not written"
            else:
                state = _BY[data["source"]]
                if data["problems"]:
                    state += f", {len(data['problems'])} to check"
            self.section_list.item(row).setText(f"{section.title}\n{state}")
        self.all_button.setEnabled(ready and len(self._sections) < len(SECTIONS))
        self.one_button.setEnabled(ready)
        self.export_button.setEnabled(bool(self._sections))
        written = len(self._sections)
        self.status_label.setText(
            f"{written} of {len(SECTIONS)} sections written. The Method section, the AI-use "
            "statement and the reference list come from the records; the AI drafts the rest "
            "from the graded evidence, and every number and citation it uses is checked."
            if ready else
            "Finish Synthesise first: the paper is written from the graded evidence.")
        self._show(self.section_list.currentRow())
