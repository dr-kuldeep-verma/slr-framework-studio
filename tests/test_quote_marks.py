"""Marking a quotation on the page where it stands."""

import pytest

from slr_studio.fulltext.marks import find_marks, mark_quote


def words(*lines):
    """Words as PyMuPDF gives them, one line below the other."""
    out = []
    for n, line in enumerate(lines):
        x = 10.0
        for w, text in enumerate(line.split()):
            out.append((x, 20.0 * n, x + 6 * len(text), 20.0 * n + 12, text, 0, n, w))
            x += 6 * len(text) + 4
    return out


PAGE = words("Trust had a signiﬁcant effect on intention",
             "to adopt (β = 0.31, p < .01), and perceived infor-",
             "mation quality raised trust in the assistant.")


def test_ligatures_and_split_words_are_marked_whole():
    marks = mark_quote(PAGE, "perceived information quality raised trust")
    assert marks.exact and len(marks.boxes) == 2
    marks = mark_quote(PAGE, "a significant effect on intention to adopt (β = 0.31, p < .01)")
    assert marks.exact and len(marks.boxes) == 2
    assert marks.boxes[0][0] > 10  # begins at "a", not at the start of the line


def test_both_parts_of_a_shortened_quotation_are_marked():
    marks = mark_quote(PAGE, "Trust had ... raised trust in the assistant")
    assert marks.exact and len(marks.boxes) == 2
    assert marks.boxes[0][2] < 80


def test_a_reworded_quotation_gets_the_closest_passage():
    marks = mark_quote(PAGE, "perceived information quality clearly raised trust in the assistant")
    assert marks.boxes and not marks.exact


def test_words_that_are_not_there_are_not_marked():
    marks = mark_quote(PAGE, "enjoyment of the destination lowered the wish to return")
    assert not marks.boxes and not marks.exact
    assert not mark_quote([], "trust").boxes
    assert not mark_quote(PAGE, "").boxes


def test_a_wrong_page_number_leads_to_the_right_page():
    pymupdf = pytest.importorskip("pymupdf")
    document = pymupdf.open()
    for text in ("Nothing to see here", "Trust raised intention to book a hotel"):
        document.new_page().insert_text((72, 72), text)
    number, marks = find_marks(document, "Trust raised intention to book", 1)
    assert number == 2 and marks.exact
