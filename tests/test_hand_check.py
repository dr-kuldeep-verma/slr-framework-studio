"""A person checking a random sample of findings against the articles."""

import pytest

from slr_studio.extraction import HandCheck, describe_finding
from slr_studio.extraction.engine import ExtractionError

from test_extraction import engine_for, included  # noqa: F401  (fixture)


@pytest.fixture
def project(included):  # noqa: F811
    engine_for(included).run(actor="human:test")
    return included


@pytest.fixture
def qt_app():
    widgets = pytest.importorskip("PySide6.QtWidgets")
    yield widgets.QApplication.instance() or widgets.QApplication([])


def test_the_sample_is_random_reproducible_and_drawn_once(project):
    check = HandCheck(project)
    n = check.draw(2, 3)
    items = check.items()
    assert n == len(items) and len({i["record_id"] for i in items}) <= 2
    with pytest.raises(ExtractionError, match="already"):
        check.draw(2, 3)
    first = [i["relationship_id"] for i in items]
    project.db.execute("DELETE FROM hand_check")
    check.draw(2, 3)
    assert [i["relationship_id"] for i in check.items()] == first


def test_an_answer_needs_a_name_and_a_wrong_one_needs_a_reason(project):
    check = HandCheck(project)
    check.draw(1, 1)
    item = check.items()[0]["id"]
    with pytest.raises(ExtractionError, match="name"):
        check.answer(item, "correct", person=" ")
    with pytest.raises(ExtractionError, match="should say"):
        check.answer(item, "wrong_direction", person="K. Verma")


def test_the_result_leaves_out_what_could_not_be_judged(project):
    check = HandCheck(project)
    check.draw(5, 5)
    items = check.items()
    assert len(items) >= 3
    assert check.sentence() == ""
    before = [tuple(r) for r in project.db.query("SELECT id, direction FROM relationship")]
    check.answer(items[0]["id"], "wrong_direction", note="no effect", person="K. Verma")
    check.answer(items[1]["id"], "cannot_tell", person="K. Verma")
    for item in items[2:]:
        check.answer(item["id"], "correct", person="K. Verma")
    r = check.result()
    assert (r["wrong"], r["cannot_tell"], r["judged"]) == (1, 1, len(items) - 1)
    assert r["low"] < r["rate"] < r["high"]
    assert check.sentence().startswith("K. Verma compared")
    # checking never changes a finding
    assert before == [tuple(r) for r in project.db.query("SELECT id, direction FROM relationship")]


def test_a_null_finding_reads_as_one():
    said = describe_finding({"predictor_label": "Trust", "outcome_label": "Use",
                             "direction": "none", "relationship_type": "association"})
    assert said == "“Trust” has NO significant effect on “Use”"


def test_the_window_saves_an_answer(project, qt_app, monkeypatch):
    from slr_studio.ui import hand_check_dialog
    from slr_studio.ui.hand_check_dialog import HandCheckDialog

    # The study drawn may have a single finding; the last answer opens a message.
    monkeypatch.setattr(hand_check_dialog.QMessageBox, "information", lambda *a: None)

    HandCheck(project).draw(1, 2)
    dialog = HandCheckDialog(project)
    assert dialog.stack.currentIndex() == 1
    dialog.answer_buttons["correct"].setChecked(True)
    dialog.name_edit.setText("K. Verma")
    dialog.self_box.setChecked(True)
    dialog._save()
    assert HandCheck(project).items()[0]["answer"] == "correct"
    dialog.done(0)
