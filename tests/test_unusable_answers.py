"""One answer the model gets wrong must not end a run."""

import json

import pytest

from slr_studio.ai import AIClient, ScriptedProvider
from slr_studio.synthesis.engine import SynthesisEngine
from slr_studio.synthesis.schemas import LinkageJudgement

from test_framework import graded  # noqa: F401  (fixture)


def test_a_plain_no_is_an_answer():
    assert LinkageJudgement.model_validate({"same_dataset": "no"}).reason == ""


@pytest.mark.parametrize("answer", [json.dumps({"same_dataset": "perhaps"}), "not json"])
def test_the_dataset_check_carries_on(graded, answer):  # noqa: F811
    graded.db.execute("UPDATE record SET authors = '[\"Same, A.\"]' WHERE active = 1")
    graded.db.execute("UPDATE report_extraction SET country = 'India', sample_size = 412")
    engine = SynthesisEngine(graded, AIClient(
        graded, ScriptedProvider(default=answer), stage="synthesise", sleep=lambda _: None))
    outcome = engine.find_dataset_links()
    assert outcome.counts["n_candidates"] > 0
    assert outcome.status == "finished"
    assert any("could not be used" in m for m in outcome.messages)
