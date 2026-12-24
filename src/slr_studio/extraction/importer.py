"""Bringing in an extraction that was made outside the application.

A reviewer may have had the included papers read somewhere else: by a
colleague, or by a model in another tool. This module loads the result under
the same rules an extraction made here has to pass:

* every quotation is looked for on the page it cites, and what is not there
  is queued for the reviewer;
* the experiment rule and the appraisal check are applied;
* only studies the review included are accepted, matched by DOI or title;
* who or what made it is recorded and named in the AI-use statement.

A codebook, with the construct each label belongs to, can come in the same
file. It arrives *proposed*: nothing counts until the reviewer approves it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field, ValidationError

from ..core.db import utc_now
from ..core.hashing import sha256_text
from ..fulltext.pdf import PdfPage
from ..importers.normalise import normalise_doi, normalise_title
from .engine import ExtractionEngine, ExtractionError, ExtractionOutcome
from .schemas import Relationship, ReportExtraction

__all__ = ["ExtractionFile", "ImportPlan", "read_extraction_file", "plan_import",
           "import_extraction", "FORMAT"]

FORMAT = "slr-extraction/1"
PROVIDER = "imported"


class MadeBy(BaseModel):
    model: str = Field(min_length=1)
    is_ai: bool = True
    date: str = ""
    note: str = ""


class ImportedReport(BaseModel):
    title: str = ""
    doi: str = ""
    report: ReportExtraction
    relationships: list[Relationship] = Field(default_factory=list)


class ImportedConstruct(BaseModel):
    name: str = Field(min_length=1)
    definition: str = ""
    #: Which way counts as more, e.g. "higher trust in the AI".
    orientation: str = ""


class ImportedMapping(BaseModel):
    label: str = Field(min_length=1)
    belongs_to: str = ""  # a construct in the codebook; empty when it fits none
    reversed: bool = False


class ExtractionFile(BaseModel):
    format: str
    made_by: MadeBy
    reports: list[ImportedReport]
    codebook: list[ImportedConstruct] = Field(default_factory=list)
    mappings: list[ImportedMapping] = Field(default_factory=list)


@dataclass
class ImportPlan:
    """What importing the file would do, worked out before anything is written."""

    file: ExtractionFile
    matched: list[tuple[dict[str, Any], ImportedReport]] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    replaced: int = 0
    kept_human: list[int] = field(default_factory=list)
    still_missing: int = 0
    use_codebook: bool = False

    def describe(self) -> str:
        n_rel = sum(len(r.relationships) for _, r in self.matched)
        lines = [f"Made by: {self.file.made_by.model}",
                 f"{len(self.matched)} included report(s), {n_rel} relationship(s) to bring in."]
        if self.replaced:
            lines.append(f"{self.replaced} of them were already extracted by the AI here; "
                         "the imported version replaces those.")
        if self.kept_human:
            lines.append(f"{len(self.kept_human)} report(s) you have corrected yourself "
                         "are left as they are.")
        if self.unmatched:
            lines.append(f"{len(self.unmatched)} report(s) in the file are not included "
                         "studies of this review and are ignored.")
        if self.still_missing:
            lines.append(f"{self.still_missing} included report(s) are not in the file and "
                         "still need extracting.")
        if self.use_codebook:
            lines.append(f"A codebook of {len(self.file.codebook)} construct(s) comes with it. "
                         "It is added as proposed, for you to approve on Synthesise.")
        elif self.file.codebook:
            lines.append("The file has a codebook, but this review already has one, so "
                         "the file's is ignored.")
        return "\n".join(lines)


def read_extraction_file(path: str | Path) -> ExtractionFile:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ExtractionError(f"This file could not be read as JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ExtractionError(
            f'This is not an extraction file. It should say "format": "{FORMAT}".')
    try:
        return ExtractionFile.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = " → ".join(str(p) for p in first["loc"])
        raise ExtractionError(
            f"The file has {exc.error_count()} problem(s). The first is at "
            f"{where}: {first['msg']}") from exc


def _corrected_by_hand(db) -> set[int]:
    return {int(r["record_id"]) for r in db.query(
        "SELECT DISTINCT rel.record_id FROM human_override o "
        "JOIN relationship rel ON rel.id = CAST(o.entity_id AS INTEGER) "
        "WHERE o.stage = 'extract' AND o.entity = 'relationship'")}


def plan_import(engine: ExtractionEngine, file: ExtractionFile) -> ImportPlan:
    db = engine.db
    plan = ImportPlan(file=file)
    included = engine.included_records()
    dois = {r["id"]: r["doi"] for r in db.query("SELECT id, doi FROM record")}
    by_doi = {normalise_doi(dois[r["id"]]): r for r in included if dois.get(r["id"])}
    by_title = {normalise_title(r["title"] or ""): r for r in included}
    human = _corrected_by_hand(db)
    done = {int(r["record_id"]) for r in db.query(
        "SELECT record_id FROM report_extraction WHERE coder_role = 'ai'")}
    seen: set[int] = set()
    for item in file.reports:
        record = (by_doi.get(normalise_doi(item.doi)) if item.doi else None) or by_title.get(
            normalise_title(item.title)) if (item.doi or item.title) else None
        if record is None:
            plan.unmatched.append(item.title or item.doi or "(untitled)")
            continue
        if record["id"] in seen:
            continue
        seen.add(record["id"])
        if record["id"] in human:
            plan.kept_human.append(record["id"])
            continue
        plan.replaced += record["id"] in done
        plan.matched.append((record, item))
    plan.still_missing = sum(
        1 for r in included if r["id"] not in seen and r["id"] not in done)
    plan.use_codebook = bool(file.codebook) and not db.scalar(
        "SELECT COUNT(*) FROM construct WHERE is_residual = 0")
    return plan


def _log_call(engine: ExtractionEngine, stage: str, task: str, plan: ImportPlan,
              output: str, entity: str, entity_id: int) -> int | None:
    """A row in the call log, so the AI-use statement names the model."""
    made = plan.file.made_by
    if not made.is_ai:
        return None
    digest = sha256_text(made.note)
    return engine.db.insert("ai_call", {
        "stage": stage, "task": task, "provider": PROVIDER, "model": made.model,
        "model_version": "", "temperature": 0.0, "prompt_hash": digest,
        "input_hash": digest, "output": output, "output_hash": sha256_text(output),
        "entity": entity, "entity_id": str(entity_id),
        "created_at": made.date if len(made.date) >= 10 else utc_now(),
    })


def import_extraction(
    engine: ExtractionEngine,
    plan: ImportPlan,
    *,
    source: str = "",
    actor: str | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> ExtractionOutcome:
    """Store the planned reports. All of it, or nothing if anything fails."""
    db = engine.db
    actor = actor or engine.audit.actor
    _, protocol_id = engine._protocol()
    ids = [record["id"] for record, _ in plan.matched]
    if not ids:
        raise ExtractionError("Nothing in this file matches an included study.")
    marks = ",".join("?" * len(ids))
    used = db.scalar(
        f"SELECT (SELECT COUNT(*) FROM harmonised_relationship WHERE record_id IN ({marks}))"
        f" + (SELECT COUNT(*) FROM gap_evidence g JOIN relationship r ON r.id = "
        f"g.relationship_id WHERE r.record_id IN ({marks}))", (*ids, *ids))
    if used:
        raise ExtractionError(
            "The synthesis or the Gap Finder has already counted the present "
            "extraction of these reports, so it cannot be replaced.")

    made = plan.file.made_by
    with db.transaction():
        run_id = db.insert("extraction_run", {
            "kind": "extract", "status": "running", "started_at": utc_now(),
            "provider": PROVIDER, "model": made.model, "prompt_version": FORMAT,
            "protocol_version": protocol_id,
            "settings": json.dumps({"source": source, "made_by": made.model_dump()}),
            "n_records": len(ids), "note": "Imported from a file",
        })
        outcome = ExtractionOutcome(run_id=run_id, n_records=len(ids))
        for index, (record, item) in enumerate(plan.matched, start=1):
            record_id = record["id"]
            db.execute("DELETE FROM relationship WHERE record_id = ? AND coder_role = 'ai'",
                       (record_id,))
            db.execute(
                "UPDATE review_queue SET resolved_at = ?, resolution = 'replaced by an "
                "imported extraction' WHERE record_id = ? AND stage = 'extract' "
                "AND resolved_at IS NULL", (utc_now(), record_id))
            pages = [PdfPage(page_no=p["page_no"], text=p["text"])
                     for p in engine._pages(record_id)]
            call_id = _log_call(
                engine, "extract", "extract:imported", plan,
                item.model_dump_json(), "record", record_id)
            engine._store_report(run_id, record_id, "ai", made.model, item.report,
                                 call_id, pages, outcome)
            for position, relationship in enumerate(item.relationships, start=1):
                rel_id, problems = engine._store_relationship(
                    run_id, record_id, "ai", made.model, relationship, position,
                    call_id, pages, outcome)
                if problems:
                    text = "; ".join(p for p in problems if p)
                    db.execute("UPDATE relationship SET needs_review = 1, "
                               "review_reason = ? WHERE id = ?", (text, rel_id))
                    engine._queue(record_id, "quote_failed", run_id,
                                  f"{relationship.predictor_label} → "
                                  f"{relationship.outcome_label}: {text}")
                    outcome.n_queued += 1
            if not item.relationships:
                engine._queue(record_id, "nothing_extracted", run_id,
                              "No relationship was extracted from this report. Either it "
                              "states none, or the extraction missed them.")
                outcome.n_queued += 1
            outcome.n_done = index
            if on_progress:
                on_progress(index, len(ids), f"Checked {index} of {len(ids)}")
        if plan.use_codebook:
            outcome.messages.append(_import_codebook(engine, plan, run_id))
        db.execute(
            "UPDATE extraction_run SET status = 'finished', finished_at = ?, n_done = ?, "
            "n_relationships = ? WHERE id = ?",
            (utc_now(), outcome.n_done, outcome.n_relationships, run_id))
        engine.audit.log(
            "extract", "extraction_imported", entity="extraction_run", entity_id=run_id,
            detail=outcome.as_dict() | {
                "source": source, "made_by": made.model_dump(),
                "n_replaced": plan.replaced, "n_unmatched": len(plan.unmatched)},
            actor=actor)
    return outcome


def _import_codebook(engine: ExtractionEngine, plan: ImportPlan, run_id: int) -> str:
    from ..synthesis.engine import SynthesisEngine

    db = engine.db
    file = plan.file
    synthesis = SynthesisEngine(engine.project, engine.client)
    call_id = _log_call(
        engine, "synthesise", "synthesise:imported", plan,
        json.dumps([c.model_dump() for c in file.codebook], ensure_ascii=False),
        "extraction_run", run_id)
    now = utc_now()
    ids: dict[str, int] = {}
    for position, construct in enumerate(file.codebook, start=1):
        key = normalise_title(construct.name)
        if not key or key in ids:
            continue
        ids[key] = db.insert("construct", {
            "name": construct.name.strip(), "name_norm": key,
            "definition": construct.definition,
            "includes": json.dumps([construct.definition] if construct.definition else []),
            # The reviewer adopts these by approving the codebook, and can
            # change any of them on the Orientation tab.
            "orientation": construct.orientation or f"more {construct.name.strip()}",
            "orientation_set_by": "imported file", "orientation_set_at": now,
            "status": "proposed", "source": "ai" if file.made_by.is_ai else "human",
            "position": position, "ai_call_id": call_id, "created_at": now,
        })
    residual = synthesis._ensure_residual()
    wanted = {normalise_title(m.label): m for m in file.mappings}
    mapped = 0
    for row in synthesis._pending_labels():
        mapping = wanted.get(normalise_title(row["label"]))
        if mapping is None:
            continue
        construct_id = ids.get(normalise_title(mapping.belongs_to), residual)
        mapping_id = synthesis._store_mapping(
            row, construct_id, None, call_id, measured_as="",
            rationale="from the imported file", confidence=None,
            contestable=False, contest_reason="")
        db.execute("UPDATE label_mapping SET reversed = ? WHERE id = ?",
                   (int(mapping.reversed), mapping_id))
        mapped += 1
    left = len(synthesis._pending_labels())
    return (f"{len(ids)} construct(s) were added as proposed and {mapped} label(s) placed. "
            "Read and approve the codebook on Synthesise."
            + (f" {left} label(s) still need mapping." if left else ""))
