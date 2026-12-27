"""Small reusable widgets."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QFont
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

__all__ = [
    "DropArea", "SimpleTable", "StopButton", "hint_label", "mark_who", "n_of", "quiet",
    "section_label", "set_empty_text", "text_area",
]


def n_of(number, noun: str) -> str:
    """"1 record", "2 records", "3 studies": a count the way a person writes it."""
    if number == 1:
        return f"1 {noun}"
    if noun.endswith("y") and noun[-2:-1] not in "aeiou":
        noun = noun[:-1] + "ie"
    shown = f"{number:,}" if isinstance(number, int) else f"{number}"
    return f"{shown} {noun}s"


def quiet(*buttons: QPushButton) -> None:
    """Draw buttons that are used now and then without a border."""
    for button in buttons:
        button.setProperty("quiet", True)


class StopButton(QPushButton):
    """There only while something is running to stop.

    Pages enable it when a run starts and disable it when the run ends;
    being seen follows from that.
    """

    def __init__(self) -> None:
        super().__init__("Stop")
        self.setEnabled(False)
        self.hide()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange and self.parent() is not None:
            self.setVisible(self.isEnabled())


class _EmptyText(QLabel):
    """A line near the top of a list while the list has nothing in it."""

    def __init__(self, view, text: str) -> None:
        super().__init__(text, view.viewport())
        self._view = view
        self.setObjectName("emptyText")
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.setWordWrap(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        model = view.model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset):
            signal.connect(self._sync)
        view.viewport().installEventFilter(self)
        self._sync()

    def _sync(self, *_args) -> None:
        self.setGeometry(self._view.viewport().rect().adjusted(12, 24, -12, -4))
        self.setVisible(self._view.model().rowCount() == 0)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize:
            self._sync()
        return False


def set_empty_text(view, text: str) -> None:
    """Say what an empty panel is waiting for, instead of showing a blank box."""
    if hasattr(view, "setPlaceholderText"):
        view.setPlaceholderText(text)
    else:
        _EmptyText(view, text)


_WHO_ICONS: dict = {}


def _who_icon(who: str):
    """A person for the reviewer, a small processor for the AI."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

    if who in _WHO_ICONS:
        return _WHO_ICONS[who]
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if who == "you":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#0a1317"))
        painter.drawEllipse(QRectF(10.5, 4, 11, 11))
        body = QPainterPath()
        body.moveTo(5, 28)
        body.cubicTo(5, 14.5, 27, 14.5, 27, 28)
        body.closeSubpath()
        painter.drawPath(body)
    else:
        painter.setPen(QPen(QColor("#445564"), 2.4))
        painter.drawRoundedRect(QRectF(8, 8, 16, 16), 3, 3)
        for at in (12.5, 19.5):
            for line in ((at, 3.5, at, 8), (at, 24, at, 28.5), (3.5, at, 8, at),
                         (24, at, 28.5, at)):
                painter.drawLine(QPointF(line[0], line[1]), QPointF(line[2], line[3]))
    painter.end()
    icon = QIcon(pixmap)
    _WHO_ICONS[who] = icon
    return icon


def mark_who(table: QTableWidget, who: list[str], column: int = 0) -> None:
    """Show who made each decision, "ai" or "you", the same way everywhere."""
    for row, value in enumerate(who):
        item = table.item(row, column)
        if item is not None:
            item.setIcon(_who_icon(value))


def section_label(text: str) -> QLabel:
    """A heading inside a page.

    The font is set here as well as in the stylesheet, so that a page still
    reads as headings and body text when it is built without the
    application stylesheet installed -- in a test, or in a dialog.
    """
    label = QLabel(text)
    label.setObjectName("sectionLabel")
    font = label.font()
    font.setPointSizeF(font.pointSizeF() + 1.5)
    font.setWeight(QFont.Weight.DemiBold)
    label.setFont(font)
    return label


def hint_label(text: str) -> QLabel:
    """Explanatory prose under a heading or beside a control.

    Word-wrapped, because every one of these is a sentence rather than a
    caption, and coloured by the stylesheet rather than here, so that the
    whole application has one grey rather than eleven.
    """
    label = QLabel(text)
    label.setObjectName("hintLabel")
    label.setWordWrap(True)
    return label


