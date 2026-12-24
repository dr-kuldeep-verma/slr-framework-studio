"""Corrections to findings that were checked outside the application.

Someone re-reads a set of extracted findings, in a spreadsheet or with another
tool, and some of them turn out wrong. This loads those corrections from a file.
A correction applies only when the study, the finding and its present value all
match, so a file made for an older extraction changes nothing.

A correction made by a person is recorded as a human override. One made by a
model is not: it is logged under the model's name, so the count of what the
reviewer changed stays true.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from ..importers.normalise import normalise_doi, normalise_title
from .engine import ExtractionEngine, ExtractionError
from .importer import MadeBy

__all__ = ["CorrectionFile", "CorrectionPlan", "read_correction_file",
           "plan_corrections", "apply_corrections", "FORMAT"]

FORMAT = "slr-corrections/1"
Direction = Literal["positive", "negative", "none", "mixed", "unclear"]


class Correction(BaseModel):
    doi: str = ""
    title: str = ""
    position: int = Field(ge=1)  # the finding's place in the report's list, from 1
    predictor_label: str
    outcome_label: str
    direction_was: Direction
    direction: Direction
    significance: str = ""
    reason: str = Field(min_length=1)


class CorrectionFile(BaseModel):
    format: str
    made_by: MadeBy
    corrections: list[Correction] = Field(min_length=1)


@dataclass
class CorrectionPlan:
    file: CorrectionFile
    matched: list[tuple[int, Correction]] = field(default_factory=list)
    already: int = 0
    problems: list[str] = field(default_factory=list)

    def describe(self) -> str:
        made = self.file.made_by
        lines = [f"{len(self.matched)} finding(s) will be changed. The corrections were "
                 f"made by {made.model}{' (an AI)' if made.is_ai else ''}."]
        if self.already:
            lines.append(f"{self.already} already have the corrected value.")
        if self.problems:
            lines.append(f"{len(self.problems)} could not be matched and will be left "
                         "alone:\n" + "\n".join(self.problems[:8]))
        return "\n\n".join(lines)


def read_correction_file(path: str | Path) -> CorrectionFile:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ExtractionError(f"This file could not be read: {exc}") from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ExtractionError(f"This is not a corrections file ({FORMAT}).")
    try:
        return CorrectionFile.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = " → ".join(str(p) for p in first["loc"])
        raise ExtractionError(f"The corrections file has a problem at {where}: "
                              f"{first['msg']}") from exc


def plan_corrections(engine: ExtractionEngine, file: CorrectionFile) -> CorrectionPlan:
    """Match every correction to a finding. Writes nothing."""
    plan = CorrectionPlan(file)
    by_doi: dict[str, int] = {}
    by_title: dict[str, int] = {}
    for record in engine.included_records():
        if doi := normalise_doi(record.get("doi") or ""):
            by_doi[doi] = record["id"]
        by_title[normalise_title(record["title"] or "")] = record["id"]
    seen: set[int] = set()
    for item in file.corrections:
        name = f"{item.doi or item.title}, finding {item.position}"
        record_id = by_doi.get(normalise_doi(item.doi) or "-") or by_title.get(
            normalise_title(item.title) or "-")
        if record_id is None:
            plan.problems.append(f"{name}: not an included study")
            continue
        found = engine.db.query_one(
            "SELECT * FROM relationship WHERE record_id = ? AND coder_role = 'ai' "
            "AND position = ? AND predictor_label = ? AND outcome_label = ?",
            (record_id, item.position, item.predictor_label, item.outcome_label))
        if found is None:
            plan.problems.append(f"{name}: no such finding")
        elif found["id"] in seen:
            plan.problems.append(f"{name}: corrected twice in this file")
        elif found["direction"] == item.direction:
            plan.already += 1
        elif found["direction"] != item.direction_was:
            plan.problems.append(f"{name}: it now says {found['direction']}, "
                                 f"not {item.direction_was}")
        else:
            seen.add(found["id"])
            plan.matched.append((found["id"], item))
    return plan


def apply_corrections(engine: ExtractionEngine, plan: CorrectionPlan, *,
                      source: str = "", actor: str | None = None) -> int:
    """Apply the matched corrections, all of them or none."""
    db, made = engine.db, plan.file.made_by
    actor = actor or engine.audit.actor
    if not plan.matched:
        raise ExtractionError("Nothing in this file matches a finding here.")
    with db.transaction():
        for relationship_id, item in plan.matched:
            fields: dict[str, Any] = {"direction": item.direction}
            if item.significance:
                fields["significance"] = item.significance
            if not made.is_ai:
                engine.correct_relationship(relationship_id, actor=actor,
                                            reason=item.reason, **fields)
                continue
            db.execute(
                f"UPDATE relationship SET {', '.join(f'{k} = :{k}' for k in fields)}, "
                "coder = :coder WHERE id = :id",
                fields | {"id": relationship_id, "coder": made.model})
            engine.audit.log(
                "extract", "ai_correction", entity="relationship",
                entity_id=relationship_id, actor=actor,
                detail={"made_by": made.model, "was": item.direction_was,
                        "now": item.direction, "reason": item.reason})
        engine.audit.log(
            "extract", "corrections_imported", entity="relationship",
            entity_id="", actor=actor,
            detail={"source": source, "made_by": made.model_dump(),
                    "n_changed": len(plan.matched), "n_already": plan.already,
                    "n_unmatched": len(plan.problems)})
    return len(plan.matched)
