"""The manuscript, section by section.

The model writes prose; it does not supply facts. Three rules hold it to that:

* **It is given the review's own records and nothing else**: the PRISMA
  counts, the graded links, the propositions, the gaps, and what each cited
  study found. Method, AI-use statement and reference list are not drafted
  at all. They are generated from the database.
* **Studies are cited by record number.** The number is turned into author
  and year from the record, so a study that does not exist cannot be cited.
* **Every number and citation in a draft is checked** against what the model
  was given. Whatever does not match is listed beside the section, for the
  reviewer to correct before the paper goes anywhere.

Where a paragraph needs literature from outside the review, the draft says
[ADD REFERENCE: ...] instead of naming one from memory.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

from pydantic import BaseModel

from ..ai.client import AIClient, BudgetExceeded, CostEstimate
from ..ai.base import AIError
from ..core.countries import countries_in
from ..core.db import utc_now

__all__ = ["SECTIONS", "Section", "ManuscriptEngine", "WritingError", "WritingOutcome",
           "CITATION"]

MAX_LINKS = 45
MAX_STUDIES = 90


class WritingError(RuntimeError):
    pass


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    words: int
    needs: tuple[str, ...]  # which facts the model is given
    brief: str
    from_records: bool = False


#: In the order they appear in the paper.
SECTIONS: tuple[Section, ...] = (
    Section("abstract", "Abstract", 220, ("counts", "links", "propositions"),
            "One paragraph: why the review was needed, what was reviewed, how evidence "
            "was compared, the three or four main findings with their counts, and what "
            "they mean."),
    Section("introduction", "Introduction", 600, ("counts", "links", "studies"),
            "The problem and why it matters; what is unsettled, shown with findings from "
            "the included studies that disagree; the review questions as a numbered list; "
            "what this review contributes."),
    Section("method", "Method", 0, (), "", from_records=True),
    Section("results", "Results", 1400, ("counts", "profile", "links", "studies"),
            "Start with the profile of the evidence. Then report the links in groups that "
            "belong together, each group under its own '### ' subheading, strongest "
            "evidence first. Give counts of studies for and against and name the "
            "exceptions. Say plainly where studies conflict and what might explain it."),
    Section("framework", "Framework and propositions", 700, ("links", "propositions"),
            "Explain how the links fit together as one framework, then state each "
            "proposition as **P1.**, **P2.** and so on, each followed by the evidence it "
            "rests on and how strong that evidence is."),
    Section("discussion", "Discussion", 900, ("links", "propositions", "studies"),
            "Two subsections: '### Theoretical implications' and '### Practical "
            "implications'. Argue only what the evidence supports."),
    Section("agenda", "Research agenda", 400, ("gaps", "links"),
            "The most important gaps and the study each one calls for. Say these are "
            "absences within the included studies, not in all literature."),
    Section("limitations", "Limitations", 250, ("counts", "profile"),
            "The limits of this review: its sources, its use of AI, reports not "
            "retrieved, vote counting, and the quality of the included studies."),
    Section("conclusion", "Conclusion", 180, ("links", "propositions"),
            "What is now known, what is not, and what should follow. No new evidence."),
)
_BY_KEY = {s.key: s for s in SECTIONS}

#: [#12] or [#12; #40] in brackets, [@12] as part of the sentence.
CITATION = re.compile(r"\[((?:#\d+)(?:\s*[;,]\s*#\d+)*)\]|\[@(\d+)\]")
_NUMBER = re.compile(r"(?<![\w#@.])\d[\d,]*(?:\.\d+)?")

_STYLE = """
Rules you must follow:
- Use only the facts given. Do not add a finding, a number, a study or a cause
  that is not there. Copy numbers exactly; do not round, add up or convert
  them.