def text_area(placeholder: str = "", *, lines: int = 4) -> QPlainTextEdit:
    """A multi-line box that always shows at least *lines* lines.

    The height is measured from the font rather than written as a number of
    pixels. A fixed 80px was three lines on the machine this was written on
    and one clipped line on a Windows laptop at 150% scaling, where the
    reviewer's objectives were cut through the middle of their own letters.

    It also needs a *minimum*, not just a maximum. With only a maximum, a
    vertical layout with more content than room shrinks whichever children
    will let it, and a scrollable box will let it all the way down to the
    height of its own frame.
    """
    box = QPlainTextEdit()
    box.setPlaceholderText(placeholder)
    metrics = box.fontMetrics()
    # Frame, the document's own margins, and a little air so the text is not
    # against the border.
    chrome = 2 * box.frameWidth() + 16
    height = metrics.lineSpacing() * lines + chrome
    # Minimum and maximum together, which is to say a fixed height. Given
    # room to grow, a QPlainTextEdit's size hint takes all of it: three of
    # these on one form turned a page of fields into a page of empty boxes.
    # Longer text scrolls inside the box.
    box.setMinimumHeight(height)
    box.setMaximumHeight(height)
    box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    box.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    box.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    return box


class DropArea(QFrame):
    """A dashed panel that accepts dropped files, with a button as a fallback.

    Drag and drop is the fast path; the button matters because not every
    reviewer is comfortable dragging, and because screen readers reach it.
    """

    files_dropped = Signal(list)

    def __init__(
        self,
        prompt: str = "Drop export files here",
        suffixes: Iterable[str] = (),
        file_filter: str = "All files (*)",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._suffixes = {s.casefold() for s in suffixes}
        self._filter = file_filter
        self.setAcceptDrops(True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumHeight(112)
        self.setObjectName("dropArea")
        self._set_active(False)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label = QLabel(prompt)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.label)

        row = QHBoxLayout()
        row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.browse_button = QPushButton("Choose files…")
        self.browse_button.clicked.connect(self._browse)
        row.addWidget(self.browse_button)
        layout.addLayout(row)

    def _set_active(self, active: bool) -> None:
        colour = "#0064e0" if active else "#a4b0bc"
        background = "#e3f0ff" if active else "transparent"
        self.setStyleSheet(
            f"#dropArea {{ border: 2px dashed {colour}; border-radius: 8px; "
            f"background: {background}; }}"
        )

    def _accepted(self, paths: list[str]) -> list[str]:
        if not self._suffixes:
            return paths
        return [p for p in paths if Path(p).suffix.casefold() in self._suffixes]

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if self._accepted(paths):
                self._set_active(True)
                event.acceptProposedAction()
                return
        event.ignore()

    def dragLeaveEvent(self, event: object) -> None:  # noqa: N802
        self._set_active(False)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._set_active(False)
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        expanded: list[str] = []
        for path in paths:
            p = Path(path)
            # Dropping a folder of exports should work as well as dropping files.
            if p.is_dir():
                expanded.extend(str(child) for child in sorted(p.iterdir()) if child.is_file())
            else:
                expanded.append(path)
        accepted = self._accepted(expanded)
        if accepted:
            self.files_dropped.emit(accepted)
            event.acceptProposedAction()

    def _browse(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose files", "", self._filter)
        if paths:
            self.files_dropped.emit(list(paths))


class SimpleTable(QTableWidget):
    """A read-only table that sizes its columns sensibly."""

    def __init__(
        self,
        headers: list[str],
        parent: QWidget | None = None,
        *,
        stretch_columns: list[int] | None = None,
        wrap: bool = False,
    ) -> None:
        super().__init__(0, len(headers), parent)
        self._fit_rows = 0
        #: Prose cells (a reason, a quotation) shown whole over several lines
        #: rather than cut off with "...".
        self._wrap = wrap
        if wrap:
            self.setWordWrap(True)
            self.setTextElideMode(Qt.TextElideMode.ElideNone)
            self.horizontalHeader().sectionResized.connect(
                lambda *args: self.resizeRowsToContents()
            )
        self.setHorizontalHeaderLabels(headers)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.setShowGrid(False)
        self.setIconSize(QSize(16, 16))
        self.verticalHeader().setVisible(False)
        header = self.horizontalHeader()
        # A heading starts where the words under it start.
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setHighlightSections(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        # Columns of prose share the leftover width, but never shrink below
        # what can be read: then the table scrolls sideways instead.
        self._prose: list[int] = []
        self._wanted: dict[int, int] = {}
        self._sharing = False
        if len(headers) > 1:
            for index in stretch_columns if stretch_columns is not None else [0]:
                if 0 <= index < len(headers):
                    header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
                    self._prose.append(index)

    #: A prose column is given room for its text between these widths.
    _PROSE = (120, 320)

    def _measure_prose(self) -> None:
        low, high = self._PROSE
        self._wanted = {
            c: max(low, min(220 if self._wrap else high, self.sizeHintForColumn(c)),
                   self.horizontalHeader().sectionSizeHint(c))
            for c in self._prose}

    def _share_width(self) -> None:
        columns = [c for c in self._prose if not self.isColumnHidden(c)]
        if not columns or self._sharing:
            return
        if not self._wanted:
            self._measure_prose()
        self._sharing = True
        try:
            left = self.viewport().width() - sum(
                self.columnWidth(c) for c in range(self.columnCount())
                if c not in columns and not self.isColumnHidden(c))
            # The widest needs first; what they leave is split evenly.
            todo = sorted(columns, key=lambda c: -self._wanted[c])
            while todo:
                column = todo.pop(0)
                width = max(self._wanted[column], left // (len(todo) + 1))
                self.setColumnWidth(column, width)
                left -= width
        finally:
            self._sharing = False
        if self._fit_rows:
            self._resize_to_rows()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._share_width()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._share_width()

    def fill(self, rows: list[list[object]]) -> None:
        # A column that fits its contents measures every row again after each
        # cell set. With the 2,800 labels of a real review that froze the
        # window for minutes, so the columns hold still until all is in.
        header = self.horizontalHeader()
        modes = [header.sectionResizeMode(c) for c in range(self.columnCount())]
        self.setUpdatesEnabled(False)
        header.blockSignals(True)
        for column in range(self.columnCount()):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        try:
            self._put(rows)
        finally:
            # The table follows its header by signal, so it must hear this part.
            header.blockSignals(False)
            for column, mode in enumerate(modes):
                header.setSectionResizeMode(column, mode)
            self.setUpdatesEnabled(True)
        self._measure_prose()
        self._share_width()
        if self._wrap:
            self.resizeRowsToContents()
        if self._fit_rows:
            self._resize_to_rows()

    def _put(self, rows: list[list[object]]) -> None:
        self.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                item = QTableWidgetItem("" if value is None else str(value))
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    item.setTextAlignment(right)
                    if r == 0 and self.horizontalHeaderItem(c) is not None:
                        self.horizontalHeaderItem(c).setTextAlignment(right)
                if self._wrap:
                    item.setToolTip(item.text())
                self.setItem(r, c, item)

    def fit_to_rows(self, max_rows: int) -> None:
        """Grow with the data up to *max_rows*, then scroll.

        A table pinned to a fixed height wastes space when it holds two rows
        and hides data when it holds twenty.
        """
        self._fit_rows = max_rows
        self._resize_to_rows()

    def _resize_to_rows(self) -> None:
        shown = min(self.rowCount(), self._fit_rows) or 1
        height = self.horizontalHeader().height() + 2 * self.frameWidth() + 2
        for row in range(shown):
            height += self.rowHeight(row) or 24
        if self.rowCount() > self._fit_rows:
            height += 2
        if self.horizontalHeader().length() > self.viewport().width():
            height += self.horizontalScrollBar().sizeHint().height()  # not over a row
        if height == self.minimumHeight() == self.maximumHeight():
            return
        self.setMinimumHeight(height)
        self.setMaximumHeight(height)


class FlowLayout(QLayout):
    """A row of buttons that wraps onto the next line when it runs out of room.

    A plain horizontal row pushed its last buttons past the window's edge on
    a narrow or scaled-up laptop screen, or with the assistant panel open:
    "Download the list (Excel)…" was there but could not be seen. Accepts
    the calls a QHBoxLayout row uses; a stretch or spacing simply adds a gap.
    """

    def __init__(self, parent=None, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    # the QHBoxLayout calls the pages use
    def addStretch(self, stretch: int = 0) -> None:  # noqa: N802 - Qt's name
        self.addSpacing(self._spacing * 2)

    def addSpacing(self, size: int) -> None:  # noqa: N802 - Qt's name
        from PySide6.QtWidgets import QSpacerItem, QSizePolicy

        self.addItem(QSpacerItem(size, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum))

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _arrange(self, rect, *, apply: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, line_height = area.x(), area.y(), 0
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            hint = item.sizeHint()
            if x + hint.width() > area.right() + 1 and line_height > 0:
                x = area.x()
                y += line_height + self._spacing
                line_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()
