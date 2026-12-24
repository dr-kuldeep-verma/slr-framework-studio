"""The manuscript as a Word document."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..core.db import utc_now
from .engine import CITATION, SECTIONS, ManuscriptEngine

__all__ = ["render_citations", "write_manuscript"]


def _authors(raw: Any) -> list[str]:
    try:
        names = json.loads(raw or "[]")
    except (TypeError, ValueError):
        names = re.split(r"\s*;\s*", str(raw or ""))
    out = []
    for name in names if isinstance(names, list) else []:
        name = re.sub(r"\(.*?\)", "", str(name)).strip(" ,")
        if name:
            out.append(name)
    return out


def _surname(name: str) -> str:
    if "," in name:
        return name.split(",")[0].strip()
    parts = name.split()
    # "Shi J." gives the family name first; "Jing Shi" gives it last.
    if len(parts) > 1 and re.fullmatch(r"(?:[A-Z]\.?-?){1,4}", parts[-1]):
        return " ".join(parts[:-1])
    return parts[-1] if parts else name


def _records(project, ids: list[int]) -> dict[int, dict[str, Any]]:
    """The cited records, with a/b suffixes where author and year repeat."""
    rows: dict[int, dict[str, Any]] = {}
    groups: dict[tuple[str, Any], list[int]] = defaultdict(list)
    for record_id in ids:
        row = project.db.query_one("SELECT * FROM record WHERE id = ?", (record_id,))
        if row is None:
            continue
        data = dict(row)
        names = _authors(data.get("authors"))
        surnames = [_surname(n) for n in names]
        data["names"] = names
        data["who"] = (
            _short_title(data["title"]) if not surnames else
            surnames[0] if len(surnames) == 1 else
            f"{surnames[0]} & {surnames[1]}" if len(surnames) == 2 else
            f"{surnames[0]} et al.")
        data["when"] = str(data.get("year") or "n.d.")
        rows[record_id] = data
        groups[data["who"], data["when"]].append(record_id)
    for same in groups.values():
        if len(same) > 1:
            same.sort(key=lambda i: (" ".join(rows[i]["names"]), rows[i]["title"] or ""))
            for n, record_id in enumerate(same):
                rows[record_id]["when"] += chr(97 + n)
    return rows


def _short_title(title: str | None) -> str:
    words = (title or "Untitled").split()
    return f"“{' '.join(words[:4])}”"


def render_citations(project, texts: list[str]) -> tuple[list[str], list[str]]:
    """The texts with authors and years in place, and their reference list."""
    ids: list[int] = []
    for text in texts:
        for match in CITATION.finditer(text):
            ids += [int(n) for n in re.findall(r"\d+", match[0]) if int(n) not in ids]
    records = _records(project, ids)

    def replace(match: re.Match) -> str:
        if match[2]:
            row = records.get(int(match[2]))
            return (f"{row['who'].replace(' & ', ' and ')} ({row['when']})" if row
                    else f"[record {match[2]} not found]")
        found, lost = [], []
        for n in re.findall(r"\d+", match[1]):
            row = records.get(int(n))
            (found if row else lost).append(
                f"{row['who']}, {row['when']}" if row else f"record {n} not found")
        return "(" + "; ".join(sorted(found, key=str.casefold) + lost) + ")"

    references = []
    for row in records.values():
        names = row["names"]
        who = (", ".join(names[:-1]) + ", & " + names[-1] if 1 < len(names) <= 20
               else ", ".join(names[:19]) + ", … " + names[-1] if len(names) > 20
               else names[0] if names else _short_title(row["title"]))
        title = (row["title"] or "Untitled").strip().rstrip(".")
        volume = f", *{row['volume']}*" if row.get("volume") else ""
        volume += f"({row['issue']})" if row.get("issue") and volume else ""
        pages = f", {row['pages']}" if row.get("pages") else ""
        doi = f" https://doi.org/{row['doi']}" if row.get("doi") else ""
        references.append(
            f"{who} ({row['when']}). {title}{'' if title.endswith('?') else '.'} "
            f"*{row.get('journal') or 'Publication not recorded'}*{volume}{pages}.{doi}")
    return ([CITATION.sub(replace, t) for t in texts],
            sorted(references, key=lambda r: r.replace("*", "").casefold()))


def _runs(paragraph, text: str) -> None:
    for part in re.split(r"(\*\*.+?\*\*|\*[^*\n]+?\*|\[ADD REFERENCE.*?\])", text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            paragraph.add_run(part[2:-2]).bold = True
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            paragraph.add_run(part[1:-1]).italic = True
        else:
            run = paragraph.add_run(part)
            if part.startswith("[ADD REFERENCE"):
                from docx.enum.text import WD_COLOR_INDEX

                run.font.highlight_color = WD_COLOR_INDEX.YELLOW


def write_manuscript(project, path: str | Path) -> Path:
    """Every section written so far, the tables, the figures and references.

    The AI-use statement is always there: it comes from the call log, and no
    argument leaves it out.
    """
    from docx import Document
    from docx.shared import Inches, Pt

    from ..exports.documents import _add_table
    from ..exports.methods import ai_use_statement

    engine = ManuscriptEngine(project, None)
    have = engine.sections()
    sections = [s for s in SECTIONS if s.key in have]
    texts, references = render_citations(project, [have[s.key]["text"] for s in sections])

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = Document()
    normal = document.styles["Normal"]
    normal.font.name, normal.font.size = "Times New Roman", Pt(11.5)
    normal.paragraph_format.line_spacing = 1.25
    document.add_heading(project.info()["title"], level=0)
    document.add_paragraph("[Author names, affiliations and correspondence]")

    for section, text in zip(sections, texts):
        document.add_heading(section.title, level=1)
        for block in re.split(r"\n\s*\n", text):
            block = block.strip()
            if not block:
                continue
            heading = re.match(r"#{2,4} (.+)", block)
            if heading:
                document.add_heading(heading[1].strip(), level=2)
                block = block[heading.end():].strip()
                if not block:
                    continue
            lines = block.split("\n")
            numbered = all(re.match(r"\s*(?:\d+\.|[-*])\s", line) for line in lines)
            if numbered:
                style = "List Number" if re.match(r"\s*\d", lines[0]) else "List Bullet"
                for line in lines:
                    _runs(document.add_paragraph(style=style),
                          re.sub(r"^\s*(?:\d+\.|[-*])\s+", "", line))
            else:
                _runs(document.add_paragraph(), " ".join(lines))
        if section.key == "results":
            links = [r for r in engine._links() if r["n_datasets"] >= 3][:30]
            if links:
                document.add_paragraph().add_run(
                    "Table. Best-studied links and the direction of their evidence").bold = True
                table = _add_table(
                    document,
                    ["Predictor", "Outcome", "Direction", "Grade", "Studies", "For",
                     "Against", "No effect"],
                    [[r["predictor"], r["outcome"], r["direction"], r["grade"],
                      r["n_datasets"], r["n_agree"], r["n_oppose"], r["n_null"]]
                     for r in links])
                table.autofit = False
                for row in table.rows:
                    for cell, width in zip(row.cells, (1.6, 1.5, .7, .75, .55, .4, .55, .6)):
                        cell.width = Inches(width)
        if section.key == "framework":
            figures = project.exports_dir / "figures"
            for image in sorted(figures.glob("*integrated*.png")) if figures.is_dir() else []:
                document.add_picture(str(image), width=Inches(6))
                document.add_paragraph().add_run(
                    "Figure. The integrated framework, drawn from the graded links").bold = True

    document.add_heading("Use of artificial intelligence", level=1)
    document.add_paragraph(ai_use_statement(project))
    document.add_heading("References", level=1)
    if not references:
        document.add_paragraph("(No included study is cited yet.)")
    for reference in references:
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.left_indent = Inches(0.4)
        paragraph.paragraph_format.first_line_indent = Inches(-0.4)
        _runs(paragraph, reference)
    missing = [s.title for s in SECTIONS if s.key not in have]
    note = document.add_paragraph()
    note.add_run(
        f"Draft written {utc_now()[:10]} by SLR Framework Studio. Check every statement "
        "against its studies before submitting, and delete this note."
        + (f" Not written yet: {', '.join(missing)}." if missing else "")).italic = True
    document.save(str(path))
    return path
