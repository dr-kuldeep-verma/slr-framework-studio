"""The eligibility prompt, and how a report is laid before the assessor.

A full text is far longer than an abstract, so two decisions matter here.

**Pages are labelled.** The report is presented page by page, each one marked
with its number in the PDF, so a quotation can say where it came from and the
app can check it. An unlabelled wall of text makes page citation a guess.

**Long reports are trimmed, visibly.** A fifty-page paper with appendices
costs more to send than the eligibility question needs. The opening pages and
a sample of the rest are sent, and the prompt says plainly that pages were
omitted and which ones, so the assessor can answer "unclear" rather than
assume the missing pages held nothing.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "PROMPT_VERSION",
    "assessor_system",
    "code_system",
    "code_user",
    "propose_codes_system",
    "second_look_system",
    "second_look_user",
    "render_report",
    "eligibility_user",
]

PROMPT_VERSION = "fulltext-1.0"

_RULES = """
Rules you must follow:
- Judge only this report against the protocol. Do not use outside knowledge
  about the authors, the journal or the study.
- Work down the exclusion codes in order and name the FIRST one the report
  fails. Do not skip to a later code because it feels more important.
- Every decision must rest on something in the report. Copy up to twenty-five
  words from it as `quote`, and give the PDF page number you copied them from
  as `quote_page`. Pages are labelled in the text below.
- The quotation is checked against that page automatically. Copy it exactly;
  do not tidy it, paraphrase it, or reconstruct it from memory. A quotation
  that cannot be found is treated as a failure of the assessment.
- If the report does not settle the question, or if the pages you would need
  were not included, answer "unclear" and say so. Do not guess.

Answer with a single JSON object and nothing else:
{"decision": "include" | "exclude" | "unclear",
 "exclusion_code": "<code, or empty when including>",
 "reason": "<one or two sentences>",
 "quote": "<up to twenty-five words copied exactly from the report>",
 "quote_page": <the PDF page number the quotation is on>}
