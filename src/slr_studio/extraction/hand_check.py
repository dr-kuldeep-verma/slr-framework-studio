"""A person checks a random sample of findings against the articles.

The machine reads every report, and a review has to say how often it misreads.
Only a person comparing findings with the pages can give that number. The
sample is drawn at random and is reproducible, what was shown is kept, and
each answer is stored with the name of the person and the time.

An answer never changes a finding. A wrong one is corrected separately, so the
error rate stays the rate of what was extracted.
"""

from __future__ import annotations

import json
import random
from typing import Any

from ..core.db import utc_now
from ..core.hashing import sha256_text
from ..synthesis.stats import wilson_interval
from .engine import ExtractionError

__all__ = ["ANSWERS", "HandCheck", "describe_finding"]

ANSWERS = {
    "correct": "Correct",
    "wrong_direction": "Wrong direction or significance",
    "wrong_variables": "Wrong variables",
    "not_found": "Not in the article",
    "cannot_tell": "Cannot tell",
}
WRONG = ("wrong_direction", "wrong_variables", "not_found")

_SAID = {
    "positive": "“{x}” RAISES “{y}”",
    "negative": "“{x}” LOWERS “{y}”",
    "none": "“{x}” has NO significant effect on “{y}”",
    "mixed": "“{x}” has MIXED effects on “{y}”",
    "unclear": "“{x}” is linked to “{y}”, direction not clear",
}


def describe_finding(finding: dict[str, Any]) -> str:
    """One extracted finding as a sentence a person can say yes or no to."""
    said = _describe(finding)
    if (finding.get("significance") == "not_significant"
            and finding["direction"] in ("positive", "negative")):
        said += " (NOT statistically significant)"
    return said


def _describe(finding: dict[str, Any]) -> str:
    x, y = finding["predictor_label"], finding["outcome_label"]
    direction, kind = finding["direction"], finding["relationship_type"]
    if kind == "moderation":
        how = {"positive": "it makes the effect stronger or more positive",
               "negative": "it makes the effect weaker or more negative",
               "none": "NO significant change", "mixed": "the change is mixed"}
        return (f"“{finding.get('moderator_label') or x}” changes the effect of “{x}” "
                f"on “{y}”: {how.get(direction, 'direction not clear')}")
    if kind == "mediation":
        how = {"positive": "the indirect effect is positive",
               "negative": "the indirect effect is negative",
               "none": "the indirect effect is NOT significant",
               "mixed": "the result is mixed"}
        return (f"“{x}” affects “{y}” THROUGH “{finding.get('mediator_label') or '?'}”: "
                f"{how.get(direction, 'direction not clear')}")
    return _SAID.get(direction, _SAID["unclear"]).format(x=x, y=y)


class HandCheck:
    def __init__(self, project) -> None:
        self.project = project
        self.db = project.db
        self.audit = project.audit

    def draw(self, n_reports: int = 5, per_report: int = 5) -> int:
        """Draw the sample. Only once: a second draw could be a kinder one."""
        if self.items():
            raise ExtractionError("A sample has already been drawn.")
        rows = self.db.query(
            "SELECT rel.*, r.stored_path FROM relationship rel "
            "JOIN report r ON r.record_id = rel.record_id "
            "WHERE rel.coder_role != 'second_coder' AND rel.quote != '' "
            "ORDER BY rel.record_id, rel.position, rel.id")
        by_report: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            by_report.setdefault(row["record_id"], []).append(dict(row))
        if not by_report:
            raise ExtractionError("There are no extracted findings to check yet.")
        info = self.project.info()
        seed = sha256_text(f"{info['created_at']}|{info['title']}|hand_check")
        rng = random.Random(int(seed[:16], 16))
        chosen = rng.sample(sorted(by_report), min(n_reports, len(by_report)))
        now, n = utc_now(), 0
        with self.db.transaction():
            for record_id in chosen:
                found = by_report[record_id]
                picked = rng.sample(range(len(found)), min(per_report, len(found)))
                for finding in (found[i] for i in sorted(picked)):
                    shown = {
                        "says": describe_finding(finding),
                        "statistics": "; ".join(
                            s for s in (finding["strength"], finding["statistic"]) if s),
                        "quote": finding["quote"], "page": finding["quote_page"],
                    }
                    self.db.execute(
                        "INSERT INTO hand_check(record_id, relationship_id, position, "
                        "shown, drawn_at) VALUES(?, ?, ?, ?, ?)",
                        (record_id, finding["id"], finding["position"],
                         json.dumps(shown, ensure_ascii=False), now))
                    n += 1
            self.audit.log("extract", "hand_check_drawn",
                           detail={"record_ids": chosen, "n_findings": n,
                                   "of_reports": len(by_report)})
        return n

    def items(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT h.*, r.title, r.year, p.stored_path FROM hand_check h "
            "JOIN record r ON r.id = h.record_id "
            "LEFT JOIN report p ON p.record_id = h.record_id ORDER BY h.id")
        return [dict(row) | json.loads(row["shown"]) for row in rows]

    def page_seen(self, item_id: int) -> None:
        self.db.execute("UPDATE hand_check SET page_seen_at = ? "
                        "WHERE id = ? AND page_seen_at IS NULL", (utc_now(), item_id))

    def answer(self, item_id: int, answer: str, *, note: str = "", person: str) -> None:
        if answer not in ANSWERS:
            raise ExtractionError(f"Unknown answer {answer!r}.")
        if not person.strip():
            raise ExtractionError("Write your name first, so the check is yours.")
        if answer in WRONG and not note.strip():
            raise ExtractionError("Write what the finding should say.")
        before = self.db.query_one("SELECT * FROM hand_check WHERE id = ?", (item_id,))
        if before is None:
            raise ExtractionError("That finding is not in the sample.")
        with self.db.transaction():
            self.db.execute(
                "UPDATE hand_check SET answer = ?, note = ?, checked_by = ?, "
                "answered_at = ? WHERE id = ?",
                (answer, note.strip(), person.strip(), utc_now(), item_id))
            self.audit.log("extract", "hand_check_answer", entity="relationship",
                           entity_id=before["relationship_id"],
                           detail={"person": person.strip(), "was": before["answer"],
                                   "now": answer, "note": note.strip()})

    def result(self) -> dict[str, Any]:
        items = self.items()
        done = [i for i in items if i["answer"]]
        judged = [i for i in done if i["answer"] != "cannot_tell"]
        wrong = sum(i["answer"] in WRONG for i in judged)
        span = wilson_interval(wrong, len(judged)) if judged else None
        return {
            "drawn": len(items), "done": len(done), "judged": len(judged),
            "wrong": wrong, "cannot_tell": len(done) - len(judged),
            "reports": len({i["record_id"] for i in items}),
            "people": sorted({i["checked_by"] for i in done}),
            "rate": wrong / len(judged) if judged else None,
            "low": span.low if span else None, "high": span.high if span else None,
        }

    def sentence(self) -> str:
        """What the Method section can say, once every finding has an answer."""
        r = self.result()
        if not r["drawn"] or r["done"] < r["drawn"] or not r["judged"]:
            return ""
        text = (f"{', '.join(r['people'])} compared {r['drawn']} randomly drawn findings "
                f"from {r['reports']} studies with the articles. {r['wrong']} of "
                f"{r['judged']} were wrong ({100 * r['rate']:.1f}%, 95% CI "
                f"{100 * r['low']:.1f}% to {100 * r['high']:.1f}%)")
        if r["cannot_tell"]:
            text += f"; {r['cannot_tell']} could not be judged"
        return text + "."
