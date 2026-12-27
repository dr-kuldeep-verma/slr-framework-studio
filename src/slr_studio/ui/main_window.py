"""The application window: a stage navigator on the left, the stage on the right."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __app_name__, __author__, __source_url__, __version__
from ..core.project import Project, ProjectError
from .feedback import Feedback
from .scrolling import make_scrollable
from .widgets import n_of
from .pages import (
    DedupPage,
    ExportPage,
    ExtractPage,
    FrameworkPage,
    FullTextPage,
    ImportPage,
    PlaceholderPage,
    ProjectPage,
    RetrievePage,
    ScreenPage,
    SynthesisePage,
    WritePage,
)

__all__ = ["MainWindow"]

#: Stages still to be built, with what each will do. Keeping them in the
#: navigator from day one means the reviewer can see the whole path.
_FUTURE_STAGES = [
]


_NAV_ICONS: dict = {}


_TICK = "<span style='color:#0d7a24'>✓</span>"

#: The button each next step is about, by the step's headline.
_MAIN_BUTTON = {
    "Lock the protocol": "lock_button",
    "Remove duplicate records": "run_button",
    "Run the pilot": "pilot_button",
    "Screen all records": "run_button",
    "Settle the records left unclear": "settle_button",
    "Get the full texts": "lookup_button",
    "Account for the reports you could not get": "rest_button",
    "Assess the full texts against the criteria": "run_button",
    "Decide the full texts waiting for you": "accept_button",
    "Extract the included studies": "run_button",
    "Propose a codebook": "propose_button",
    "Approve the codebook": "approve_button",
    "Map the extracted labels to constructs": "map_button",
    "Harmonise the directions": "harmonise_button",
    "Find studies that share a dataset": "find_links_button",
    "Count and grade the evidence": "grade_button",
    "Run the sensitivity analyses": "sensitivity_button",
    "Propose themes": "propose_themes_button",
    "Approve the themes": "approve_theme_button",
    "Draft the propositions": "draft_button",
    "Decide the propositions": "accept_button",
    "Draw the framework": "maps_button",
    "Draft the paper": "all_button",
    "Export the review": "export_button",
}


def _nav_icon(mark: str):
    """A small tick, dot or blank for the section list (drawn, no image files)."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

    if mark in _NAV_ICONS:
        return _NAV_ICONS[mark]
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if mark == "done":
        painter.setBrush(QColor("#0d7a24"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(4, 4, 24, 24)
        pen = QPen(QColor("#ffffff"), 3.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath(QPointF(10, 16.5))
        path.lineTo(14.5, 21)
        path.lineTo(22, 11.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
    elif mark == "next":
        painter.setPen(QPen(QColor("#0064e0"), 2.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(6, 6, 20, 20)
        painter.setBrush(QColor("#0064e0"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(11, 11, 10, 10)
    painter.end()
    icon = QIcon(pixmap)
    _NAV_ICONS[mark] = icon
    return icon


class NewProjectDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New review")
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Resident participation in sustainable tourism")
        form.addRow("Review title", self.title_edit)

        folder_row = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("Choose an empty folder for this review")
        folder_row.addWidget(self.folder_edit, 1)
        button = QPushButton("Browse…")
        button.clicked.connect(self._browse)
        folder_row.addWidget(button)
        form.addRow("Project folder", folder_row)

        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("you@university.edu")
        form.addRow("Contact email", self.email_edit)
        layout.addLayout(form)

        note = QLabel(
            "The folder holds project.slr, the imported files, PDFs, figures and "
            "exports. Nothing leaves your computer except the calls you make to "
            "a language model."
        )
        note.setWordWrap(True)
        note.setObjectName("hintLabel")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        make_scrollable(self)

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose a project folder")
        if folder:
            self.folder_edit.setText(folder)

    def values(self) -> tuple[str, str, str]:
        return (
            self.folder_edit.text().strip(),
            self.title_edit.text().strip(),
            self.email_edit.text().strip(),
        )


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.project: Project | None = None
        self.setWindowTitle(__app_name__)
        self.resize(1180, 760)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.nav = QListWidget()
        self.nav.setFixedWidth(208)
        self.nav.setObjectName("nav")
        self.nav.setIconSize(QSize(18, 18))
        # Styled in theme.py. The stages are the spine of the
        # application, so how they look is not a per-window decision.
        layout.addWidget(self.nav)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # The strip above the stage says what the page is, then what it is
        # for. One label had to do both jobs and did neither: the stage name
        # was nowhere on screen except in the navigator.
        header_bar = QWidget()
        header_bar.setObjectName("headerBar")
        header_layout = QVBoxLayout(header_bar)
        header_layout.setContentsMargins(28, 16, 28, 8)
        header_layout.setSpacing(4)
        self.header_title = QLabel()
        self.header_title.setObjectName("headerTitle")
        header_layout.addWidget(self.header_title)
        self.header = QLabel()
        self.header.setObjectName("headerSubtitle")
        # A long summary wraps onto a second line rather than running off the
        # right edge: a strip that grows is better than a sentence cut in half.
        self.header.setWordWrap(True)
        header_layout.addWidget(self.header)
        right_layout.addWidget(header_bar)

        # "What do I do next?" answered on every page: the next step for this
        # review, a button that goes to its page, and how to do it.
        self.next_bar = QFrame()
        self.next_bar.setObjectName("nextStepBar")
        next_layout = QHBoxLayout(self.next_bar)
        next_layout.setContentsMargins(28, 8, 28, 8)
        self.next_label = QLabel()
        self.next_label.setObjectName("nextStepText")
        self.next_label.setWordWrap(True)
        self.next_label.setTextFormat(Qt.TextFormat.RichText)
        next_layout.addWidget(self.next_label, 1)
        self.next_how = QPushButton("Show me how")
        self.next_how.clicked.connect(self.show_next_step)
        next_layout.addWidget(self.next_how)
        self.next_go = QPushButton()
        self.next_go.clicked.connect(self._go_to_next_step)
        next_layout.addWidget(self.next_go)
        self.ask_button = QPushButton("Ask the assistant")
        self.ask_button.setToolTip("Ask how to do something, or what went wrong (Ctrl+K)")
        self.ask_button.clicked.connect(self.toggle_assistant)
        next_layout.addWidget(self.ask_button)
        self._next = None
        right_layout.addWidget(self.next_bar)

        self.stack = QStackedWidget()
        right_layout.addWidget(self.stack, 1)

        # Under every page: whether this section is finished, and a button
        # on to the next one (or back to one that still needs the reviewer).
        self.section_bar = QFrame()
        self.section_bar.setObjectName("sectionBar")
        section_layout = QHBoxLayout(self.section_bar)
        section_layout.setContentsMargins(28, 8, 28, 8)
        self.section_back = QPushButton()
        self.section_back.clicked.connect(lambda: self._step_page(-1))
        section_layout.addWidget(self.section_back)
        self.section_label = QLabel()
        self.section_label.setObjectName("sectionText")
        self.section_label.setWordWrap(True)
        self.section_label.setTextFormat(Qt.TextFormat.RichText)
        section_layout.addWidget(self.section_label, 1)
        self.section_next = QPushButton()
        self.section_next.clicked.connect(self._section_next_clicked)
        section_layout.addWidget(self.section_next)
        self._section_target = None
        right_layout.addWidget(self.section_bar)
        layout.addWidget(right, 1)
        self.setCentralWidget(central)

        # The assistant, docked on the right; hidden until asked for.
        from .assistant_panel import AssistantPanel

        self.assistant = AssistantPanel(self)
        self.assistant.action_requested.connect(self.run_assistant_action)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.assistant)
        self.assistant.hide()

        self._build_pages()
        self.nav.currentRowChanged.connect(self._change_page)
        self._build_menu()

        self.counts_label = QLabel("No project open")
        self.statusBar().addPermanentWidget(self.counts_label)
        self.statusBar().showMessage(f"{__app_name__} {__version__}")
        self.feedback = Feedback(self)
        self.nav.setCurrentRow(0)
        self._set_project(None)

    # -- construction ------------------------------------------------------

    def _build_pages(self) -> None:
        self.pages: list = [
            ProjectPage(), ImportPage(), DedupPage(), ScreenPage(),
            RetrievePage(), FullTextPage(), ExtractPage(), SynthesisePage(),
            FrameworkPage(), WritePage(), ExportPage(),
        ]
        for title, summary, stage in _FUTURE_STAGES:
            self.pages.append(PlaceholderPage(title, summary, stage))
        for page in self.pages:
            page.tidy_tabs()
            page.data_changed.connect(self._refresh_all)
            page.status_message.connect(self.statusBar().showMessage)
            self.stack.addWidget(page)
            self.nav.addItem(QListWidgetItem(page.title))

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("&File")

        new_action = QAction("&New review…", self)
        new_action.setShortcut(QKeySequence.StandardKey.New)
        new_action.triggered.connect(self.new_project)
        file_menu.addAction(new_action)

        open_action = QAction("&Open review…", self)
        open_action.setShortcut(QKeySequence.StandardKey.Open)
        open_action.triggered.connect(self.open_project)
        file_menu.addAction(open_action)

        file_menu.addSeparator()
        close_action = QAction("&Close review", self)
        close_action.triggered.connect(lambda: self._set_project(None))
        file_menu.addAction(close_action)

        quit_action = QAction("E&xit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        tools_menu = self.menuBar().addMenu("&Tools")
        model_action = QAction("&Model settings…", self)
        model_action.triggered.connect(self.model_settings)
        tools_menu.addAction(model_action)
        tools_menu.addSeparator()

        verify_action = QAction("&Verify audit trail", self)
        verify_action.triggered.connect(self.verify_audit)
        tools_menu.addAction(verify_action)

        folder_action = QAction("Open project &folder", self)
        folder_action.triggered.connect(self.open_folder)
        tools_menu.addAction(folder_action)

        tools_menu.addSeparator()
        demo_action = QAction("Build &demonstration project…", self)
        demo_action.setStatusTip(
            "A small review carried end to end with a mock model, so the "
            "stages can be looked at before any API key is entered."
        )
        demo_action.triggered.connect(self.build_demo)
        tools_menu.addAction(demo_action)

        help_menu = self.menuBar().addMenu("&Help")
        next_action = QAction("&What do I do next?", self)
        next_action.setShortcut(QKeySequence("F1"))
        next_action.triggered.connect(self.show_next_step)
        help_menu.addAction(next_action)
        assistant_action = QAction("&Ask the assistant", self)
        assistant_action.setShortcut(QKeySequence("Ctrl+K"))
        assistant_action.triggered.connect(self.toggle_assistant)
        help_menu.addAction(assistant_action)
        shortcut_action = QAction("Add shortcuts to Desktop and Start menu", self)
        shortcut_action.triggered.connect(self.add_shortcuts)
        shortcut_action.setVisible(sys.platform == "win32")
        help_menu.addAction(shortcut_action)
        about_action = QAction("&About", self)
        about_action.triggered.connect(self.about)
        help_menu.addAction(about_action)

    # -- project -----------------------------------------------------------

    def new_project(self) -> None:
        dialog = NewProjectDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        folder, title, email = dialog.values()
        if not folder or not title:
            QMessageBox.warning(
                self, "Missing details", "A review needs a title and a folder."
            )
            return
        try:
            project = Project.create(
                folder, title, actor="human:desktop", contact_email=email
            )
        except ProjectError as exc:
            QMessageBox.critical(self, "Could not create the review", str(exc))
            return
        self._set_project(project)
        self.nav.setCurrentRow(0)
        self.statusBar().showMessage(f"Created {title}")

    def open_project(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open review", "", "SLR project (project.slr);;All files (*)"
        )
        if not path:
            return
        try:
            project = Project.open(path, actor="human:desktop")
        except Exception as exc:
            QMessageBox.critical(self, "Could not open the review", str(exc))
            return
        self._set_project(project)

    def _set_project(self, project: Project | None) -> None:
        if self.project is not None and self.project is not project:
            self.assistant.wait()  # an answer still being written uses the review
            self.project.close()
        self.project = project
        self.assistant.set_project(project)
        # Every page gets the new review even if one of them fails to
        # refresh. Stopping at the first failure left the pages after it
        # holding the review just closed, and the next action on one of them
        # failed with "Cannot operate on a closed database".
        problems: list[str] = []
        for page in self.pages:
            try:
                page.set_project(project)
            except Exception as exc:
                page.project = project
                problems.append(f"{page.title}: {exc}")
                from ..errorlog import log_exception

                log_exception(exc, where=f"opening review, page {page.title}")
        if problems:
            QMessageBox.warning(
                self, "Part of the review could not be shown",
                "The review is open, but these pages could not be refreshed:\n\n"
                + "\n".join(problems),
            )
        if project is None:
            self.setWindowTitle(__app_name__)
            self.counts_label.setText("No project open")
        else:
            info = project.info()
            self.setWindowTitle(f"{info['title']} — {__app_name__}")
        self._refresh_counts()
        self._refresh_next_step()
        self._change_page(self.nav.currentRow())

    def _refresh_all(self) -> None:
        for page in self.pages:
            page.refresh()
        self._refresh_counts()
        self._refresh_next_step()

    def _refresh_next_step(self) -> None:
        from ..core.next_step import next_step

        if self.project is None:
            self._next = None
            self.next_label.setText(
                "<b>Next step:</b> open a review (File → Open review…) or "
                "start one (File → New review…)."
            )
            self.next_go.setVisible(False)
            self.next_how.setVisible(False)
            self._refresh_section_bar(None)
            return
        try:
            step = next_step(self.project)
        except Exception as exc:  # the guide must never break the window
            from ..errorlog import log_exception

            log_exception(exc, where="working out the next step")
            self.next_bar.setVisible(False)
            return
        self._next = step
        self.next_bar.setVisible(True)
        progress = f" <span style='color:#445564'>({step.progress})</span>" if step.progress else ""
        prefix = "Done:" if step.done else "Next step:"
        self.next_label.setText(f"<b>{prefix}</b> {step.headline}{progress}")
        self.next_how.setVisible(bool(step.steps or step.why))
        current = self.pages[self.nav.currentRow()].title if self.nav.currentRow() >= 0 else ""
        self.next_go.setText(f"Go to {step.page}")
        # The bar under the page already has the button that goes there.
        self.next_go.setVisible(False)
        for page in self.pages:
            page.emphasise(_MAIN_BUTTON.get(step.headline) if page.title == step.page else None)
        self._refresh_section_bar(step)

    def _page_index(self, title: str) -> int:
        for index, page in enumerate(self.pages):
            if page.title == title:
                return index
        return -1

    def _refresh_section_bar(self, step) -> None:
        """Say whether this section is done, and offer the way on.

        The next step is always the first unfinished thing in the review's
        order, so every section before its page is finished.
        """
        row = self.nav.currentRow()
        self._refresh_nav_marks(step)
        if step is None or row < 0 or self.project is None:
            self.section_bar.setVisible(False)
            return
        self.section_bar.setVisible(True)
        here = self.pages[row].title
        target = self._page_index(step.page)
        previous = self.pages[row - 1].title if row > 0 else ""
        self.section_back.setText(f"← {previous}" if previous else "")
        self.section_back.setVisible(bool(previous))

        if step.done or (target > row):
            state = "done"
            following = self.pages[row + 1].title if row + 1 < len(self.pages) else ""
            if step.done and not following:
                text = f"{_TICK} <b>The review is complete</b>"
            else:
                text = f"{_TICK} <b>{here} is complete</b>"
            goto = row + 1 if row + 1 < len(self.pages) else None
            if not step.done and target > row:
                # Skip sections with nothing to do yet straight to the work.
                goto = target
            label = f"Continue to {self.pages[goto].title} →" if goto is not None else ""
            primary = True
        elif target == row:
            state = "here"
            progress = f" ({step.progress})" if step.progress else ""
            text = f"<span style='color:#445564'>{here} is not finished{progress}</span>"
            goto = row + 1 if row + 1 < len(self.pages) else None
            label = f"Skip ahead to {self.pages[goto].title}" if goto is not None else ""
            primary = False
        else:
            state = "back"
            text = (f"<b>{step.page} still needs you</b>"
                    + (f" ({step.progress})" if step.progress else ""))
            goto = target
            label = f"← Back to {step.page}"
            primary = True
        self.section_bar.setProperty("state", state)
        self.section_bar.style().unpolish(self.section_bar)
        self.section_bar.style().polish(self.section_bar)
        self.section_label.setText(text)
        self._section_target = goto
        self.section_next.setText(label)
        self.section_next.setVisible(bool(label))
        self.section_next.setObjectName("primary" if primary else "")
        self.section_next.style().unpolish(self.section_next)
        self.section_next.style().polish(self.section_next)

    def _section_next_clicked(self) -> None:
        if self._section_target is None:
            return
        page = self.pages[self._section_target]
        self.nav.setCurrentRow(self._section_target)
        if (self._next is not None and page.title == self._next.page
                and self._next.focus and hasattr(page, "focus_on")):
            page.focus_on(self._next.focus)

    def _step_page(self, delta: int) -> None:
        row = self.nav.currentRow() + delta
        if 0 <= row < len(self.pages):
            self.nav.setCurrentRow(row)

    def _refresh_nav_marks(self, step) -> None:
        """A tick beside each finished section, a dot beside the current one."""
        target = -1 if step is None else (
            len(self.pages) if step.done else self._page_index(step.page))
        for index in range(self.nav.count()):
            item = self.nav.item(index)
            if step is None:
                mark = "blank"
            elif index < target:
                mark = "done"
            elif index == target:
                mark = "next"
            else:
                mark = "blank"
            item.setIcon(_nav_icon(mark))
            item.setToolTip({"done": "Finished", "next": "The next step is here"}.get(mark, ""))

    def _go_to_next_step(self) -> None:
        if self._next is None:
            return
        for index, page in enumerate(self.pages):
            if page.title == self._next.page:
                self.nav.setCurrentRow(index)
                if self._next.focus and hasattr(page, "focus_on"):
                    page.focus_on(self._next.focus)
                return

    def toggle_assistant(self) -> None:
        shown = not self.assistant.isVisible()
        self.assistant.setVisible(shown)
        if shown:
            self.assistant.input.setFocus()

    def run_assistant_action(self, action_id: str) -> None:
        """Do what the reviewer clicked under an answer: the app's own button."""
        if action_id.startswith("go:"):
            self._go_to_page(action_id[3:])
            return
        page_actions = {
            "run_dedup": ("Deduplicate", "_run"),
            "run_pilot": ("Screen", "_run_pilot"),
            "screen_all": ("Screen", "_run_full"),
            "settle_unclear": ("Screen", "_settle_unclear"),
            "screening_log": ("Screen", "_export"),
            "find_open_access": ("Retrieve", "_lookup"),
            "retrieval_list": ("Retrieve", "_download_list"),
        }
        if action_id in page_actions:
            title, method = page_actions[action_id]
            page = self._go_to_page(title)
            if self.project is not None and page is not None:
                getattr(page, method)()
            return
        if action_id == "next_step":
            self.show_next_step()
        elif action_id == "model_settings":
            self.model_settings()
        elif action_id == "verify_audit":
            self.verify_audit()
        elif action_id == "add_shortcuts":
            self.add_shortcuts()
        elif action_id == "open_error_log":
            self.open_error_log()

    def _go_to_page(self, title: str):
        for index, page in enumerate(self.pages):
            if page.title == title:
                self.nav.setCurrentRow(index)
                return page
        return None

    def open_error_log(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        from ..errorlog import log_path

        path = log_path()
        if not path.exists():
            QMessageBox.information(self, "Error log", "No unexpected errors have been recorded.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def add_shortcuts(self) -> None:
        """Desktop and Start-menu shortcuts that open the app with one click."""
        from .winshell import ShortcutError, create_shortcuts

        try:
            made = create_shortcuts()
        except ShortcutError as exc:
            QMessageBox.warning(self, "Could not add the shortcuts", str(exc))
            return
        QMessageBox.information(
            self, "Shortcuts added",
            "SLR Framework Studio is now on your Desktop and in the Start "
            "menu. One click opens it.\n\nTo keep it on the taskbar: start "
            "it from one of these shortcuts, then right-click its taskbar "
            "button and choose Pin to taskbar. If you pinned it before, unpin "
            "that old button first: it was the one that did nothing.\n\n"
            + "\n".join(str(p) for p in made),
        )

    def offer_shortcuts_once(self) -> None:
        """On Windows, offer the shortcuts the first time the app opens."""
        if sys.platform != "win32":
            return
        from PySide6.QtCore import QSettings

        settings = QSettings()
        if settings.value("shortcuts_offered", False, type=bool):
            return
        settings.setValue("shortcuts_offered", True)
        answer = QMessageBox.question(
            self, "Open with one click",
            "Add SLR Framework Studio to your Desktop and Start menu, so one "
            "click opens it and it can be pinned to the taskbar?\n\nYou can "
            "do this later from Help → Add shortcuts to Desktop and Start menu.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.add_shortcuts()

    def show_next_step(self) -> None:
        """The next step's instructions, in a window of their own."""
        self._refresh_next_step()
        if self._next is None:
            QMessageBox.information(
                self, "What to do next",
                "Open a review with File → Open review…, or start one with "
                "File → New review….",
            )
            return
        step = self._next
        box = QMessageBox(self)
        box.setWindowTitle("What to do next")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"<b>{step.headline}</b>" + (f" ({step.progress})" if step.progress else ""))
        body = ([step.why, ""] if step.why else []) + [
            f"{i}. {line}" for i, line in enumerate(step.steps, 1)
        ]
        body.append(f"\nThis happens on the {step.page} page.")
        box.setInformativeText("\n".join(body))
        go = box.addButton(f"Go to {step.page}", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is go:
            self._go_to_next_step()

    def _refresh_counts(self) -> None:
        if self.project is None:
            return
        counts = self.project.counts()
        self.counts_label.setText(
            f"identified {counts.get('n_identified', 0)}  ·  "
            f"duplicates removed {counts.get('n_duplicates_removed', 0)}  ·  "
            f"to screen {counts.get('n_screened', 0)}"
        )

    def _change_page(self, row: int) -> None:
        if row < 0 or row >= len(self.pages):
            return
        page = self.pages[row]
        self.stack.setCurrentIndex(row)
        if hasattr(self, "assistant"):
            self.assistant.set_page(page.title)
        self.header_title.setText(page.title)
        self.header.setText(page.subtitle)
        self.header.setVisible(bool(page.subtitle))
        page.refresh()
        page.scroll_to_top()
        if hasattr(self, "next_bar"):
            self._refresh_next_step()

    # -- tools -------------------------------------------------------------

    def model_settings(self) -> None:
        if self.project is None:
            QMessageBox.information(
                self, "No review open",
                "The model is chosen per review, so that reopening a finished "
                "review shows what it was actually screened with. Open or "
                "create one first.",
            )
            return
        from ..ai.settings import load_settings, save_settings
        from .dialogs import ModelSettingsDialog

        dialog = ModelSettingsDialog(load_settings(self.project), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        save_settings(self.project, dialog.values(), actor="human:desktop")
        self.assistant.model_changed()
        self.statusBar().showMessage("Model settings saved.")
        self._refresh_all()

    def verify_audit(self) -> None:
        if self.project is None:
            return
        breaks = self.project.audit.verify()
        protocol_problems = self.project.protocol.verify()
        if not breaks and not protocol_problems:
            n = len(self.project.audit.entries())
            QMessageBox.information(
                self,
                "Audit trail intact",
                f"All {n} entries verify against the hash chain, and every "
                "locked protocol version matches its stored hash. Nothing has "
                "been altered or removed since it was written.",
            )
        elif not breaks:
            QMessageBox.critical(
                self, "Protocol altered", "\n".join(protocol_problems)
            )
        else:
            detail = "\n".join(f"entry {b.entry_id}: {b.reason}" for b in breaks[:10])
            QMessageBox.critical(
                self,
                "Audit trail broken",
                f"{n_of(len(breaks), 'problem')} found.\n\n{detail}",
            )

    def open_folder(self) -> None:
        if self.project is None:
            return
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self.project.root))))

    def build_demo(self) -> None:
        """Build the bundled demonstration project and open it.

        Somebody opening this application for the first time has no corpus
        and no API key, and an empty window with a dozen stages that all say
        they need a project tells them nothing. This builds a small review
        end to end against a mock model so the stages can be clicked
        through, and says plainly that none of it is a finding.
        """
        from PySide6.QtWidgets import QApplication, QFileDialog

        folder = QFileDialog.getExistingDirectory(
            self, "Choose an empty folder for the demonstration project"
        )
        if not folder:
            return
        target = Path(folder)
        if any(target.iterdir()):
            QMessageBox.warning(
                self,
                "Choose an empty folder",
                f"{target} is not empty. Choose an empty folder: the "
                "demonstration will not be written over anything you have.",
            )
            return

        if (
            QMessageBox.question(
                self,
                "Build the demonstration project",
                "This builds a small review from two sample RIS files and "
                "three generated PDFs, carried all the way to the "
                "framework. It uses a mock model, so it needs no API key and "
                "costs nothing, and it takes a minute or so.\n\n"
                "Nothing in it is a finding about anything.",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return

        from ..demo import build_demo_project

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            project = build_demo_project(target, framework=True)
        except Exception as exc:  # pragma: no cover - surfaced to the user
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(
                self, "The demonstration could not be built", str(exc)
            )
            return
        finally:
            QApplication.restoreOverrideCursor()

        self._set_project(project)
        self.statusBar().showMessage(
            "Demonstration project built. Nothing in it is a finding."
        )

    def about(self) -> None:
        # This dialog is the application's "Appropriate Legal Notices" in the
        # sense of section 5(d) of the AGPL: an interactive program has to
        # offer a prominent, convenient place showing the copyright, the
        # absence of warranty, that the work may be conveyed under this
        # licence, and how to read it. A Help menu item is what the licence
        # names as meeting that.
        QMessageBox.about(
            self,
            f"About {__app_name__}",
            f"<b>{__app_name__}</b> {__version__}<br><br>"
            "A PRISMA 2020 review workbench. AI makes the first pass at every "
            "stage; a human confirms or overrides each decision before it "
            "counts, and every decision of either kind is written to an "
            "append-only audit trail.<br><br>"
            "Your data stays on this computer apart from the calls you choose "
            "to make to a language model.<br><br>"
            "<hr>"
            f"Copyright © 2026 {__author__}<br><br>"
            "This program is free software: you may redistribute it and/or "
            "modify it under the terms of the GNU Affero General Public "
            "License as published by the Free Software Foundation, either "
            "version 3 of the licence, or (at your option) any later "
            "version.<br><br>"
            "It is distributed in the hope that it will be useful, but "
            "<b>with no warranty</b>; without even the implied warranty of "
            "merchantability or fitness for a particular purpose. See the "
            "GNU Affero General Public License for more detail.<br><br>"
            "The full licence is in the <code>LICENSE</code> file beside "
            "this program, and at "
            "<a href='https://www.gnu.org/licenses/'>gnu.org/licenses</a>. "
            "The source code is at "
            f"<a href='{__source_url__}'>{__source_url__}</a>.",
        )

    def closeEvent(self, event) -> None:  # noqa: N802
        self.assistant.wait()
        self.feedback.connection.stop()
        if self.project is not None:
            self.project.close()
        super().closeEvent(event)
