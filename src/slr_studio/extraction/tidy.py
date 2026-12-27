"""Putting an extraction in order after the run.

Three things a run can leave behind, none of which needs a report to be
extracted again:

* **Quotations that are nearly right.** A model often leaves the statistics
  out of a sentence it quotes, or joins two halves of it. The article's own
  words are looked up and take the quotation's place, but only when
  every quoted word of substance stands there in order, and the article adds no
  "not" the quotation left out. No model is asked. A quotation that cannot
  be placed this way stays flagged.
* **Wrong page numbers.** The words are in the article, on another page.
* **Unanswered questions.** The reviewer's own questions that a report's
  answer left out: first looked for in the answer as it was logged, then
  asked again on their own.

The quotation as the model gave it stays in the audit log.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Callable

from pydantic import BaseModel, Field, field_validator

from ..ai.providers import parse_json_object
from ..fulltext.pdf import PdfPage, find_quote, normalise_for_match
from ..fulltext.prompts import render_report
from .again import own_answers, read_own_fields
from .schemas import answers_as_text

__all__ = ["article_wording", "tidy", "unanswered", "TidyOutcome", "OwnAnswers"]

_TOKEN = re.compile(r"[^\W_]+(?:[.,][0-9]+)*", re.UNICODE)
_NOT = {"not", "no", "nor", "neither", "never", "without", "insignificant",
        "nonsignificant", "unsupported", "rejected", "failed", "fails", "cannot"}
#: The only quoted words that may be missing from the article's passage. A
#: single different word of substance ("cognitive" for "affective") is another
#: finding, however alike the two sentences are.
_SMALL = {"a", "an", "the", "of", "to", "and", "in", "on", "that", "this", "these",
          "was", "were", "is", "are", "be", "s", "also", "by", "for", "with", "it"}
_SMALL_MISSING = 2
_SHORTEST = 6


class OwnAnswers(BaseModel):
    own_answers: dict[str, str] = Field(default_factory=dict)
    model_config = {"extra": "ignore"}

    @field_validator("own_answers", mode="before")
    @classmethod
    def _as_text(cls, value: object) -> object:
        return answers_as_text(value)


@dataclass
class TidyOutcome:
    n_reworded: int = 0
    n_repaged: int = 0
    n_not_found: int = 0
    n_recovered: int = 0
    n_asked: int = 0
    n_still_unanswered: int = 0

    def describe(self) -> str:
        return (
            f"{self.n_reworded} quotation(s) now give the article's own words, and "
            f"{self.n_repaged} have their page corrected. {self.n_not_found} could not "
            "be found and stay flagged. Your questions were answered for "
            f"{self.n_recovered + self.n_asked} more report(s)"
            + (f"; {self.n_still_unanswered} still have none." if self.n_still_unanswered
               else ".")
        )


def _words(text: str) -> list[tuple[str, int, int]]:
    out = []
    for match in _TOKEN.finditer(text):
        word = normalise_for_match(match[0]).replace(" ", "")
        if word:
            out.append((word, match.start(), match.end()))
    return out


def article_wording(quote: str, page_text: str) -> str | None:
    """The passage of the page this quotation was taken from, or None."""
    # A word split at a line end is one word on the page and in the quotation.
    text = re.sub(r"\u00ad\s*", "", page_text)
    text = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "", text)
    page = _words(text)
    quoted = [w for w, _, _ in _words(quote)]
    if len(quoted) < _SHORTEST or not page:
        return None
    words = [w for w, _, _ in page]
    anchor = SequenceMatcher(None, quoted, words, autojunk=False).find_longest_match()
    if anchor.size < 3:
        return None
    # Look only around the longest run of shared words, so a stray "the" on
    # the other side of the page cannot stretch the passage.
    reach = len(quoted) + 40
    low = max(0, anchor.b - reach)
    around = words[low:anchor.b + anchor.size + reach]
    blocks = [b for b in SequenceMatcher(None, quoted, around, autojunk=False)
              .get_matching_blocks() if b.size]
    while len(blocks) > 1 and blocks[0].size < 3 and (
            blocks[1].b - blocks[0].b - blocks[0].size > 12):
        blocks.pop(0)
    while len(blocks) > 1 and blocks[-1].size < 3 and (
            blocks[-1].b - blocks[-2].b - blocks[-2].size > 12):
        blocks.pop()
    found = {i for b in blocks for i in range(b.a, b.a + b.size)}
    missing = [w for i, w in enumerate(quoted) if i not in found]
    if len(missing) > _SMALL_MISSING or any(w not in _SMALL for w in missing):
        return None
    first, last = low + blocks[0].b, low + blocks[-1].b + blocks[-1].size - 1
    passage = words[first:last + 1]
    if len(passage) > 2 * len(quoted) + 30:
        return None
    if (_NOT & set(passage)) != (_NOT & set(quoted)):
        return None
    end = page[last][2]
    # The bracket right after the last word holds that result's own statistics.
    bracket = re.match(r"\s*\([^()]{1,160}(?:\([^()]{0,40}\)[^()]{0,120})*\)", text[end:])
    if bracket:
        end += bracket.end()
    return re.sub(r"\s+", " ", text[page[first][1]:end]).strip()


def _decimals(text: str) -> set[str]:
    return {d.lstrip("0") for d in re.findall(r"\d*\.\d+", text or "")}


def _quote_problem(part: str) -> bool:
    return part.strip().startswith("the quotation is")


def _fix_quotations(engine, outcome: TidyOutcome, on_progress, should_stop) -> None:
    db = engine.db
    rows = [dict(r) for r in db.query(
        "SELECT id, record_id, strength, statistic, quote, quote_page, quote_found_on, review_reason "
        "FROM relationship WHERE coder_role = 'ai' AND quote <> '' AND quote_verified = 0 "
        "ORDER BY record_id, position")]
    by_record: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_record.setdefault(row["record_id"], []).append(row)
    for done, (record_id, group) in enumerate(by_record.items(), start=1):
        if should_stop():
            return
        pages = {p["page_no"]: p["text"] for p in engine._pages(record_id)}
        objects = [PdfPage(page_no=n, text=t) for n, t in pages.items()]
        with db.transaction():
            for row in group:
                _fix_one(engine, row, pages, objects, outcome)
            _refresh_queue(db, record_id)
        on_progress(done, len(by_record), "Looking up quotations")


def _fix_one(engine, row, pages, objects, outcome: TidyOutcome) -> None:
    quote, page_no = row["quote"], row["quote_found_on"]
    if page_no is None:
        cited = row["quote_page"] or 1
        numbers = _decimals(f"{row['strength']} {row['statistic']}")
        candidates = []
        for number in sorted(pages, key=lambda n: (abs(n - cited), n)):
            wording = article_wording(quote, pages[number])
            if not wording or not find_quote(wording, objects, number).on_cited_page:
                continue
            given = _decimals(wording)
            if numbers and given and not given & numbers:
                continue  # the same sentence about another study's numbers
            candidates.append((wording, number))
        if candidates:
            # An article with several studies repeats its sentences; the one
            # that gives this finding's own numbers is the one quoted.
            quote, page_no = max(
                candidates, key=lambda c: len(_decimals(c[0]) & numbers))
    if page_no is None:
        outcome.n_not_found += 1
        return
    reworded = quote != row["quote"]
    rest = "; ".join(p for p in (row["review_reason"] or "").split("; ")
                     if p and not _quote_problem(p))
    engine.db.execute(
        "UPDATE relationship SET quote = ?, quote_page = ?, quote_found_on = ?, "
        "quote_verified = 1, verify_detail = ?, review_reason = ?, needs_review = ? "
        "WHERE id = ?",
        (quote, page_no, page_no,
         "given in the article's own words" if reworded else "page corrected",
         rest, int(bool(rest)), row["id"]))
    engine.audit.log(
        "extract", "quotation_tidied", actor="system", entity="relationship",
        entity_id=row["id"],
        detail={"from": row["quote"], "to": quote,
                "page_from": row["quote_page"], "page_to": page_no})
    if reworded:
        outcome.n_reworded += 1
    else:
        outcome.n_repaged += 1


def _refresh_queue(db, record_id: int) -> None:
    """Write the waiting item for this report again from what is still open."""
    from ..core.db import utc_now

    left = [dict(r) for r in db.query(
        "SELECT predictor_label, outcome_label, review_reason FROM relationship "
        "WHERE record_id = ? AND coder_role = 'ai' AND needs_review = 1 "
        "AND review_reason <> '' ORDER BY position", (record_id,))]
    for reason, wanted in (("quote_failed", True), ("direction_mismatch", False)):
        lines = []
        for row in left:
            parts = [p for p in row["review_reason"].split("; ") if p]
            direction = any(not _quote_problem(p) for p in parts)
            if direction != wanted:
                lines.append(f"{row['predictor_label']} → {row['outcome_label']}: "
                             + "; ".join(parts))
        db.execute(
            "UPDATE review_queue SET detail = ?, resolved_at = ?, resolution = ? "
            "WHERE record_id = ? AND stage = 'extract' AND reason = ? "
            "AND resolved_at IS NULL",
            ("\n".join(lines), None if lines else utc_now(),
             "" if lines else "quotation found", record_id, reason))


def unanswered(engine) -> list[dict[str, Any]]:
    """Included reports where one of the reviewer's questions has no entry."""
    names = [q["name"] for q in
             read_own_fields(engine.project.info()["extraction_questions"] or "")]
    if not names:
        return []
    out = []
    for row in engine.db.query(
            "SELECT id, record_id, own_answers, ai_call_id FROM report_extraction "
            "WHERE coder_role = 'ai' ORDER BY record_id"):
        have = own_answers(dict(row))
        if any(name not in have for name in names):
            out.append(dict(row) | {"have": have, "names": names})
    return out


