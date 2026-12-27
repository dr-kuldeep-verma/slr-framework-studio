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


def test_a_repeated_note_is_still_the_label(mapped):  # noqa: F811
    project, _ = mapped
    db = project.db
    db.execute("DELETE FROM label_mapping")

    class Echo(Mapper):
        def complete(self, **kwargs):
            answer = super().complete(**kwargs)
            notes = [line[2:] for line in kwargs["user"].splitlines() if line.startswith("- ")]
            found = json.loads(answer.text)
            for mapping, note in zip(found["mappings"], notes, strict=True):
                mapping["label"] = note
            answer.text = json.dumps(found)
            return answer

    engine = engine_for(project, Echo())
    engine.map_labels(actor="human:test")
    assert db.scalar("SELECT COUNT(*) FROM label_mapping WHERE construct_id IS NULL") == 0

    # A review mapped before the note was recognised gets its answers back.
    n = db.scalar("SELECT COUNT(*) FROM label_mapping")
    calls = db.scalar("SELECT COUNT(*) FROM ai_call")
    db.execute("UPDATE label_mapping SET construct_id = NULL, "
               "contest_reason = 'the model did not answer for this label'")
    assert engine.estimate("mapping").n_calls == 0
    outcome = engine.map_labels(actor="human:test")
    assert outcome.counts["n_mapped"] == n
    assert db.scalar("SELECT COUNT(*) FROM label_mapping WHERE construct_id IS NULL") == 0
    assert db.scalar("SELECT COUNT(*) FROM ai_call") == calls


def test_a_label_never_answered_is_asked_again(mapped):  # noqa: F811
    project, _ = mapped
    db = project.db
    db.execute("DELETE FROM label_mapping")

    class Silent(Mapper):
        def complete(self, **kwargs):
            answer = super().complete(**kwargs)
            answer.text = '{"mappings": []}'
            return answer

    engine_for(project, Silent()).map_labels(actor="human:test")
    n = db.scalar("SELECT COUNT(*) FROM label_mapping WHERE construct_id IS NULL")
    assert n
    engine = engine_for(project, Mapper())
    engine.client.use_cache = False
    engine.map_labels(actor="human:test")
    assert db.scalar("SELECT COUNT(*) FROM label_mapping WHERE construct_id IS NULL") == 0
    assert db.scalar("SELECT COUNT(*) FROM label_mapping") == n


def test_doubtful_labels_are_asked_again_with_their_studies(mapped):  # noqa: F811
    project, _ = mapped
    db = project.db
    rows = [dict(r) for r in db.query("SELECT id, label FROM label_mapping ORDER BY id")]
    db.execute("UPDATE label_mapping SET contestable = 1, contest_reason = 'vague', "
               "status = 'proposed' WHERE id IN (?, ?)", (rows[0]["id"], rows[1]["id"]))
    db.execute("UPDATE label_mapping SET status = 'accepted' WHERE id = ?", (rows[1]["id"],))
    provider = Mapper()
    seen = []
    original = provider.complete
    provider.complete = lambda **k: seen.append(k["user"]) or original(**k)
    engine = engine_for(project, provider)
    assert [r["label"] for r in engine.doubtful_labels()] == [rows[0]["label"]]
    assert engine.estimate("doubtful").n_calls == 1
    engine.map_doubtful(actor="human:test")
    assert len(seen) == 1 and "seen in:" in seen[0] and "→" in seen[0]
    assert db.scalar("SELECT COUNT(*) FROM label_mapping") == len(rows)
    assert not engine.doubtful_labels()


def test_a_label_never_placed_is_not_counted(mapped):  # noqa: F811
    project, engine = mapped
    project.db.execute("UPDATE label_mapping SET construct_id = NULL WHERE id = "
                       "(SELECT MIN(id) FROM label_mapping)")
    outcome = engine.harmonise(actor="human:test")
    assert outcome.counts["n_unmapped"] > 0
    engine.build_datasets(actor="human:test")
    engine.count_directions(actor="human:test")


def test_a_moved_label_can_be_said_to_run_backwards(mapped):  # noqa: F811
    project, engine = mapped
    db = project.db
    row = dict(db.query_one("SELECT * FROM label_mapping WHERE role = 'predictor' LIMIT 1"))
    other = db.scalar("SELECT id FROM construct WHERE id <> ? AND status = 'approved' "
                      "AND is_residual = 0", (row["construct_id"],))
    engine.confirm_mapping(row["id"], construct_id=other, backwards=True, reason="human first")
    after = db.query_one("SELECT * FROM label_mapping WHERE id = ?", (row["id"],))
    assert (after["construct_id"], after["reversed"], after["status"]) == (other, 1, "overridden")
    engine.confirm_mapping(row["id"], backwards=False)
    assert db.scalar("SELECT reversed FROM label_mapping WHERE id = ?", (row["id"],)) == 0


def test_any_label_can_be_found_by_its_words(mapped):  # noqa: F811
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from slr_studio.ui.pages import SynthesisePage

    app = QApplication.instance() or QApplication([])
    project, engine = mapped
    project.db.execute("UPDATE label_mapping SET contestable = 0")
    assert engine.contestable_mappings() == []
    found = engine.contestable_mappings("trust")
    assert found and all("trust" in r["label"].casefold() for r in found)
    assert found[0]["n_studies"] >= found[-1]["n_studies"] > 0
    page = SynthesisePage()
    page.set_project(project)
    page.refresh()
    page.find_label.setText("trust")
    assert app is not None and page.contestable_list.count() == len(found)
    page.contestable_list.setCurrentRow(0)
    assert page.mapping_combo.currentData() == found[0]["construct_id"]
    page.deleteLater()
