"""Excluding a study after it was included and extracted."""

import pytest
from openpyxl import Workbook

from slr_studio.ai import AIClient, MockProvider
from slr_studio.fulltext import EligibilityEngine
from slr_studio.fulltext.decision_list import read_exclusion_list
from slr_studio.fulltext.engine import EligibilityError

from test_framework import graded  # noqa: F401  (fixture)


def engine_for(project):
    return EligibilityEngine(project, AIClient(project, MockProvider(), stage="fulltext"))


def extracted(project):
    return [r["record_id"] for r in project.db.query(
        "SELECT DISTINCT record_id FROM relationship ORDER BY record_id")]


def rows(project, record_id):
    return [tuple(r) for table in ("report_extraction", "relationship") for r in
            project.db.query(f"SELECT * FROM {table} WHERE record_id = ? ORDER BY id",
                             (record_id,))]


class TestItsEvidence:
    def test_it_stops_counting(self, graded):  # noqa: F811
        record_id = extracted(graded)[0]
        engine_for(graded).resolve(record_id, "exclude", exclusion_code="E1", reason="x")
        for table in ("relationship", "report_extraction", "harmonised_relationship"):
            assert not graded.db.scalar(
                f"SELECT COUNT(*) FROM {table} WHERE record_id = ?", (record_id,))

    def test_it_comes_back_whole(self, graded):  # noqa: F811
        record_id = extracted(graded)[0]
        before = rows(graded, record_id)
        engine = engine_for(graded)
        engine.resolve(record_id, "exclude", exclusion_code="E1", reason="x")
        engine.resolve(record_id, "include")
        assert rows(graded, record_id) == before
        assert not graded.db.scalar("SELECT COUNT(*) FROM set_aside_extraction")


class TestSeveral:
    def test_all_or_none(self, graded):  # noqa: F811
        good = extracted(graded)[0]
        with pytest.raises(EligibilityError, match="not an included"):
            engine_for(graded).exclude_many([(good, "E1", "a"), (99999, "E1", "b")])
        assert good in extracted(graded)

    def test_each_keeps_its_code_and_reason(self, graded):  # noqa: F811
        code = graded.exclusion_codes()[1]["code"]
        good = extracted(graded)[0]
        assert engine_for(graded).exclude_many([(good, code, "my reason")]) == 1
        row = graded.db.query_one(
            "SELECT * FROM fulltext_status WHERE record_id = ?", (good,))
        assert (row["decision"], row["exclusion_code"], row["source"]) == ("exclude", code, "human")


class TestTheList:
    def sheet(self, path, *body, head=("ID", "Title", "Code", "Reason")):
        book = Workbook()
        book.active.append(head)
        for row in body:
            book.active.append(row)
        book.save(path)
        return path

    INCLUDED = [{"id": 5, "title": "Trust in Guides"}, {"id": 8, "title": "Other"}]

    def test_it_is_read(self, tmp_path):
        path = self.sheet(tmp_path / "a.xlsx", (5, "Trust in guides", "E4", "why"))
        assert read_exclusion_list(path, self.INCLUDED) == [(5, "E4", "why")]

    @pytest.mark.parametrize("row, match", [
        ((5, "Other", "E4", ""), "another study"), ((7, "", "E4", ""), "not an included"),
        ((5, "", "", ""), "no code")])
    def test_a_doubtful_row_stops_everything(self, tmp_path, row, match):
        path = self.sheet(tmp_path / "a.xlsx", (8, "Other", "E5", ""), row)
        with pytest.raises(EligibilityError, match=match):
            read_exclusion_list(path, self.INCLUDED)

    def test_the_columns_are_needed(self, tmp_path):
        path = self.sheet(tmp_path / "a.xlsx", (5,), head=("Number",))
        with pytest.raises(EligibilityError, match="columns"):
            read_exclusion_list(path, self.INCLUDED)
