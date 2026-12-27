"""The shared pieces every page is drawn with."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QListWidget, QPushButton, QVBoxLayout, QWidget,
)

from slr_studio.ui import main_window  # noqa: E402
from slr_studio.ui.widgets import (  # noqa: E402
    SimpleTable, StopButton, mark_who, n_of, set_empty_text,
)


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


@pytest.mark.parametrize("number, noun, said", [
    (0, "record", "0 records"), (1, "record", "1 record"), (1290, "record", "1,290 records"),
    (2, "study", "2 studies"), (1, "study", "1 study"), (3, "audit entry", "3 audit entries"),
])
def test_a_count_reads_like_a_sentence(number, noun, said):
    assert n_of(number, noun) == said


def test_stop_is_seen_only_during_a_run(app):
    page = QWidget()
    stop = StopButton()
    QVBoxLayout(page).addWidget(stop)
    page.show()
    assert not stop.isVisible()
    stop.setEnabled(True)
    assert stop.isVisible()
    stop.setEnabled(False)
    assert not stop.isVisible()


def test_an_empty_list_says_so_until_it_has_something(app):
    view = QListWidget()
    set_empty_text(view, "Nothing is waiting for you")
    label = view.findChild(QWidget, "emptyText")
    assert not label.isHidden()
    view.addItem("a record")
    assert label.isHidden()
    view.clear()
    assert not label.isHidden()


def test_who_decided_is_marked(app):
    table = SimpleTable(["Reviewer"])
    table.fill([["AI screener A"], ["You"]])
    mark_who(table, ["ai", "you"])
    icons = [table.item(row, 0).icon() for row in (0, 1)]
    assert all(not icon.isNull() for icon in icons)
    assert icons[0].cacheKey() != icons[1].cacheKey()


def test_every_main_button_exists_on_its_page(app):
    """A next step that names a button no page has would emphasise nothing."""
    window = main_window.MainWindow()
    names = set(main_window._MAIN_BUTTON.values())
    found = {n for n in names for p in window.pages
             if isinstance(getattr(p, n, None), QPushButton)}
    assert found == names


def test_only_one_button_is_emphasised(app):
    window = main_window.MainWindow()
    page = next(p for p in window.pages if p.title == "Screen")
    page.emphasise("pilot_button")
    page.emphasise("run_button")
    marked = [b for b in page.findChildren(QPushButton) if b.objectName() == "primary"]
    assert marked == [page.run_button]


def test_a_table_of_thousands_of_rows_fills_at_once():
    """2,816 labels froze the Synthesise page for minutes."""
    import time

    from PySide6.QtWidgets import QApplication, QHeaderView

    from slr_studio.ui.widgets import SimpleTable

    app = QApplication.instance() or QApplication([])
    table = SimpleTable(["Label", "Role", "Construct", "Measured as", "Uses"],
                        stretch_columns=[0, 3])
    table.resize(1000, 400)
    table.show()
    started = time.monotonic()
    for _ in range(2):
        table.fill([[f"label {n}", "predictor", "Trust", "what it measured " * 4, n]
                    for n in range(3000)])
        app.processEvents()
    assert time.monotonic() - started < 10
    header = table.horizontalHeader()
    assert abs(header.length() - table.viewport().width()) <= 2  # fills the width
    assert header.sectionResizeMode(1) == QHeaderView.ResizeMode.ResizeToContents
    assert table.columnWidth(1) >= table.fontMetrics().horizontalAdvance("predictor")
    assert abs(header.length() - table.viewport().width()) <= 2
    table.deleteLater()
