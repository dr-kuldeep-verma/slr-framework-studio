"""An extraction guide of one's own, and reading every report again."""

from __future__ import annotations

import json
import os

import pytest
from test_extraction import engine_for, included  # noqa: F401  (fixture)

from slr_studio.core.project import Project
from slr_studio.extraction import ExtractionError, read_own_fields, start_again
from slr_studio.extraction.prompts import extraction_system
from slr_studio.extraction.schemas import DESIGN_FAMILIES, ReportExtraction


def test_questions_are_read_one_to_a_line():
    assert read_own_fields("Stage: when in the trip\n\nTool: which one: name it") == [
        {"name": "Stage", "question": "when in the trip"},
        {"name": "Tool", "question": "which one: name it"}]
    for bad in ("no question here", "A: x\na: y"):
        with pytest.raises(ExtractionError):
            read_own_fields(bad)


def test_the_guide_and_questions_reach_the_model_only_when_written():
    plain = extraction_system("P", DESIGN_FAMILIES)
    own = extraction_system("P", DESIGN_FAMILIES, guide="Skip pretests.",
                            questions=[{"name": "Stage", "question": "when"}])
    assert "REVIEWER'S GUIDE" not in plain and "own_answers" not in plain
    assert "Skip pretests." in own and "- Stage: when" in own


def test_answers_to_own_questions_are_kept_as_text():
    report = ReportExtraction(own_answers={"Stage": ["planning", "booking"], "Tool": None})
    assert report.own_answers == {"Stage": "planning; booking", "Tool": ""}
    assert ReportExtraction(own_answers="nonsense").own_answers == {}


def test_a_limit_is_estimated_and_run(included):  # noqa: F811
    engine = engine_for(included)
    total = len(engine.pending_records())
    assert total > 1
    estimate = engine.estimate(1)
    assert estimate.n_calls + estimate.n_cached == 1
    engine.run(actor="human:test", limit=1)
    assert len(engine.pending_records()) == total - 1


def test_starting_again_keeps_a_whole_copy(included):  # noqa: F811
    db = included.db
    engine = engine_for(included)
    engine.run(actor="human:test")
    before = db.scalar("SELECT COUNT(*) FROM relationship")
    assert before
    done = start_again(included, actor="human:test")
    assert db.scalar("SELECT COUNT(*) FROM relationship") == 0
    assert engine.pending_records() == engine.included_records()
    assert not db.query("PRAGMA foreign_key_check")
    copy = Project.open(done["copy"])
    assert copy.db.scalar("SELECT COUNT(*) FROM relationship") == before
    copy.db.close()
    engine.run(actor="human:test")
    assert db.scalar("SELECT COUNT(*) FROM relationship") == before
    with pytest.raises(ExtractionError):
        db.execute("DELETE FROM relationship")
        db.execute("DELETE FROM report_extraction")
        start_again(included)


def test_a_late_exclusion_is_read_again_and_stays_out(included):  # noqa: F811
    db = included.db
    engine = engine_for(included)
    engine.run(actor="human:test")
    record = engine.included_records()[0]["id"]
    from slr_studio.fulltext.engine import set_aside

    set_aside(db, record)
    db.execute("UPDATE fulltext_status SET decision = 'exclude' WHERE record_id = ?", (record,))
    start_again(included, actor="human:test")
    assert record in {r["id"] for r in engine.pending_records()}
    engine.run(actor="human:test")
    assert engine.pending_records() == []
    assert engine.extraction_for(record) is None
    rows = json.loads(db.scalar(
        "SELECT rows FROM set_aside_extraction WHERE record_id = ?", (record,)))
    assert rows["report_extraction"]


def test_the_page_offers_it(included, monkeypatch):  # noqa: F811
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QDialog

    from slr_studio.ui.pages import ExtractPage
    from slr_studio.ui.pages import extract_page as module

    app = QApplication.instance() or QApplication([])
    page = ExtractPage()
    page.set_project(included)
    page.refresh()

    class Fake:
        def __init__(self, *_):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def values(self):
            return "Skip pretests.", "Stage: when"

    monkeypatch.setattr(module, "ExtractionGuideDialog", Fake)
    page._edit_guide()
    assert app is not None
    assert included.info()["extraction_guide"] == "Skip pretests."
    assert "Skip pretests." in engine_for(included)._system()
    page.deleteLater()
