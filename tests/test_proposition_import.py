"""Propositions written outside the app, held to the app's own rule."""

import json

import pytest

from slr_studio.framework import (
    FrameworkError, import_propositions, plan_propositions, read_proposition_file,
)

from test_framework import engine_for, graded  # noqa: F401  (fixture)


def a_file(tmp_path, links, statement="Trust matters."):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({
        "format": "slr-propositions/1", "made_by": {"model": "The author", "is_ai": False},
        "propositions": [{"statement": statement, "links": links}]}), encoding="utf-8")
    return read_proposition_file(path)


def test_it_cites_graded_links_and_waits_for_a_decision(graded, tmp_path):  # noqa: F811
    engine = engine_for(graded)
    link = engine.inventory()[0]
    names = {"predictor": link["predictor_name"], "outcome": link["outcome_name"]}
    plan = plan_propositions(engine, a_file(tmp_path, [names, names]))
    assert plan.cited == [[link["id"]]]
    assert import_propositions(engine, plan) == 1
    stored = [p for p in engine.propositions() if p["statement"] == "Trust matters."]
    assert len(stored) == 1 and stored[0]["status"] == "proposed"
    assert any(e["graded_link_id"] == link["id"] for e in engine.elements())


def test_a_second_import_replaces_only_what_is_undecided(graded, tmp_path):  # noqa: F811
    engine = engine_for(graded)
    link = engine.inventory()[0]
    names = [{"predictor": link["predictor_name"], "outcome": link["outcome_name"]}]
    import_propositions(engine, plan_propositions(engine, a_file(tmp_path, names, "First.")))
    first = next(p for p in engine.propositions() if p["statement"] == "First.")
    engine.decide_proposition(first["id"], accepted=True)
    for text in ("Second.", "Third."):
        import_propositions(engine, plan_propositions(engine, a_file(tmp_path, names, text)))
    left = {p["statement"] for p in engine.propositions()}
    assert {"First.", "Third."} <= left and "Second." not in left


def test_a_link_that_is_not_graded_stops_it(graded, tmp_path):  # noqa: F811
    with pytest.raises(FrameworkError, match="not in the graded inventory"):
        plan_propositions(engine_for(graded), a_file(
            tmp_path, [{"predictor": "Moonlight", "outcome": "Tides"}]))


@pytest.mark.parametrize("text", ["no", "[]", '{"format": "slr-corrections/1"}',
                                  '{"format": "slr-propositions/1", "propositions": []}'])
def test_other_files_are_refused(tmp_path, text):
    path = tmp_path / "x.json"
    path.write_text(text)
    with pytest.raises(FrameworkError):
        read_proposition_file(path)
