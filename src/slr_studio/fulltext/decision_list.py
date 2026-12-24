"""Reading a reviewer's list of studies to exclude from an Excel sheet."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..importers.normalise import normalise_title
from .engine import EligibilityError

__all__ = ["read_exclusion_list"]


def read_exclusion_list(
    path: str | Path, included: list[dict[str, Any]]
) -> list[tuple[int, str, str]]:
    """(record, code, reason) for each row. Any doubt about a row stops it.

    When the sheet also gives titles, each has to match its record: a list
    made for another review, or sorted by one column only, must not exclude
    the wrong study.
    """
    from openpyxl import load_workbook

    try:
        book = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise EligibilityError(f"This file could not be opened as Excel: {exc}") from exc
    try:
        for sheet in book.worksheets:
            rows = [list(r) for r in sheet.iter_rows(values_only=True)]
            for start, row in enumerate(rows[:10]):
                names = [str(v or "").strip().casefold() for v in row]
                if "id" in names and "code" in names:
                    return _read(rows[start + 1:], names, included)
    finally:
        book.close()
    raise EligibilityError("No sheet has the columns ID and Code in its first rows.")


def _read(rows, names, included) -> list[tuple[int, str, str]]:
    titles = {r["id"]: r["title"] or "" for r in included}

    def cell(row, name: str) -> str:
        if name not in names or names.index(name) >= len(row):
            return ""
        return str(row[names.index(name)] if row[names.index(name)] is not None else "").strip()

    items: list[tuple[int, str, str]] = []
    problems: list[str] = []
    seen: set[int] = set()
    for row in rows:
        raw = cell(row, "id").lstrip("#")
        if not raw:
            continue
        number = raw[:-2] if raw.endswith(".0") else raw
        if not number.isdigit() or int(number) not in titles:
            problems.append(f"{raw} is not an included study")
            continue
        record_id = int(number)
        title = cell(row, "title")
        if title and normalise_title(title) != normalise_title(titles[record_id]):
            problems.append(f"the title given for {record_id} is another study's")
            continue
        code = cell(row, "code")
        if not code:
            problems.append(f"{record_id} has no code")
            continue
        if record_id not in seen:
            seen.add(record_id)
            items.append((record_id, code, cell(row, "reason")))
    if problems:
        raise EligibilityError(
            f"{len(problems)} row(s) cannot be used, so nothing was excluded: "
            + "; ".join(problems[:6]) + ("; …" if len(problems) > 6 else "."))
    if not items:
        raise EligibilityError("The list has no studies in it.")
    return items
