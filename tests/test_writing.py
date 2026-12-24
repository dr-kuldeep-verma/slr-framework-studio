"""The manuscript: drafted from the records, checked against them."""

import json

import pytest
from docx import Document

from slr_studio.ai import AIClient, MockProvider, ScriptedProvider
from slr_studio.writing import (
    SECTIONS, ManuscriptEngine, WritingError, render_citations, write_manuscript,
)

from test_framework import graded  # noqa: F401  (fixture)


def engine_for(project, provider=None):
    return ManuscriptEngine(project, AIClient(
        project, provider or MockProvider(), stage="write", sleep=lambda _: None))


def test_there_must_be_evidence_first(project):
    with pytest.raises(WritingError, match="Synthesise"):
        engine_for(project).write()


class TestDrafting:
    def test_every_section_is_written_the_abstract_last(self, graded):  # noqa: F811
        outcome = engine_for(graded).write()
        assert set(outcome.written) == {s.key for s in SECTIONS}
        assert outcome.written[-1] == "abstract"

    def test_the_method_comes_from_the_records(self, graded):  # noqa: F811
        provider = MockProvider()
        engine = engine_for(graded, provider)
        engine.write(["method"])
        assert provider.n_calls == 0
        assert engine.sections()["method"]["source"] == "record"

    def test_the_model_is_given_links_and_the_studies_behind_them(self, graded):  # noqa: F811
        text, cited = engine_for(graded).facts(("links", "studies"))
        assert "GRADED LINKS" in text and "STUDIES" in text and cited

    def test_written_sections_are_not_written_again(self, graded):  # noqa: F811
        engine = engine_for(graded)
        engine.write()
        assert engine.write().written == []


class TestChecking:
    def draft(self, project, text):
        provider = ScriptedProvider(default=json.dumps({"text": text}))
        engine = engine_for(project, provider)
        engine.write(["results"])
        return engine.sections()["results"]["problems"]

    def test_a_study_it_was_not_given_is_reported(self, graded):  # noqa: F811
        assert any("#99999" in p for p in self.draft(graded, "Trust mattered [#99999]."))

    def test_a_number_that_is_not_in_the_records_is_reported(self, graded):  # noqa: F811
        problems = self.draft(graded, "It rose by 73.4% in most places.")
        assert any("73.4" in p for p in problems)

    def test_outside_literature_is_a_task_not_a_reference(self, graded):  # noqa: F811
        problems = self.draft(graded, "Trust is old [ADD REFERENCE: a review of trust].")
        assert problems == ["Add a reference: a review of trust."]

    def test_a_clean_draft_has_nothing_to_check(self, graded):  # noqa: F811
        _, cited = engine_for(graded).facts(("links",))
        assert self.draft(graded, f"Two patterns stand out [#{min(cited)}].") == []


class TestTheReviewersVersion:
    def test_saving_marks_it_as_theirs_and_checks_it(self, graded):  # noqa: F811
        engine = engine_for(graded)
        engine.write(["discussion"])
        problems = engine.save("discussion", "I say 881 things.")
        row = engine.sections()["discussion"]
        assert row["source"] == "human" and row["text"] == "I say 881 things." and problems


class TestTheWordFile:
    def test_citations_become_authors_and_a_reference_list(self, graded):  # noqa: F811
        _, cited = engine_for(graded).facts(("links",))
        first = min(cited)
        (text,), references = render_citations(graded, [f"[@{first}] found it [#{first}]."])
        assert "#" not in text and "[@" not in text and len(references) == 1
        assert str(graded.db.scalar("SELECT year FROM record WHERE id = ?", (first,))) in text

    def test_a_record_that_does_not_exist_is_not_invented(self, graded):  # noqa: F811
        (text,), references = render_citations(graded, ["So it is [#99999]."])
        assert "not found" in text and references == []

    def test_same_author_and_year_get_letters(self, graded):  # noqa: F811
        a, b = [r["id"] for r in graded.db.query("SELECT id FROM record WHERE active = 1 LIMIT 2")]
        graded.db.execute("UPDATE record SET authors = '[\"Shi, J.\"]', year = 2026 "
                          "WHERE id IN (?, ?)", (a, b))
        (text,), _ = render_citations(graded, [f"Both [#{a}; #{b}]."])
        assert text == "Both (Shi, 2026a; Shi, 2026b)."

    def test_the_ai_use_statement_is_always_there(self, graded, tmp_path):  # noqa: F811
        engine_for(graded).write()
        path = write_manuscript(graded, tmp_path / "paper.docx")
        text = "\n".join(p.text for p in Document(str(path)).paragraphs)
        assert "Artificial intelligence was used" in text
        assert "drafting sections of the manuscript" in text
        assert "References" in text and "[#" not in text


class TestThePage:
    @pytest.fixture
    def page(self, graded):  # noqa: F811
        pytest.importorskip("PySide6", reason="the desktop interface is optional")
        from PySide6.QtWidgets import QApplication

        from slr_studio.ui.pages import WritePage

        self.app = QApplication.instance() or QApplication([])
        engine_for(graded).write()
        page = WritePage()
        page.set_project(graded)
        return page

    def test_it_lists_the_sections_and_who_wrote_them(self, page):
        assert "from the records" in page.section_list.item(2).text()
        assert "drafted by the AI" in page.section_list.item(3).text()

    def test_an_edit_is_saved_as_the_reviewers(self, page):
        page.section_list.setCurrentRow(1)
        page.editor.setPlainText("My own introduction.")
        assert page.save_button.isEnabled()
        page._save()
        assert "edited by you" in page.section_list.item(1).text()

    def test_a_refresh_does_not_lose_what_is_being_typed(self, page):
        page.section_list.setCurrentRow(1)
        page.editor.setPlainText("Half a sentence")
        page.refresh()
        assert page.editor.toPlainText() == "Half a sentence"
        page.save_button.setEnabled(False)