- Cite an included study by its record number: [#12], or [#12; #40] for
  several, or [@12] where the authors are part of the sentence ("[@12] found
  that..."). Cite only studies listed under STUDIES or beside a link. Never
  write an author's name yourself.
- Where a sentence needs literature from outside this review, write
  [ADD REFERENCE: what is needed]. Never name such a work.
- "n of k" counts are counts of studies, not sizes of effect. Never say
  "proves" or "confirms"; say what the studies found.
- Write plain, exact academic prose for a journal. Vary sentence length. Do
  not use em dashes, rhetorical questions, "not only ... but also", or words
  such as crucial, pivotal, delve, landscape, underscore or tapestry.
  Subheadings are statements or topics, not questions.
- Do not repeat the section's own title. Separate paragraphs with a blank
  line. Use '### ' for subheadings and **bold** only for proposition labels.

Answer with a single JSON object and nothing else:
{"text": "<the section>"}
""".strip()


class SectionDraft(BaseModel):
    text: str


@dataclass
class WritingOutcome:
    status: str = "finished"
    written: list[str] = field(default_factory=list)
    n_problems: int = 0
    messages: list[str] = field(default_factory=list)


def _one_line(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


class ManuscriptEngine:
    def __init__(self, project, client: AIClient | None) -> None:
        self.project = project
        self.db = project.db
        self.audit = project.audit
        self.client = client

    # -- what is there -------------------------------------------------------

    def ready(self) -> bool:
        return bool(self.db.scalar("SELECT COUNT(*) FROM graded_link"))

    def sections(self) -> dict[str, dict[str, Any]]:
        rows = {}
        for row in self.db.query("SELECT * FROM manuscript_section"):
            data = dict(row)
            data["problems"] = json.loads(data["problems"] or "[]")
            rows[data["key"]] = data
        return rows

    # -- the facts -------------------------------------------------------------

    def _links(self) -> list[dict[str, Any]]:
        order = {"strong": 0, "moderate": 1, "contested": 2, "emerging": 3,
                 "tentative": 4, "asserted": 5}
        links = [dict(r) for r in self.db.query("SELECT * FROM v_graded_inventory")]
        links.sort(key=lambda r: (order.get(r["grade"], 9), -r["n_datasets"], r["id"]))
        # Contested links are often the most interesting thing a review finds,
        # so the best-studied of any grade come first.
        links.sort(key=lambda r: r["n_datasets"] < 3)
        return links[:MAX_LINKS]

    def _studies_behind(self, link: dict[str, Any]) -> list[int]:
        return [int(r["record_id"]) for r in self.db.query(
            "SELECT DISTINCT h.record_id FROM harmonised_relationship h "
            "JOIN construct p ON p.id = h.predictor_construct "
            "JOIN construct o ON o.id = h.outcome_construct "
            "WHERE h.counts = 1 AND p.name = ? AND o.name = ? ORDER BY h.record_id",
            (link["predictor"], link["outcome"]))]

    def facts(self, needs: tuple[str, ...]) -> tuple[str, set[int]]:
        """The text the model is given, and the studies it may cite."""
        info = self.project.info()
        blocks = [
            f"THE REVIEW\nTitle: {info['title']}\nAim: {info.get('objectives') or '(not stated)'}\n"
            f"Questions:\n" + "\n".join(
                f"- {q}" for q in (info.get("research_questions") or []))]
        cited: list[int] = []
        if "counts" in needs:
            blocks.append(self._counts_block())
        if "profile" in needs:
            blocks.append(self._profile_block())
        if "links" in needs or "studies" in needs:
            lines = []
            for link in self._links():
                ids = self._studies_behind(link)
                cited += [i for i in ids if i not in cited]
                shown = "; ".join(f"#{i}" for i in ids[:14])
                lines.append(
                    f"- {link['predictor']} → {link['outcome']}: {link['direction']}, "
                    f"grade {link['grade']}; {link['n_datasets']} dataset(s), "
                    f"{link['n_agree']} in this direction, {link['n_oppose']} against, "
                    f"{link['n_null']} no effect. Studies: {shown}"
                    + (f" and {len(ids) - 14} more" if len(ids) > 14 else ""))
            if "links" in needs:
                blocks.append(
                    "GRADED LINKS (best studied first; counts are of studies with separate "
                    "samples)\n" + "\n".join(lines))
        if "propositions" in needs:
            rows = self.db.query(
                "SELECT * FROM proposition WHERE status <> 'rejected' ORDER BY number, id")
            if rows:
                blocks.append("PROPOSITIONS\n" + "\n".join(
                    f"- P{n}: {r['statement']} Mechanism: {_one_line(r['mechanism'], 200)} "
                    f"Boundary: {_one_line(r['boundary_conditions'], 160)}"
                    for n, r in enumerate(rows, start=1)))
        if "gaps" in needs:
            rows = self.db.query(
                "SELECT statement, suggested_question FROM gap_register "
                "ORDER BY priority IS NULL, priority DESC, id LIMIT 14")
            if rows:
                blocks.append("GAPS WITHIN THE INCLUDED STUDIES\n" + "\n".join(
                    f"- {r['statement']}" + (f" Suggested study: {r['suggested_question']}"
                                             if r["suggested_question"] else "")
                    for r in rows))
        if "studies" in needs:
            lines = []
            for record_id in cited[:MAX_STUDIES]:
                row = self.db.query_one(
                    "SELECT r.year, e.country, e.design_family, e.sample_size, e.key_findings "
                    "FROM record r LEFT JOIN report_extraction e ON e.record_id = r.id "
                    "AND e.coder_role = 'ai' WHERE r.id = ?", (record_id,))
                lines.append(
                    f"#{record_id} ({row['year']}; {_one_line(row['country'] or '', 40)}; "
                    f"{(row['design_family'] or '').replace('_', ' ')}"
                    + (f"; n = {row['sample_size']}" if row["sample_size"] else "")
                    + f"): {_one_line(row['key_findings'] or '', 260)}")
            blocks.append("STUDIES\n" + "\n".join(lines))
        return "\n\n".join(blocks), set(cited)

    def _counts_block(self) -> str:
        from ..exports.prisma import read_counts

        c = read_counts(self.project)
        databases = "; ".join(f"{name or 'unnamed'} {n}" for name, n in c.databases)
        n_rel = self.db.scalar(
            "SELECT COUNT(*) FROM relationship WHERE coder_role = 'ai'") or 0
        n_constructs = self.db.scalar(
            "SELECT COUNT(*) FROM construct WHERE status = 'approved' AND is_residual = 0") or 0
        n_links = self.db.scalar("SELECT COUNT(*) FROM graded_link") or 0
        return (
            "THE FLOW OF STUDIES\n"
            f"Sources: {databases}. Identified {c.n_identified}; duplicates removed "
            f"{c.n_duplicates_removed}; screened {c.n_screened}; excluded at screening "
            f"{c.n_excluded_screening}; sought {c.n_sought}; not retrieved "
            f"{c.n_not_retrieved}; assessed in full {c.n_assessed}; excluded at full text "
            f"{c.n_excluded_fulltext}; included {c.n_included}.\n"
            f"Findings extracted: {n_rel}. Constructs: {n_constructs}. Links graded: "
            f"{n_links}.")

    def _profile_block(self) -> str:
        def tally(sql: str, limit: int = 8) -> str:
            return "; ".join(
                f"{str(r['k'] or 'not stated').replace('_', ' ')} {r['n']}"
                for r in self.db.query(sql + f" LIMIT {limit}"))

        source = ("FROM record r JOIN fulltext_status f ON f.record_id = r.id AND "
                  "f.decision = 'include' LEFT JOIN report_extraction e ON "
                  "e.record_id = r.id AND e.coder_role = 'ai' ")
        return "PROFILE OF THE INCLUDED STUDIES\n" + "\n".join([
            "Year: " + tally(f"SELECT r.year AS k, COUNT(*) AS n {source} GROUP BY 1 "
                             "ORDER BY 1 DESC", 12),
            "Design: " + tally(f"SELECT e.design_family AS k, COUNT(*) AS n {source} "
                               "GROUP BY 1 ORDER BY n DESC"),
            "Country of data (a study can count in several): " + "; ".join(
                f"{name} {n}" for name, n in Counter(
                    c for row in self.db.query(f"SELECT e.country AS k {source}")
                    for c in countries_in(row["k"])).most_common(8)),
            "Journal: " + tally(f"SELECT r.journal AS k, COUNT(*) AS n {source} "
                                "GROUP BY 1 ORDER BY n DESC", 6),
            "Methodological concern: " + tally(
                f"SELECT e.appraisal_concern AS k, COUNT(*) AS n {source} GROUP BY 1 "
                "ORDER BY n DESC"),
        ])

    # -- drafting --------------------------------------------------------------

    def _prompt(self, section: Section) -> tuple[str, str, set[int]]:
        text, cited = self.facts(section.needs)
        system = (
            "You are drafting one section of the manuscript of a systematic review, for "
            "a peer-reviewed journal.\n\n" + _STYLE)
        user = (
            f"{text}\n\nTHE SECTION TO WRITE: {section.title}\n{section.brief}\n"
            f"About {section.words} words.")
        return system, user, cited

    def to_write(self, keys: list[str] | None = None) -> list[Section]:
        """The asked-for sections, or every one not written yet."""
        have = self.sections()
        wanted = [_BY_KEY[k] for k in keys] if keys else [
            s for s in SECTIONS if s.key not in have]
        # The abstract summarises the rest, so it is drafted last.
        return sorted(wanted, key=lambda s: s.key == "abstract")

    def estimate(self, keys: list[str] | None = None) -> CostEstimate:
        self._require_links()
        todo = [s for s in self.to_write(keys) if not s.from_records]
        return self.client.estimate(
            [self._prompt(s)[:2] for s in todo], schema=SectionDraft,
            expected_completion_tokens=1200)

    def _require_links(self) -> None:
        if not self.ready():
            raise WritingError(
                "There is no graded evidence to write about yet. Finish Synthesise first; "
                "Framework and Gap Finder make the paper better but can come later.")

    def write(
        self,
        keys: list[str] | None = None,
        *,
        actor: str | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> WritingOutcome:
        self._require_links()
        actor = actor or self.audit.actor
        outcome = WritingOutcome()
        todo = self.to_write(keys)
        for index, section in enumerate(todo, start=1):
            if should_stop is not None and should_stop():
                outcome.status = "paused"
                outcome.messages.append("Stopped. The sections already written are kept.")
                break
            if section.from_records:
                self._store(section.key, self.method_text(), "record", [], None, actor)
            else:
                system, user, cited = self._prompt(section)
                try:
                    result = self.client.ask(
                        "write:section", system=system, user=user, schema=SectionDraft,
                        entity="manuscript_section", entity_id=section.key, max_tokens=4000)
                except (BudgetExceeded, AIError) as exc:
                    outcome.status = "paused"
                    outcome.messages.append(str(exc))
                    break
                text = result.value.text.strip()
                problems = self.check(text, user, cited)
                outcome.n_problems += len(problems)
                self._store(section.key, text, "ai", problems, result.ai_call_id, actor)
            outcome.written.append(section.key)
            if on_progress:
                on_progress(index, len(todo), f"Wrote {section.title}")
        return outcome

    def check(self, text: str, facts: str, cited: set[int]) -> list[str]:
        """What in a draft does not match what the model was given."""
        problems = []
        ids = {int(n) for match in CITATION.finditer(text)
               for n in re.findall(r"\d+", match[0])}
        for record_id in sorted(ids - cited):
            problems.append(f"It cites #{record_id}, which it was not given. Check or remove it.")
        known = {n.replace(",", "") for n in _NUMBER.findall(facts)}
        bare = CITATION.sub(" ", text)
        odd = []
        for number in _NUMBER.findall(bare):
            value = number.replace(",", "").rstrip(".")
            # Small whole numbers are counting words ("3 patterns stand out").
            if value in known or (value.isdigit() and int(value) <= 10) or value in odd:
                continue
            odd.append(value)
        if odd:
            problems.append(
                "These numbers are not in the review's records: " + ", ".join(odd[:12])
                + ". Check each one.")
        for need in re.findall(r"\[ADD REFERENCE:?\s*(.*?)\]", text):
            problems.append(f"Add a reference: {need or 'see the marked place'}.")
        return problems

    # -- the reviewer's hand -----------------------------------------------------

    def _store(self, key: str, text: str, source: str, problems: list[str],
               ai_call_id: int | None, actor: str) -> None:
        now = utc_now()
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO manuscript_section(key, text, source, problems, ai_call_id, "
                "created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET text = excluded.text, "
                "source = excluded.source, problems = excluded.problems, "
                "ai_call_id = excluded.ai_call_id, updated_at = excluded.updated_at",
                (key, text, source, json.dumps(problems, ensure_ascii=False), ai_call_id,
                 now, now))
            self.audit.log(
                "write", "section_written", entity="manuscript_section", entity_id=key,
                detail={"source": source, "n_words": len(text.split()),
                        "n_problems": len(problems)}, actor=actor)

    def save(self, key: str, text: str, *, actor: str | None = None) -> list[str]:
        """Keep the reviewer's version, and say what still does not match."""
        section = _BY_KEY[key]
        facts, cited = self.facts(section.needs) if section.needs else ("", set())
        known = {int(r["record_id"]) for r in self.db.query(
            "SELECT record_id FROM fulltext_status WHERE decision = 'include'")}
        problems = [] if section.from_records else self.check(text, facts, cited | known)
        self._store(key, text, "human", problems, None, actor or self.audit.actor)
        return problems

    def method_text(self) -> str:
        """The Method section, from the records. No model is asked."""
        from ..exports.methods import _paragraphs

        return "\n\n".join(f"### {heading}\n\n{prose}"
                           for heading, prose in _paragraphs(self.project))
