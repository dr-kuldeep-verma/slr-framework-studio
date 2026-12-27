"""Putting an extraction in order after a run."""

from __future__ import annotations

import json
import os

import pytest
from test_extraction import engine_for, included  # noqa: F401  (fixture)

from slr_studio.ai.mock import ScriptedProvider
from slr_studio.extraction.schemas import ExtractionAnswer
from slr_studio.extraction.tidy import article_wording, tidy, unanswered

PAGE = ("Some opening text about trust. The effect of usefulness on trust (β = 0.31, "
        "p < .001) was positive and signif-\nicant in the full sample (N = 400). "
        "AI text has a higher level of affective outcome than human text.")


@pytest.mark.parametrize("quote, wording", [
    ("The effect of usefulness on trust was positive and significant in the full sample",
     "The effect of usefulness on trust (β = 0.31, p < .001) was positive and significant "
     "in the full sample (N = 400)"),
    # One different word of substance is a different finding.
    ("AI text has a higher level of cognitive outcome than human text", None),
    # The article does not say "not".
    ("The effect of usefulness on trust was not positive and significant", None),
    ("positive and significant", None),
    ("", None),
])
def test_the_articles_own_words(quote, wording):
    assert article_wording(quote, PAGE) == wording


def test_a_not_in_the_article_is_never_added_silently():
    page = "The effect of price on the final intention to book was not in fact significant here."
    assert article_wording(
        "The effect of price on the final intention to book was significant here", page) is None


def test_answers_beside_the_report_are_moved_into_it():
    answer = ExtractionAnswer.model_validate(
        {"report": {"country": "India"}, "own_answers": {"Stage": "planning"}})
    assert answer.report.own_answers == {"Stage": "planning"}


@pytest.fixture
def loose(included):  # noqa: F811
    engine = engine_for(included)
    engine.run(actor="human:test")
    db = included.db
    row = dict(db.query_one(
        "SELECT * FROM relationship WHERE coder_role = 'ai' AND quote <> '' LIMIT 1"))
    page = db.query_one("SELECT * FROM report_page WHERE record_id = ? ORDER BY page_no LIMIT 1",
                        (row["record_id"],))
    db.execute("UPDATE report_page SET text = ? WHERE id = ?",
               (PAGE + " " + page["text"], page["id"]))
    db.execute(
        "UPDATE relationship SET quote = ?, quote_page = 9, quote_found_on = NULL, "
        "quote_verified = 0, needs_review = 1, "
        "review_reason = 'the quotation is not in the report' WHERE id = ?",
        ("The effect of usefulness on trust was positive and significant in the full sample",
         row["id"]))
    engine._queue(row["record_id"], "quote_failed", None, "a → b: the quotation is not in it")
    included.update_info(extraction_questions="Stage: when in the trip")
    return included, row["id"], page["page_no"]


def test_tidying_repairs_and_logs(loose):
    project, rel, page_no = loose
    provider = ScriptedProvider(default='{"own_answers": {"Stage": "planning"}}')
    engine = engine_for(project, provider)
    assert unanswered(engine)
    outcome = tidy(engine, actor="human:test")
    row = project.db.query_one("SELECT * FROM relationship WHERE id = ?", (rel,))
    assert "β = 0.31" in row["quote"] and row["quote_page"] == page_no
    assert row["quote_verified"] == 1 and row["needs_review"] == 0
    assert outcome.n_reworded == 1 and not unanswered(engine)
    entry = json.loads(project.db.scalar(
        "SELECT detail FROM audit_log WHERE action = 'quotation_tidied'"))
    assert "β" not in entry["from"] and entry["page_from"] == 9
    answers = [json.loads(r["own_answers"])["Stage"] for r in project.db.query(
        "SELECT own_answers FROM report_extraction WHERE coder_role = 'ai'")]
    assert set(answers) == {"planning"}
    assert project.db.scalar(
        "SELECT COUNT(*) FROM ai_call WHERE task = 'extract:questions'") == outcome.n_asked
    assert not tidy(engine, actor="human:test").n_reworded


def test_an_answer_given_beside_the_report_costs_no_call(loose):
    project, *_ = loose
    project.db.execute("UPDATE ai_call SET output = ? WHERE task = 'extract:report'",
                       ('{"report": {}, "own_answers": {"Stage": "booking"}}',))
    outcome = tidy(engine_for(project, ScriptedProvider()), actor="human:test")
    assert outcome.n_asked == 0 and outcome.n_recovered > 0


def test_the_button(loose, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QMessageBox

    from slr_studio.ui.pages import ExtractPage

    app = QApplication.instance() or QApplication([])
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(
        lambda *a, **_k: asked.append(a[2]) or QMessageBox.StandardButton.No))
    page = ExtractPage()
    page.set_project(loose[0])
    page.refresh()
    page._tidy()
    assert app is not None and "1 quotation did not match" in asked[0]
    page.deleteLater()
