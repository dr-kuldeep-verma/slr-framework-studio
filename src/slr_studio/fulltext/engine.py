"""Assessing retrieved reports for eligibility.

One AI assessment per report, followed by a check the AI cannot talk its way
past: the words it quoted are looked for on the page it cited. Three outcomes
are kept apart, because they mean different things:

* **found on the cited page** — the assessment is grounded;
* **found elsewhere in the report** — a page number off by a little, which a
  reviewer can accept at a glance;
* **found nowhere** — the decision rests on words the report does not
  contain, so it is flagged and queued whatever it decided.

An exclusion here is final and is reported in the PRISMA diagram, so anything
borderline goes in front of a human rather than through.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from ..ai.base import ProviderError, RateLimitError
from ..ai.client import AIClient, BudgetExceeded, CostEstimate
from ..core.db import utc_now
from .pdf import PdfPage, find_quote
from .condense import condense_pages
from .prompts import (
    PROMPT_VERSION,
    assessor_system,
    code_system,
    code_user,
    eligibility_user,
    propose_codes_system,
    render_report,
    second_look_system,
    second_look_user,
)
from .schemas import CodeChoice, CodeProposals, EligibilityAnswer

__all__ = [
    "EligibilityEngine",
    "EligibilitySettings",
    "FullTextOutcome",
    "EligibilityError",
]

ProgressFn = Callable[[int, int, str], None]
StopFn = Callable[[], bool]

#: A second look sends the whole report; only a book would be cut at this.
SECOND_LOOK_CHARS = 250_000


class EligibilityError(RuntimeError):
    pass


@dataclass
class EligibilitySettings:
    max_tokens: int = 900
    #: How much of a report is sent. A long paper is trimmed, and the prompt
    #: says which pages were left out.
    max_report_chars: int = 60_000
    head_pages: int = 6
    budget_usd: float | None = None
    #: Send every include to a human as well. On by default: at this stage an
    #: inclusion decides what the review is made of.
    review_all_inclusions: bool = True
    #: Leave out what eligibility does not turn on: the reference list, the
    #: literature review and the results. See condense.py.
    trim: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "max_tokens": self.max_tokens,
            "max_report_chars": self.max_report_chars,
            "head_pages": self.head_pages,
            "budget_usd": self.budget_usd,
            "review_all_inclusions": self.review_all_inclusions,
            "trim": self.trim,
            "prompt_version": PROMPT_VERSION,
        }


@dataclass
class FullTextOutcome:
    run_id: int
    status: str = "finished"
    n_records: int = 0
    n_done: int = 0
    n_included: int = 0
    n_excluded: int = 0
    n_unclear: int = 0
    n_quotes_checked: int = 0
    n_quotes_on_cited_page: int = 0
    n_quotes_elsewhere: int = 0
    n_quotes_not_found: int = 0
    n_queued: int = 0
    n_calls: int = 0
    n_cached: int = 0
    cost_usd: float = 0.0
    messages: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "n_records": self.n_records,
            "n_done": self.n_done,
            "n_included": self.n_included,
            "n_excluded": self.n_excluded,
            "n_unclear": self.n_unclear,
            "n_quotes_checked": self.n_quotes_checked,
            "n_quotes_on_cited_page": self.n_quotes_on_cited_page,
            "n_quotes_elsewhere": self.n_quotes_elsewhere,
            "n_quotes_not_found": self.n_quotes_not_found,
            "n_queued": self.n_queued,
            "n_calls": self.n_calls,
            "n_cached": self.n_cached,
            "cost_usd": round(self.cost_usd, 4),
            "messages": list(self.messages),
        }


_RECORD_COLUMNS = "id, title, abstract, year, journal, doc_type, language, authors"


class EligibilityEngine:
    def __init__(
        self,
        project,
        client: AIClient,
        settings: EligibilitySettings | None = None,
    ) -> None:
        self.project = project
        self.db = project.db
        self.audit = project.audit
        self.client = client
        self.settings = settings or EligibilitySettings()
        if self.settings.budget_usd is not None:
            self.client.set_budget(self.settings.budget_usd)

    # -- what there is to do ----------------------------------------------

    def pending_records(self) -> list[dict[str, Any]]:
        """Retrieved reports with no eligibility decision yet."""
        return [
            dict(r)
            for r in self.db.query(
                f"SELECT {_RECORD_COLUMNS} FROM record r "
                "JOIN report rep ON rep.record_id = r.id AND rep.status = 'retrieved' "
                "WHERE r.active = 1 "
                "AND NOT EXISTS (SELECT 1 FROM fulltext_status f "
                "                WHERE f.record_id = r.id) ORDER BY r.id"
            )
        ]

    def _pages(self, record_id: int) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT page_no, text, ocr FROM report_page WHERE record_id = ? "
                "ORDER BY page_no",
                (record_id,),
            )
        ]

    def _sent(self, pages: list[dict[str, Any]], scope: str = "eligibility"):
        """The pages as the model is shown them. Quotations are checked against
        the stored pages, not against these."""
        return condense_pages(pages, scope) if self.settings.trim else pages

    def counts(self) -> dict[str, int]:
        row = self.db.query_one("SELECT * FROM v_prisma_fulltext")
        return dict(row) if row else {}

    def exclusion_reasons(self) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT * FROM v_fulltext_exclusion_reasons ORDER BY n DESC, exclusion_code"
            )
        ]

    # -- the protocol ------------------------------------------------------

    def _protocol(self) -> tuple[str, int | None]:
        current = self.project.protocol.current()
        if current is None:
            raise EligibilityError(
                "The protocol has not been locked. Eligibility decisions are "
                "final and are reported in the PRISMA diagram, so they must be "
                "traceable to a fixed protocol."
            )
        return current.content, current.id

    # -- estimating --------------------------------------------------------

    def estimate(self) -> CostEstimate:
        records = self.pending_records()
        protocol_text, _ = self._protocol()
        system = assessor_system(protocol_text, self.project.exclusion_codes())
        prompts: list[tuple[str, str]] = []
        for record in records:
            text, _ = render_report(
                self._sent(self._pages(record["id"])),
                max_chars=self.settings.max_report_chars,
                head_pages=self.settings.head_pages,
            )
            prompts.append((system, eligibility_user(record, text)))
        estimate = self.client.estimate(
            prompts, schema=EligibilityAnswer, expected_completion_tokens=220
        )
        estimate.notes.append(
            "Full texts are much longer than abstracts, so this stage costs "
            "far more per record than screening did."
        )
        return estimate

    # -- the run -----------------------------------------------------------

    def run(
        self,
        *,
        actor: str | None = None,
        on_progress: ProgressFn | None = None,
        should_stop: StopFn | None = None,
        limit: int | None = None,
        second_look: bool = False,
    ) -> FullTextOutcome:
        actor = actor or self.audit.actor
        protocol_text, protocol_id = self._protocol()
        system = assessor_system(protocol_text, self.project.exclusion_codes())

        records = self.unclear_to_settle() if second_look else self.pending_records()
        if second_look:
            system = second_look_system(protocol_text, self.project.exclusion_codes())
        if limit is not None:
            records = records[:limit]

        baseline = (self.client.n_calls, self.client.n_cached, self.client.spent_usd)
        run_id = self.db.insert(
            "fulltext_run",
            {
                "kind": "fulltext",
                "status": "running",
                "started_at": utc_now(),
                "provider": self.client.provider.name,
                "model": self.client.provider.model,
                "temperature": self.client.temperature,
                "prompt_version": PROMPT_VERSION,
                "protocol_version": protocol_id,
                "settings": json.dumps(
                    self.settings.as_dict() | {"second_look": second_look}),
                "note": "Second look at unclear reports" if second_look else "",
                "n_records": len(records),
            },
        )
        outcome = FullTextOutcome(run_id=run_id, n_records=len(records))

        for index, record in enumerate(records, start=1):
            if should_stop is not None and should_stop():
                outcome.status = "paused"
                outcome.messages.append(
                    f"Paused after {outcome.n_done} of {len(records)} reports. "
                    "Nothing already assessed will be asked again."
                )
                break
            try:
                self._assess(run_id, record, system, outcome, actor, second_look)
            except (BudgetExceeded, RateLimitError) as exc:
                outcome.status = "paused"
                outcome.messages.append(str(exc))
                break
            except ProviderError as exc:
                if not exc.retryable:
                    # Otherwise the run is listed as "running" for ever.
                    self.db.execute(
                        "UPDATE fulltext_run SET status = 'failed', finished_at = ?, "
                        "n_done = ?, note = ? WHERE id = ?",
                        (utc_now(), outcome.n_done, str(exc)[:500], run_id))
                    raise
                outcome.status = "paused"
                outcome.messages.append(f"The provider kept failing ({exc}).")
                break
            outcome.n_done = index
            if on_progress:
                on_progress(index, len(records), f"Assessed {index} of {len(records)}")

        counts = self.counts()
        outcome.n_included = counts.get("n_included", 0)
        outcome.n_excluded = counts.get("n_excluded", 0)
        outcome.n_unclear = counts.get("n_unclear", 0)
        outcome.n_calls = self.client.n_calls - baseline[0]
        outcome.n_cached = self.client.n_cached - baseline[1]
        outcome.cost_usd = round(self.client.spent_usd - baseline[2], 6)

        if outcome.n_quotes_not_found:
            outcome.messages.append(
                f"{outcome.n_quotes_not_found} assessment(s) quoted words that "
                "are not in the report at all. Those are flagged and queued "
                "for you whatever they decided."
            )
        self.db.execute(
            "UPDATE fulltext_run SET status = ?, finished_at = ?, n_done = ?, "
            "n_calls = ?, n_cached = ?, cost_usd = ? WHERE id = ?",
            (
                outcome.status,
                utc_now() if outcome.status != "paused" else None,
                outcome.n_done, outcome.n_calls, outcome.n_cached,
                outcome.cost_usd, run_id,
            ),
        )
        self.audit.log(
            "fulltext", "eligibility_run", entity="fulltext_run", entity_id=run_id,
            detail=outcome.as_dict(), actor=actor,
        )
        return outcome

    def _assess(
        self,
        run_id: int,
        record: dict[str, Any],
        system: str,
        outcome: FullTextOutcome,
        actor: str,
        second_look: bool = False,
    ) -> None:
        record_id = record["id"]
        pages = self._pages(record_id)
        report_text, shown = render_report(
            self._sent(pages, "whole" if second_look else "eligibility"),
            max_chars=SECOND_LOOK_CHARS if second_look else self.settings.max_report_chars,
            head_pages=self.settings.head_pages,
        )
        result = self.client.ask(
            "fulltext:second_look" if second_look else "fulltext:assess",
            system=system,
            user=(second_look_user(record, report_text, self._doubt(record_id))
                  if second_look else eligibility_user(record, report_text)),
            schema=EligibilityAnswer,
            entity="record",
            entity_id=record_id,
            max_tokens=self.settings.max_tokens,
        )
        answer: EligibilityAnswer = result.value
        if answer.decision == "exclude":
            # "E4 - not generative AI" means E4; a code the protocol does not
            # have is left as written, and _triage sends it to the reviewer.
            answer.exclusion_code = (
                self.valid_code(answer.exclusion_code) or answer.exclusion_code)

        location = find_quote(
            answer.quote,
            [PdfPage(page_no=p["page_no"], text=p["text"]) for p in pages],
            answer.quote_page,
        )
        if answer.quote:
            outcome.n_quotes_checked += 1
            if not location.found:
                outcome.n_quotes_not_found += 1
            elif location.on_cited_page:
                outcome.n_quotes_on_cited_page += 1
            else:
                outcome.n_quotes_elsewhere += 1

        with self.db.transaction():
            self._store_decision(
                run_id, record_id, "assessor", self.client.provider.model,
                answer, result.ai_call_id, location,
            )
            needs_review, reason, queue_reason = self._triage(answer, location)
            if second_look:
                self._close_queue(record_id, f"second look: {answer.decision}")
            self._set_status(
                record_id, answer.decision, answer.exclusion_code, "ai",
                self.client.provider.model,
                needs_review=needs_review, review_reason=reason,
            )
            if needs_review:
                self._queue(record_id, queue_reason, run_id, reason)
                outcome.n_queued += 1

    # -- the unclear ones --------------------------------------------------

    def unclear_to_settle(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query(
            f"SELECT {_RECORD_COLUMNS} FROM record r "
            "JOIN fulltext_status f ON f.record_id = r.id "
            "WHERE r.active = 1 AND f.decision = 'unclear' ORDER BY r.id")]

    def _doubt(self, record_id: int) -> str:
        reasons = [d["reason"] for d in self.decisions_for(record_id)
                   if d["decision"] == "unclear"]
        return reasons[-1] if reasons else "(not recorded)"

    def estimate_second_look(self) -> CostEstimate:
        protocol_text, _ = self._protocol()
        system = second_look_system(protocol_text, self.project.exclusion_codes())
        prompts = []
        for record in self.unclear_to_settle():
            text, _ = render_report(
                self._sent(self._pages(record["id"]), "whole"), max_chars=SECOND_LOOK_CHARS)
            prompts.append((system, second_look_user(record, text, self._doubt(record["id"]))))
        return self.client.estimate(
            prompts, schema=EligibilityAnswer, expected_completion_tokens=220)

    def _close_queue(self, record_id: int, resolution: str) -> None:
        self.db.execute(
            "UPDATE review_queue SET resolved_at = ?, resolution = ? "
            "WHERE record_id = ? AND stage = 'fulltext' AND resolved_at IS NULL",
            (utc_now(), resolution, record_id))

    # -- quotations --------------------------------------------------------

    def recheck_quotes(self) -> int:
        """Check again, without the AI, quotations that were not found.

        The check learns to read more PDFs over time (words split by a soft
        hyphen were once missed). Where the words are there after all, the
        report goes where it would have gone: an inclusion to be confirmed,
        an exclusion accepted, an unclear one still unclear.
        """
        fixed = 0
        rows = self.db.query(
            "SELECT f.record_id, f.decision FROM fulltext_status f "
            "WHERE f.source = 'ai' AND EXISTS (SELECT 1 FROM review_queue q "
            "  WHERE q.record_id = f.record_id AND q.stage = 'fulltext' "
            "  AND q.reason = 'quote_failed' AND q.resolved_at IS NULL)")
        for row in rows:
            record_id = row["record_id"]
            stored = self.db.query_one(
                "SELECT * FROM fulltext_decision WHERE record_id = ? "
                "AND reviewer_role = 'assessor' ORDER BY id DESC LIMIT 1", (record_id,))
            if stored is None or not stored["quote"] or stored["quote_verified"]:
                continue
            location = find_quote(
                stored["quote"],
                [PdfPage(page_no=p["page_no"], text=p["text"]) for p in self._pages(record_id)],
                stored["quote_page"])
            if not location.on_cited_page:
                continue
            answer = EligibilityAnswer(**{k: stored[k] for k in (
                "decision", "exclusion_code", "reason", "quote", "quote_page")})
            needs_review, reason, queue_reason = self._triage(answer, location)
            with self.db.transaction():
                self.db.execute(
                    "UPDATE fulltext_decision SET quote_verified = 1, quote_found_on = ?, "
                    "verify_detail = '' WHERE id = ?", (location.page_no, stored["id"]))
                self.db.execute(
                    "UPDATE fulltext_status SET needs_review = ?, review_reason = ? "
                    "WHERE record_id = ?", (int(needs_review), reason, record_id))
                self._close_queue(record_id, "quotation found on rechecking")
                if needs_review:
                    self._queue(record_id, queue_reason, None, reason)
                self.audit.log(
                    "fulltext", "quote_rechecked", entity="record", entity_id=record_id,
                    detail={"page": location.page_no, "decision": stored["decision"]})
            fixed += 1
        return fixed

    # -- accepting inclusions together -------------------------------------

    def inclusion_codes(self) -> str:
        """The inclusion criteria an included report meets: "IC1–IC5".

        Every one has to be met, so this is the same for each included
        report. "all inclusion criteria" when the protocol does not number
        them.
        """
        codes = re.findall(r"^\W*(I[CN]?\d+)\b",
                           str(self.project.info().get("inclusion_criteria") or ""), re.M)
        if not codes:
            return "all inclusion criteria"
        return codes[0] if len(codes) == 1 else f"{codes[0]}–{codes[-1]}"

    def inclusions_to_confirm(self) -> list[int]:
        return [int(r["record_id"]) for r in self.db.query(
            "SELECT DISTINCT q.record_id FROM review_queue q "
            "JOIN fulltext_status f ON f.record_id = q.record_id "
            "WHERE q.stage = 'fulltext' AND q.resolved_at IS NULL "
            "AND q.reason = 'confirm_inclusion' AND f.decision = 'include' "
            "AND f.source = 'ai' ORDER BY q.record_id")]

    def accept_inclusions(self, *, keep: int = 0, actor: str | None = None) -> int:
        """Accept the AI's inclusions together, leaving a random few to check.

        The decision stays the AI's: the reviewer has not read these, and
        the record does not say they have.
        """
        actor = actor or self.audit.actor
        ids = self.inclusions_to_confirm()
        kept = sorted(random.Random(len(ids)).sample(ids, min(max(keep, 0), len(ids))))
        accepted = [i for i in ids if i not in set(kept)]
        note = f"meets {self.inclusion_codes()}; accepted without individual reading"
        with self.db.transaction():
            for record_id in accepted:
                self.db.execute(
                    "UPDATE fulltext_status SET needs_review = 0, review_reason = ? "
                    "WHERE record_id = ?", (note, record_id))
                self._close_queue(record_id, "accepted in bulk")
            if accepted:
                self.audit.log(
                    "fulltext", "inclusions_accepted", detail={
                        "n": len(accepted), "criteria": self.inclusion_codes(),
                        "record_ids": accepted, "kept_for_checking": kept},
                    actor=actor)
        return len(accepted)

    def _triage(self, answer: EligibilityAnswer, location) -> tuple[bool, str, str]:
        """Decide whether a human has to look at this one, and why."""
        if answer.quote and not location.found:
            return (
                True,
                "the quotation supporting this decision is not in the report",
                "quote_failed",
            )
        if answer.decision == "unclear":
            return True, "the assessor could not settle it", "unclear"
        if answer.decision == "exclude" and not answer.quote:
            return (
                True,
                "excluded without quoting anything from the report",
                "quote_failed",
            )
        if answer.decision == "exclude" and not self.valid_code(answer.exclusion_code):
            return (
                True,
                f"excluded under {answer.exclusion_code!r}, which is not one of "
                "the protocol's codes",
                "unclear",
            )
        if answer.quote and not location.on_cited_page:
            return True, location.detail, "quote_failed"
        if answer.decision == "include" and self.settings.review_all_inclusions:
            return (
                True,
                "included: confirm before it enters the synthesis",
                "confirm_inclusion",
            )
        return False, "", ""

    def _store_decision(
        self,
        run_id: int | None,
        record_id: int,
        role: str,
        reviewer: str,
        answer: EligibilityAnswer,
        ai_call_id: int | None,
        location,
    ) -> int:
        payload = {
            "run_id": run_id,
            "record_id": record_id,
            "reviewer_role": role,
            "reviewer": reviewer,
            "decision": answer.decision,
            "exclusion_code": answer.exclusion_code,
            "reason": answer.reason,
            "quote": answer.quote,
            "quote_page": answer.quote_page,
            "quote_verified": 1 if (location and location.on_cited_page) else 0,
            "quote_found_on": location.page_no if location else None,
            "verify_detail": (location.detail if location else ""),
            "ai_call_id": ai_call_id,
            "created_at": utc_now(),
        }
        existing = self.db.query_one(
            "SELECT id FROM fulltext_decision WHERE record_id = ? "
            "AND reviewer_role = ? AND IFNULL(run_id, 0) = IFNULL(?, 0)",
            (record_id, role, run_id),
        )
        if existing is not None:
            assignments = ", ".join(f"{k} = :{k}" for k in payload)
            payload["id"] = existing["id"]
            self.db.execute(
                f"UPDATE fulltext_decision SET {assignments} WHERE id = :id", payload
            )
            return int(existing["id"])
        return self.db.insert("fulltext_decision", payload)

    def _set_status(
        self,
        record_id: int,
        decision: str,
        exclusion_code: str,
        source: str,
        decided_by: str,
        *,
        needs_review: bool = False,
        review_reason: str = "",
    ) -> None:
        self.db.execute(
            "INSERT INTO fulltext_status(record_id, decision, exclusion_code, "
            "  source, decided_by, decided_at, needs_review, review_reason) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(record_id) DO UPDATE SET decision = excluded.decision, "
            "  exclusion_code = excluded.exclusion_code, source = excluded.source, "
            "  decided_by = excluded.decided_by, decided_at = excluded.decided_at, "
            "  needs_review = excluded.needs_review, "
            "  review_reason = excluded.review_reason",
            (
                record_id, decision, exclusion_code, source, decided_by, utc_now(),
                1 if needs_review else 0, review_reason,
            ),
        )

    def _queue(self, record_id: int, reason: str, run_id: int | None, detail: str) -> None:
        existing = self.db.query_one(
            "SELECT id FROM review_queue WHERE record_id = ? AND reason = ? "
            "AND stage = 'fulltext' AND resolved_at IS NULL",
            (record_id, reason),
        )
        if existing is not None:
            return
        self.db.insert(
            "review_queue",
            {
                "record_id": record_id,
                "reason": reason,
                "detail": detail,
                "stage": "fulltext",
                "created_at": utc_now(),
            },
        )

    # -- the human queue ---------------------------------------------------

    def review_queue(self, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT q.*, r.title, r.year, r.journal, r.authors, r.doi, "
            "       f.decision AS current_decision, f.exclusion_code AS current_code, "
            "       f.source AS decided_how, f.review_reason, "
            "       rep.filename, rep.n_pages, rep.n_pages_ocr "
            "FROM review_queue q "
            "JOIN record r ON r.id = q.record_id "
            "LEFT JOIN fulltext_status f ON f.record_id = q.record_id "
            "LEFT JOIN report rep ON rep.record_id = q.record_id "
            "WHERE q.resolved_at IS NULL AND q.stage = 'fulltext' "
            "ORDER BY CASE q.reason WHEN 'quote_failed' THEN 0 "
            "                       WHEN 'unclear' THEN 1 "
            "                       WHEN 'conflict' THEN 2 ELSE 3 END, q.id LIMIT ?",
            (limit,),
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["authors"] = json.loads(item.get("authors") or "[]")
            except ValueError:
                item["authors"] = []
            item["assessments"] = self.decisions_for(item["record_id"])
            out.append(item)
        return out

    def decisions_for(self, record_id: int) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT reviewer_role, reviewer, decision, exclusion_code, reason, "
                "       quote, quote_page, quote_verified, quote_found_on, "
                "       verify_detail, created_at "
                "FROM fulltext_decision WHERE record_id = ? ORDER BY id",
                (record_id,),
            )
        ]

    def page_text(self, record_id: int, page_no: int) -> str:
        """The text of one page, so a reviewer can see the quotation in place."""
        row = self.db.query_one(
            "SELECT text FROM report_page WHERE record_id = ? AND page_no = ?",
            (record_id, page_no),
        )
        return str(row["text"]) if row else ""

    # -- the exclusion code ------------------------------------------------

    def valid_code(self, text: str) -> str:
        """The one protocol code ``text`` names, or "" if none or several."""
        named = {
            code["code"] for code in self.project.exclusion_codes()
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(code['code'])}(?![A-Za-z0-9])",
                         text or "", re.IGNORECASE)
        }
        return named.pop() if len(named) == 1 else ""

    def suggested_code(self, record_id: int) -> tuple[str, str]:
        """The code already on file for this report, and where it came from.

        Costs nothing: it reads what was written at full text. Title and
        abstract screening is not used, because the full text may since have
        settled that doubt. ("", "") when nothing names exactly one code.
        """
        for row in reversed(self.decisions_for(record_id)):
            who = "the AI's" if row["reviewer_role"] == "assessor" else "your"
            code = self.valid_code(row["exclusion_code"])
            if code:
                return code, f"from {who} full-text decision"
            code = self.valid_code(row["reason"]) if row["decision"] != "include" else ""
            if code:
                return code, f"named in {who} full-text reason"
        return "", ""

    def choose_code(self, record_id: int, note: str = "") -> CodeChoice:
        """Ask the model which code an exclusion belongs under. One call.

        The reviewer has already decided to exclude; this never changes a
        decision, and nothing is stored but the logged call. A code the
        protocol does not have comes back empty.
        """
        protocol_text, _ = self._protocol()
        record = self.db.query_one(
            f"SELECT {_RECORD_COLUMNS} FROM record WHERE id = ?", (record_id,))
        if record is None:
            raise EligibilityError(f"There is no record {record_id}.")
        report_text, _ = render_report(
            self._sent(self._pages(record_id)),
            max_chars=self.settings.max_report_chars,
            head_pages=self.settings.head_pages,
        )
        choice: CodeChoice = self.client.ask(
            "fulltext:code",
            system=code_system(protocol_text, self.project.exclusion_codes()),
            user=code_user(dict(record), report_text, note),
            schema=CodeChoice,
            entity="record",
            entity_id=record_id,
            max_tokens=self.settings.max_tokens,
        ).value
        choice.exclusion_code = self.valid_code(choice.exclusion_code)
        return choice

    def propose_codes(self, record_id: int, note: str = "") -> CodeProposals:
        """Ask the model what codes the list lacks. One call; adds nothing."""
        protocol_text, _ = self._protocol()
        record = self.db.query_one(
            f"SELECT {_RECORD_COLUMNS} FROM record WHERE id = ?", (record_id,))
        if record is None:
            raise EligibilityError(f"There is no record {record_id}.")
        report_text, _ = render_report(
            self._sent(self._pages(record_id)),
            max_chars=self.settings.max_report_chars,
            head_pages=self.settings.head_pages,
        )
        return self.client.ask(
            "fulltext:propose_codes",
            system=propose_codes_system(protocol_text, self.project.exclusion_codes()),
            user=code_user(dict(record), report_text, note),
            schema=CodeProposals,
            entity="record",
            entity_id=record_id,
            max_tokens=self.settings.max_tokens,
        ).value

    def judged_by_ai_only(self) -> list[int]:
        """Reports the AI kept or left unclear and no human has settled.

        These are the ones a new exclusion code could change. An exclusion
        already stands under an earlier code, and a human decision is final.
        """
        return [
            int(r["record_id"]) for r in self.db.query(
                "SELECT record_id FROM fulltext_status "
                "WHERE source = 'ai' AND decision <> 'exclude' ORDER BY record_id")
        ]

    def reopen_for_new_codes(self, *, actor: str | None = None) -> int:
        """Put those reports back in line for assessment under the new list.

        The earlier assessments stay in the decision history; only the
        standing decision is withdrawn, so the next run asks again.
        """
        ids = self.judged_by_ai_only()
        with self.db.transaction():
            for record_id in ids:
                self.db.execute(
                    "DELETE FROM fulltext_status WHERE record_id = ?", (record_id,))
                self.db.execute(
                    "UPDATE review_queue SET resolved_at = ?, resolution = ? "
                    "WHERE record_id = ? AND stage = 'fulltext' AND resolved_at IS NULL",
                    (utc_now(), "reassess under amended codes", record_id),
                )
            if ids:
                self.audit.log(
                    "fulltext", "reopened_for_new_codes",
                    detail={"n": len(ids), "record_ids": ids},
                    actor=actor or self.audit.actor,
                )
        return len(ids)

    def resolve(
        self,
        record_id: int,
        decision: str,
        *,
        exclusion_code: str = "",
        reason: str = "",
        actor: str | None = None,
    ) -> None:
        """A human settles a report. This always wins."""
        if decision not in ("include", "exclude", "unclear"):
            raise EligibilityError(f"{decision!r} is not a decision")
        if decision == "exclude" and not exclusion_code:
            raise EligibilityError(
                "An exclusion at full text needs a code: PRISMA reports these "
                "with their reasons."
            )
        if decision == "exclude" and exclusion_code == "Other" and not reason.strip():
            raise EligibilityError("'Other' needs the reason, in a few words.")
        actor = actor or self.audit.actor
        previous = self.db.query_one(
            "SELECT decision, exclusion_code, source FROM fulltext_status "
            "WHERE record_id = ?",
            (record_id,),
        )
        answer = EligibilityAnswer(
            decision=decision,
            exclusion_code=exclusion_code if decision == "exclude" else "",
            reason=reason or "Decided by the reviewer after reading the report.",
        )
        with self.db.transaction():
            self._store_decision(None, record_id, "human", actor, answer, None, None)
            self._set_status(
                record_id, decision, answer.exclusion_code, "human", actor
            )
            if decision == "include":
                self._bring_back(record_id)
            else:
                self._set_aside(record_id)
            self.db.execute(
                "UPDATE review_queue SET resolved_at = ?, resolution = ? "
                "WHERE record_id = ? AND stage = 'fulltext' AND resolved_at IS NULL",
                (utc_now(), decision, record_id),
            )
            if previous is not None and previous["decision"] != decision:
                self.audit.log_override(
                    "fulltext", "record", record_id, "eligibility",
                    {"decision": previous["decision"],
                     "exclusion_code": previous["exclusion_code"]},
                    {"decision": decision, "exclusion_code": answer.exclusion_code},
                    reason=reason, actor=actor,
                )
            else:
                self.audit.log(
                    "fulltext", "human_review", entity="record", entity_id=record_id,
                    detail={"decision": decision,
                            "exclusion_code": answer.exclusion_code,
                            "reason": reason,
                            "confirmed_ai": previous is not None},
                    actor=actor,
                )

    # -- a decision that changes after extraction ----------------------------

    def _set_aside(self, record_id: int) -> None:
        """Take a report's extraction out of everything that counts it.

        The synthesis, the gaps and the exports all read the extraction
        tables. A study excluded after it was extracted has to leave them, or
        it would go on voting. Its rows are kept in full and come back if the
        report is included again.
        """
        rows = {table: [dict(r) for r in self.db.query(
                    f"SELECT * FROM {table} WHERE record_id = ?", (record_id,))]
                for table in ("report_extraction", "relationship")}
        if not any(rows.values()):
            return
        now = utc_now()
        mine = "(SELECT id FROM relationship WHERE record_id = ?)"
        self.db.execute(
            "INSERT INTO set_aside_extraction(record_id, rows, created_at) VALUES(?, ?, ?) "
            "ON CONFLICT(record_id) DO UPDATE SET rows = excluded.rows, "
            "created_at = excluded.created_at",
            (record_id, json.dumps(rows, ensure_ascii=False), now))
        self.db.execute(f"DELETE FROM harmonised_relationship WHERE relationship_id IN {mine}",
                        (record_id,))
        self.db.execute(f"UPDATE gap_evidence SET relationship_id = NULL "
                        f"WHERE relationship_id IN {mine}", (record_id,))
        for table in ("relationship", "report_extraction"):
            self.db.execute(f"DELETE FROM {table} WHERE record_id = ?", (record_id,))
        self.db.execute(
            "UPDATE review_queue SET resolved_at = ?, resolution = 'report excluded' "
            "WHERE record_id = ? AND stage = 'extract' AND resolved_at IS NULL",
            (now, record_id))

    def _bring_back(self, record_id: int) -> None:
        row = self.db.query_one(
            "SELECT rows FROM set_aside_extraction WHERE record_id = ?", (record_id,))
        if row is None:
            return
        for table, rows in json.loads(row["rows"]).items():
            if self.db.query_one(f"SELECT 1 FROM {table} WHERE record_id = ?", (record_id,)):
                continue  # extracted afresh since
            for data in rows:
                self.db.insert(table, data)
        self.db.execute("DELETE FROM set_aside_extraction WHERE record_id = ?", (record_id,))

    def exclude_many(
        self, items: list[tuple[int, str, str]], *, actor: str | None = None
    ) -> int:
        """Exclude several included reports, each with its own code and reason."""
        codes = {c["code"] for c in self.project.exclusion_codes()} | {"Other"}
        included = {r["id"] for r in self.included_records()}
        for record_id, code, reason in items:
            if record_id not in included:
                raise EligibilityError(f"Report {record_id} is not an included study.")
            if code not in codes:
                raise EligibilityError(f"{code!r} is not one of this review's exclusion codes.")
        with self.db.transaction():
            for record_id, code, reason in items:
                self.resolve(record_id, "exclude", exclusion_code=code, reason=reason,
                             actor=actor)
        return len(items)

    # -- reporting ---------------------------------------------------------

    def runs(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query("SELECT * FROM fulltext_run ORDER BY id")]

    def included_records(self) -> list[dict[str, Any]]:
        """The studies the synthesis will be built from."""
        return [
            dict(r)
            for r in self.db.query(
                "SELECT r.id, r.title, r.year, r.journal, r.doi, r.authors "
                "FROM record r JOIN fulltext_status f ON f.record_id = r.id "
                "WHERE f.decision = 'include' ORDER BY r.year DESC, r.id"
            )
        ]

    def summary(self) -> dict[str, Any]:
        counts = self.counts()
        return counts | {
            "protocol_locked": self.project.protocol.is_locked(),
            "n_pending": len(self.pending_records()),
            "unverified_quotes": int(
                self.db.scalar(
                    "SELECT COUNT(*) FROM fulltext_decision "
                    "WHERE quote <> '' AND quote_verified = 0"
                ) or 0
            ),
            "quotes_not_found": int(
                self.db.scalar(
                    "SELECT COUNT(*) FROM fulltext_decision "
                    "WHERE quote <> '' AND quote_found_on IS NULL"
                ) or 0
            ),
        }