def _logged_answers(engine, call_id) -> dict[str, str]:
    """Answers the model gave beside the report instead of inside it."""
    text = engine.db.scalar("SELECT output FROM ai_call WHERE id = ?", (call_id,)) or ""
    try:
        return answers_as_text(parse_json_object(text).get("own_answers"))
    except (ValueError, AttributeError):
        return {}


def _save_answers(engine, row, answers: dict[str, str]) -> bool:
    kept = row["have"] | {k: v for k, v in answers.items() if k in row["names"]}
    engine.db.execute("UPDATE report_extraction SET own_answers = ? WHERE id = ?",
                      (json.dumps(kept, ensure_ascii=False), row["id"]))
    return all(name in kept for name in row["names"])


def _ask_system(questions: list[dict[str, str]]) -> str:
    return (
        "You read one research report for a systematic review and answer a few "
        "questions about it, using only what the report says. Leave an answer "
        "empty when the report does not say.\n\n"
        + "\n".join(f"- {q['name']}: {q['question']}" for q in questions)
        + "\n\nReply with one JSON object and nothing else, with these names exactly:\n"
        + json.dumps({"own_answers": {q["name"]: "" for q in questions}}, ensure_ascii=False)
    )


def tidy(
    engine,
    *,
    ask: bool = True,
    on_progress: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    actor: str | None = None,
) -> TidyOutcome:
    on_progress = on_progress or (lambda *_: None)
    should_stop = should_stop or (lambda: False)
    outcome = TidyOutcome()
    _fix_quotations(engine, outcome, on_progress, should_stop)

    for row in unanswered(engine):
        if _save_answers(engine, row, _logged_answers(engine, row["ai_call_id"])):
            outcome.n_recovered += 1

    left = unanswered(engine)
    if ask and left:
        system = _ask_system(
            read_own_fields(engine.project.info()["extraction_questions"]))
        for done, row in enumerate(left, start=1):
            if should_stop():
                break
            result = engine.client.ask(
                "extract:questions", system=system, user=question_prompt(engine, row),
                schema=OwnAnswers, entity="record", entity_id=row["record_id"],
                max_tokens=600)
            answers = {n: "" for n in row["names"]} | result.value.own_answers
            _save_answers(engine, row, answers)
            outcome.n_asked += 1
            on_progress(done, len(left), "Asking your questions")
    outcome.n_still_unanswered = len(unanswered(engine))
    engine.audit.log(
        "extract", "extraction_tidied", entity="project", entity_id=1,
        actor=actor or engine.audit.actor, detail=dict(vars(outcome)))
    return outcome


def question_prompt(engine, row) -> str:
    text, _ = render_report(
        engine._sent(engine._pages(row["record_id"])),
        max_chars=engine.settings.max_report_chars,
        head_pages=engine.settings.head_pages)
    title = engine.db.scalar("SELECT title FROM record WHERE id = ?", (row["record_id"],))
    return f"Title: {title}\n\n{text}\n\nAnswer the questions about this report."
