"""Where on a page a quotation stands, for marking it.

A PDF viewer's search finds a quotation only when every character agrees.
Ligatures, words split at a line end and subscripts break that, and marking
the first few words instead points at the wrong place as often as the right
one. Here the page's words are compared as the quotation check compares them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .pdf import normalise_for_match

__all__ = ["QuoteMarks", "mark_quote", "find_marks"]

#: Below this share of the quoted words, the passage is not called found.
_ENOUGH = 0.6
_ELLIPSIS = re.compile(r"\[?(?:\.\s?\.\s?\.|…)\]?")

Box = tuple[float, float, float, float]


@dataclass
class QuoteMarks:
    boxes: list[Box] = field(default_factory=list)
    #: True when the words stand there exactly, False for the closest passage.
    exact: bool = False
    share: float = 0.0


def _letters(text: str) -> str:
    return normalise_for_match(text).replace(" ", "")


def _exact(piece: str, letters: str, owner: list[int], start: int) -> tuple[set[int], int] | None:
    """Words holding *piece*, read without spaces, from *start* on."""
    needle = _letters(piece)
    if not needle:
        return set(), start
    at = letters.find(needle, start)
    while at > 0 and owner[at - 1] == owner[at]:
        at = letters.find(needle, at + 1)  # it began in the middle of a word
    if at < 0:
        return None
    end = at + len(needle)
    # Everything between, so that a lone "=" leaves no hole in the marking.
    return set(range(owner[at], owner[end - 1] + 1)), end


def _closest(quote: str, words: list[str]) -> tuple[set[int], float]:
    """The run of words most like the quotation, and how much of it is there."""
    quoted = [w for w in (_letters(p) for p in quote.split()) if w]
    if len(quoted) < 4 or not words:
        return set(), 0.0
    anchor = SequenceMatcher(None, quoted, words, autojunk=False).find_longest_match()
    if anchor.size < 2:
        return set(), 0.0
    reach = len(quoted) + 45
    low = max(0, anchor.b - reach)
    around = words[low:anchor.b + anchor.size + reach]
    blocks = [b for b in SequenceMatcher(None, quoted, around, autojunk=False)
              .get_matching_blocks() if b.size]
    # A lone "the" far from the rest is chance, not the quotation.
    while len(blocks) > 1 and blocks[0].size < 3 and (
            blocks[1].b - blocks[0].b - blocks[0].size > 10):
        blocks.pop(0)
    while len(blocks) > 1 and blocks[-1].size < 3 and (
            blocks[-1].b - blocks[-2].b - blocks[-2].size > 10):
        blocks.pop()
    share = sum(b.size for b in blocks) / len(quoted)
    first, last = low + blocks[0].b, low + blocks[-1].b + blocks[-1].size - 1
    if last - first < 2 * len(quoted) + 30:
        return set(range(first, last + 1)), share
    return {low + n for b in blocks for n in range(b.b, b.b + b.size)}, share


def _lines(words: list[tuple], chosen: set[int]) -> list[Box]:
    """One box for each line of the passage, rather than one for each word."""
    boxes: list[list[float]] = []
    previous = None
    for index in sorted(chosen):
        x0, y0, x1, y1, _text, block, line = words[index][:7]
        if previous == (block, line, index - 1):
            box = boxes[-1]
            box[0], box[1] = min(box[0], x0), min(box[1], y0)
            box[2], box[3] = max(box[2], x1), max(box[3], y1)
        else:
            boxes.append([x0, y0, x1, y1])
        previous = (block, line, index)
    return [tuple(b) for b in boxes]


def mark_quote(words: list[tuple], quote: str) -> QuoteMarks:
    """Mark *quote* among *words*, as PyMuPDF's ``get_text("words")`` gives them."""
    letters, owner = "", []
    texts = []
    for index, word in enumerate(words):
        text = _letters(word[4])
        texts.append(text)
        letters += text
        owner += [index] * len(text)
    chosen: set[int] = set()
    start = 0
    for piece in _ELLIPSIS.split(quote or ""):
        found = _exact(piece, letters, owner, start)
        if found is None:
            chosen = set()
            break
        chosen |= found[0]
        start = found[1]
    if chosen:
        return QuoteMarks(_lines(words, chosen), True, 1.0)
    chosen, share = _closest(_ELLIPSIS.sub(" ", quote or ""), texts)
    if share < _ENOUGH:
        return QuoteMarks(share=share)
    return QuoteMarks(_lines(words, chosen), False, share)


def find_marks(document, quote: str, page_no: int) -> tuple[int, QuoteMarks]:
    """The page to open and what to mark there.

    The recorded page first, then its neighbours, then the rest: a page number
    can be one out, and the reviewer should not have to hunt for it.
    """
    best = (page_no, QuoteMarks())
    pages = sorted(range(1, document.page_count + 1), key=lambda n: (abs(n - page_no), n))
    for number in pages:
        marks = mark_quote(document[number - 1].get_text("words"), quote)
        if marks.exact:
            return number, marks
        if marks.boxes and marks.share > best[1].share + 0.1:
            best = (number, marks)
    return best
