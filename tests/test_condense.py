"""Sending less of each paper without losing what a step rests on."""

from slr_studio.fulltext.condense import condense_pages

BODY = "The survey measured how residents judged the scheme and what followed from it. "


def paper(**over):
    texts = {
        1: "A Study of Something\nAbstract\n" + BODY * 4 + "\n1. Introduction\n" + BODY * 6,
        2: "More of the introduction. " + BODY * 14,
        3: "2. Literature review\nLITREV " + BODY * 18,
        4: "3. Methods\nWe surveyed 412 visitors in Kerala.\n" + BODY * 22,
        5: "4. Results\nTrust predicted intention (β = 0.41).\n" + BODY * 14,
        6: "5. Discussion\nDISCUSS " + BODY * 14,
        7: "References\nSmith, J. (2020). Tables and trust. Journal, 1, 2-3.\n"
           + "Jones, K. (2019). Another paper. Journal, 4, 5.\n" * 30,
        8: "More, A. (2018). References go on. Journal.\nTable 3. Path results\nTrust 0.41 ***",
    } | over
    return [{"page_no": n, "text": t, "ocr": 0} for n, t in texts.items()]


def joined(pages):
    return "\n".join(p["text"] for p in pages)


class TestWhole:
    def test_the_reference_list_goes_and_later_tables_stay(self):
        text = joined(condense_pages(paper()))
        assert "Smith, J." not in text and "More, A." not in text
        assert "Path results" in text and "Reference list not shown" in text

    def test_the_rest_is_kept(self):
        text = joined(condense_pages(paper()))
        for part in ("LITREV", "412 visitors", "β = 0.41", "DISCUSS"):
            assert part in text

    def test_a_contents_page_is_not_the_reference_list(self):
        pages = paper()
        pages[0]["text"] = "Contents\nReferences\n" + pages[0]["text"]
        pages[6]["text"] = pages[6]["text"].replace("References\n", "")
        assert "412 visitors" in joined(condense_pages(pages))

    def test_pages_keep_their_numbers(self):
        by_page = {p["page_no"]: p["text"] for p in condense_pages(paper())}
        assert "412 visitors" in by_page[4] and "Path results" in by_page[8]

    def test_the_stored_pages_are_not_changed(self):
        pages = paper()
        before = [dict(p) for p in pages]
        condense_pages(pages, "eligibility")
        assert pages == before


class TestPerStep:
    def test_eligibility_gets_the_opening_and_the_methods(self):
        text = joined(condense_pages(paper(), "eligibility"))
        assert "Abstract" in text and "412 visitors" in text
        assert "LITREV" not in text and "DISCUSS" not in text
        assert "literature review not shown" in text and "Results onwards not shown" in text

    def test_extraction_keeps_the_results_and_after(self):
        text = joined(condense_pages(paper(), "extraction"))
        assert "β = 0.41" in text and "DISCUSS" in text and "Path results" in text
        assert "LITREV" not in text

    def test_without_a_methods_heading_everything_is_sent(self):
        pages = paper()
        pages[3]["text"] = pages[3]["text"].replace("3. Methods", "How we went about it here")
        text = joined(condense_pages(pages, "extraction"))
        assert "LITREV" in text and "Smith, J." not in text

    def test_a_short_methods_section_is_not_cut_at_the_first_results_heading(self):
        pages = paper()
        pages[3]["text"] = "3. Methods\nStudy 1 is brief."
        text = joined(condense_pages(pages, "eligibility"))
        assert "Study 1 is brief" in text and "β = 0.41" in text


def test_table_rows_are_not_run_together():
    rows = "Trust on intention to visit the site  0.41  0.03  <.001\nease of use on intention  0.12"
    pages = [{"page_no": 1, "text": rows, "ocr": 0}]
    assert condense_pages(pages)[0]["text"].count("\n") == 1
