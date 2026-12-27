"""One finding at a time, beside the page of the article it came from."""

from __future__ import annotations

import html

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QRadioButton, QScrollArea, QSpinBox, QSplitter,
    QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from ..extraction import ANSWERS, HandCheck
from ..extraction.engine import ExtractionError
from ..fulltext.marks import QuoteMarks, find_marks
from .scrolling import FittingScrollArea
from .widgets import n_of

__all__ = ["HandCheckDialog"]

_HELP = (
    "<ol style='margin-left:-20px'><li>Are these the two things the article links?</li>"
    "<li>Is the direction right (raises, lowers, no effect)?</li>"
    "<li>Is the significance right? With p above .05 it should say NO significant "
    "effect.</li></ol>"
)


class HandCheckDialog(QDialog):
    def __init__(self, project, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Check findings by hand")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.project = project
        self.check = HandCheck(project)
        self._items: list[dict] = []
        self._row = 0
        self._page = 1
        self._zoom = 1.5
        self._fit = True  # the page fills the width until A− or A+ is used
        self._pdf = None
        self._pdf_path = None
        self._marks = QuoteMarks()
        self._marks_page = 0
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_start())
        self.stack.addWidget(self._build_check())
        layout = QVBoxLayout(self)
        layout.addWidget(self.stack)
        self.resize(1240, 720)
        self._load()

    # -- the two screens ---------------------------------------------------

    def _build_start(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        intro = QLabel(
            "<h2>Check a random sample yourself</h2><p>The app draws studies and "
            "findings at random. You read the page of each article and say whether "
            "the finding is right. Your answers are saved with your name and the "
            "time, and give an error rate you can report.</p><p>You can stop and "
            "come back at any time. The sample is drawn once.</p>")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.reports_box = QSpinBox()
        self.reports_box.setRange(1, 200)
        self.reports_box.setValue(5)
        self.findings_box = QSpinBox()
        self.findings_box.setRange(1, 50)
        self.findings_box.setValue(5)
        form.addRow("Studies", self.reports_box)
        form.addRow("Findings from each", self.findings_box)
        layout.addLayout(form)
        self.draw_button = QPushButton("Draw the sample")
        self.draw_button.clicked.connect(self._draw)
        layout.addWidget(self.draw_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)
        return page

    def _build_check(self) -> QWidget:
        body = QWidget()
        box = QVBoxLayout(body)
        self.progress_label = QLabel()
        self.progress_label.setWordWrap(True)
        box.addWidget(self.progress_label)
        self.finding_view = QTextBrowser()
        self.finding_view.setMinimumHeight(170)
        box.addWidget(self.finding_view, 1)
        self.group = QButtonGroup(self)
        self.answer_buttons: dict[str, QRadioButton] = {}
        for key, text in ANSWERS.items():
            button = QRadioButton(text)
            self.group.addButton(button)
            self.answer_buttons[key] = button
            box.addWidget(button)
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("If it is wrong: what should it say?")
        box.addWidget(self.note_edit)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Your name")
        box.addWidget(self.name_edit)
        self.self_box = QCheckBox("I read the page myself. No AI answered for me.")
        box.addWidget(self.self_box)
        row = QHBoxLayout()
        self.back_button = QPushButton("← Back")
        self.back_button.clicked.connect(lambda: self._go(self._row - 1))
        self.save_button = QPushButton("Save and next →")
        self.save_button.setObjectName("primary")
        self.save_button.clicked.connect(self._save)
        row.addWidget(self.back_button)
        row.addWidget(self.save_button, 1)
        # Everything on the left scrolls on a small screen; Back and Save stay.
        self.left_scroll = FittingScrollArea()
        self.left_scroll.setWidget(body)
        self.left_scroll.setMinimumWidth(body.minimumSizeHint().width() + 24)
        left = QWidget()
        side_box = QVBoxLayout(left)
        side_box.setContentsMargins(0, 0, 0, 0)
        side_box.addWidget(self.left_scroll, 1)
        side_box.addLayout(row)

        right = QWidget()
        side = QVBoxLayout(right)
        tools = QHBoxLayout()
        for text, step in (("← Page", -1), ("Page →", 1)):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, s=step: self._turn(s))
            tools.addWidget(button)
        for text, factor in (("A−", 1 / 1.2), ("A+", 1.2)):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, f=factor: self._scale(f))
            tools.addWidget(button)
        self.page_label = QLabel()
        tools.addWidget(self.page_label, 1)
        self.open_button = QPushButton("Open the whole PDF")
        self.open_button.clicked.connect(self._open_pdf)
        tools.addWidget(self.open_button)
        side.addLayout(tools)
        self.page_view = QLabel()
        self.page_view.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.page_view)
        side.addWidget(self.scroll, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([430, 810])
        return splitter

    # -- moving about --------------------------------------------------------

    def _draw(self) -> None:
        try:
            self.check.draw(self.reports_box.value(), self.findings_box.value())
        except ExtractionError as exc:
            QMessageBox.warning(self, "Check by hand", str(exc))
            return
        self._load()

    def _load(self) -> None:
        self._items = self.check.items()
        self.stack.setCurrentIndex(1 if self._items else 0)
        if self._items:
            names = [i["checked_by"] for i in self._items if i["checked_by"]]
            if names:
                self.name_edit.setText(names[-1])
            todo = [n for n, i in enumerate(self._items) if not i["answer"]]
            self._go(todo[0] if todo else 0)

    def _go(self, row: int) -> None:
        if not 0 <= row < len(self._items):
            return
        self._row = row
        item = self._items[row]
        self.group.setExclusive(False)
        for key, button in self.answer_buttons.items():
            button.setChecked(key == item["answer"])
        self.group.setExclusive(True)
        self.note_edit.setText(item["note"])
        self.back_button.setEnabled(row > 0)

        def esc(value) -> str:
            return html.escape(str(value or ""))

        self.finding_view.setHtml(
            f"<p style='color:#445564'>{esc(item['title'])} ({esc(item['year'])})</p>"
            f"<p style='font-size:15px'><b>The app recorded:</b><br>{esc(item['says'])}</p>"
            f"<p><b>Statistics recorded:</b> {esc(item['statistics']) or 'none'}</p>"
            f"<p><b>Quotation, PDF page {esc(item['page'])}:</b><br>“{esc(item['quote'])}”</p>"
            f"<p><b>Ask yourself</b></p>{_HELP}")
        self._show_progress()
        self._open_document(item)
        self._marks, self._marks_page = QuoteMarks(), int(item["page"] or 1)
        if self._pdf is not None:
            self._marks_page, self._marks = find_marks(
                self._pdf, item["quote"], self._marks_page)
        self._show_page(self._marks_page)

    def _show_progress(self) -> None:
        r = self.check.result()
        text = f"<b>Finding {self._row + 1} of {r['drawn']}</b> · {r['done']} answered"
        if r["done"] == r["drawn"]:
            text += "<br><b>Finished.</b> " + html.escape(self.check.sentence())
        self.progress_label.setText(text)

    def _save(self) -> None:
        answer = next((k for k, b in self.answer_buttons.items() if b.isChecked()), "")
        if not answer:
            QMessageBox.information(self, "Check by hand", "Choose an answer first.")
            return
        if not self.self_box.isChecked():
            QMessageBox.information(
                self, "Check by hand",
                "Tick the box to confirm that you read the page yourself. The "
                "paper will say that a person made this check.")
            return
        try:
            self.check.answer(self._items[self._row]["id"], answer,
                              note=self.note_edit.text(), person=self.name_edit.text())
        except ExtractionError as exc:
            QMessageBox.information(self, "Check by hand", str(exc))
            return
        self._items = self.check.items()
        if self._row + 1 < len(self._items):
            self._go(self._row + 1)
        else:
            self._show_progress()
            r = self.check.result()
            QMessageBox.information(
                self, "Check by hand",
                self.check.sentence() or f"{n_of(r['drawn'] - r['done'], 'finding')} left "
                "to answer. Use Back to reach them.")

    # -- the article -----------------------------------------------------------

    def _open_document(self, item: dict) -> None:
        path = (self.project.root / item["stored_path"].replace("\\", "/")
                if item["stored_path"] else None)
        if path == self._pdf_path and self._pdf is not None:
            return
        self._close_document()
        if path is None or not path.exists():
            return
        try:
            import pymupdf
            self._pdf = pymupdf.open(path)
            self._pdf_path = path
        except Exception:  # a damaged file must not end the check
            self._pdf = None

    def _close_document(self) -> None:
        if self._pdf is not None:
            self._pdf.close()
        self._pdf = self._pdf_path = None

    def _show_page(self, number: int) -> None:
        if self._pdf is None:
            self.page_view.setPixmap(QPixmap())
            self.page_view.setText("The PDF of this article could not be opened.")
            self.page_label.setText("")
            return
        import pymupdf

        self._page = max(1, min(number, self._pdf.page_count))
        page = self._pdf[self._page - 1]
        if self._fit:
            room = self.scroll.viewport().width() - 8
            self._zoom = max(0.8, min(4.0, room / page.rect.width))
        item = self._items[self._row]
        marks = self._marks.boxes if self._page == self._marks_page else []
        picture = page.get_pixmap(matrix=pymupdf.Matrix(self._zoom, self._zoom), alpha=False)
        image = QImage(picture.samples, picture.width, picture.height, picture.stride,
                       QImage.Format.Format_RGB888).copy()
        if marks:
            from PySide6.QtGui import QColor, QPainter

            painter = QPainter(image)
            for box in marks:
                rect = pymupdf.Rect(box) * page.rotation_matrix
                painter.fillRect(int(rect.x0 * self._zoom), int(rect.y0 * self._zoom),
                                 int(rect.width * self._zoom), int(rect.height * self._zoom),
                                 QColor(255, 214, 0, 90))
            painter.end()
        self.page_view.setPixmap(QPixmap.fromImage(image))
        self.page_label.setText(f"PDF page {self._page} of {self._pdf.page_count}"
                                + self._say_marks(bool(marks)))
        # A passage may run into the next column, which starts higher up.
        first = pymupdf.Rect(marks[0]) * page.rotation_matrix if marks else None
        top = int(first.y0 * self._zoom) - 220 if first else 0
        # The scroll area learns the new page's height on the next pass.
        QTimer.singleShot(0, self, lambda: self.scroll.verticalScrollBar().setValue(max(0, top)))
        if self._page in (item["page"], self._marks_page):
            self.check.page_seen(item["id"])

    def _say_marks(self, here: bool) -> str:
        if here:
            return (" · quotation marked" if self._marks.exact
                    else " · closest passage marked")
        if self._marks.boxes:
            return f" · the quotation is on page {self._marks_page}"
        return " · the quotation was not found in this PDF"

    def _turn(self, step: int) -> None:
        self._show_page(self._page + step)

    def _scale(self, factor: float) -> None:
        self._fit = False
        self._zoom = max(0.8, min(4.0, self._zoom * factor))
        self._show_page(self._page)

    def _open_pdf(self) -> None:
        if self._pdf_path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._pdf_path)))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fit and self._pdf is not None:
            self._show_page(self._page)

    def done(self, code: int) -> None:
        self._close_document()
        super().done(code)
