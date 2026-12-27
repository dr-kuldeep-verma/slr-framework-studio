"""Extracting the included reports again, from nothing.

The present extraction and everything counted from it leave the review, so a
new reading cannot mix with an old one. A complete copy of the review is
written first, beside it, and can be opened like any other review.

What the reviewer decided about the studies and the constructs stays: the
inclusion decisions, the approved codebook with its orientations, the themes
and which reports share a survey. Propositions stay as drafts to read again,
because the evidence under them is about to change.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ..core.db import utc_now
from .engine import ExtractionError

__all__ = ["what_would_go", "start_again", "OWN_FIELD_LIMIT", "read_own_fields"]

OWN_FIELD_LIMIT = 12

#: Cleared in this order, so nothing is left pointing at a removed row.
_CLEARED = (
    "direction_link", "sensitivity_result", "contradiction", "link_vote",
    "harmonised_relationship", "hand_check", "label_mapping",
    "dataset_member", "dataset",
)


def read_own_fields(text: str) -> list[dict[str, str]]:
    """The reviewer's own questions, one to a line: ``name: what to record``."""
    fields: list[dict[str, str]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        name, separator, question = line.partition(":")
        name, question = name.strip(), question.strip()
        if not separator or not name or not question:
            raise ExtractionError(
                f"Write each question as name: what to record. This line is not: {line.strip()}")
        if name.casefold() in {f["name"].casefold() for f in fields}:
            raise ExtractionError(f"Two questions are both called {name}.")
        fields.append({"name": name, "question": question})
    if len(fields) > OWN_FIELD_LIMIT:
        raise ExtractionError(f"At most {OWN_FIELD_LIMIT} questions can be asked.")
    return fields


def what_would_go(project) -> dict[str, int]:
    count = project.db.scalar
    return {
        "reports": count("SELECT COUNT(*) FROM report_extraction WHERE coder_role = 'ai'") or 0,
        "relationships": count("SELECT COUNT(*) FROM relationship WHERE coder_role = 'ai'") or 0,
        "hand_checks": count("SELECT COUNT(*) FROM hand_check WHERE answer <> ''") or 0,
        "set_aside": count("SELECT COUNT(*) FROM set_aside_extraction") or 0,
        "propositions": count(
            "SELECT COUNT(*) FROM proposition WHERE status IN ('accepted','edited')") or 0,
    }


def _copy_review(project) -> Path:
    stamp = utc_now().replace(":", "").replace("-", "")
    folder = Path(project.root) / f"before-new-extraction-{stamp}"
    folder.mkdir()
    target = folder / "project.slr"
    copy = sqlite3.connect(target)
    try:
        project.db.conn.backup(copy)
        if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ExtractionError("The copy of the review could not be read back. "
                                  "Nothing was changed.")
    finally:
        copy.close()
    return folder


def start_again(project, *, late_too: bool = True, actor: str | None = None) -> dict[str, Any]:
    """Copy the review, then clear the extraction. Returns what was done.

    ``late_too`` also reads the reports excluded after extraction again, so
    the check that puts them back compares like with like. They stay excluded.
    """
    db = project.db
    actor = actor or project.audit.actor
    gone = what_would_go(project)
    if not gone["reports"]:
        raise ExtractionError("Nothing has been extracted yet.")
    folder = _copy_review(project)
    now = utc_now()
    with db.transaction():
        for table in _CLEARED:
            db.execute(f"DELETE FROM {table}")
        db.execute("UPDATE gap_evidence SET relationship_id = NULL "
                   "WHERE relationship_id IS NOT NULL")
        db.execute("DELETE FROM relationship WHERE coder_role = 'ai'")
        db.execute("DELETE FROM report_extraction WHERE coder_role = 'ai'")
        if late_too:
            db.execute("UPDATE set_aside_extraction SET rows = '{}'")
        else:
            db.execute("DELETE FROM set_aside_extraction")
        db.execute(
            "UPDATE review_queue SET resolved_at = ?, resolution = 'extracted again' "
            "WHERE stage IN ('extract', 'synthesise') AND resolved_at IS NULL", (now,))
        db.execute(
            "UPDATE proposition SET status = 'proposed', status_reason = "
            "'The studies were extracted again; read it against the new evidence.' "
            "WHERE status IN ('accepted', 'edited')")
        project.audit.log(
            "extract", "extraction_started_again", actor=actor, entity="project", entity_id=1,
            detail=gone | {"copy": folder.name, "late_too": late_too})
    return gone | {"copy": str(folder)}


def own_answers(row: dict[str, Any]) -> dict[str, str]:
    try:
        return json.loads(row.get("own_answers") or "{}")
    except ValueError:
        return {}
