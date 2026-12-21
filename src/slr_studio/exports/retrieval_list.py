"""The list of reports to retrieve, as an Excel workbook.

Getting full texts is the one stage the application cannot do for the
reviewer: they go to the library site, sign in and save each PDF themselves.
That is easier from a spreadsheet they can sort, filter, tick off and share
with a colleague or librarian than from a list inside the application.

Two sheets:

* **To retrieve** -- one row per report sought, those still to find first,
  with clickable DOI and open-access links and a suggested file name. A PDF
  saved under that name is matched to its record by the number in the name.
* **Summary** -- how many are retrieved, still to find, not retrievable or
  abstract only, matching the PRISMA "reports sought" box.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

__all__ = ["write_retrieval_list", "suggested_filename", "record_id_from_filename"]

_HEADER_FILL = PatternFill("solid", fgColor="E5EDFF")
_PENDING_FILL = PatternFill("solid", fgColor="FFF4E0")
_HEADER_FONT = Font(bold=True)
_LINK_FONT = Font(color="1F4FB4", underline="single")
_WRAP = Alignment(vertical="top", wrap_text=True)
_TOP = Alignment(vertical="top")

_STATUS_WORDS = {
    "pending": "Still to find",
    "retrieved": "Retrieved",
    "not_retrieved": "Not retrieved",
    "abstract_only": "Abstract only",
}
#: Still-to-find first, so the work is at the top.
_STATUS_ORDER = {"pending": 0, "not_retrieved": 1, "abstract_only": 2, "retrieved": 3}

_NAME_PREFIX = re.compile(r"^\s*R0*(\d+)(?=\D|$)", re.IGNORECASE)


def _first_author_surname(authors: list[Any]) -> str:
    if not authors:
        return ""
    first = str(authors[0]).strip()
    surname = first.split(",")[0].strip() if "," in first else first.split(" ")[-1]
    return re.sub(r"[^\w\-]+", "", surname)[:30]


def suggested_filename(record: dict[str, Any]) -> str:
    """'R0123 Smith 2024.pdf': the number ties the file to its record."""
    parts = [f"R{int(record['id']):04d}"]
    surname = _first_author_surname(record.get("authors") or [])
    if surname:
        parts.append(surname)
    if record.get("year"):
        parts.append(str(record["year"]))
    return " ".join(parts) + ".pdf"


def record_id_from_filename(name: str) -> int | None:
    """The record number in a file named as the retrieval list suggests."""
    match = _NAME_PREFIX.match(Path(name).stem)
    return int(match.group(1)) if match else None


def _link(cell, url: str, text: str | None = None) -> None:
    if not url:
        return
    cell.value = text or url
    cell.hyperlink = url
    cell.font = _LINK_FONT


def write_retrieval_list(project, path: str | Path | None = None) -> Path:
    """Write the retrieval list and return where it went."""
    from ..fulltext.retrieval import RetrievalService

    path = Path(path) if path else project.exports_dir / "retrieval-list.xlsx"
    rows = RetrievalService(project).retrieval_list()
    rows.sort(key=lambda r: (_STATUS_ORDER.get(r["status"], 9), r["id"]))

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "To retrieve"
    headers = [
        ("No.", 6), ("Record", 8), ("Status", 14), ("Got it", 8),
        ("At screening", 12), ("First author", 18), ("Year", 7), ("Title", 60),
        ("Journal", 28), ("DOI", 26), ("DOI link", 30),
        ("Free copy (open access)", 40), ("Open-access status", 16),
        ("Save the PDF as", 26), ("File attached", 26), ("Reason (not retrieved)", 30),
    ]
    for column, (name, width) in enumerate(headers, start=1):
        cell = sheet.cell(row=1, column=column, value=name)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _WRAP
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.freeze_panes = "A2"

    for index, record in enumerate(rows, start=1):
        row = index + 1
        status = record["status"]
        best = next((loc for loc in record["oa_locations"] if loc.get("url")), None)
        authors = record.get("authors") or []
        first_author = str(authors[0]) if authors else ""
        if len(authors) > 1:
            first_author += " et al."
        values = [
            index, record["id"], _STATUS_WORDS.get(status, status),
            "✓" if status == "retrieved" else "",
            record.get("screening_decision", ""), first_author, record.get("year") or "",
            record.get("title") or "", record.get("journal") or "", record.get("doi") or "",
            None, None,
            record["oa_status"] or ("not looked up" if not record["looked_up"] else ""),
            suggested_filename(record), record.get("filename") or "",
            record.get("reason") or "",
        ]
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row=row, column=column, value=value)
            cell.alignment = _WRAP if column in (8, 9, 16) else _TOP
            if status == "pending":
                cell.fill = _PENDING_FILL
        _link(sheet.cell(row=row, column=11), record.get("doi_link") or "")
        if best:
            _link(sheet.cell(row=row, column=12), best["url"])
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(len(rows) + 1, 1)}"

    summary = workbook.create_sheet("Summary")
    counts: dict[str, int] = {}
    for record in rows:
        counts[record["status"]] = counts.get(record["status"], 0) + 1
    n_free = sum(1 for r in rows if r["status"] == "pending" and r["oa_locations"])
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        ("Review", project.info().get("title") or ""),
        ("Written", stamp),
        ("", ""),
        ("Reports sought", len(rows)),
        ("Retrieved", counts.get("retrieved", 0)),
        ("Still to find", counts.get("pending", 0)),
        ("  of which a free copy is known", n_free),
        ("Not retrieved", counts.get("not_retrieved", 0)),
        ("Abstract only", counts.get("abstract_only", 0)),
        ("", ""),
        ("How to use this list",
         "Work down the orange rows. Open the free copy if there is one, "
         "otherwise the DOI link through your library. Save each PDF under "
         "the name in 'Save the PDF as' and drop the files on the Retrieve "
         "page: the R-number ties each file to its record. A report you "
         "cannot get is marked on the Retrieve page with Mark as not "
         "retrieved…, with the reason."),
        ("", ""),
        ("Never", "This list gives links; the application never downloads "
                  "from a paywalled site or uses your library login."),
    ]
    for row, (label, value) in enumerate(lines, start=1):
        summary.cell(row=row, column=1, value=label).font = _HEADER_FONT
        cell = summary.cell(row=row, column=2, value=value)
        cell.alignment = _WRAP
    summary.column_dimensions["A"].width = 32
    summary.column_dimensions["B"].width = 90

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    project.audit.log(
        "retrieve", "retrieval_list_exported",
        detail={"path": path.name, "n_sought": len(rows),
                "n_pending": counts.get("pending", 0)},
    )
    return path
