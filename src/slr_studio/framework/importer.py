"""Propositions written outside the application.

A reviewer may have written the propositions in the manuscript already. This
loads them from a file and holds them to the rule every proposition here has to
meet: each one names the links it rests on, by their two constructs, and one
that names a link not in the graded inventory stops the whole import.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from ..core.db import utc_now
from ..extraction.importer import MadeBy
from ..importers.normalise import normalise_title
from .engine import FrameworkEngine, FrameworkError

__all__ = ["read_proposition_file", "plan_propositions", "import_propositions", "FORMAT"]

FORMAT = "slr-propositions/1"


class ImportedLink(BaseModel):
    predictor: str = Field(min_length=1)
    outcome: str = Field(min_length=1)


class ImportedProposition(BaseModel):
    statement: str = Field(min_length=1)
    links: list[ImportedLink] = Field(min_length=1)
    mechanism: str = ""
    theories: list[str] = Field(default_factory=list)
    moderators: str = ""
    boundary_conditions: str = ""
    falsifying_test: str = ""
    element_kind: str = "evidenced_link"
    theme: str = ""


class PropositionFile(BaseModel):
    format: str
    made_by: MadeBy
    propositions: list[ImportedProposition] = Field(min_length=1)


@dataclass
class PropositionPlan:
    file: PropositionFile
    cited: list[list[int]] = field(default_factory=list)
    n_replaced: int = 0

    def describe(self) -> str:
        made = self.file.made_by
        text = (f"{len(self.cited)} proposition(s), written by {made.model}"
                f"{' (an AI)' if made.is_ai else ''}, citing "
                f"{len({i for ids in self.cited for i in ids})} graded link(s).")
        if self.n_replaced:
            text += (f"\n\nThey replace {self.n_replaced} drafted proposition(s) you have "
                     "not decided on. What you accepted, edited or rejected stays.")
        return text + "\n\nEach one waits for your decision."


def read_proposition_file(path: str | Path) -> PropositionFile:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise FrameworkError(f"This file could not be read: {exc}") from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise FrameworkError(f"This is not a propositions file ({FORMAT}).")
    try:
        return PropositionFile.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = " → ".join(str(p) for p in first["loc"])
        raise FrameworkError(f"The propositions file has a problem at {where}: "
                             f"{first['msg']}") from exc


def plan_propositions(engine: FrameworkEngine, file: PropositionFile) -> PropositionPlan:
    """Find the graded link behind every citation. Writes nothing."""
    known = {
        (normalise_title(link["predictor_name"]), normalise_title(link["outcome_name"])):
        link["id"] for link in engine._require_inventory()
    }
    plan = PropositionPlan(file)
    missing = []
    for number, item in enumerate(file.propositions, start=1):
        ids = []
        for link in item.links:
            found = known.get((normalise_title(link.predictor), normalise_title(link.outcome)))
            if found is None:
                missing.append(f"Proposition {number}: {link.predictor} → {link.outcome}")
            elif found not in ids:
                ids.append(found)
        plan.cited.append(ids)
    if missing:
        raise FrameworkError("These links are not in the graded inventory:\n"
                             + "\n".join(missing[:10]))
    plan.n_replaced = engine.db.scalar(
        "SELECT COUNT(*) FROM proposition WHERE status = 'proposed'") or 0
    return plan


def import_propositions(engine: FrameworkEngine, plan: PropositionPlan, *,
                        source: str = "", actor: str | None = None) -> int:
    """Store the propositions as proposed. The reviewer decides on each."""
    db = engine.db
    links = engine.inventory()
    themes = {normalise_title(t["name"]): t["id"] for t in engine.themes()}
    with db.transaction():
        undecided = "SELECT id FROM proposition WHERE status = 'proposed'"
        for table in ("proposition_link", "framework_element"):
            db.execute(f"DELETE FROM {table} WHERE proposition_id IN ({undecided})")
        db.execute("DELETE FROM proposition WHERE status = 'proposed'")
        number = db.scalar("SELECT MAX(number) FROM proposition") or 0
        for item, cited in zip(plan.file.propositions, plan.cited):
            number += 1
            proposition_id = db.insert("proposition", {
                "number": number, "theme_id": themes.get(normalise_title(item.theme)),
                "statement": item.statement, "mechanism": item.mechanism,
                "theories": json.dumps(item.theories), "moderators": item.moderators,
                "boundary_conditions": item.boundary_conditions,
                "falsifying_test": item.falsifying_test,
                "element_kind": item.element_kind, "created_at": utc_now()})
            for link_id in cited:
                db.insert("proposition_link", {"proposition_id": proposition_id,
                                               "graded_link_id": link_id})
            engine._store_element(item, proposition_id, cited, links)
        engine.audit.log(
            "framework", "propositions_imported", entity="proposition",
            detail={"source": source, "made_by": plan.file.made_by.model_dump(),
                    "n_imported": len(plan.cited), "n_replaced": plan.n_replaced},
            actor=actor or engine.audit.actor)
    return len(plan.cited)
