"""Sending the model the parts of a paper a step needs, and no more.

A journal article is a fifth reference list and a quarter literature review.
Neither helps decide whether a study is eligible or what it found, and both
are paid for on every call. This module cuts them, under three rules:

* **What is cut is said.** The text carries a note where something was left
  out, so the model can answer "unclear" instead of assuming it held nothing.
* **When in doubt, send it.** The body is only shortened when a Methods
  heading is found where one belongs; otherwise only the reference list goes.
* **Tables and appendices after the references stay**, because manuscripts in
  press often put their results tables there.

Quotations are still checked against the whole stored paper, never against
what was sent.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["condense_pages"]

_NUM = r"(?:\(?(?:\d{1,2}(?:\.\d{1,2})*|[IVX]{1,5})[.)]?\s+)?"
_REFERENCES = re.compile(
    rf"^\s*{_NUM}(references?(?: list| cited)?|bibliography|works cited|literature cited)\s*:?\s*$",
    re.IGNORECASE)
#: What may follow a reference list and still matter.
_AFTER_REFERENCES = re.compile(
    r"^\s*(appendix|appendices|annex|supplementa(?:ry|l)\b|table\s+[A-Z]?\d+|fig(?:ure|\.)\s+[A-Z]?\d+)",
    re.IGNORECASE)
_METHODS = re.compile(
    rf"^\s*{_NUM}(?:(?:research|study)\s+)?(?:materials?\s+and\s+)?"
    r"(?:method(?:s|ology)?(?:\s+and\s+(?:materials?|data|procedures?|results|analysis))?"
    r"|(?:research|study|experimental)\s+(?:design|methods?|methodology|procedures?)"
    r"(?:\s+and\s+(?:methods?|methodology|data(?:\s+collection)?))?"
    r"|overview\s+of\s+(?:the\s+)?(?:studies|experiments)"
    r"|study\s+1\b.{0,60}|experiment\s+1\b.{0,60})\s*$",
    re.IGNORECASE)
_RESULTS = re.compile(
    rf"^\s*{_NUM}(?:data\s+analysis\s+and\s+)?"
    r"(?:results?|findings?|analysis\s+and\s+results?)(?:\s+and\s+(?:discussions?|findings?|analysis))?\s*$",
    re.IGNORECASE)
_DISCUSSION = re.compile(
    rf"^\s*{_NUM}(?:general\s+)?(?:discussions?|conclusions?)\b.{{0,40}}$", re.IGNORECASE)

_CUT = "[... {what} not shown ...]"


def _lines(pages: list[dict[str, Any]]) -> list[tuple[int, str]]:
    return [(index, line) for index, page in enumerate(pages)
            for line in (page.get("text") or "").splitlines()]


def _drop_references(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Cut the reference list; keep tables and appendices printed after it."""
    n_chars = sum(len(t) for _, t in lines) or 1
    seen = 0
    start = None
    for i, (_, text) in enumerate(lines):
        # A heading in the first two fifths is a table of contents, not the list.
        if seen > 0.4 * n_chars and _REFERENCES.match(text):
            start = i
        seen += len(text)
    if start is None:
        return lines
    page = lines[start][0]
    kept = lines[:start] + [(page, _CUT.format(what="Reference list"))]
    for i in range(start + 1, len(lines)):
        text = lines[i][1]
        if len(text) <= 160 and _AFTER_REFERENCES.match(text):
            return kept + lines[i:]
    return kept


def _first(lines, pattern, start: int, end: int) -> int | None:
    for i in range(start, end):
        text = lines[i][1]
        if len(text) <= 90 and pattern.match(text):
            return i
    return None


def _reflow(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Join lines broken only by the page width. Table rows are left alone."""
    out: list[tuple[int, str]] = []
    for page, text in lines:
        text = text.rstrip()
        if not text.strip():
            continue
        if out and out[-1][0] == page:
            before = out[-1][1]
            if (len(before) > 45 and before[-1] not in ".:;?!]" and text[0].islower()
                    and before.count("  ") < 2):
                joined = before[:-1] + text if (before.endswith("-") and before[-2:-1].isalpha()
                                                ) else f"{before} {text}"
                out[-1] = (page, joined)
                continue
        out.append((page, text))
    return out


def condense_pages(
    pages: list[dict[str, Any]], scope: str = "whole"
) -> list[dict[str, Any]]:
    """The same pages with what a step does not need taken out.

    ``scope`` is "whole" (everything but the reference list), "eligibility"
    (the opening two pages and the methods) or "extraction" (the opening page
    and everything from the methods on).
    """
    pages = sorted(pages, key=lambda p: p["page_no"])
    lines = _drop_references(_lines(pages))

    if scope in ("eligibility", "extraction") and len(pages) > 3:
        head_pages = 2 if scope == "eligibility" else 1
        body = next((i for i, (p, _) in enumerate(lines) if p >= head_pages), len(lines))
        total = sum(len(t) for _, t in lines) or 1
        methods = _first(lines, _METHODS, 0, len(lines))
        # Too late to be the methods section: probably a heading inside it.
        if methods is not None:
            before = sum(len(t) for _, t in lines[:methods])
            if before > 0.7 * total:
                methods = None
        if methods is not None:
            end = len(lines)
            if scope == "eligibility":
                # Methods up to the results, but never a sliver: a "Results"
                # heading straight after belongs to a structured abstract or to
                # a first study, and the sample may be described later.
                stop = _first(lines, _RESULTS, methods + 1, len(lines))
                if stop is None:
                    stop = _first(lines, _DISCUSSION, methods + 1, len(lines))
                if stop is not None and sum(len(t) for _, t in lines[methods:stop]) >= 1500:
                    end = stop
            chosen = list(lines[:body])
            if methods > body:
                chosen.append((lines[methods][0],
                               _CUT.format(what="Introduction and literature review")))
            chosen += lines[max(body, methods):end]
            if end < len(lines):
                chosen.append((lines[end - 1][0], _CUT.format(what="Results onwards")))
            lines = chosen

    by_page: dict[int, list[str]] = {}
    for index, text in _reflow(lines):
        by_page.setdefault(index, []).append(text)
    return [dict(pages[i]) | {"text": "\n".join(texts)} for i, texts in sorted(by_page.items())]
