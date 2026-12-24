"""An extraction made outside the app, brought in under the app's own rules."""

import json

import pytest

from slr_studio.ai import AIClient, MockProvider
from slr_studio.exports.methods import _paragraphs, ai_use_statement
from slr_studio.extraction import import_extraction, plan_import, read_extraction_file
from slr_studio.extraction.engine import ExtractionError
from slr_studio.synthesis.engine import SynthesisEngine

from test_extraction import engine_for, included  # noqa: F401  (fixture)


@pytest.fixture
def payload(included):  # noqa: F811
    """A file made from what the offline model extracts, under another name."""
    engine = engine_for(included)
    engine.run(actor="human:test")
    reports = []
    for record in engine.included_records():
        study = engine.extraction_for(record["id"])
        report = {k: study[k] for k in ("country", "design", "design_family", "sample_size",
                                        "key_findings", "quote", "quote_page",
                                        "appraisal_instrument")}
        reports.append({
            "title": record["title"], "report": report,
            "relationships": [
                {k: r[k] for k in ("predictor_label", "outcome_label", "relationship_type",
                                   "direction", "evidence_basis", "quote", "quote_page")}
                for r in engine.relationships_for(record["id"])]})
    labels = sorted({r[k] for item in reports for r in item["relationships"]
                     for k in ("predictor_label", "outcome_label")})
    return {
        "format": "slr-extraction/1",
        "made_by": {"model": "Outside Model 9", "date": "2026-12-24T00:00:00Z"},
        "reports": reports,
        "codebook": [{"name": "Participation", "definition": "Taking part"},
                     {"name": "Support", "definition": "Backing for tourism"}],
        "mappings": [{"label": label, "belongs_to": ("Participation", "Support")[i % 2],
                      "reversed": i == 0} for i, label in enumerate(labels)],
    }


def load(tmp_path, engine, payload):
    path = tmp_path / "extraction.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return plan_import(engine, read_extraction_file(path))


class TestReading:
    @pytest.mark.parametrize("text", ["not json", "[]", '{"format": "other"}'])
    def test_other_files_are_refused(self, tmp_path, text):
        path = tmp_path / "x.json"
        path.write_text(text)
        with pytest.raises(ExtractionError):
            read_extraction_file(path)

    def test_the_first_problem_is_named(self, tmp_path):
        path = tmp_path / "x.json"
        path.write_text(json.dumps({"format": "slr-extraction/1", "made_by": {"model": "m"},
                                    "reports": [{"title": "t"}]}))
        with pytest.raises(ExtractionError, match="reports"):
            read_extraction_file(path)


class TestImporting:
    def test_it_replaces_the_ai_extraction_and_says_so(self, included, tmp_path, payload):  # noqa: F811
        engine = engine_for(included)
        before = engine.counts()["n_relationships"]
        plan = load(tmp_path, engine, payload)
        assert plan.replaced == len(payload["reports"]) == len(plan.matched)
        assert "replaces" in plan.describe()
        outcome = import_extraction(engine, plan, source="extraction.json")
        assert engine.counts()["n_relationships"] == before == outcome.n_relationships
        row = included.db.query_one("SELECT DISTINCT coder FROM relationship")
        assert row["coder"] == "Outside Model 9"

    def test_quotations_are_checked_against_the_pdf(self, included, tmp_path, payload):  # noqa: F811
        payload["reports"][0]["relationships"][0]["quote"] = "words that are in no such report"
        engine = engine_for(included)
        outcome = import_extraction(engine, load(tmp_path, engine, payload))
        assert outcome.n_quotes_not_found == 1
        assert any(i["reason"] == "quote_failed" for i in engine.review_queue())

    def test_no_model_is_called(self, included, tmp_path, payload):  # noqa: F811
        provider = MockProvider()
        engine = engine_for(included, provider)
        import_extraction(engine, load(tmp_path, engine, payload))
        assert provider.n_calls == 0

    def test_only_included_studies_are_taken(self, included, tmp_path, payload):  # noqa: F811
        payload["reports"].append(payload["reports"][0] | {"title": "A paper from elsewhere"})
        plan = load(tmp_path, engine_for(included), payload)
        assert plan.unmatched == ["A paper from elsewhere"]

    def test_a_report_corrected_by_hand_is_left_alone(self, included, tmp_path, payload):  # noqa: F811
        engine = engine_for(included)
        relationship = engine.inventory()[0]
        new = "negative" if relationship["direction"] != "negative" else "positive"
        engine.correct_relationship(relationship["relationship_id"], direction=new, reason="read it")
        plan = load(tmp_path, engine, payload)
        assert plan.kept_human == [relationship["record_id"]]
        assert relationship["record_id"] not in [r["id"] for r, _ in plan.matched]

    def test_evidence_already_counted_is_not_replaced(self, included, tmp_path, payload):  # noqa: F811
        engine = engine_for(included)
        import_extraction(engine, load(tmp_path, engine, payload))
        synthesis = SynthesisEngine(included, AIClient(included, MockProvider(), stage="synthesise"))
        synthesis.approve_codebook()
        synthesis.harmonise()
        with pytest.raises(ExtractionError, match="already counted"):
            import_extraction(engine, load(tmp_path, engine, payload))


class TestTheCodebook:
    def test_it_waits_for_the_reviewer(self, included, tmp_path, payload):  # noqa: F811
        engine = engine_for(included)
        import_extraction(engine, load(tmp_path, engine, payload))
        synthesis = SynthesisEngine(included, AIClient(included, MockProvider(), stage="synthesise"))
        assert not synthesis.codebook_approved()
        assert {c["name"] for c in synthesis.constructs(status="proposed")} == {
            "Participation", "Support"}
        assert synthesis._pending_labels() == []

    def test_a_label_said_to_run_backwards_is_flipped(self, included, tmp_path, payload):  # noqa: F811
        engine = engine_for(included)
        import_extraction(engine, load(tmp_path, engine, payload))
        synthesis = SynthesisEngine(included, AIClient(included, MockProvider(), stage="synthesise"))
        synthesis.approve_codebook()
        synthesis.harmonise()
        reversed_label = payload["mappings"][0]["label"]
        for flip in synthesis.sign_flips():
            assert reversed_label in (flip["predictor_label"], flip["outcome_label"])
        assert synthesis.sign_flips()


class TestWhatIsReported:
    def test_the_statement_names_the_outside_model(self, included, tmp_path, payload):  # noqa: F811
        engine = engine_for(included)
        import_extraction(engine, load(tmp_path, engine, payload))
        statement = ai_use_statement(included)
        assert "Outside Model 9 via a file the reviewer imported" in statement
        assert "Not every decision was checked individually" in statement
        assert "confirmed or overridden by a person" not in statement

    def test_the_methods_do_not_claim_a_check_that_was_not_made(self, included, tmp_path, payload):  # noqa: F811
        engine = engine_for(included)
        import_extraction(engine, load(tmp_path, engine, payload))
        text = dict(_paragraphs(included))["Data extraction"]
        assert "Outside Model 9 outside the application" in text
        assert "re-derived" not in text


@pytest.mark.parametrize("label, flips", [
    ("Source disclosure", False), ("Understanding of AI", False), ("Travel distance", False),
    ("Unique experience", False), ("Distrust", True), ("Dissatisfaction", True),
    ("Lack of trust", True), ("Uncertainty", True)])
def test_only_real_reversals_flip(label, flips):
    mapping = {"orientation": "more of it", "construct_name": "Thing", "reversed": None}
    assert SynthesisEngine._runs_against(label, mapping) is flips
