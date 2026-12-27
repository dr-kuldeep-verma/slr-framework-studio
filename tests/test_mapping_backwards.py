"""Labels that run backwards, and labels of studies excluded late."""

from __future__ import annotations

import json
import time

from test_synthesis import corpus, engine_for, mapped  # noqa: F401  (fixtures)

from slr_studio.ai.base import Provider
from slr_studio.core.db import utc_now
from slr_studio.synthesis.prompts import mapping_system
from slr_studio.synthesis.schemas import LabelMapping


class Mapper(Provider):
    name = "mapper"
    sends_data_off_device = True

    def __init__(self):
        super().__init__("mapper-1")
        self.systems = []

    def complete(self, *, system, user, max_tokens=0, temperature=0.0, timeout=0.0):
        from slr_studio.ai.base import LLMResponse, Usage

        self.systems.append(system)
        time.sleep(0.05)
        labels = [line[2:].split(" (used as")[0] for line in user.splitlines()
                  if line.startswith("- ")]
        return LLMResponse(
            text=json.dumps({"mappings": [
                {"label": label, "construct": "trust", "measured_as": "trust in others",
                 "confidence": 0.9, "runs_backwards": "suspicion" in label.casefold()}
                for label in labels]}),
            model="mapper-1", model_version="1", usage=Usage(1, 1), stop_reason="end_turn")


def test_the_model_is_told_what_more_means():
    text = mapping_system([{"name": "Trust", "definition": "d", "orientation": "higher trust"}])
    assert "More of it means: higher trust" in text and "runs_backwards" in text


def test_an_answer_without_it_leaves_the_words_to_decide():
    assert LabelMapping(label="x", construct="trust", measured_as="abc").runs_backwards is None


def test_a_backward_label_turns_its_finding_and_late_labels_are_mapped(mapped):  # noqa: F811
    project, engine = mapped
    db = project.db
    db.execute("UPDATE relationship SET predictor_label = 'suspicion of officials' "
               "WHERE id = (SELECT MIN(id) FROM relationship WHERE direction = 'positive')")
    db.execute("DELETE FROM label_mapping")
    db.execute(
        "INSERT INTO set_aside_extraction (record_id, rows, created_at) VALUES (?, ?, ?)",
        (db.scalar("SELECT MAX(id) FROM record"),
         json.dumps({"relationship": [{"coder_role": "ai", "predictor_label": "late label",
                                       "outcome_label": "late outcome"}]}), utc_now()))
    engine = engine_for(project, Mapper())
    engine.settings.mapping_batch = 1
    engine.map_labels(actor="human:test")
    rows = {r["label"]: r["reversed"] for r in db.query("SELECT label, reversed FROM label_mapping")}
    assert rows["suspicion of officials"] == 1 and rows["late label"] == 0
    assert not engine._pending_labels()
    engine.harmonise(actor="human:test")
    turned = db.query("SELECT r.predictor_label FROM harmonised_relationship h "
                      "JOIN relationship r ON r.id = h.relationship_id WHERE h.flipped = 1")
    assert [r["predictor_label"] for r in turned] == ["suspicion of officials"]
