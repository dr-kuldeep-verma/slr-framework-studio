"""Counting which way the studies point, significant or not."""

from __future__ import annotations

import os
import sqlite3

import pytest
from test_synthesis import (  # noqa: F401  (fixtures)
    add_relationship,
    add_report,
    corpus,
    engine_for,
    mapped,
)

from slr_studio.synthesis import DirectionRules, SynthesisError, effect_sign
from slr_studio.synthesis.direction import Result, count_links

TRUST = "trust -> participation"
FAIR = "fairness -> participation"


@pytest.mark.parametrize("text, sign", [
    ("β = 0.08, p = .21", 1),
    ("β = −0.08, p = .21", -1),
    ("M_AI = 5.66 vs. M_human = 5.35", 1),
    ("M = $4.10 vs $4.60", -1),
    ("−0.052", -1),
    (".18**", 1),
    ("not significant", None),
    ("", None),
    ("M = 5.1 vs. 4.9 vs. 5.4", None),
])
def test_the_sign_of_a_reported_effect(text, sign):
    assert effect_sign(text, "") == sign


def test_a_sample_and_a_link_need_a_clear_majority():
    split = [Result((1, 2), 1, 1, True, None), Result((1, 2), 1, -1, True, None)]
    rest = [Result((1, 2), n, 1, True, None) for n in range(2, 6)]
    link = count_links(split + rest, DirectionRules())[(1, 2)]
    assert (link.n, link.n_positive, link.n_unclear) == (5, 4, 1)
    assert link.verdict == "consistent"
    assert count_links(rest, DirectionRules())[(1, 2)].verdict == "too few"


def counted(engine):
    engine.harmonise(actor="human:test")
    engine.build_datasets(actor="human:test")
    engine.grade(actor="human:test")
    return engine.count_directions(actor="human:test")


def by_link(engine, analysis="all"):
    return {r["link_key"]: r for r in engine.direction_links(analysis)}


def test_the_count_matches_the_corpus_and_leaves_the_grades_alone(mapped):  # noqa: F811
    project, engine = mapped
    engine.harmonise(actor="human:test")
    engine.build_datasets(actor="human:test")
    engine.grade(actor="human:test")
    before = [tuple(r) for r in project.db.query("SELECT link_key, grade FROM graded_link")]
    engine.count_directions(actor="human:test")
    links = by_link(engine)
    assert (links[TRUST]["n_positive"], links[TRUST]["verdict"]) == (6, "consistent")
    assert (links[FAIR]["n_positive"], links[FAIR]["n_negative"]) == (4, 3)
    assert links[FAIR]["verdict"] == "contested"
    assert before == [
        tuple(r) for r in project.db.query("SELECT link_key, grade FROM graded_link")]


def test_a_result_that_is_not_significant_keeps_its_sign(mapped):  # noqa: F811
    project, engine = mapped
    for title, strength in (("Null study up", "β = 0.05"), ("Null study silent", "")):
        record = add_report(project, title=title, authors=f"{title}, Q", sample_size=77)
        row = add_relationship(project, record, predictor="community trust",
                               outcome="resident participation", direction="none")
        project.db.execute("UPDATE relationship SET strength = ? WHERE id = ?", (strength, row))
    counted(engine)
    link = by_link(engine)[TRUST]
    assert (link["n_samples"], link["n_positive"], link["n_unclear"]) == (8, 7, 1)
    assert link["n_clear_positive"] == 6


def test_high_concern_studies_are_left_out_of_the_second_count(mapped):  # noqa: F811
    project, engine = mapped
    project.db.execute(
        "UPDATE report_extraction SET appraisal_concern = 'high' WHERE record_id IN "
        "(SELECT id FROM record WHERE title IN ('Trust study 1', 'Trust study 2'))")
    counted(engine)
    assert by_link(engine)[TRUST]["n_samples"] == 6
    assert by_link(engine, "no_high_concern")[TRUST]["n_samples"] == 4