""".strip()


def _criteria_block(protocol_text: str, exclusion_codes: list[dict[str, Any]]) -> str:
    lines = ["THE PROTOCOL", "", protocol_text.strip(), "", "EXCLUSION CODES, IN ORDER", ""]
    if exclusion_codes:
        for code in exclusion_codes:
            definition = code.get("definition") or ""
            lines.append(
                f"{code['position']}. {code['code']} — {code['label']}: {definition}"
            )
    else:
        lines.append("(none defined)")
    return "\n".join(lines)


def assessor_system(protocol_text: str, exclusion_codes: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        [
            "You are assessing the full text of a report for eligibility in a "
            "systematic review that follows PRISMA 2020.",
            "This is the last stage at which a study can be excluded. An "
            "exclusion here is final and must be defensible: it will be "
            "reported, with its reason, in the PRISMA flow diagram.",
            _criteria_block(protocol_text, exclusion_codes),
            _RULES,
        ]
    )


def second_look_system(protocol_text: str, exclusion_codes: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        [
            "You are giving a second and last look to a report whose "
            "eligibility a first assessment left unsettled, in a systematic "
            "review that follows PRISMA 2020.",
            "This time you are given the whole report, and the reviewer wants "
            "it decided. An exclusion is final and is reported with its reason.",
            _criteria_block(protocol_text, exclusion_codes),
            "Rules you must follow:\n"
            "- Judge only this report against the protocol, not from outside "
            "knowledge.\n"
            "- Include it if the report shows that it meets the inclusion "
            "criteria.\n"
            "- Exclude it if it fails a code, or if after reading all of it a "
            "criterion is still not shown to be met: a study whose eligibility "
            "cannot be established from its own report is not eligible. Name "
            "the FIRST code concerned, and say in the reason what the report "
            "does not establish.\n"
            '- Answer "unclear" only if the text is not the indexed article, '
            "or cannot be read.\n"
            "- Copy up to twenty-five words exactly from the report as `quote`: "
            "the passage that comes closest to settling the question. Give the "
            "PDF page it is on as `quote_page`. It is checked automatically.\n\n"
            "Answer with a single JSON object and nothing else:\n"
            '{"decision": "include" | "exclude" | "unclear", '
            '"exclusion_code": "<code, or empty when including>", '
            '"reason": "<one or two sentences>", '
            '"quote": "<words copied exactly>", "quote_page": <page number>}',
        ]
    )


def second_look_user(record: dict[str, Any], report_text: str, earlier: str) -> str:
    return (f"WHAT THE FIRST ASSESSMENT COULD NOT SETTLE: {earlier}\n\n"
            + eligibility_user(record, report_text))


def code_system(protocol_text: str, exclusion_codes: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        [
            "You are naming the exclusion code for a report the reviewer has "
            "decided to exclude from a systematic review at full text.",
            "The decision to exclude is the reviewer's and is already made. "
            "Your only task is to say which code it belongs under.",
            _criteria_block(protocol_text, exclusion_codes),
            "Work down the codes in order and name the FIRST one the report "
            "fails, judging from the report and from the reviewer's note if "
            "there is one. If the report fails none of them, leave the code "
            "empty and say so; do not force one.\n\n"
            "Answer with a single JSON object and nothing else:\n"
            '{"exclusion_code": "<code, or empty if none fits>", '
            '"reason": "<one sentence>"}',
        ]
    )


def propose_codes_system(protocol_text: str, exclusion_codes: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        [
            "You are proposing additional exclusion codes for a systematic "
            "review whose reviewer finds the present list incomplete at full "
            "text.",
            _criteria_block(protocol_text, exclusion_codes),
            "Rules you must follow:\n"
            "- Propose up to five codes that the present list does not already "
            "cover, each following from the review's own questions and "
            "inclusion criteria.\n"
            "- A code must be a general rule that can be applied in the same "
            "way to every report. Never write one that fits a single report, "
            "and never one that turns on a study's results, their direction or "
            "their significance.\n"
            "- The report the reviewer is looking at, and their note, show "
            "what prompted this. If that report meets the inclusion criteria, "
            "say so plainly in the comment.\n"
            "- Give each code a name of two to five words and a one-sentence "
            "definition with examples, in the style of the present list.\n"
            "- If nothing sensible is missing, return an empty list and say so.\n\n"
            "Answer with a single JSON object and nothing else:\n"
            '{"codes": [{"label": "<name>", "definition": "<one sentence>"}], '
            '"comment": "<one or two sentences>"}',
        ]
    )


def code_user(record: dict[str, Any], report_text: str, note: str = "") -> str:
    text = eligibility_user(record, report_text)
    return f"THE REVIEWER'S NOTE: {note}\n\n{text}" if note else text


def render_report(
    pages: list[dict[str, Any]],
    *,
    max_chars: int = 60_000,
    head_pages: int = 6,
) -> tuple[str, list[int]]:
    """Lay out the report for the assessor.

    Returns the text and the list of page numbers actually included. The
    opening pages carry the title, abstract, methods and usually enough to
    decide eligibility, so they are kept whole; later pages are added until
    the budget runs out. Whatever is dropped is announced in the text.
    """
    if not pages:
        return "(no text could be read from this report)", []

    blocks: list[tuple[int, str]] = []
    budget = max_chars

    ordered = sorted(pages, key=lambda p: p["page_no"])
    head = ordered[:head_pages]
    tail = ordered[head_pages:]

    for page in head + tail:
        text = (page.get("text") or "").strip()
        if not text:
            continue
        marker = f"[PDF page {page['page_no']}"
        if page.get("ocr"):
            marker += ", read by OCR and possibly imperfect"
        marker += "]"
        block = f"{marker}\n{text}"
        if len(block) > budget:
            if page["page_no"] in [p["page_no"] for p in head]:
                # Never silently truncate an opening page: say so in place.
                block = block[:budget] + "\n[... the rest of this page was omitted]"
            else:
                continue
        blocks.append((page["page_no"], block))
        budget -= len(block)
        if budget <= 0:
            break

    blocks.sort(key=lambda pair: pair[0])
    included = [page_no for page_no, _ in blocks]
    omitted = [p["page_no"] for p in ordered if p["page_no"] not in included]
    header = ["THE REPORT"]
    if omitted:
        header.append(
            f"Note: this report has {len(ordered)} pages and "
            f"{len(included)} are shown below. Pages "
            f"{', '.join(str(p) for p in omitted)} were omitted for length. If "
            "you would need them to decide, answer \"unclear\" and say which "
            "pages you would need."
        )
    # Pages are emitted in reading order so a page number means what it says.
    body = (
        "\n\n".join(block for _, block in blocks)
        if blocks
        else "(no text could be read from this report)"
    )
    return "\n\n".join(header) + "\n\n" + body, included


def eligibility_user(record: dict[str, Any], report_text: str) -> str:
    bibliographic = [
        "THE RECORD AS INDEXED",
        f"Title: {record.get('title') or '(no title)'}",
        f"Year: {record.get('year') or 'not stated'}",
        f"Publication: {record.get('journal') or 'not stated'}",
        f"Type: {record.get('doc_type') or 'not stated'}",
    ]
    return "\n".join(bibliographic) + "\n\n" + report_text + (
        "\n\nAssess this report against the protocol."
    )
