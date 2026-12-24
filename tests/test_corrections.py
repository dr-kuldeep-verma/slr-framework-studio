"""Corrections to findings that were checked outside the app."""

import json

import pytest

from slr_studio.extraction import apply_corrections, plan_corrections, read_correction_file
from slr_studio.extraction.engine import ExtractionError

from test_extraction import engine_for, included  # noqa: F401  (fixture)


@pytest.fixture
def engine(included):  # noqa: F811
    engine = engine_for(included)
    engine.run(actor="human:test")
    return engine


def first(engine):
    record = engine.included_records()[0]
    return record, engine.relationships_for(record["id"])[0]


def plan_for(engine, tmp_path, is_ai=True, **changes):
    record, found = first(engine)
    item = {"title": record["title"], "position": found["position"],
            "predictor_label": found["predictor_label"],
            "outcome_label": found["outcome_label"], "direction_was": found["direction"],
            "direction": "none" if found["direction"] != "none" else "mixed",
            "reason": "p = .08"} | changes
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"format": "slr-corrections/1", "corrections": [item],
                                "made_by": {"model": "Checker 1", "is_ai": is_ai}}),
                    encoding="utf-8")
    return plan_corrections(engine, read_correction_file(path))


def overrides(engine):
    return engine.db.scalar("SELECT COUNT(*) FROM human_override WHERE stage = 'extract'")


def test_a_correction_by_an_ai_is_not_counted_as_the_reviewers(engine, tmp_path):
    before = overrides(engine)
    plan = plan_for(engine, tmp_path)
    assert "(an AI)" in plan.describe()
    assert apply_corrections(engine, plan, source="c.json") == 1
    changed = first(engine)[1]
    assert changed["direction"] == plan.matched[0][1].direction
    assert changed["coder"] == "Checker 1"
    assert overrides(engine) == before
    detail = engine.db.scalar("SELECT detail FROM audit_log WHERE action = 'ai_correction'")
    assert "Checker 1" in detail and "p = .08" in detail


def test_a_correction_by_a_person_is_an_override(engine, tmp_path):
    before = overrides(engine)
    apply_corrections(engine, plan_for(engine, tmp_path, is_ai=False))
    assert overrides(engine) == before + 1


@pytest.mark.parametrize("changes, says", [
    ({"title": "Some other study"}, "not an included study"),
    ({"predictor_label": "Something else"}, "no such finding"),
    ({"direction_was": "unclear"}, "it now says"),
])
def test_what_does_not_match_is_left_alone(engine, tmp_path, changes, says):
    plan = plan_for(engine, tmp_path, **changes)
    assert not plan.matched and says in plan.problems[0]
    with pytest.raises(ExtractionError):
        apply_corrections(engine, plan)


def test_loading_it_twice_changes_nothing_more(engine, tmp_path):
    was = first(engine)[1]["direction"]
    plan = plan_for(engine, tmp_path)
    apply_corrections(engine, plan)
    again = plan_for(engine, tmp_path, direction_was=was,
                     direction=plan.matched[0][1].direction)
    assert again.already == 1 and not again.matched


@pytest.mark.parametrize("text", ["no", "[]", '{"format": "slr-extraction/1"}',
                                  '{"format": "slr-corrections/1", "corrections": []}'])
def test_other_files_are_refused(tmp_path, text):
    path = tmp_path / "x.json"
    path.write_text(text)
    with pytest.raises(ExtractionError):
        read_correction_file(path)