def test_a_construct_can_be_left_out_and_put_back(mapped):  # noqa: F811
    project, engine = mapped
    fairness = project.db.scalar("SELECT id FROM construct WHERE name = 'fairness'")
    engine.set_single_direction(fairness, False, actor="human:test")
    counted(engine)
    assert set(by_link(engine)) == {TRUST}
    engine.set_single_direction(fairness, True, actor="human:test")
    engine.count_directions(actor="human:test")
    assert set(by_link(engine)) == {TRUST, FAIR}


def test_harmonising_again_clears_a_count_that_no_longer_fits(mapped):  # noqa: F811
    _, engine = mapped
    counted(engine)
    engine.harmonise(actor="human:test")
    assert engine.direction_links() == []


def test_it_refuses_before_harmonising(mapped):  # noqa: F811
    _, engine = mapped
    with pytest.raises(SynthesisError, match="Harmonise"):
        engine.count_directions()


def test_the_methods_and_the_workbook_report_it(mapped, tmp_path):  # noqa: F811
    from openpyxl import load_workbook

    from slr_studio.exports.graded_inventory import write_graded_inventory
    from slr_studio.exports.methods import _direction_count

    project, engine = mapped
    assert _direction_count(project.db) == ""
    counted(engine)
    assert "2 link(s) had enough samples and 1 were consistent" in _direction_count(project.db)
    path = write_graded_inventory(project, tmp_path / "inventory.xlsx")
    sheet = load_workbook(path)["By direction"]
    assert TRUST in [row[0].value for row in sheet.iter_rows(min_row=2)]


def test_an_older_review_gains_the_table():
    from slr_studio.core.schema import migrate_to_v15

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE construct (id INTEGER PRIMARY KEY, name TEXT)")
    db.execute("INSERT INTO construct (name) VALUES ('trust')")
    migrate_to_v15(db)
    migrate_to_v15(db)
    assert db.execute("SELECT no_single_direction FROM construct").fetchone() == (0,)
    assert db.execute("SELECT COUNT(*) FROM direction_link").fetchone() == (0,)


def test_the_page_shows_the_count(mapped):  # noqa: F811
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from slr_studio.ui.pages import SynthesisePage

    app = QApplication.instance() or QApplication([])
    project, engine = mapped
    counted(engine)
    page = SynthesisePage()
    page.set_project(project)
    page.refresh()
    assert app is not None
    assert page.direction_table.rowCount() == 2
    assert "1 consistent" in page.direction_label.text()
    page.orientation_table.setCurrentCell(0, 0)
    page._toggle_single_direction()
    assert project.db.scalar("SELECT SUM(no_single_direction) FROM construct") == 1
    page.deleteLater()


def test_a_lean_that_was_not_significant_is_not_a_clear_result(mapped):  # noqa: F811
    _project, mapped = mapped
    counted(mapped)
    before = by_link(mapped)
    clear = sum(v["n_clear_positive"] + v["n_clear_negative"] for v in before.values())
    assert clear
    mapped.db.execute("UPDATE relationship SET significance = 'not_significant' "
                      "WHERE direction IN ('positive', 'negative')")
    counted(mapped)
    after = by_link(mapped)
    assert sum(v["n_clear_positive"] + v["n_clear_negative"] for v in after.values()) == 0
    assert {k: v["n_positive"] for k, v in after.items()} == {
        k: v["n_positive"] for k, v in before.items()}  # the lean itself still counts
    assert {r["direction"] for r in mapped._vote_rows()} <= {"none", "mixed"}


def test_the_hand_check_says_when_a_result_was_not_significant():
    from slr_studio.extraction import describe_finding

    finding = {"predictor_label": "Quality", "outcome_label": "Intention",
               "direction": "positive", "relationship_type": "mediation",
               "mediator_label": "Trust", "significance": "not_significant"}
    assert describe_finding(finding).endswith("(NOT statistically significant)")
    assert "NOT" not in describe_finding(finding | {"significance": "significant"})
